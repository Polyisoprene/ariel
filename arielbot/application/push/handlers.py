from nonebot import logger
from arielbot.domain.events import DynamicDetected, LiveStatusChanged
from arielbot.domain.interfaces.bot_client import BotClient


class DynPushHandler:
    def __init__(self, bot_client: BotClient):
        self._client = bot_client

    async def handle(self, event: DynamicDetected) -> None:
        for gid, bid in event.targets:
            message = (
                f"{event.uname}发布了新动态:\n\n"
                f"传送门→https://t.bilibili.com/{event.dyn_id}"
            )
            try:
                await self._client.send_group_msg(
                    gid, bid, message, image=event.rendered_image
                )
            except Exception as e:
                logger.error(
                    f"发送动态推送失败 group={gid} bot={bid}: {e}"
                )


class LivePushHandler:
    def __init__(self, bot_client: BotClient):
        self._client = bot_client

    async def handle(self, event: LiveStatusChanged) -> None:
        if not event.is_live:
            return
        for gid, bid in event.targets:
            message = (
                f"【{event.uname}】开播啦!!!\n\n"
                f"标题：{event.title}\n\n"
                f"传送门：https://live.bilibili.com/{event.room_id}"
            )
            try:
                await self._client.send_group_msg(
                    gid, bid, message, cover=event.cover_url
                )
            except Exception as e:
                logger.error(
                    f"发送直播推送失败 group={gid} bot={bid}: {e}"
                )