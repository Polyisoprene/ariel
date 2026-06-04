from typing import Any, Callable, Awaitable
from nonebot.adapters import Bot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, MessageSegment
from arielbot.application.auth_service import AuthService


def make_login_handler(auth_service: AuthService) -> Callable[[Bot, GroupMessageEvent], Awaitable[None]]:
    async def handler(bot: Bot, event: GroupMessageEvent) -> None:
        async def send(msg: Any) -> None:
            if isinstance(msg, bytes):
                await bot.send(event, message=MessageSegment.image(msg))
            else:
                await bot.send(event, message=MessageSegment.text(str(msg)))
        await auth_service.login(send)
    return handler
