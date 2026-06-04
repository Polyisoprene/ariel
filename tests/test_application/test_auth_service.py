import pytest
import asyncio
import pickle
from unittest.mock import AsyncMock, MagicMock, patch, ANY
from arielbot.application.auth_service import AuthService


@pytest.fixture
def mock_auth_api():
    return AsyncMock()


@pytest.fixture
def mock_cookie_repo():
    return AsyncMock()


@pytest.fixture
def mock_cookie_manager():
    return AsyncMock()


@pytest.fixture
def service(mock_auth_api, mock_cookie_repo, mock_cookie_manager):
    def identity(x):
        return x
    return AuthService(
        mock_auth_api, mock_cookie_repo,
        identity, identity,
        cookie_manager=mock_cookie_manager,
    )


class TestLogin:
    async def test_get_qrcode_fails(self, service, mock_auth_api):
        mock_auth_api.get_qrcode.return_value = None
        send = AsyncMock()
        await service.login(send)
        send.assert_called_once_with("获取扫码链接失败")

    async def test_poll_returns_none(self, service, mock_auth_api):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = None
        send = AsyncMock()
        await service.login(send)
        send.assert_any_call("登录失败")

    async def test_poll_code_86038(self, service, mock_auth_api):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = {"code": 86038}
        send = AsyncMock()
        await service.login(send)
        send.assert_any_call("登录失败")

    async def test_login_success(self, service, mock_auth_api, mock_cookie_repo, mock_cookie_manager):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = {
            "code": 0, "url": "http://x?DedeUserID=1",
            "refresh_token": "token",
        }
        send = AsyncMock()
        await service.login(send)
        mock_cookie_repo.clear.assert_called_once()
        mock_cookie_repo.save.assert_called_once()
        mock_cookie_manager.load_cookie.assert_called_once()
        send.assert_any_call("登录成功")

    async def test_cookie_parse_fails(self, service, mock_auth_api):
        service._parse_cookie = lambda x: None
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = {
            "code": 0, "url": "http://x", "refresh_token": "t",
        }
        send = AsyncMock()
        await service.login(send)
        send.assert_any_call("cookie 解析失败")

    async def test_no_refresh_token(self, service, mock_auth_api):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = {"code": 0, "url": "http://x"}
        send = AsyncMock()
        await service.login(send)
        send.assert_any_call("cookie 解析失败")

    async def test_timeout(self, service, mock_auth_api):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = {"code": 1}

        async def fake_poll():
            await asyncio.sleep(999)

        mock_auth_api.poll_scan.side_effect = fake_poll

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(service._poll_scan_result(), timeout=0.01)
