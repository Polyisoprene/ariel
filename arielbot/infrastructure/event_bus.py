import asyncio
import time
from typing import Any, Callable, Dict, List, Optional, Type
from nonebot import logger
from arielbot.domain.interfaces.event_bus import EventBus

#: 队列满时等待多久再判定失败；推送一条带图消息通常远小于这个时间
_PUT_TIMEOUT = 30.0
#: 队列满的提示日志最小间隔，避免积压时每条事件都刷两行
_FULL_LOG_INTERVAL = 60.0


class SimpleEventBus(EventBus):
    """进程内事件总线。

    发布采用「先尝试入队，队列满则等待」的策略：原实现用 ``put_nowait``，
    一旦队列积压就直接丢弃并只打一条 warning，推送会静默消失，且从用户视角
    无法区分「没抓到动态」和「抓到了但丢了」。改为有上限的等待，超时才放弃，
    并保证丢弃是可观测的。
    """

    def __init__(self, maxsize: int = 100):
        self._handlers: Dict[Type, List[Callable]] = {}
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        self._task: Optional[asyncio.Task] = None
        self._dropped: int = 0
        self._last_full_log: float = -1e9

    def subscribe(self, event_type: Type, handler: Callable) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    async def publish(self, event: Any) -> None:
        name = type(event).__name__
        try:
            self._queue.put_nowait(event)
            return
        except asyncio.QueueFull:
            now = time.monotonic()
            if now - self._last_full_log >= _FULL_LOG_INTERVAL:
                self._last_full_log = now
                logger.warning(
                    f"事件队列已满({self._queue.qsize()}/{self._queue.maxsize})，"
                    f"暂停消费等待空位（下游发送可能过慢）"
                )
        try:
            await asyncio.wait_for(self._queue.put(event), timeout=_PUT_TIMEOUT)
        except asyncio.TimeoutError:
            self._dropped += 1
            logger.error(
                f"事件队列持续堵塞，丢弃 {name}（累计丢弃 {self._dropped} 个）。"
                f"请检查下游群发消息耗时"
            )

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._dispatch_loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _dispatch_loop(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                for event_type, handlers in list(self._handlers.items()):
                    if isinstance(event, event_type):
                        for handler in handlers:
                            try:
                                await handler(event)
                            except Exception as e:
                                logger.error(
                                    f"事件处理器异常 {type(event).__name__}: {e!r}"
                                )
            finally:
                self._queue.task_done()
