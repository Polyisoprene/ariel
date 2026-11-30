import base64
import pickle
import struct
from unittest.mock import AsyncMock, patch
import pytest
from arielbot.infrastructure.adapters.bili_cookie_utils import (
    parse_login_cookie, serialize_cookie,
)
from arielbot.infrastructure.adapters.bot_client import BotClient


class TestBiliCookie:
    def test_parse_login_cookie(self):
        result = {
            "url": "http://x?DedeUserID=1&SESSDATA=sess&bili_jct=jct&gourl=http://g",
        }
        cookies = parse_login_cookie(result)
        assert cookies is not None
        assert cookies["DedeUserID"] == "1"
        assert cookies["SESSDATA"] == "sess"
        assert "gourl" not in cookies

    def test_parse_login_cookie_no_url(self):
        assert parse_login_cookie({"url": ""}) is None

    def test_parse_login_cookie_extracts_sessdata_expiry(self):
        # 现行 SESSDATA 形如 <hash>,<expire_ts>,<md5>，整体 URL 编码，不是 base64
        result = {
            "url": "http://x?SESSDATA=abc%2C1750000000%2Cdeadbeef&bili_jct=jct"
        }
        cookies = parse_login_cookie(result)
        assert cookies is not None
        assert cookies["Expires"] == "1750000000"

    def test_parse_login_cookie_uses_set_cookie_jar(self):
        # 扫码成功时登录态只在 poll 响应的 Set-Cookie 里，url 只是 crossDomain 票据
        result = {
            "url": "https://passport.biligame.com/x/passport-login/web/crossDomain"
                   "?ticket=xxx&gourl=y&first_domain=.bilibili.com",
            "cookies": {
                "SESSDATA": "abc%2C1750000000%2Cdeadbeef",
                "bili_jct": "jct",
                "DedeUserID": "1",
            },
        }
        cookies = parse_login_cookie(result)
        assert cookies is not None
        assert cookies["bili_jct"] == "jct"
        assert cookies["Expires"] == "1750000000"

    def test_parse_login_cookie_rejects_crossdomain_ticket(self):
        # 只有 ticket/first_domain 时不能当登录态写库
        result = {
            "url": "https://passport.biligame.com/x/passport-login/web/crossDomain"
                   "?ticket=xxx&gourl=y&first_domain=.bilibili.com",
        }
        assert parse_login_cookie(result) is None

    def test_parse_login_cookie_short_sessdata(self):
        # SESSDATA 里没有逗号分段时无法解析过期时间，但不影响登录态本身
        result = {"url": "http://x?SESSDATA=YQ==&bili_jct=jct"}
        cookies = parse_login_cookie(result)
        assert cookies is not None
        assert "Expires" not in cookies

    def test_serialize_roundtrip(self):
        data = {"a": "b", "c": 1}
        blob = serialize_cookie(data)
        restored = pickle.loads(blob)
        assert restored == data


class TestBotClient:
    @pytest.mark.asyncio
    @patch("arielbot.infrastructure.adapters.bot_client.get_bot")
    async def test_send_group_msg_bot_not_found(self, mock_get_bot):
        mock_get_bot.side_effect = KeyError("not found")
        client = BotClient()
        await client.send_group_msg(100, 999)

    @pytest.mark.asyncio
    @patch("arielbot.infrastructure.adapters.bot_client.get_bot")
    async def test_send_group_msg_bot_not_found_valueerror(self, mock_get_bot):
        # nonebot2 各版本 get_bot 抛 KeyError 或 ValueError,都应静默跳过
        mock_get_bot.side_effect = ValueError("not found")
        client = BotClient()
        await client.send_group_msg(100, 999)

    @pytest.mark.asyncio
    @patch("arielbot.infrastructure.adapters.bot_client.get_bot")
    async def test_send_group_msg(self, mock_get_bot):
        mock_bot = AsyncMock()
        mock_get_bot.return_value = mock_bot
        client = BotClient()
        await client.send_group_msg(100, 1, text="hello", image=b"img")
        mock_bot.send_group_msg.assert_called_once()
