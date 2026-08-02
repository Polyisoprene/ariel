from typing import Optional
import asyncio
from nonebot import get_bot, logger
from nonebot.adapters.onebot.v11 import Bot, MessageSegment
from arielbot.domain.interfaces.bot_client import BotClient as BotClientABC

import httpx

_IMAGE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"
    ),
    "Referer": "https://www.bilibili.com/",
}

_SEND_TIMEOUT = 30.0


class BotClient(BotClientABC):
    def __init__(self, client: Optional[httpx.AsyncClient] = None) -> None:
        self._http = client if client is not None else httpx.AsyncClient()
        self._own_client = client is None
        self._cover_cache: dict[str, bytes] = {}

    async def send_group_msg(self, group_id: int, bot_id: int,
                              text: str = "", image: Optional[bytes] = None,
                              cover: Optional[str] = None) -> None:
        try:
            bot: Bot = get_bot(str(bot_id))
        except (KeyError, ValueError):
            logger.warning(f"Bot {bot_id} not connected, skip sending message to group {group_id}")
            return
        message = MessageSegment.text(text)
        if image:
            message += MessageSegment.image(image)
        if cover:
            image_data = await self._download_image(cover)
            if image_data is not None:
                message += MessageSegment.image(image_data)
        try:
            await asyncio.wait_for(
                bot.send_group_msg(group_id=group_id, message=message),
                timeout=_SEND_TIMEOUT,
            )
        except asyncio.TimeoutError:
            logger.warning(
                f"send_group_msg timeout ({_SEND_TIMEOUT}s) for group {group_id}"
            )

    async def _download_image(self, url: str) -> Optional[bytes]:
        cached = self._cover_cache.get(url)
        if cached is not None:
            return cached
        try:
            resp = await self._http.get(url, headers=_IMAGE_HEADERS,
                                        follow_redirects=True)
            resp.raise_for_status()
            self._cover_cache[url] = resp.content
            return resp.content
        except Exception as e:
            logger.warning(f"下载封面图片失败 {url}: {e}")
            return None

    async def close(self) -> None:
        if self._own_client:
            await self._http.aclose()