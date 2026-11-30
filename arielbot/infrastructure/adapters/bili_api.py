import time
import asyncio
import httpx
import urllib.parse
from hashlib import md5
from functools import reduce
from typing import Any, Optional, List
from nonebot import logger
from dynamicadaptor.DynamicConversion import formate_message
from arielbot.domain.interfaces.api import BiliContentAPI
from arielbot.infrastructure.adapters.bili_auth import CookieManager

_mixinKeyEncTab = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52
]
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"

_sign_headers = {
    "User-Agent": _USER_AGENT,
    "Referer": "https://www.bilibili.com/"
}

_BASE_HEADERS = {
    "user-agent": _USER_AGENT,
    "origin": "https://t.bilibili.com",
}

_WBI_TTL = 3600

#: 只有 -101 才代表「cookie 里没有登录态」，其余错误码多为风控或参数问题，
#: 不应据此丢弃已登录的 cookie。
_CODE_NOT_LOGGED_IN = -101


class _ThrottledLog:
    """同一 key 的告警在 interval 秒内只输出一次。

    定时任务每 8~10 秒跑一轮，若某个错误是持续性的，不做节流会把日志刷爆
    并掩盖真正的新问题。
    """

    def __init__(self, interval: float = 600.0) -> None:
        self._interval = interval
        self._last: dict[str, float] = {}

    def warning(self, key: str, msg: str) -> None:
        now = time.monotonic()
        if now - self._last.get(key, 0.0) >= self._interval:
            self._last[key] = now
            logger.warning(msg)

    def error(self, key: str, msg: str) -> None:
        now = time.monotonic()
        if now - self._last.get(key, 0.0) >= self._interval:
            self._last[key] = now
            logger.error(msg)


_throttle = _ThrottledLog()


def _fmt_code(payload: dict) -> str:
    return f"code={payload.get('code')} msg={payload.get('message')!r}"


