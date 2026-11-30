import re
import json
import time
import asyncio
import hashlib
import httpx
import pickle
import binascii
from typing import Optional
from nonebot import logger
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Cipher import PKCS1_OAEP
from http.cookies import SimpleCookie
from datetime import datetime, timezone
from urllib.parse import unquote
from arielbot.domain.interfaces.api import BiliAuthAPI
from arielbot.domain.interfaces.repository import CookieRepository

_RSA_KEY = RSA.importKey(
    "-----BEGIN PUBLIC KEY-----\n"
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg\n"
    "Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71\n"
    "nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40\n"
    "JNrRuoEUXpabUzGB8QIDAQAB\n"
    "-----END PUBLIC KEY-----"
)
_HEADERS = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36 Edg/134.0.0.0"
}
_REFRESH_CSRF_PATTERN = re.compile(
    r'<div\s+id\s*=\s*["\']1-name["\']\s*>(.*?)</div>', flags=re.DOTALL
)

#: 主动续期阈值：剩余有效期不足 1 小时才续，与 info 接口的 refresh 标记互为补充
_EXPIRE_MARGIN = 3600
#: 同一份 cookie 两次续期之间的最小间隔，避免续期失败时反复打接口
_REFRESH_MIN_INTERVAL = 600.0
#: 失效后重新载入数据库的最小间隔
_RELOAD_MIN_INTERVAL = 60.0


def _fingerprint(cookie: Optional[dict]) -> str:
    """给 cookie 内容算一个稳定指纹，用来判断"库里的 cookie 有没有换过"。"""
    if not cookie:
        return ""
    try:
        raw = json.dumps({k: v for k, v in cookie.items() if k != "Expires"},
                         sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        raw = repr(sorted(map(str, cookie.items())))
    return hashlib.sha1(raw.encode()).hexdigest()


def _sessdata_expiry(cookie: dict) -> Optional[int]:
    """SESSDATA 形如 ``<hash>,<expire_ts>,<md5>``（URL 编码），第二段是过期时间。"""
    raw = cookie.get("SESSDATA")
    if not raw:
        return None
    try:
        ts = int(unquote(str(raw)).split(",")[1])
    except (IndexError, ValueError):
        return None
    return ts if ts > 0 else None


class BiliAuthAdapter(BiliAuthAPI):
    def __init__(self) -> None:
        self.qrcode_key: Optional[str] = None
        self.headers = _HEADERS.copy()
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))

    async def close(self) -> None:
        await self._client.aclose()

    async def get_qrcode(self) -> Optional[str]:
        url = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
        try:
            response = await self._client.get(url, headers=self.headers)
            response.raise_for_status()
            data = response.json()
            payload = data.get("data") or {}
            key = payload.get("qrcode_key")
            url_ = payload.get("url")
            if not key or not url_:
                logger.error(f"获取二维码失败: code={data.get('code')} msg={data.get('message')!r}")
                return None
            self.qrcode_key = key
            return url_
        except Exception as e:
            logger.error(f"获取二维码异常: {e!r}")
            return None

    async def poll_scan(self) -> Optional[dict]:
        if self.qrcode_key is None:
            return None
        url = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
        params = {"qrcode_key": self.qrcode_key}
        try:
            response = await self._client.get(url, headers=self.headers, params=params)
            response.raise_for_status()
            data = response.json().get("data")
            if not isinstance(data, dict):
                logger.error("扫码轮询返回了非字典数据")
                return None
            # 扫码成功时登录态只出现在本响应的 Set-Cookie 头里，响应体的 url
            # 仅是 passport.biligame.com 的一次性 crossDomain 票据，
            # 必须从 client 的 cookie jar 取值并随结果带出去。
            if data.get("code") == 0:
                jar = {c.name: c.value for c in self._client.cookies.jar}
                if jar:
                    data["cookies"] = jar
            return data
        except Exception as e:
            logger.error(f"扫码轮询异常: {e!r}")
            return None


