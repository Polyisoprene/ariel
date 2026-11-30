import asyncio
import aiosqlite
from contextlib import asynccontextmanager
from typing import AsyncIterator, List, Optional
from nonebot import logger
from arielbot.paths import data_path

#: 事务锁的最长等待时间，超时说明有跨 Task 的嵌套误用
_LOCK_TIMEOUT: float = 30.0


class DatabaseManager:
    """SQLite 访问层。

    连接模型：整个进程复用**一条** aiosqlite 连接，用 asyncio.Lock 串行化写事务。
    原实现每次 ``transaction()`` 都新建连接并重设 PRAGMA；动态检查每 8 秒就要为
    每条动态开 3~4 个事务，大量短连接在 WAL 下既浪费也有 ``database is locked``
    的风险。改为连接复用的同时保留原有事务语义：

    - 顶层调用：加锁 → BEGIN → yield → COMMIT / ROLLBACK
    - 嵌套调用（同一 Task）：直接复用当前事务，不再 BEGIN，避免
      ``cannot start a transaction within a transaction``
    """

    def __init__(self, db_path: Optional[str] = None):
        self._db_path: str = db_path or data_path("data.sqlite")
        self._initialized: bool = False
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock: asyncio.Lock = asyncio.Lock()
        self._owner: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------ 连接

    async def _get_conn(self) -> aiosqlite.Connection:
        if self._conn is not None:
            return self._conn
        conn = await aiosqlite.connect(self._db_path)
        await conn.execute("PRAGMA journal_mode = WAL")
        await conn.execute("PRAGMA busy_timeout = 5000")
        await conn.execute("PRAGMA foreign_keys = ON")
        await conn.commit()
        self._conn = conn
        return conn

    async def close(self) -> None:
        if self._conn is not None:
            try:
                await self._conn.close()
            except Exception as e:
                logger.warning(f"关闭数据库连接失败: {e!r}")
            finally:
                self._conn = None
                self._initialized = False

    # ------------------------------------------------------------------ 事务

    async def initialize(self) -> None:
        """显式初始化 schema（迁移 + 建表 + 建索引），不开启事务。

        需要在事务之外做一次性准备时使用（例如测试夹具），避免为了「先把表建
        出来」而长期占用一个事务。
        """
        conn = await self._get_conn()
        await self._lock.acquire()
        try:
            cursor = await conn.cursor()
            try:
                await self._ensure_initialized(cursor, conn)
            finally:
                await cursor.close()
        finally:
            self._lock.release()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Cursor]:
        conn = await self._get_conn()
        task = asyncio.current_task()

        # 嵌套调用：当前任务已在事务中，复用连接，不再 BEGIN
        if self._owner is task:
            cursor = await conn.cursor()
            try:
                yield cursor
            finally:
                await cursor.close()
            return

        # 用带超时的 acquire：若有人在事务未结束时跨 task 再次进入，宁可快速
        # 失败给出明确原因，也不要静默死锁把整个定时任务拖死
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout=_LOCK_TIMEOUT)
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"等待数据库锁超过 {_LOCK_TIMEOUT:.0f}s：疑似有未结束的事务被"
                f"跨 Task 复用（transaction() 只支持同一 Task 内嵌套）"
            ) from None

        self._owner = task
        cursor = await conn.cursor()
        try:
            await self._ensure_initialized(cursor, conn)
            await cursor.execute("BEGIN")
            yield cursor
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise
        finally:
            self._owner = None
            await cursor.close()
            self._lock.release()

    async def _ensure_initialized(
        self, cursor: aiosqlite.Cursor, conn: aiosqlite.Connection
    ) -> None:
        if self._initialized:
            return
        await self._migrate(cursor)
        await self._create_tables(cursor)
        await self._create_indexes(cursor)
        await conn.commit()
        self._initialized = True

    # ------------------------------------------------------------------ schema

    async def _create_tables(self, cursor: aiosqlite.Cursor) -> None:
        await cursor.executescript("""
            CREATE TABLE IF NOT EXISTS subTarget (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nickname TEXT NOT NULL,
                uid TEXT NOT NULL UNIQUE,
                live_status INTEGER NOT NULL DEFAULT 1 CHECK(live_status IN (0, 1))
            );
            CREATE TABLE IF NOT EXISTS subChannel (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT NOT NULL,
                groupId INTEGER NOT NULL,
                bot INTEGER NOT NULL,
                live_active INTEGER NOT NULL DEFAULT 1 CHECK(live_active IN (0, 1)),
                dyn_active INTEGER NOT NULL DEFAULT 1 CHECK(dyn_active IN (0, 1)),
                FOREIGN KEY (uid) REFERENCES subTarget(uid) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS botStatus (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bot INTEGER NOT NULL,
                groupId INTEGER NOT NULL,
                push_active INTEGER NOT NULL DEFAULT 1 CHECK(push_active IN (0, 1)),
                bot_active INTEGER NOT NULL DEFAULT 1 CHECK(bot_active IN (0, 1)),
                UNIQUE(bot, groupId)
            );
            CREATE TABLE IF NOT EXISTS Cookie (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cookie BLOB NOT NULL,
                refresh_token TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS Dynamic (
                dyn_id TEXT NOT NULL PRIMARY KEY,
                uname TEXT NOT NULL,
                dyn_content BLOB NOT NULL,
                created_at TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS DynamicArchive (
                dyn_id TEXT NOT NULL PRIMARY KEY,
                uname TEXT NOT NULL,
                dyn_content BLOB NOT NULL,
                archived_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                created_at TIMESTAMP
            );
        """)

    @staticmethod
    async def _table_exists(cursor: aiosqlite.Cursor, name: str) -> bool:
        await cursor.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        )
        return (await cursor.fetchone()) is not None

    @staticmethod
    async def _columns(cursor: aiosqlite.Cursor, table: str) -> List[str]:
        await cursor.execute(f"PRAGMA table_info({table})")
        return [row[1] for row in await cursor.fetchall()]

    async def _migrate(self, cursor: aiosqlite.Cursor) -> None:
        await self._migrate_dynamic(cursor)
        await self._migrate_subchennal(cursor)
        await self._migrate_archive(cursor)

    async def _migrate_dynamic(self, cursor: aiosqlite.Cursor) -> None:
        """Dynamic 表补 created_at 列（历史动态没有发布时间）。"""
        try:
            if not await self._table_exists(cursor, "Dynamic"):
                return
            if "created_at" in await self._columns(cursor, "Dynamic"):
                return
            await cursor.execute("ALTER TABLE Dynamic ADD COLUMN created_at TIMESTAMP")
            await cursor.execute(
                "UPDATE Dynamic SET created_at = datetime('now', '+8 hours')"
            )
            logger.info("数据库迁移：Dynamic 表已补 created_at 列")
        except Exception as e:
            logger.warning(f"Dynamic 表迁移跳过: {e!r}")

    async def _migrate_subchennal(self, cursor: aiosqlite.Cursor) -> None:
        """把历史拼写错误的 subChennal 并入 subChannel 后删除。

        原实现无条件 RENAME，一旦 subChannel 已存在就永久失败，于是每次启动都
        打印一条 ``subChennal rename skipped``。实际两张表可能同时存在（改名
        失败留下的残留）。这里改为：能改名就改名，不能就搬运数据后 DROP，
        保证迁移幂等且不丢数据。
        """
        try:
            if not await self._table_exists(cursor, "subChennal"):
                return
            if await self._table_exists(cursor, "subChannel"):
                await cursor.execute("""
                    INSERT OR IGNORE INTO subChannel
                        (uid, groupId, bot, live_active, dyn_active)
                    SELECT uid, groupId, bot, live_active, dyn_active
                    FROM subChennal
                """)
                moved = cursor.rowcount
                await cursor.execute("DROP TABLE subChennal")
                logger.info(f"数据库迁移：subChennal 已合并 {moved} 行并删除")
            else:
                await cursor.execute("ALTER TABLE subChennal RENAME TO subChannel")
                logger.info("数据库迁移：subChennal 已重命名为 subChannel")
        except Exception as e:
            logger.warning(f"subChennal 迁移跳过: {e!r}")

    async def _migrate_archive(self, cursor: aiosqlite.Cursor) -> None:
        """DynamicArchive 补 created_at 列。

        归档表原来只有 archived_at（UTC，默认 CURRENT_TIMESTAMP），把动态自身的
        发布时间丢掉了，导致归档内容无法按发布时间检索或清理。已有行用
        archived_at + 8h 回填，与 Dynamic.created_at 的本地时间口径对齐。
        """
        try:
            if not await self._table_exists(cursor, "DynamicArchive"):
                return
            if "created_at" in await self._columns(cursor, "DynamicArchive"):
                return
            await cursor.execute(
                "ALTER TABLE DynamicArchive ADD COLUMN created_at TIMESTAMP"
            )
            await cursor.execute(
                "UPDATE DynamicArchive SET created_at = datetime(archived_at, '+8 hours') "
                "WHERE created_at IS NULL"
            )
            logger.info("数据库迁移：DynamicArchive 已补 created_at 并从 archived_at 回填")
        except Exception as e:
            logger.warning(f"DynamicArchive 迁移跳过: {e!r}")

    async def _create_indexes(self, cursor: aiosqlite.Cursor) -> None:
        await cursor.executescript("""
            CREATE INDEX IF NOT EXISTS idx_subchannel_uid ON subChannel(uid);
            CREATE INDEX IF NOT EXISTS idx_subchannel_group_bot
                ON subChannel(groupId, bot);
            CREATE INDEX IF NOT EXISTS idx_botstatus_group_bot
                ON botStatus(groupId, bot);
        """)
        try:
            await cursor.executescript("""
                CREATE UNIQUE INDEX IF NOT EXISTS uidx_subchannel_uid_group_bot
                    ON subChannel(uid, groupId, bot);
            """)
        except Exception as e:
            logger.warning(f"subChannel 唯一索引建立跳过: {e!r}")
        # created_at 索引依赖迁移后的列，单独处理，缺列就跳过
        for ddl in (
            "CREATE INDEX IF NOT EXISTS idx_dynamic_created ON Dynamic(created_at);",
            "CREATE INDEX IF NOT EXISTS idx_archive_created ON DynamicArchive(created_at);",
        ):
            try:
                await cursor.execute(ddl)
            except Exception as e:
                logger.warning(f"索引创建跳过({ddl.split()[5]}): {e!r}")
