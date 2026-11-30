import pickle
from urllib.parse import urlsplit, parse_qs, unquote
from typing import Optional

#: B 站扫码登录的真正 cookie 必须同时具备这两项
_REQUIRED_COOKIE_KEYS = ("SESSDATA", "bili_jct")


def _sessdata_expiry(cookies: dict) -> Optional[str]:
    """从 SESSDATA 中取出过期时间戳。

    SESSDATA 的值为 ``<hash>,<expire_ts>,<md5>``（URL 编码），
    第二段就是会话过期时间。CookieManager._check_expire 依赖 ``Expires`` 字段，
    缺失时会无条件触发一次续期，因此这里补上。
    """
    raw = cookies.get("SESSDATA")
    if not raw:
        return None
    try:
        parts = unquote(raw).split(",")
        ts = int(parts[1])
    except (IndexError, ValueError):
        return None
    return str(ts) if ts > 0 else None


def _finalize(cookies: dict) -> Optional[dict]:
    if not all(cookies.get(k) for k in _REQUIRED_COOKIE_KEYS):
        return None
    expires = _sessdata_expiry(cookies)
    if expires:
        cookies["Expires"] = expires
    return cookies


def parse_login_cookie(scan_result: dict) -> Optional[dict]:
    """解析扫码登录结果，返回可直接用于请求的 cookie 字典。

    B 站现行流程：``qrcode/poll`` 命中 code=0 时，SESSDATA / bili_jct /
    DedeUserID 通过响应的 ``Set-Cookie`` 头下发，而响应体里的 ``url`` 只是
    ``passport.biligame.com/x/passport-login/web/crossDomain?ticket=...`` 的
    一次性跳转票据，其 query 里**没有**登录态。
    因此优先使用 ``BiliAuthAdapter.poll_scan`` 收集到的 ``cookies`` 字段，
    仅在其缺失时回退到旧版的 url query 解析。
    """
    from_headers = scan_result.get("cookies")
    if isinstance(from_headers, dict) and from_headers:
        return _finalize(dict(from_headers))

    try:
        query_str = urlsplit(scan_result["url"]).query
        params = parse_qs(query_str)
    except Exception:
        return None

    legacy = {k: v[0] for k, v in params.items()}
    legacy.pop("gourl", None)
    # 旧格式若只解析出 ticket / first_domain 之类，说明是 crossDomain 票据，
    # 不是登录态，直接判失败，避免把垃圾数据写进数据库。
    return _finalize(legacy)


def serialize_cookie(cookie: dict) -> bytes:
    return pickle.dumps(cookie)
