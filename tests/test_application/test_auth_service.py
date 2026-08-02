import pytest
import asyncio
from unittest.mock import AsyncMock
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
def send():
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


def _scan_result(**overrides):
    result = {
        "code": 0,
        "url": "http://x?DedeUserID=1&SESSDATA=sess&bili_jct=jct",
        "refresh_token": "token",
    }
    result.update(overrides)
    return result


class TestLogin:
    async def test_get_qrcode_fails(self, service, mock_auth_api, send):
        mock_auth_api.get_qrcode.return_value = None
        await service.login(send)
        send.assert_awaited_once_with("获取扫码链接失败")

    async def test_poll_returns_none(self, service, mock_auth_api, send):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = None
        await service.login(send)
        # send 先被调用一次发送二维码,最后一次调用是结果消息
        send.assert_awaited_with("登录失败")

    async def test_poll_code_86038(self, service, mock_auth_api, send):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = {"code": 86038}
        await service.login(send)
        send.assert_awaited_with("登录失败")

    async def test_login_success(self, service, mock_auth_api, mock_cookie_repo,
                                 mock_cookie_manager, send):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = _scan_result()
        await service.login(send)
        mock_cookie_repo.save.assert_awaited_once()
        # clear 不再单独调用,保存是原子的
        mock_cookie_repo.clear.assert_not_awaited()
        mock_cookie_manager.load_cookie.assert_awaited_once()
        send.assert_awaited_with("登录成功")

    async def test_cookie_parse_fails(self, service, mock_auth_api, send):
        service._parse_cookie = lambda x: None
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = _scan_result()
        await service.login(send)
        send.assert_awaited_with("cookie 解析失败")

    async def test_no_refresh_token(self, service, mock_auth_api, send):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = _scan_result(refresh_token=None)
        await service.login(send)
        send.assert_awaited_with("cookie 解析失败")

    async def test_timeout(self, service, mock_auth_api):
        mock_auth_api.get_qrcode.return_value = "http://qr"
        mock_auth_api.poll_scan.return_value = {"code": 1}

        async def fake_poll():
            await asyncio.sleep(999)

        mock_auth_api.poll_scan.side_effect = fake_poll

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(service._poll_scan_result(), timeout=0.01)
