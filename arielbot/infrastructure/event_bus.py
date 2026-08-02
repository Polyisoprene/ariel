import asyncio
from typing import Any, Callable, Dict, List, Optional, Set, Type
from nonebot import logger
from arielbot.domain.interfaces.event_bus import EventBus


class SimpleEventBus(EventBus):
    def __init__(self) -> None:
        self._handlers: Dict[Type, List[Callable]] = {}
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._task: Optional[asyncio.Task] = None
        self._semaphore: asyncio.Semaphore = asyncio.Semaphore(10)
        self._running_tasks: Set[asyncio.Task] = set()

    def subscribe(self, event_type: Type, handler: Callable) -> None:
        if event_type not in self._handlers:
            self._handlers[event_type] = []
        self._handlers[event_type].append(handler)

    async def publish(self, event: Any) -> None:
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning(f"EventBus queue full, dropping {type(event).__name__}")

    async def start(self) -> None:
        self._task = asyncio.create_task(self._dispatch_loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for task in list(self._running_tasks):
            task.cancel()
        if self._running_tasks:
            await asyncio.gather(*self._running_tasks, return_exceptions=True)

    async def _dispatch_loop(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                for event_type, handlers in self._handlers.items():
                    if isinstance(event, event_type):
                        for handler in handlers:
                            await self._semaphore.acquire()
                            task = asyncio.create_task(
                                self._run_handler(handler, event)
                            )
                            self._running_tasks.add(task)
                            task.add_done_callback(self._running_tasks.discard)
            finally:
                self._queue.task_done()

    async def _run_handler(self, handler: Callable, event: Any) -> None:
        try:
            await handler(event)
        except Exception as e:
            logger.error(
                f"Event handler error for {type(event).__name__}: {e}"
            )
        finally:
            self._semaphore.release()