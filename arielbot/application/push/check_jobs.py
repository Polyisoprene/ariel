import pickle
from typing import Any
import nonebot
from nonebot import logger
from arielbot.domain.events import DynamicDetected, LiveStatusChanged
from arielbot.domain.interfaces.api import BiliContentAPI
from arielbot.domain.interfaces.repository import (
    DynCacheRepository,
    SubTargetRepository,
    SubChannelRepository,
)
from arielbot.domain.interfaces.renderer import DynRenderer
from arielbot.domain.interfaces.event_bus import EventBus


def _any_bot_connected() -> bool:
    """是否至少有一个 QQ bot 已连上。

    启动瞬间定时任务会先于 OneBot 连接就绪而触发。此时若照常处理动态，消息
    会因 ``get_bot()`` 找不到 bot 而被丢弃，但动态又已经被写进缓存，于是这条
    推送**永久丢失**。所以没有可用 bot 时应当整轮延后，而不是消费掉。
    """
    try:
        return bool(nonebot.get_bots())
    except Exception:
        # 取不到状态时按「有 bot」处理，避免因探测失败把推送整个停掉
        return True


def _connected_bot_ids() -> set:
    """当前已连接的 bot self_id 集合（int）。"""
    try:
        return {int(bid) for bid in nonebot.get_bots().keys()}
    except Exception:
        return set()


class DynCheckJob:
    def __init__(self, content_api: BiliContentAPI,
                 dyn_cache_repo: DynCacheRepository,
                 sub_target_repo: SubTargetRepository,
                 sub_channel_repo: SubChannelRepository,
                 dyn_renderer: DynRenderer,
                 event_bus: EventBus):
        self._api = content_api
        self._dyn_cache_repo = dyn_cache_repo
        self._target_repo = sub_target_repo
        self._sub_channel_repo = sub_channel_repo
        self._dyn_renderer = dyn_renderer
        self._event_bus = event_bus

    async def run(self) -> None:
        if not _any_bot_connected():
            logger.debug("暂无已连接的 bot，本轮动态检查延后（不消费动态）")
            return
        follow_dynamic_list = await self._api.get_follow_dynamics()
        if follow_dynamic_list is None:
            return
        for dynamic in follow_dynamic_list:
            try:
                await self._process_dynamic(dynamic)
            except Exception as e:
                logger.error(f"处理动态 {dynamic.message_id} 失败: {e!r}")

    async def _process_dynamic(self, dynamic: Any) -> None:
        cached = await self._dyn_cache_repo.exists(dynamic.message_id)
        if cached:
            return
        logger.info(
            f"检测到{dynamic.header.name}的新动态: {dynamic.message_id}"
        )
        targets = await self._sub_channel_repo.find_push_targets_for_dyn(
            dynamic.header.mid
        )
        if not targets:
            logger.info("没有需要推送的群，跳过该动态")
            await self._dyn_cache_repo.save(
                dynamic.message_id, dynamic.header.name, pickle.dumps(dynamic)
            )
            await self._target_repo.update(
                dynamic.header.name, dynamic.header.mid
            )
            return

        # 有群订阅，但对应的 bot 可能还没连上（多 bot 场景下经常只有一个在线）。
        # 此时如果照常缓存-推送，未连接 bot 的那些群会永久收不到这条动态，
        # 所以先按在线 bot 过滤；一个都投递不了就整条延后，不写缓存。
        connected = _connected_bot_ids()
        deliverable = [t for t in targets if not connected or t[1] in connected]
        if not deliverable:
            logger.info(
                f"{dynamic.header.name} 的动态 {dynamic.message_id} 暂无可投递的在线 bot，"
                f"延后到下一轮"
            )
            return
        if len(deliverable) != len(targets):
            skipped = [t for t in targets if t not in deliverable]
            logger.debug(f"跳过 {len(skipped)} 个离线 bot 的群: {skipped}")

        rendered = await self._dyn_renderer.render(dynamic)
        await self._dyn_cache_repo.save(
            dynamic.message_id, dynamic.header.name, pickle.dumps(dynamic)
        )
        await self._target_repo.update(
            dynamic.header.name, dynamic.header.mid
        )
        await self._event_bus.publish(DynamicDetected(
            dynamic=dynamic,
            dyn_id=dynamic.message_id,
            uname=dynamic.header.name,
            targets=deliverable,
            rendered_image=rendered,
        ))


class LiveCheckJob:
    def __init__(self, content_api: BiliContentAPI,
                 sub_channel_repo: SubChannelRepository,
                 event_bus: EventBus):
        self._api = content_api
        self._channel_repo = sub_channel_repo
        self._event_bus = event_bus
        self._live_cache: dict[str, int] = {}

    async def run(self) -> None:
        if not _any_bot_connected():
            logger.debug("暂无已连接的 bot，本轮直播检查延后")
            return
        uid_list = await self._channel_repo.find_all_subscribed_uids()
        if not uid_list:
            # 订阅被清空时同步清空缓存；否则重新订阅回来时，缓存里残留的
            # 「上次已开播」状态会把这唯一一次开播通知吃掉
            self._live_cache.clear()
            return
        check_result = await self._api.get_room_info_by_uids(uid_list)
        if not check_result:
            return
        if not isinstance(check_result, dict):
            logger.warning(
                f"直播状态返回值类型异常: {type(check_result).__name__}，跳过本轮"
            )
            return
        for k, v in check_result.items():
            # 单个 up 的数据异常不应中断整轮检查
            try:
                await self._process_live_status(k, v)
            except Exception as e:
                logger.error(f"处理直播状态 uid={k} 失败: {e!r}")
        # 剔除已退订 uid 的缓存，避免内存里长期残留无效条目
        subscribed = set(uid_list)
        for stale in [k for k in self._live_cache if k not in subscribed]:
            del self._live_cache[stale]

    async def _process_live_status(self, uid_key: str, info: dict) -> None:
        # 缺关键字段说明这条数据本身异常（例如 up 已注销、接口降级），
        # 直接跳过，不要发一条标题/房间号都空的开播通知
        if not isinstance(info, dict):
            logger.debug(f"直播状态不是字典，跳过 uid={uid_key}")
            return
        missing = [k for k in ("live_status", "uid", "uname", "room_id") if info.get(k) is None]
        if missing:
            logger.debug(f"直播状态缺少字段 {missing}，跳过 uid={uid_key}")
            return

        current = 1 if info["live_status"] == 1 else 0
        prev = self._live_cache.get(uid_key, current)
        self._live_cache[uid_key] = current
        if prev == current:
            return
        if prev == 1:
            return
        uid = str(info["uid"])
        targets = await self._channel_repo.find_push_targets_for_live(uid)
        if not targets:
            return
        await self._event_bus.publish(LiveStatusChanged(
            uid=uid,
            uname=str(info["uname"]),
            room_id=int(info["room_id"]),
            title=str(info.get("title") or ""),
            cover_url=str(info.get("cover_from_user") or ""),
            is_live=(current == 1),
            targets=targets,
        ))
