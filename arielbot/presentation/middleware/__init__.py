from typing import Callable, Awaitable
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters import Bot
from nonebot.drivers import Driver
from arielbot.application.bot_status_service import BotStatusService


def make_bot_is_active_rule(bot_status_service: BotStatusService) -> Callable[[GroupMessageEvent], Awaitable[bool]]:
    async def bot_is_active(event: GroupMessageEvent) -> bool:
        return await bot_status_service.is_bot_active(event.self_id, event.group_id)
    return bot_is_active


def register_lifecycle_hooks(driver: Driver, bot_status_service: BotStatusService) -> None:
    # 生命周期状态直接调用服务,不走事件总线队列:
    # 队列满时丢弃 BotDisconnected 等事件会导致 bot_active 状态残留
    @driver.on_bot_connect
    async def _(bot: Bot) -> None:
        await bot_status_service.on_bot_connect(int(bot.self_id))

    @driver.on_bot_disconnect
    async def _(bot: Bot) -> None:
        await bot_status_service.on_bot_disconnect(int(bot.self_id))

    @driver.on_shutdown
    async def _() -> None:
        await bot_status_service.shutdown_all()