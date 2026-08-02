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
        # SESSDATA base64 解码后末 4 字节为小端时间戳
        payload = b"prefix" + struct.pack("<I", 1750000000)
        sessdata = base64.b64encode(payload).decode()
        result = {"url": f"http://x?SESSDATA={sessdata}"}
        cookies = parse_login_cookie(result)
        assert cookies["Expires"] == "1750000000"

    def test_parse_login_cookie_short_sessdata(self):
        # 合法 base64 但解码后不足 4 字节,无法解析过期时间
        result = {"url": "http://x?SESSDATA=YQ=="}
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