class BiliContentAdapter(BiliContentAPI):
    def __init__(self, cookie_manager: CookieManager):
        self._cookie_mgr = cookie_manager
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        self._img_key: Optional[str] = None
        self._sub_key: Optional[str] = None
        self._wbi_cached_at: float = 0.0

    async def close(self) -> None:
        await self._client.aclose()

    async def _ensure_cookie(self) -> bool:
        cookie = await self._cookie_mgr.ensure_cookie()
        return cookie is not None

    @property
    def _cookie(self) -> Optional[dict]:
        return self._cookie_mgr.cookie

    async def _on_api_error(self, endpoint: str, payload: dict) -> None:
        """统一处理非 0 的 code。

        - -101 表示 cookie 已无登录态，通知 CookieManager 立即作废并尝试重载，
          否则会拿着坏 cookie 无限重试；
        - 其余错误按 endpoint 做节流告警，并带上真实 code/message。
        """
        code = payload.get("code")
        if code == _CODE_NOT_LOGGED_IN:
            _throttle.error(
                f"auth:{endpoint}",
                f"{endpoint} 登录态失效({_fmt_code(payload)})，通知 CookieManager 重载",
            )
            await self._cookie_mgr.mark_invalid(reason=f"{endpoint} {_fmt_code(payload)}")
            return
        _throttle.warning(f"err:{endpoint}", f"{endpoint} 请求失败 {_fmt_code(payload)}")

    async def _get_wbi_keys(self) -> None:
        if self._img_key and self._sub_key and time.time() - self._wbi_cached_at < _WBI_TTL:
            return
        endpoint = "x/web-interface/nav"
        try:
            resp = await self._client.get(
                "https://api.bilibili.com/x/web-interface/nav", headers=_sign_headers
            )
            resp.raise_for_status()
            payload = resp.json()
            wbi = (payload.get("data") or {}).get("wbi_img")
            if not isinstance(wbi, dict) or not wbi.get("img_url") or not wbi.get("sub_url"):
                _throttle.warning(
                    f"wbi:{endpoint}", f"获取 WBI keys 失败，响应无 wbi_img: {_fmt_code(payload)}"
                )
                return
            img_url = wbi["img_url"]
            sub_url = wbi["sub_url"]
            self._img_key = img_url.rsplit("/", 1)[1].split(".")[0]
            self._sub_key = sub_url.rsplit("/", 1)[1].split(".")[0]
            self._wbi_cached_at = time.time()
        except Exception as e:
            _throttle.warning(f"wbi-exc:{endpoint}", f"获取 WBI keys 异常，将在下次请求时重试: {e!r}")

    def _get_mixin_key(self, orig: str) -> str:
        return reduce(lambda s, i: s + orig[i], _mixinKeyEncTab, "")[:32]

    async def _enc_wbi(self, params: dict) -> dict:
        if not self._img_key or not self._sub_key:
            raise RuntimeError("WBI keys not initialized")
        mixin_key = self._get_mixin_key(self._img_key + self._sub_key)
        curr_time = round(time.time())
        params["wts"] = curr_time
        params = dict(sorted(params.items()))
        params = {
            k: "".join(filter(lambda c: c not in "!'()*", str(v)))
            for k, v in params.items()
        }
        query = urllib.parse.urlencode(params)
        wbi_sign = md5((query + mixin_key).encode()).hexdigest()
        params["w_rid"] = wbi_sign
        return params

    async def get_follow_dynamics(self) -> Optional[list]:
        endpoint = "polymer/web-dynamic/v1/feed/all"
        if not await self._ensure_cookie():
            _throttle.warning("no-cookie:feed", "拉取关注动态跳过：当前无可用 cookie")
            return None
        headers = {**_BASE_HEADERS, "referer": "https://t.bilibili.com/?spm_id_from=333.1007.0.0"}
        params = {
            "timezone_offset": "-480",
            "type": "all",
            "web_location": "333.1365",
            "platform": "web",
            "page": 1,
            "features": "itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,decorationCard,onlyfansAssetsV2,forwardListHidden,ugcDelete,onlyfansQaCard,commentsNewVersion",
        }
        try:
            response = await self._client.get(
                "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/all",
                headers=headers, cookies=self._cookie, params=params,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") != 0:
                await self._on_api_error(endpoint, payload)
                return None
            items = (payload.get("data") or {}).get("items")
            if not items:
                return []
            return [await formate_message(i) for i in items]
        except Exception as e:
            _throttle.warning(f"exc:{endpoint}", f"{endpoint} 请求异常: {e!r}")
            return None

    async def get_dynamic_by_id(self, dyn_id: str) -> Optional[Any]:
        endpoint = "polymer/web-dynamic/v1/detail"
        if not await self._ensure_cookie():
            return None
        await self._get_wbi_keys()
        if self._img_key is None or self._sub_key is None:
            _throttle.warning("wbi-missing:detail", "get img_key or sub_key error")
            return None
        headers = {**_BASE_HEADERS, "referer": f"https://t.bilibili.com/{dyn_id}?spm_id_from=333.1365.list.card_time.click"}
        params = {
            "timezone_offset": "-480",
            "platform": "web",
            "gaia_source": "main_web",
            "id": dyn_id,
            "features": "itemOpusStyle,opusBigCover,onlyfansVote,endFooterHidden,decorationCard,onlyfansAssetsV2,ugcDelete,onlyfansQaCard,editable,opusPrivateVisible",
        }
        signed_params = await self._enc_wbi(params)
        try:
            response = await self._client.get(
                "https://api.bilibili.com/x/polymer/web-dynamic/v1/detail",
                headers=headers, params=signed_params, cookies=self._cookie,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") != 0:
                await self._on_api_error(endpoint, payload)
                return None
            item = (payload.get("data") or {}).get("item")
            if item is None:
                _throttle.warning(
                    f"noitem:{endpoint}", f"{endpoint} 响应缺少 data.item，dyn_id={dyn_id} {_fmt_code(payload)}"
                )
                return None
            return await formate_message(item)
        except Exception as e:
            _throttle.warning(f"exc:{endpoint}", f"{endpoint} 请求异常 dyn_id={dyn_id}: {e!r}")
            return None

    async def get_room_info_by_uids(self, uids: List[str]) -> Optional[dict]:
        endpoint = "room/v1/Room/get_status_info_by_uids"
        url = "https://api.live.bilibili.com/room/v1/Room/get_status_info_by_uids"

        # B 站对该接口有偶发的空返回（code=0 但 data=[]），重试一次通常即可恢复。
        # 这类空返回若直接当成"全部无效"会漏掉整轮开播检测。
        last_payload: dict = {}
        for attempt in range(2):
            try:
                response = await self._client.post(
                    url, headers=_BASE_HEADERS, json={"uids": uids}
                )
                response.raise_for_status()
                payload = response.json()
            except Exception as e:
                _throttle.warning(f"exc:{endpoint}", f"{endpoint} 请求异常: {e!r}")
                return None

            if payload.get("code") != 0:
                _throttle.warning(f"err:{endpoint}", f"{endpoint} 请求失败 {_fmt_code(payload)}")
                return None

            data = payload.get("data")
            if isinstance(data, dict):
                # 部分 uid 被静默丢弃时（实测传 2 个只回 1 个，code 仍为 0），
                # 不告警会导致该 UP 的开播永远检测不到。
                missing = [u for u in uids if u not in data]
                if missing:
                    _throttle.warning(
                        f"missing:{endpoint}",
                        f"{endpoint} 未返回 {len(missing)}/{len(uids)} 个 uid 的状态: {missing}",
                    )
                return data

            last_payload = payload
            if attempt == 0 and uids:
                _throttle.warning(
                    f"retry:{endpoint}",
                    f"{endpoint} 返回非字典 data={data!r}，1 秒后重试一次",
                )
                await asyncio.sleep(1.0)
                continue
            break

        # 全部 uid 均无效（up 已注销 / uid 写错）时 B 站返回的是空 list 而非 dict，
        # 直接透传会让调用方 .items() 抛 AttributeError。
        _throttle.warning(
            f"nondict:{endpoint}",
            f"{endpoint} 重试后仍返回非字典 {_fmt_code(last_payload)}，本轮跳过",
        )
        return {}

    async def get_user_info(self, uid: str) -> Optional[dict | str]:
        endpoint = "x/web-interface/card"
        if not await self._ensure_cookie():
            return "未登录"
        headers = {**_BASE_HEADERS, "Host": "api.bilibili.com", "referer": "https://t.bilibili.com/"}
        params = {"mid": uid, "photo": "true", "web_location": "0.0"}
        try:
            response = await self._client.get(
                "https://api.bilibili.com/x/web-interface/card",
                headers=headers, cookies=self._cookie, params=params,
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") != 0:
                await self._on_api_error(endpoint, payload)
                return "未找到相关UP信息"
            card = (payload.get("data") or {}).get("card")
            if card is None:
                _throttle.warning(
                    f"nocard:{endpoint}", f"{endpoint} 响应缺少 data.card，uid={uid} {_fmt_code(payload)}"
                )
                return "未找到相关UP信息"
            return payload["data"]
        except Exception as e:
            _throttle.warning(f"exc:{endpoint}", f"{endpoint} 请求异常 uid={uid}: {e!r}")
            return str(e)

    async def follow_user(self, uid: str, act: int) -> Optional[bool]:
        endpoint = "x/relation/modify"
        if not await self._ensure_cookie():
            return None
        cookie = self._cookie
        if cookie is None:
            return None
        url = 'https://api.bilibili.com/x/relation/modify?statistics={"appId":100,"platform":5}&x-bili-device-req-json={"platform":"web","device":"pc","spmid":"0.0"}'
        data = {
            "fid": str(uid),
            "act": str(act),
            "re_src": "11",
            "gaia_source": "web_main",
            "spmid": "0.0",
            "extend_content": '{"entity":"user","entity_id":477332594}',
            "is_from_frontend_component": "true",
            "csrf": cookie.get("bili_jct", ""),
        }
        try:
            response = await self._client.post(url, headers=_BASE_HEADERS, cookies=cookie, data=data)
            response.raise_for_status()
            payload = response.json()
            if payload.get("code") == 0:
                return True
            await self._on_api_error(f"{endpoint}(uid={uid},act={act})", payload)
            return None
        except Exception as e:
            _throttle.warning(f"exc:{endpoint}", f"{endpoint} 请求异常 uid={uid}: {e!r}")
            return None
