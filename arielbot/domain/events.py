from dataclasses import dataclass
from typing import Any, List, Tuple


@dataclass
class DynamicDetected:
    dynamic: Any
    dyn_id: str
    uname: str
    targets: List[Tuple[int, int]]
    rendered_image: bytes


@dataclass
class LiveStatusChanged:
    uid: str
    uname: str
    #: B 站返回的 room_id / live_status 均为整数，原声明为 str 与事实不符
    room_id: int
    title: str
    cover_url: str
    is_live: bool
    targets: List[Tuple[int, int]]


@dataclass
class BotConnected:
    bot_id: int


@dataclass
class BotDisconnected:
    bot_id: int


@dataclass
class BotShutdown:
    pass