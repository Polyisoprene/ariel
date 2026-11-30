from typing import Optional, Tuple
from arielbot.domain.interfaces.repository import CookieRepository
from arielbot.infrastructure.database import DatabaseManager


class SqlCookieRepository(CookieRepository):
    def __init__(self, db: DatabaseManager):
        self._db = db

    async def get(self) -> Optional[Tuple[bytes, str]]:
        async with self._db.transaction() as cursor:
            await cursor.execute("SELECT cookie, refresh_token FROM Cookie ORDER BY id DESC LIMIT 1")
            return await cursor.fetchone()

    async def save(self, cookie_blob: bytes, refresh_token: str) -> None:
        """清空旧 cookie 并写入新的，同一事务内完成。

        分成「先 clear 再 save」两步时，中间若失败/崩溃会留下完全没有 cookie
        的状态，下次启动判定为未登录。这里合并为原子操作，库里始终只有一份
        有效 cookie。
        """
        async with self._db.transaction() as cursor:
            await cursor.execute("DELETE FROM Cookie")
            await cursor.execute(
                "INSERT INTO Cookie (cookie, refresh_token) VALUES (?, ?)",
                (cookie_blob, refresh_token),
            )

    async def update(self, cookie_blob: bytes, refresh_token: str,
                     old_refresh_token: str) -> None:
        async with self._db.transaction() as cursor:
            await cursor.execute(
                "UPDATE Cookie SET cookie=?, refresh_token=? WHERE refresh_token=?",
                (cookie_blob, refresh_token, old_refresh_token),
            )

    async def clear(self) -> None:
        async with self._db.transaction() as cursor:
            await cursor.execute("DELETE FROM Cookie")