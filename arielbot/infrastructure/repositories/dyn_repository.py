from typing import Optional, Tuple
from nonebot import logger
from arielbot.domain.interfaces.repository import DynCacheRepository
from arielbot.infrastructure.database import DatabaseManager

#: created_at 统一使用本地时间（+8h），与 Dynamic.created_at 口径保持一致
_LOCAL_NOW = "datetime('now', '+8 hours')"


class SqlDynCacheRepository(DynCacheRepository):
    def __init__(self, db: DatabaseManager):
        self._db = db

    async def exists(self, dyn_id: str) -> bool:
        """热表或归档表里存在即算存在。

        只查热表的话，动态被归档后会重新被判为「新动态」，一旦它再次出现在
        关注流里就会被重复推送。
        """
        async with self._db.transaction() as cursor:
            await cursor.execute(
                "SELECT 1 FROM Dynamic WHERE dyn_id=? "
                "UNION ALL SELECT 1 FROM DynamicArchive WHERE dyn_id=? LIMIT 1",
                (dyn_id, dyn_id),
            )
            return (await cursor.fetchone()) is not None

    async def save(self, dyn_id: str, uname: str, content: bytes) -> None:
        async with self._db.transaction() as cursor:
            await cursor.execute(
                "INSERT OR IGNORE INTO Dynamic (dyn_id, uname, dyn_content, created_at) "
                f"VALUES (?, ?, ?, {_LOCAL_NOW})",
                (dyn_id, uname, content),
            )

    async def find(self, dyn_id: str) -> Optional[bytes]:
        async with self._db.transaction() as cursor:
            await cursor.execute(
                "SELECT dyn_content FROM Dynamic WHERE dyn_id=?",
                (dyn_id,),
            )
            row = await cursor.fetchone()
            if row:
                return row[0]
            await cursor.execute(
                "SELECT dyn_content FROM DynamicArchive WHERE dyn_id=?",
                (dyn_id,),
            )
            row = await cursor.fetchone()
            return row[0] if row else None

    async def archive_old_dynamics(self, days: int = 7) -> None:
        """把超过 days 天的动态从热表移到归档表。

        归档时必须一并带上 created_at，否则动态的发布时间在归档后永久丢失，
        既无法按时间检索，也无法据此做后续清理。
        """
        offset = f"-{days} days"
        cutoff = "datetime('now', '+8 hours', ?)"
        async with self._db.transaction() as cursor:
            await cursor.execute(
                "INSERT OR IGNORE INTO DynamicArchive "
                "(dyn_id, uname, dyn_content, created_at) "
                "SELECT dyn_id, uname, dyn_content, created_at FROM Dynamic "
                f"WHERE created_at IS NOT NULL AND created_at < {cutoff}",
                (offset,),
            )
            await cursor.execute(
                "DELETE FROM Dynamic "
                f"WHERE created_at IS NOT NULL AND created_at < {cutoff}",
                (offset,),
            )
            removed = cursor.rowcount
        logger.info(f"动态归档：已迁移 {days} 天前的动态，热表清除 {max(removed, 0)} 条")

    async def prune_archive(self, days: int) -> int:
        """清理归档表中早于 days 天的记录，返回删除行数。

        默认不启用（retention<=0 直接返回 0），避免误删历史数据：
        ``/sd <id>`` 依赖归档表查询老动态。
        """
        if days <= 0:
            return 0
        async with self._db.transaction() as cursor:
            await cursor.execute(
                "DELETE FROM DynamicArchive "
                "WHERE created_at IS NOT NULL AND created_at < datetime('now', '+8 hours', ?)",
                (f"-{days} days",),
            )
            return cursor.rowcount if cursor.rowcount > 0 else 0

    async def stats(self) -> Tuple[int, int]:
        """返回 (热表条数, 归档条数)，用于定期观测数据规模。"""
        async with self._db.transaction() as cursor:
            await cursor.execute("SELECT COUNT(*) FROM Dynamic")
            hot = (await cursor.fetchone())[0]
            await cursor.execute("SELECT COUNT(*) FROM DynamicArchive")
            cold = (await cursor.fetchone())[0]
            return int(hot), int(cold)
