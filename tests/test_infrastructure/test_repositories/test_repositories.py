import pytest
from arielbot.infrastructure.database import DatabaseManager


class TestDatabaseManager:
    @pytest.fixture
    def db(self, tmp_path):
        # transaction() 每次打开新连接, :memory: 下每个连接是独立空库,
        # 必须使用持久化的临时文件数据库
        return DatabaseManager(str(tmp_path / "test.sqlite"))

    @pytest.mark.asyncio
    async def test_transaction_creates_tables(self, db):
        async with db.transaction() as cursor:
            await cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [r[0] for r in await cursor.fetchall()]
            assert "subTarget" in tables
            assert "subChannel" in tables
            assert "botStatus" in tables
            assert "Cookie" in tables
            assert "Dynamic" in tables
            assert "DynamicArchive" in tables

    @pytest.mark.asyncio
    async def test_transaction_commit(self, db):
        async with db.transaction() as cursor:
            await cursor.execute(
                "INSERT INTO subTarget (uid, nickname) VALUES (?, ?)",
                ("1", "test"),
            )
        async with db.transaction() as cursor:
            await cursor.execute("SELECT uid FROM subTarget WHERE uid='1'")
            row = await cursor.fetchone()
            assert row is not None

    @pytest.mark.asyncio
    async def test_transaction_rollback_on_error(self, db):
        async with db.transaction() as cursor:
            await cursor.execute(
                "INSERT INTO subTarget (uid, nickname) VALUES (?, ?)",
                ("1", "test"),
            )
        with pytest.raises(RuntimeError):
            async with db.transaction() as cursor:
                await cursor.execute(
                    "INSERT INTO subTarget (uid, nickname) VALUES (?, ?)",
                    ("2", "dup"),
                )
                raise RuntimeError("force rollback")
        async with db.transaction() as cursor:
            await cursor.execute("SELECT nickname FROM subTarget WHERE uid='1'")
            row = await cursor.fetchone()
            assert row[0] == "test"
            # 第二个事务的插入应随回滚丢弃
            await cursor.execute("SELECT 1 FROM subTarget WHERE uid='2'")
            assert await cursor.fetchone() is None


class TestSubRepositories:
    @pytest.fixture
    async def db(self, tmp_path):
        manager = DatabaseManager(str(tmp_path / "test.sqlite"))
        # 用 initialize() 建表，而不是长期占着一个事务：
        # 事务是按 Task 归属的，夹具里开着会在测试体内再次进入时被锁挡住
        await manager.initialize()
        yield manager

    @pytest.mark.asyncio
    async def test_sub_target_repository(self, db):
        from arielbot.infrastructure.repositories.target_repository import SqlSubTargetRepository
        repo = SqlSubTargetRepository(db)
        await repo.save("1", "name")
        target = await repo.get("1")
        assert target.nickname == "name"
        await repo.update("newname", "1")
        target = await repo.get("1")
        assert target.nickname == "newname"
        await repo.delete("1")
        assert await repo.get("1") is None

    @pytest.mark.asyncio
    async def test_sub_channel_repository_save_get_update_delete(self, db):
        from arielbot.infrastructure.repositories.target_repository import SqlSubTargetRepository
        from arielbot.infrastructure.repositories.sub_repository import SqlSubChannelRepository
        # subChannel 外键引用 subTarget,必须先建 target 行
        await SqlSubTargetRepository(db).save("1", "name")
        repo = SqlSubChannelRepository(db)
        await repo.save("1", 100, 200)
        ch = await repo.get("1", 100, 200)
        assert ch.live_active is True
        assert ch.dyn_active is True
        await repo.update(False, False, "1", 100, 200)
        ch = await repo.get("1", 100, 200)
        assert ch.live_active is False
        assert ch.dyn_active is False
        await repo.delete("1", 100, 200)
        assert await repo.get("1", 100, 200) is None

    @pytest.mark.asyncio
    async def test_bot_status_repository(self, db):
        from arielbot.infrastructure.repositories.bot_repository import SqlBotStatusRepository
        repo = SqlBotStatusRepository(db)
        assert await repo.get(1, 2) is None
        await repo.save(1, 2, True, True)
        status = await repo.get(1, 2)
        assert status.push_active is True
        await repo.update_push(1, 2, False)
        status = await repo.get(1, 2)
        assert status.push_active is False
        await repo.update_active(1, False)
        status = await repo.get(1, 2)
        assert status.bot_active is False
        bots = await repo.list_all_bots()
        assert 1 in bots
        await repo.deactivate_all()
        status = await repo.get(1, 2)
        assert status.bot_active is False

    @pytest.mark.asyncio
    async def test_cookie_repository(self, db):
        from arielbot.infrastructure.repositories.cookie_repository import SqlCookieRepository
        repo = SqlCookieRepository(db)
        assert await repo.get() is None
        await repo.save(b"data", "token")
        row = await repo.get()
        assert row[0] == b"data"
        # save 原子替换:旧 cookie 在同一事务内被清掉
        await repo.save(b"data2", "token2")
        row = await repo.get()
        assert row[0] == b"data2"
        await repo.update(b"new", "token3", "token2")
        row = await repo.get()
        assert row[0] == b"new"
        await repo.clear()
        assert await repo.get() is None

    @pytest.mark.asyncio
    async def test_dyn_cache_repository(self, db):
        from arielbot.infrastructure.repositories.dyn_repository import SqlDynCacheRepository
        repo = SqlDynCacheRepository(db)
        assert await repo.exists("1") is False
        await repo.save("1", "up", b"content")
        assert await repo.exists("1") is True
        assert await repo.find("1") == b"content"

    @pytest.mark.asyncio
    async def test_archived_dynamic_still_exists(self, db):
        # 回归测试:归档到 DynamicArchive 后 exists 仍返回 True,避免重复推送
        from arielbot.infrastructure.repositories.dyn_repository import SqlDynCacheRepository
        repo = SqlDynCacheRepository(db)
        await repo.save("1", "up", b"content")
        # 回拨 created_at 使其满足归档阈值
        async with db.transaction() as cursor:
            await cursor.execute(
                "UPDATE Dynamic SET created_at = datetime('now', '+8 hours', '-10 days') "
                "WHERE dyn_id='1'"
            )
        await repo.archive_old_dynamics(days=7)
        assert await repo.find("1") == b"content"
        assert await repo.exists("1") is True
