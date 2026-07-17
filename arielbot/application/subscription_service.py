from arielbot.domain.interfaces.api import BiliContentAPI
from arielbot.domain.interfaces.repository import SubTargetRepository, SubChannelRepository


class SubscriptionService:
    def __init__(self, content_api: BiliContentAPI,
                 target_repo: SubTargetRepository,
                 channel_repo: SubChannelRepository):
        self._api = content_api
        self._target_repo = target_repo
        self._channel_repo = channel_repo

    async def add_sub(self, uid: str, group_id: int, bot_id: int) -> str:
        target = await self._target_repo.get(uid)
        if target:
            ch = await self._channel_repo.get(uid, group_id, bot_id)
            if ch:
                if not ch.live_active or not ch.dyn_active:
                    await self._channel_repo.update(True, True, uid, group_id, bot_id)
                    return f"成功添加订阅 --> {target.nickname}({uid})"
                else:
                    return f"本群已订阅过 --> {target.nickname}({uid})"
            else:
                await self._channel_repo.save(uid, group_id, bot_id)
                return f"成功添加订阅 --> {target.nickname}({uid})"
        else:
            uid_info = await self._api.get_user_info(uid)
            if isinstance(uid_info, str):
                return uid_info
            if uid_info is None:
                return "获取UP信息失败"
            card = uid_info.get("card")
            if not card or "name" not in card:
                return "未找到相关UP信息"
            if uid_info.get("following") is not True:
                follow_result = await self._api.follow_user(uid, 1)
                if not follow_result:
                    return "添加订阅失败"
            await self._target_repo.save(uid, card["name"])
            await self._channel_repo.save(uid, group_id, bot_id)
            return f"成功添加订阅 --> {card['name']}({uid})"

    async def del_sub(self, uid: str, group_id: int, bot_id: int) -> str:
        ch = await self._channel_repo.get(uid, group_id, bot_id)
        if not ch:
            return f"本群没有订阅 --> {uid}"
        await self._channel_repo.delete(uid, group_id, bot_id)
        remaining = await self._channel_repo.count_by_uid(uid)
        if remaining == 0:
            await self._target_repo.delete(uid)
            return f"成功删除订阅 --> {uid}"
        target = await self._target_repo.get(uid)
        if target:
            return f"成功删除订阅 --> {target.nickname}({uid})"
        return f"成功删除订阅 --> {uid}"

    async def toggle_live(self, uid: str, group_id: int, bot_id: int, active: bool) -> str:
        ch = await self._channel_repo.get(uid, group_id, bot_id)
        if not ch:
            return f"本群没有订阅 --> {uid}"
        await self._channel_repo.update(
            active, ch.dyn_active, uid, group_id, bot_id
        )
        return "开启直播推送成功" if active else "关闭直播推送成功"

    async def toggle_dyn(self, uid: str, group_id: int, bot_id: int, active: bool) -> str:
        ch = await self._channel_repo.get(uid, group_id, bot_id)
        if not ch:
            return f"本群没有订阅 --> {uid}"
        await self._channel_repo.update(
            ch.live_active, active, uid, group_id, bot_id
        )
        return "开启动态推送成功" if active else "关闭动态推送成功"