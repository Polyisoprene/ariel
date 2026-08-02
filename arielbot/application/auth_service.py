import asyncio
import qrcode
from io import BytesIO
from typing import Any, Awaitable, Callable, Optional
from arielbot.domain.interfaces.api import BiliAuthAPI
from arielbot.domain.interfaces.repository import CookieRepository
from arielbot.infrastructure.adapters.bili_auth import CookieManager

_POLL_INTERVAL: int = 3
_LOGIN_TIMEOUT: int = 300


class AuthService:
    def __init__(self, auth_api: BiliAuthAPI, cookie_repo: CookieRepository,
                 parse_cookie_fn: Callable[[dict], Optional[dict]],
                 serialize_cookie_fn: Callable[[dict], bytes],
                 cookie_manager: Optional[CookieManager] = None) -> None:
        self._auth_api: BiliAuthAPI = auth_api
        self._cookie_repo: CookieRepository = cookie_repo
        self._parse_cookie: Callable[[dict], Optional[dict]] = parse_cookie_fn
        self._serialize_cookie: Callable[[dict], bytes] = serialize_cookie_fn
        self._cookie_manager: Optional[CookieManager] = cookie_manager

    async def login(self, send: Callable[[Any], Awaitable[None]]) -> None:
        scan_url = await self._auth_api.get_qrcode()
        if scan_url is None:
            await send("获取扫码链接失败")
            return

        await self._send_qrcode(send, scan_url)

        try:
            scan_result = await asyncio.wait_for(
                self._poll_scan_result(), timeout=_LOGIN_TIMEOUT
            )
        except asyncio.TimeoutError:
            await send("登录超时，请重新尝试")
            return

        if scan_result is None:
            await send("登录失败")
            return

        await self._save_login_cookie(send, scan_result)

    async def _send_qrcode(self, send: Callable[[Any], Awaitable[None]], scan_url: str) -> None:
        qrcode_buffer = BytesIO()
        qr = qrcode.QRCode()
        qr.add_data(scan_url)
        img = qr.make_image(image_factory=qrcode.image.pure.PyPNGImage)
        img.save(qrcode_buffer)
        await send(qrcode_buffer.getvalue())

    async def _poll_scan_result(self) -> Optional[dict]:
        while True:
            scan_result = await self._auth_api.poll_scan()
            if scan_result is None or scan_result.get("code") == 86038:
                return None
            if scan_result.get("code") == 0:
                return scan_result
            await asyncio.sleep(_POLL_INTERVAL)

    async def _save_login_cookie(self, send: Callable[[Any], Awaitable[None]], scan_result: dict) -> None:
        cookies = self._parse_cookie(scan_result)
        refresh_token = scan_result.get("refresh_token")
        if cookies is None or refresh_token is None:
            await send("cookie 解析失败")
            return

        # save 内部已在同一事务中清空旧 cookie 并写入新 cookie,保证原子性
        await self._cookie_repo.save(
            self._serialize_cookie(cookies), refresh_token
        )
        if self._cookie_manager:
            await self._cookie_manager.load_cookie()
        await send("登录成功")