class CookieManager:
    """管理 B 站 cookie 的生命周期。

    状态模型::

        NO_COOKIE ──load──> ACTIVE ──API 返回 -101──> INVALID
                    ^            ^                      │
                    │            └──库里的 cookie 变了──┘
                    └──库为空─────┘

    只有 ACTIVE 状态对外提供 cookie。INVALID 状态下会记住"这份 cookie 是坏的"
    的指纹：只要数据库里的 cookie 没被换成新的，就一直不对外提供，从而避免
    拿着坏 cookie 每 8 秒撞一次接口刷日志。用户重新 /login 换了 cookie 之后
    指纹变化，状态自动回到 ACTIVE。
    """

    def __init__(self, cookie_repo: CookieRepository) -> None:
        self._cookie_repo: CookieRepository = cookie_repo
        self._cookie: Optional[dict] = None
        self._refresh_token: Optional[str] = None
        self._refresh_lock: asyncio.Lock = asyncio.Lock()
        self.headers = _HEADERS.copy()
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(30.0))

        # --- 状态机字段 ---
        self._invalid: bool = False
        self._invalid_fingerprint: str = ""
        self._last_reload_at: float = -1e9
        self._last_refresh_at: float = -1e9

    async def close(self) -> None:
        await self._client.aclose()

    @property
    def cookie(self) -> Optional[dict]:
        return self._cookie

    @property
    def refresh_token(self) -> Optional[str]:
        return self._refresh_token

    @property
    def is_logged_in(self) -> bool:
        return bool(self._cookie) and not self._invalid

    # ------------------------------------------------------------------ 对外接口

    async def ensure_cookie(self) -> Optional[dict]:
        if self._cookie is not None and not self._invalid:
            return self._cookie

        async with self._refresh_lock:
            if self._cookie is not None and not self._invalid:
                return self._cookie

            now = time.monotonic()
            if now - self._last_reload_at < _RELOAD_MIN_INTERVAL:
                return None
            self._last_reload_at = now
            await self.load_cookie()

            if self._invalid:
                logger.warning("cookie 仍处于失效状态，本轮跳过（等待重新登录）")
                return None
            return self._cookie

    async def mark_invalid(self, reason: str) -> None:
        """API 返回 -101 时调用：作废当前 cookie，并记住它的指纹。"""
        async with self._refresh_lock:
            if self._cookie is None or self._invalid:
                return
            self._invalid = True
            self._invalid_fingerprint = _fingerprint(self._cookie)
            logger.error(
                f"cookie 已失效（{reason}），在重新登录或换发成功前暂停接口调用"
            )

    async def force_refresh(self) -> bool:
        """无视节流、立即尝试续期一次，返回 cookie 是否真的换新了。

        -101 并不总是说明 cookie 死透了：有时只是续期窗口到了。此时主动续期
        一次往往就能恢复，不必等到用户重新扫码。续期失败则返回 False，
        由调用方决定是否作废。
        """
        async with self._refresh_lock:
            if self._cookie is None:
                return False
            before = _fingerprint(self._cookie)

            timestamp: Optional[int] = None
            info = await self._get_cookie_info()
            if info is not None:
                ts = info.get("timestamp")
                if isinstance(ts, int):
                    timestamp = ts
            if timestamp is None:
                timestamp = int(time.time())

            # 绕过 _refresh_cookie 内部的节流，强制尝试一次
            self._last_refresh_at = -1e9
            await self._refresh_cookie(timestamp)

            changed = _fingerprint(self._cookie) != before
            if changed:
                logger.info("cookie 已换发成功")
            return changed

    async def load_cookie(self) -> None:
        result = await self._cookie_repo.get()
        if result is None:
            if self._cookie is not None:
                logger.warning("数据库中的 cookie 记录已被清除，进入未登录状态")
            self._cookie = None
            self._refresh_token = None
            self._invalid = False
            self._invalid_fingerprint = ""
            logger.info("未登录")
            return

        self._refresh_token = result[1]
        try:
            loaded = pickle.loads(result[0])
        except Exception as e:
            logger.error(f"cookie 反序列化失败，视为未登录: {e!r}")
            self._cookie = None
            self._invalid = False
            self._invalid_fingerprint = ""
            return

        fp = _fingerprint(loaded)
        was_invalid = self._invalid
        if was_invalid and fp == self._invalid_fingerprint:
            # 库里的还是那份坏 cookie，保持失效，不对接接口
            self._cookie = loaded
            return

        self._cookie = loaded
        self._invalid = False
        self._invalid_fingerprint = ""
        if was_invalid:
            logger.info("检测到数据库中的 cookie 已更新，登录态重新激活")
        await self._check_expire()

    # ------------------------------------------------------------------ 续期

    async def _check_expire(self) -> None:
        if self._cookie is None:
            return

        # 先问 B 站这份 cookie 需不需要续（refresh 标记是官方判断依据）
        info = await self._get_cookie_info()
        if info is not None:
            if not info.get("refresh"):
                return
            timestamp = info.get("timestamp")
            if isinstance(timestamp, int):
                await self._refresh_cookie(timestamp)
                return
            logger.warning("cookie/info 未返回有效的 timestamp，跳过一次续期")
            return

        # info 拿不到时退化为本地过期时间判断
        expires = _sessdata_expiry(self._cookie) or self._cookie.get("Expires")
        try:
            remaining = int(expires) - int(time.time())
        except (TypeError, ValueError):
            return
        if remaining > _EXPIRE_MARGIN:
            return
        timestamp = int(time.time())
        await self._refresh_cookie(timestamp)

    async def _get_cookie_info(self) -> Optional[dict]:
        url = "https://passport.bilibili.com/x/passport-login/web/cookie/info"
        params = {"csrf": self._cookie.get("bili_jct", "")}
        try:
            response = await self._client.get(
                url, headers=self.headers, params=params, cookies=self._cookie
            )
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data")
            if not isinstance(data, dict):
                logger.warning(
                    f"cookie/info 响应异常: code={payload.get('code')} "
                    f"msg={payload.get('message')!r}"
                )
                return None
            return data
        except Exception as e:
            logger.warning(f"cookie/info 请求异常: {e!r}")
            return None

    def _encrypt_correspond_path(self, timestamp: int) -> Optional[str]:
        try:
            cipher = PKCS1_OAEP.new(_RSA_KEY, SHA256)
            encrypted = cipher.encrypt(f"refresh_{timestamp}".encode())
            return binascii.b2a_hex(encrypted).decode()
        except Exception as e:
            logger.error(f"生成 correspond_path 失败: {e!r}")
            return None

    async def _refresh_cookie(self, timestamp: int) -> None:
        now = time.monotonic()
        if now - self._last_refresh_at < _REFRESH_MIN_INTERVAL:
            return
        self._last_refresh_at = now

        correspond_path = self._encrypt_correspond_path(timestamp)
        if correspond_path is None:
            logger.error("cookie 续期中止：correspond_path 生成失败")
            return

        refresh_csrf = await self._get_refresh_csrf(correspond_path)
        if refresh_csrf is None:
            logger.error("cookie 续期中止：未能获取 refresh_csrf")
            return

        new_data = await self._get_new_cookie(refresh_csrf)
        if new_data is None:
            logger.error("cookie 续期中止：换发新 cookie 失败")
            return

        new_cookie, new_token = new_data
        try:
            await self._cookie_repo.update(
                pickle.dumps(new_cookie), new_token, self._refresh_token
            )
        except Exception as e:
            logger.error(f"cookie 续期成功但写库失败，内存态已更新: {e!r}")
        self._cookie = new_cookie
        self._refresh_token = new_token
        self._invalid = False
        self._invalid_fingerprint = ""
        logger.info("cookie 续期成功")

    async def _get_refresh_csrf(self, correspond_path: str) -> Optional[str]:
        url = f"https://www.bilibili.com/correspond/1/{correspond_path}"
        try:
            response = await self._client.get(url, headers=self.headers, cookies=self._cookie)
            match = _REFRESH_CSRF_PATTERN.search(response.text)
            if not match:
                logger.warning("correspond 页面中未找到 refresh_csrf（选择器可能已失效）")
                return None
            return match.group(1).strip()
        except Exception as e:
            logger.error(f"获取 refresh_csrf 异常: {e!r}")
            return None

    async def _get_new_cookie(self, refresh_csrf: str) -> Optional[tuple]:
        url = "https://passport.bilibili.com/x/passport-login/web/cookie/refresh"
        data = {
            "csrf": self._cookie.get("bili_jct", ""),
            "refresh_csrf": refresh_csrf,
            "source": "main_web",
            "refresh_token": self._refresh_token,
        }
        try:
            response = await self._client.post(
                url, headers=self.headers, data=data, cookies=self._cookie
            )
            payload = response.json()
            body = payload.get("data")
            if payload.get("code") != 0 or not isinstance(body, dict):
                logger.error(
                    f"cookie 换发被拒绝: code={payload.get('code')} msg={payload.get('message')!r}"
                )
                return None
            new_refresh_token = body.get("refresh_token")
            if not new_refresh_token:
                logger.error("cookie 换发响应缺少 refresh_token")
                return None

            raw_set_cookies = [
                v for k, v in response.headers.multi_items() if k.lower() == "set-cookie"
            ]
            parsed = [
                p for p in (self._parse_cookie_attributes(c) for c in raw_set_cookies) if p
            ]
            if not parsed:
                logger.error("cookie 换发响应没有可解析的 Set-Cookie")
                return None

            new_cookie: dict[str, str] = {}
            expiry: Optional[int] = None
            for item in parsed:
                new_cookie[item["name"]] = item["value"]
                if item.get("expires") and expiry is None:
                    try:
                        dt = datetime.strptime(
                            item["expires"], "%a, %d %b %Y %H:%M:%S GMT"
                        ).replace(tzinfo=timezone.utc)
                        expiry = int(dt.timestamp())
                    except ValueError:
                        pass

            # 从 SESSDATA 兜底取过期时间，避免因个别 Set-Cookie 缺 Expires 而整体失败
            if expiry is None:
                expiry = _sessdata_expiry(new_cookie)
            if expiry is not None:
                new_cookie["Expires"] = str(expiry)
            elif "Expires" not in new_cookie:
                logger.warning("换发的新 cookie 无法确定过期时间，将在下次加载时重新探测")

            if "SESSDATA" not in new_cookie or "bili_jct" not in new_cookie:
                logger.error(f"换发的新 cookie 关键字段缺失: {sorted(new_cookie)}")
                return None
            return (new_cookie, new_refresh_token)
        except Exception as e:
            logger.error(f"cookie 换发异常: {e!r}")
            return None

    def _parse_cookie_attributes(self, cookie_str: str) -> Optional[dict]:
        cookie = SimpleCookie()
        try:
            cookie.load(cookie_str)
        except Exception:
            return None
        for _, morsel in cookie.items():
            return {
                "name": morsel.key,
                "value": morsel.value,
                "expires": morsel.get("expires", None),
            }
        return None
