import pytest
from unittest.mock import AsyncMock
from arielbot.application.push.check_jobs import DynCheckJob, LiveCheckJob
from arielbot.domain.events import DynamicDetected, LiveStatusChanged


class FakeHeader:
    def __init__(self, mid, name):
        self.mid = mid
        self.name = name


class FakeDynamic:
    def __init__(self, message_id, mid, name):
        self.message_id = message_id
        self.header = FakeHeader(mid, name)


@pytest.fixture
def mock_api():
    return AsyncMock()


@pytest.fixture
def mock_dyn_cache():
    return AsyncMock()


@pytest.fixture
def mock_target_repo():
    return AsyncMock()


@pytest.fixture
def mock_sub_channel():
    return AsyncMock()


@pytest.fixture
def mock_dyn_renderer():
    return AsyncMock()


@pytest.fixture
def mock_event_bus():
    return AsyncMock()


@pytest.fixture
def dyn_job(mock_api, mock_dyn_cache, mock_target_repo, mock_sub_channel,
            mock_dyn_renderer, mock_event_bus):
    return DynCheckJob(mock_api, mock_dyn_cache, mock_target_repo,
                       mock_sub_channel, mock_dyn_renderer, mock_event_bus)


@pytest.fixture
def live_job(mock_api, mock_sub_channel, mock_event_bus):
    return LiveCheckJob(mock_api, mock_sub_channel, mock_event_bus)


def _live_info(live_status, uid="1", uname="up", room_id="100"):
    return {
        "live_status": live_status,
        "uid": uid,
        "uname": uname,
        "room_id": room_id,
        "title": "t",
        "cover_from_user": "http://c",
    }


class TestDynCheckJob:
    async def test_api_returns_none(self, dyn_job, mock_api):
        mock_api.get_follow_dynamics.return_value = None
        await dyn_job.run()
        mock_api.get_follow_dynamics.assert_called_once()

    async def test_cached_dynamic_skipped(self, dyn_job, mock_api, mock_dyn_cache, mock_dyn_renderer):
        dyn = FakeDynamic("123", "mid", "up")
        mock_api.get_follow_dynamics.return_value = [dyn]
        mock_dyn_cache.exists.return_value = True
        await dyn_job.run()
        mock_dyn_cache.save.assert_not_called()
        mock_dyn_renderer.render.assert_not_called()

    async def test_no_targets_still_caches_and_updates(self, dyn_job, mock_api, mock_dyn_cache,
                                                      mock_sub_channel, mock_target_repo,
                                                      mock_dyn_renderer):
        dyn = FakeDynamic("123", "mid", "up")
        mock_api.get_follow_dynamics.return_value = [dyn]
        mock_dyn_cache.exists.return_value = False
        mock_sub_channel.find_push_targets_for_dyn.return_value = []
        await dyn_job.run()
        mock_dyn_cache.save.assert_called_once()
        mock_target_repo.update.assert_called_once_with("up", "mid")
        mock_dyn_renderer.render.assert_not_called()

    async def test_publishes_event(self, dyn_job, mock_api, mock_dyn_cache, mock_sub_channel,
                                   mock_dyn_renderer, mock_event_bus):
        dyn = FakeDynamic("456", "mid", "up2")
        mock_api.get_follow_dynamics.return_value = [dyn]
        mock_dyn_cache.exists.return_value = False
        mock_sub_channel.find_push_targets_for_dyn.return_value = [(100, 200)]
        mock_dyn_renderer.render.return_value = b"rendered"
        await dyn_job.run()
        mock_event_bus.publish.assert_called_once()
        event = mock_event_bus.publish.call_args[0][0]
        assert isinstance(event, DynamicDetected)
        assert event.dyn_id == "456"
        assert event.rendered_image == b"rendered"

    async def test_cache_saved_before_publish(self, dyn_job, mock_api, mock_dyn_cache,
                                              mock_sub_channel, mock_dyn_renderer, mock_event_bus):
        # 回归测试:缓存必须先于发布写入,否则写库失败/崩溃会导致重复推送
        order = []
        dyn = FakeDynamic("789", "mid", "up")
        mock_api.get_follow_dynamics.return_value = [dyn]
        mock_dyn_cache.exists.return_value = False
        mock_sub_channel.find_push_targets_for_dyn.return_value = [(100, 200)]
        mock_dyn_renderer.render.return_value = b"img"
        mock_dyn_cache.save.side_effect = lambda *a, **k: order.append("save")
        mock_event_bus.publish.side_effect = lambda *a, **k: order.append("publish")
        await dyn_job.run()
        assert order == ["save", "publish"]

    async def test_multiple_dynamics(self, dyn_job, mock_api, mock_dyn_cache, mock_sub_channel,
                                     mock_dyn_renderer, mock_event_bus):
        d1 = FakeDynamic("1", "m1", "u1")
        d2 = FakeDynamic("2", "m2", "u2")
        mock_api.get_follow_dynamics.return_value = [d1, d2]
        mock_dyn_cache.exists.return_value = False
        mock_sub_channel.find_push_targets_for_dyn.return_value = [(1, 2)]
        mock_dyn_renderer.render.return_value = b"img"
        await dyn_job.run()
        assert mock_event_bus.publish.call_count == 2

    async def test_one_failure_does_not_stop_others(self, dyn_job, mock_api, mock_dyn_cache,
                                                    mock_sub_channel, mock_dyn_renderer, mock_event_bus):
        d1 = FakeDynamic("1", "m1", "u1")
        d2 = FakeDynamic("2", "m2", "u2")
        mock_api.get_follow_dynamics.return_value = [d1, d2]
        mock_dyn_cache.exists.return_value = False
        mock_sub_channel.find_push_targets_for_dyn.return_value = [(1, 2)]
        mock_dyn_renderer.render.side_effect = [RuntimeError("render failed"), b"img"]
        await dyn_job.run()
        mock_event_bus.publish.assert_called_once()
        assert mock_event_bus.publish.call_args[0][0].dyn_id == "2"


