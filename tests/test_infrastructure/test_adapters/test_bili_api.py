import pytest
from unittest.mock import AsyncMock
from arielbot.infrastructure.adapters.bili_api import BiliContentAdapter


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


@pytest.fixture
def cookie_manager():
    mgr = AsyncMock()
    mgr.cookie = {}
    return mgr


@pytest.fixture
def adapter(cookie_manager):
    a = BiliContentAdapter(cookie_manager)
    a._client = AsyncMock()
    return a


class TestGetFollowDynamics:
    async def test_refresh_on_login_expired(self, adapter, cookie_manager):
        # -101(未登录)时强制刷新 cookie 并重试一次
        cookie_manager.ensure_cookie.return_value = {}
        adapter._client.get.side_effect = [
            FakeResponse({"code": -101}),
            FakeResponse({"code": 0, "data": {"items": []}}),
        ]
        result = await adapter.get_follow_dynamics()
        assert result == []
        cookie_manager.force_refresh.assert_awaited_once()
        assert adapter._client.get.call_count == 2

    async def test_refresh_failed_returns_none(self, adapter, cookie_manager):
        cookie_manager.ensure_cookie.return_value = {}
        cookie_manager.force_refresh.return_value = False
        adapter._client.get.side_effect = [FakeResponse({"code": -101})]
        result = await adapter.get_follow_dynamics()
        assert result is None

    async def test_unexpected_response(self, adapter, cookie_manager):
        cookie_manager.ensure_cookie.return_value = {}
        adapter._client.get.return_value = FakeResponse(["not", "a", "dict"])
        result = await adapter.get_follow_dynamics()
        assert result is None

    async def test_not_logged_in_returns_none(self, adapter, cookie_manager):
        cookie_manager.ensure_cookie.return_value = None
        result = await adapter.get_follow_dynamics()
        assert result is None
        adapter._client.get.assert_not_called()


class TestRoomInfoChunking:
    async def test_chunked_requests_merged(self, adapter):
        uids = [str(i) for i in range(25)]
        adapter._client.post.side_effect = [
            FakeResponse({"data": {"1": {"live_status": 0}, "2": {"live_status": 1}}}),
            FakeResponse({"data": {"21": {"live_status": 0}}}),
        ]
        result = await adapter.get_room_info_by_uids(uids)
        assert "1" in result and "21" in result
        assert adapter._client.post.call_count == 2
        first_chunk = adapter._client.post.call_args_list[0].kwargs["json"]["uids"]
        second_chunk = adapter._client.post.call_args_list[1].kwargs["json"]["uids"]
        assert len(first_chunk) == 20
        assert len(second_chunk) == 5

    async def test_partial_chunk_failure_keeps_others(self, adapter):
        uids = [str(i) for i in range(25)]
        adapter._client.post.side_effect = [
            FakeResponse({"data": {"1": {"live_status": 0}}}),
            RuntimeError("boom"),
        ]
        result = await adapter.get_room_info_by_uids(uids)
        assert result == {"1": {"live_status": 0}}
