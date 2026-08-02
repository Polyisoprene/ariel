import base64
import pickle
import struct
from urllib.parse import urlsplit, parse_qs
from typing import Optional


def parse_login_cookie(scan_result: dict) -> Optional[dict]:
    try:
        query_str = urlsplit(scan_result["url"]).query
        params = parse_qs(query_str)
        cookies = {k: v[0] for k, v in params.items()}
        # gourl 不一定存在,缺失时不能抛 KeyError 导致整个解析失败
        cookies.pop("gourl", None)
        if not cookies:
            return None
        # 登录接口返回的 cookie 不带 Expires,从 SESSDATA 解析过期时间,
        # 否则 CookieManager._check_expire 会在每次启动时触发刷新
        expires = _sessdata_expiry(cookies.get("SESSDATA"))
        if expires is not None:
            cookies["Expires"] = str(expires)
        return cookies
    except Exception:
        return None


def _sessdata_expiry(sessdata: Optional[str]) -> Optional[int]:
    """SESSDATA base64 解码后,末 4 字节为小端序的过期时间戳(秒)。"""
    if not sessdata:
        return None
    try:
        padding = len(sessdata) % 4
        if padding:
            sessdata += "=" * (4 - padding)
        decoded = base64.b64decode(sessdata)
        if len(decoded) < 4:
            return None
        return struct.unpack("<I", decoded[-4:])[0]
    except Exception:
        return None


def serialize_cookie(cookie: dict) -> bytes:
    return pickle.dumps(cookie)