class TestLiveCheckJob:
    async def test_no_uids_clears_cache(self, live_job, mock_sub_channel):
        live_job._live_cache["stale"] = 1
        mock_sub_channel.find_all_subscribed_uids.return_value = []
        await live_job.run()
        assert live_job._live_cache == {}

    async def test_api_returns_none(self, live_job, mock_sub_channel, mock_api):
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1"]
        mock_api.get_room_info_by_uids.return_value = None
        await live_job.run()
        mock_api.get_room_info_by_uids.assert_called_once()

    async def test_first_observation_never_publishes(self, live_job, mock_sub_channel,
                                                     mock_api, mock_event_bus):
        # 首次观测到开播视为"此前未知",不推送(避免重启后误报)
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1"]
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(1)}
        await live_job.run()
        mock_event_bus.publish.assert_not_called()

    async def test_status_unchanged_no_publish(self, live_job, mock_sub_channel,
                                               mock_api, mock_event_bus):
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1"]
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(0)}
        await live_job.run()
        mock_event_bus.publish.assert_not_called()

    async def test_live_started_publishes_event(self, live_job, mock_sub_channel, mock_api,
                                                mock_event_bus):
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1"]
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(0)}
        await live_job.run()
        mock_sub_channel.find_push_targets_for_live.return_value = [(100, 200)]
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(1)}
        await live_job.run()
        mock_event_bus.publish.assert_called_once()
        event = mock_event_bus.publish.call_args[0][0]
        assert isinstance(event, LiveStatusChanged)
        assert event.is_live is True
        assert event.uid == "1"

    async def test_live_ended_no_publish(self, live_job, mock_sub_channel, mock_api, mock_event_bus):
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1"]
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(1)}
        await live_job.run()
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(0)}
        await live_job.run()
        mock_event_bus.publish.assert_not_called()

    async def test_live_started_no_targets(self, live_job, mock_sub_channel, mock_api, mock_event_bus):
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1"]
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(0)}
        await live_job.run()
        mock_sub_channel.find_push_targets_for_live.return_value = []
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(1)}
        await live_job.run()
        mock_event_bus.publish.assert_not_called()

    async def test_bad_entry_does_not_stop_others(self, live_job, mock_sub_channel,
                                                  mock_api, mock_event_bus):
        # 单条数据缺 key 不应中断整轮轮询
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1", "2"]
        mock_api.get_room_info_by_uids.return_value = {
            "1": _live_info(0),
            "2": _live_info(0),
        }
        await live_job.run()
        mock_sub_channel.find_push_targets_for_live.return_value = [(100, 200)]
        mock_api.get_room_info_by_uids.return_value = {
            "1": {"live_status": 1},  # 缺 uid/uname/room_id 等 key
            "2": _live_info(1, uid="2", room_id="200"),
        }
        await live_job.run()
        mock_event_bus.publish.assert_called_once()
        assert mock_event_bus.publish.call_args[0][0].uid == "2"

    async def test_unsubscribed_uid_pruned_from_cache(self, live_job, mock_sub_channel, mock_api):
        mock_sub_channel.find_all_subscribed_uids.return_value = ["1"]
        mock_api.get_room_info_by_uids.return_value = {"1": _live_info(0)}
        await live_job.run()
        assert "1" in live_job._live_cache
        mock_sub_channel.find_all_subscribed_uids.return_value = ["2"]
        mock_api.get_room_info_by_uids.return_value = {"2": _live_info(0)}
        await live_job.run()
        assert "1" not in live_job._live_cache
        assert "2" in live_job._live_cache
