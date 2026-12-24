"""Check real Home Assistant interfaces with mocked Comelit I/O."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from custom_components.comelit_intercom_wifi import (
    ComelitData,
    async_setup,
    async_setup_entry,
    async_unload_entry,
    config_flow,
)
from custom_components.comelit_intercom_wifi.api import (
    ComelitAuthError,
    ComelitError,
    Endpoint,
)
from custom_components.comelit_intercom_wifi.button import ComelitReleaseButton
from custom_components.comelit_intercom_wifi.camera import ComelitCamera
from custom_components.comelit_intercom_wifi.const import DOMAIN
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)


@pytest.fixture
async def hass(tmp_path, monkeypatch):
    import custom_components.comelit_intercom_wifi as integration

    monkeypatch.setattr(integration, "async_get_clientsession", Mock())
    monkeypatch.setattr(config_flow, "async_get_clientsession", Mock())
    instance = HomeAssistant(str(tmp_path))
    instance.config_entries = config_entries.ConfigEntries(instance, {})
    yield instance
    await instance.async_stop(force=True)


def entry(doorbell=None, data=None, options=None):
    camera = Endpoint("camera#1", "Entrada", ("RTCSessionController",), ("CAMERA",))
    lock = Endpoint("lock#1", "Fechadura entrada", ("PowerController",), ())
    runtime = ComelitData(AsyncMock(), [camera, lock], {camera.id: AsyncMock()})
    runtime.doorbell = doorbell
    return SimpleNamespace(
        unique_id="user@example.invalid",
        data=data or {"email": "user@example.invalid", "password": "fake"},
        entry_id="test",
        runtime_data=runtime,
        options=options or {},
        async_start_reauth=Mock(),
        async_on_unload=Mock(),
        add_update_listener=Mock(),
    )


async def test_config_flow_validates_discovery_without_actuation(hass, monkeypatch):
    fake = AsyncMock()
    fake.discover.return_value = entry().runtime_data.endpoints
    monkeypatch.setattr(config_flow, "ComelitClient", Mock(return_value=fake))
    flow = config_flow.ComelitConfigFlow()
    flow.hass, flow.context = hass, {"source": "user"}
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = Mock()
    flow.handler = DOMAIN
    result = await flow.async_step_user(
        {"email": " User@example.invalid ", "password": "fake"}
    )
    assert result["type"] == "create_entry"
    assert result["data"]["email"] == "user@example.invalid"
    fake.discover.assert_awaited_once()
    fake.release.assert_not_awaited()
    fake.offer.assert_not_awaited()


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ComelitAuthError("invalid"), "invalid_auth"),
        (ComelitError("offline"), "cannot_connect"),
        (None, "no_devices"),
    ],
)
async def test_config_flow_errors(hass, monkeypatch, failure, expected):
    fake = AsyncMock()
    fake.discover.side_effect = failure
    fake.discover.return_value = []
    monkeypatch.setattr(config_flow, "ComelitClient", Mock(return_value=fake))
    flow = config_flow.ComelitConfigFlow()
    flow.hass, flow.context, flow.handler = hass, {"source": "user"}, DOMAIN
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = Mock()
    result = await flow.async_step_user(
        {"email": "user@example.invalid", "password": "fake"}
    )
    assert result["errors"] == {"base": expected}


async def test_reauthentication_updates_existing_entry(hass, monkeypatch):
    account = entry()
    fake = AsyncMock()
    fake.discover.return_value = account.runtime_data.endpoints
    monkeypatch.setattr(config_flow, "ComelitClient", Mock(return_value=fake))
    flow = config_flow.ComelitConfigFlow()
    flow.hass, flow.context, flow.handler = hass, {"source": "reauth"}, DOMAIN
    flow._get_reauth_entry = Mock(return_value=account)
    flow.async_update_reload_and_abort = Mock(
        return_value={"type": "abort", "reason": "reauth_successful"}
    )
    result = await flow.async_step_reauth_confirm({"password": "new-fake"})
    assert result["reason"] == "reauth_successful"
    assert (
        flow.async_update_reload_and_abort.call_args.kwargs["data_updates"]["password"]
        == "new-fake"
    )


async def test_button_dispatch_and_auth_recovery(hass):
    account = entry()
    button = ComelitReleaseButton(account, account.runtime_data.endpoints[1])
    button.hass = hass
    await button.async_press()
    account.runtime_data.client.release.assert_awaited_once_with(button.endpoint)
    account.runtime_data.client.release.side_effect = ComelitAuthError("expired")
    with pytest.raises(HomeAssistantError):
        await button.async_press()
    account.async_start_reauth.assert_called_once_with(hass)


async def test_camera_image_and_record_path_permissions(hass, tmp_path):
    account = entry()
    camera = ComelitCamera(account, account.runtime_data.endpoints[0])
    camera.hass = hass
    camera.async_write_ha_state = Mock()
    camera.video.image.return_value = b"jpeg"
    assert await camera.async_camera_image() == b"jpeg"
    assert camera.frame_interval == 0.25
    assert camera.entity_registry_enabled_default
    with pytest.raises(ServiceValidationError):
        await camera.async_record(str(tmp_path / "out.mp4"))
    camera.video.record.assert_not_awaited()
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    await camera.async_record(str(tmp_path / "out.mp4"), 3)
    camera.video.record.assert_awaited_once_with(tmp_path / "out.mp4", 3)
    assert not camera.is_recording
    with pytest.raises(ServiceValidationError):
        await camera.async_record("relative.mp4")


async def test_non_camera_rtc_endpoints_disabled_by_default(hass):
    account = entry()
    endpoint = Endpoint("camera#1", "Switchboard", ("RTCSessionController",), ())
    assert not ComelitCamera(account, endpoint).entity_registry_enabled_default


async def test_camera_transient_failure_is_logged_once_until_recovery(hass, caplog):
    account = entry()
    camera = ComelitCamera(account, account.runtime_data.endpoints[0])
    camera.hass = hass
    camera.video.image.side_effect = ComelitError("Comelit request failed (HTTP 500)")
    assert await camera.async_camera_image() is None
    assert await camera.async_camera_image() is None
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "HTTP 500" in warnings[0].message
    assert not warnings[0].exc_info
    account.async_start_reauth.assert_not_called()
    camera.video.image.side_effect = None
    camera.video.image.return_value = b"jpeg"
    assert await camera.async_camera_image() == b"jpeg"
    camera.video.image.side_effect = ComelitError("No video frames arrived")
    assert await camera.async_camera_image() is None
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 2


async def test_camera_auth_failure_requests_reauth_without_http_traceback(hass):
    account = entry()
    camera = ComelitCamera(account, account.runtime_data.endpoints[0])
    camera.hass = hass
    camera.video.image.side_effect = ComelitAuthError("expired")
    assert await camera.async_camera_image() is None
    account.async_start_reauth.assert_called_once_with(hass)


def _live_view(hass, monkeypatch, images):
    """A camera whose next images are scripted, and an open MJPEG request for it."""
    from custom_components.comelit_intercom_wifi import camera as camera_mod
    from homeassistant.components import camera as ha_camera

    account = entry()
    camera = ComelitCamera(account, account.runtime_data.endpoints[0])
    camera.hass = hass
    request = Mock()
    request.transport.is_closing.return_value = False
    script = iter(images)

    async def image():
        item = next(script, None)
        if item is None:                      # end of the script: the viewer leaves
            request.transport = None
            raise ComelitError("no more")
        if isinstance(item, Exception):
            raise item
        return item

    camera.video = Mock(image=AsyncMock(side_effect=image), closed=False, retry_in=0)
    response = AsyncMock()
    monkeypatch.setattr(ha_camera.web, "StreamResponse", Mock(return_value=response))
    monkeypatch.setattr(camera_mod.asyncio, "sleep", AsyncMock())
    return account, camera, request, response


async def test_live_view_survives_failures_until_the_viewer_leaves(hass, monkeypatch):
    _, camera, request, response = _live_view(hass, monkeypatch, [
        ComelitError("Comelit request failed (HTTP 504)"), b"first",
        ComelitError("No video frames arrived"), ComelitError("cooling down"), b"second"])
    assert await camera.handle_async_mjpeg_stream(request) is response
    sent = b"".join(call.args[0] for call in response.write.await_args_list)
    assert b"first" in sent and b"second" in sent
    assert camera.video.image.await_count == 6    # nothing is requested after the viewer left


async def test_live_view_waits_for_the_cooldown_and_notices_the_viewer_leaving(
        hass, monkeypatch):
    from custom_components.comelit_intercom_wifi import camera as camera_mod

    _, camera, request, _ = _live_view(hass, monkeypatch, [])
    camera.video.retry_in = 30

    async def leave(_delay):
        request.transport.is_closing.return_value = True

    camera_mod.asyncio.sleep.side_effect = leave
    await camera.handle_async_mjpeg_stream(request)
    camera.video.image.assert_not_awaited()


async def test_live_view_ends_when_rejected_unloaded_or_without_images(hass, monkeypatch):
    from custom_components.comelit_intercom_wifi import camera as camera_mod

    account, camera, request, response = _live_view(
        hass, monkeypatch, [ComelitAuthError("expired"), b"never"])
    await camera.handle_async_mjpeg_stream(request)
    account.async_start_reauth.assert_called_once_with(hass)
    response.write.assert_not_awaited()

    _, camera, request, _ = _live_view(hass, monkeypatch, [b"never"])
    camera.video.closed = True
    await camera.handle_async_mjpeg_stream(request)
    camera.video.image.assert_not_awaited()

    _, camera, request, _ = _live_view(hass, monkeypatch, [b"never"])
    monkeypatch.setattr(camera_mod, "STREAM_GIVE_UP", 0)
    await camera.handle_async_mjpeg_stream(request)
    camera.video.image.assert_not_awaited()


async def test_recording_failure_remains_visible_to_caller(hass, tmp_path):
    account = entry()
    camera = ComelitCamera(account, account.runtime_data.endpoints[0])
    camera.hass = hass
    camera.async_write_ha_state = Mock()
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    camera.video.record.side_effect = ComelitError("No video frames arrived")
    with pytest.raises(HomeAssistantError, match="recording failed"):
        await camera.async_record(str(tmp_path / "out.mp4"))
    assert not camera.is_recording


async def test_record_action_registered(hass):
    assert await async_setup(hass, {})
    assert hass.services.has_service(DOMAIN, "record")


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ComelitAuthError("invalid"), ConfigEntryAuthFailed),
        (ComelitError("offline"), ConfigEntryNotReady),
    ],
)
async def test_entry_setup_failure_classification(hass, monkeypatch, failure, expected):
    import custom_components.comelit_intercom_wifi as integration

    fake = AsyncMock()
    fake.discover.side_effect = failure
    monkeypatch.setattr(integration, "ComelitClient", Mock(return_value=fake))
    with pytest.raises(expected):
        await async_setup_entry(hass, entry())


async def test_unload_closes_media_only_if_platforms_unloaded(hass, monkeypatch):
    account = entry()
    unload = AsyncMock(return_value=False)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload)
    assert not await async_unload_entry(hass, account)
    video = next(iter(account.runtime_data.videos.values()))
    video.close.assert_not_awaited()
    unload.return_value = True
    assert await async_unload_entry(hass, account)
    video.close.assert_awaited_once()


# --- Unified integration: doorbell push + video in one entry ------------------------------

from custom_components.comelit_intercom_wifi import doorbell as doorbell_mod  # noqa: E402
from custom_components.comelit_intercom_wifi.event import (  # noqa: E402
    default_camera_endpoint,
    default_release_endpoint,
)

APT = "11111111-2222-3333-4444-555555555555"
DEV = "66666666-7777-8888-9999-aaaaaaaaaaaa-00001"
PHONE = {"channelId": "phone", "context": "VIP", "profileId": "7", "token": "PHONE",
         "remoteDevice": {"uuid": DEV, "family": "VIP", "model": "siWP", "apartmentId": APT}}


def _channel_entry(hass, **data):
    account = entry(data={"email": "user@example.invalid", "password": "fake", **data})
    hass.config_entries.async_update_entry = Mock(
        side_effect=lambda e, data: setattr(e, "data", data))
    return account


async def test_new_channel_copies_phone_binding_and_never_touches_phone(hass):
    account = _channel_entry(hass)
    client = AsyncMock()
    client.list_channels.return_value = [PHONE]
    await doorbell_mod.async_ensure_channel(hass, account, client, [], "FCM")
    body = client.register_channel.await_args.args[0]
    assert body["token"] == body["voipToken"] == "FCM"
    assert body["remoteDevice"] == PHONE["remoteDevice"] and body["profileId"] == "7"
    assert body["channelId"] != "phone"
    client.delete_channel.assert_not_awaited()
    assert account.data["channel_id"] == body["channelId"]
    assert account.data["client_id"] == body["clientId"]


async def test_healthy_channel_is_left_alone_and_stale_one_is_recreated(hass):
    account = _channel_entry(hass, channel_id="ours", client_id="cid")
    ours = {**PHONE, "channelId": "ours", "token": "FCM", "enabled": True,
            "expiresAt": "2099-01-01T00:00:00.000Z"}
    client = AsyncMock()
    client.list_channels.return_value = [PHONE, ours]
    await doorbell_mod.async_ensure_channel(hass, account, client, [], "FCM")
    client.register_channel.assert_not_awaited()
    await doorbell_mod.async_ensure_channel(hass, account, client, [], "NEW-TOKEN")
    client.delete_channel.assert_awaited_once_with("ours")
    assert client.register_channel.await_args.args[0]["channelId"] == "ours"


async def test_channel_falls_back_to_discovered_endpoint_binding(hass):
    account = _channel_entry(hass)
    client = AsyncMock()
    client.list_channels.return_value = []
    await doorbell_mod.async_ensure_channel(
        hass, account, client, ["camera#1", f"_DA_{APT}_{DEV}_VIP#EN#SB100001"], "FCM")
    body = client.register_channel.await_args.args[0]
    assert body["remoteDevice"]["uuid"] == DEV and body["remoteDevice"]["apartmentId"] == APT
    client.list_channels.return_value = []
    with pytest.raises(ComelitError):
        await doorbell_mod.async_ensure_channel(hass, account, client, ["camera#1"], "FCM")


async def test_doorbell_entities_only_when_doorbell_enabled(hass):
    from custom_components.comelit_intercom_wifi import binary_sensor, camera, event, image

    from custom_components.comelit_intercom_wifi import sensor

    for module, count in ((binary_sensor, 2), (event, 1), (image, 1), (sensor, 2)):
        added = Mock()
        await module.async_setup_entry(hass, entry(), added)
        added.assert_not_called()
        await module.async_setup_entry(hass, entry(doorbell=AsyncMock()), added)
        assert len(list(added.call_args.args[0])) == count
    added = Mock()
    await camera.async_setup_entry(hass, entry(), added)
    assert [type(e).__name__ for e in added.call_args.args[0]] == ["ComelitCamera"]
    await camera.async_setup_entry(hass, entry(doorbell=AsyncMock()), added)
    assert [type(e).__name__ for e in added.call_args.args[0]] == [
        "ComelitCamera", "ComelitSnapshotCamera"]


async def test_display_defaults_to_own_camera_and_lock():
    camera = Endpoint("cam", "Entrada", ("RTCSessionController",), ("CAMERA",))
    other = Endpoint("sw", "Switchboard", ("RTCSessionController",), ())
    relay = Endpoint("relay", "Atuador", ("PowerController",), ())
    lock = Endpoint("lock", "Fechadura", ("PowerController",), ("SMARTLOCK",))
    assert default_camera_endpoint([other, camera], {"cam": 1, "sw": 1}) is camera
    assert default_camera_endpoint([other, camera], {"sw": 1}) is other
    assert default_camera_endpoint([camera], {}) is None
    assert default_release_endpoint([relay, lock]) is lock
    assert default_release_endpoint([relay]) is relay
    assert default_release_endpoint([camera]) is None


async def test_close_stops_doorbell_and_video():
    push = AsyncMock()
    account = entry(doorbell=push)
    await account.runtime_data.close()
    push.async_stop.assert_awaited_once()
    assert account.runtime_data.doorbell is None
    next(iter(account.runtime_data.videos.values())).close.assert_awaited_once()


async def test_disabling_doorbell_removes_our_push_channel(hass):
    import custom_components.comelit_intercom_wifi as integration

    account = _channel_entry(hass, channel_id="ours")
    account.options = {"enable_doorbell": False}
    client = AsyncMock()
    assert await integration._async_start_doorbell(hass, account, client, []) is None
    client.delete_channel.assert_awaited_once_with("ours")
    assert "channel_id" not in account.data


async def test_doorbell_failure_classification(hass, monkeypatch):
    import custom_components.comelit_intercom_wifi as integration

    fake = AsyncMock()
    fake.discover.return_value = entry().runtime_data.endpoints
    monkeypatch.setattr(integration, "ComelitClient", Mock(return_value=fake))
    monkeypatch.setattr(integration, "_async_load_videos", AsyncMock(return_value={}))
    monkeypatch.setattr(integration.dr, "async_get", Mock())
    for failure, expected in ((ComelitAuthError("x"), ConfigEntryAuthFailed),
                              (ComelitError("x"), ConfigEntryNotReady)):
        monkeypatch.setattr(integration, "_async_start_doorbell",
                            AsyncMock(side_effect=failure))
        with pytest.raises(expected):
            await async_setup_entry(hass, entry())


# --- Push health, Repairs and reauth ---------------------------------------------------

def _push(hass, monkeypatch, client=None):
    account = _channel_entry(hass)
    account.title = "user@example.invalid"
    push = doorbell_mod.DoorbellPush(hass, account, client or AsyncMock(), [])
    push._fcm = Mock(connected=True, gave_up=False, async_stop=AsyncMock(),
                     async_restart=AsyncMock(return_value=""))
    issues = {}
    monkeypatch.setattr(doorbell_mod.ir, "async_create_issue",
                        lambda hass_, domain, issue_id, **kw: issues.__setitem__(issue_id, kw))
    monkeypatch.setattr(doorbell_mod.ir, "async_delete_issue",
                        lambda hass_, domain, issue_id: issues.pop(issue_id, None))
    return account, push, issues


async def test_channel_check_failures_raise_and_clear_a_repair_issue(hass, monkeypatch):
    client = AsyncMock()
    account, push, issues = _push(hass, monkeypatch, client)
    monkeypatch.setattr(doorbell_mod, "async_ensure_channel",
                        AsyncMock(side_effect=ComelitError("Comelit request failed (HTTP 500)")))
    await push._async_periodic_check()
    assert not push.health.check_ok and issues == {}
    await push._async_periodic_check()
    issue = issues[f"push_channel_failing_{account.entry_id}"]
    assert issue["translation_placeholders"]["error"] == "Comelit request failed (HTTP 500)"
    doorbell_mod.async_ensure_channel.side_effect = None
    doorbell_mod.async_ensure_channel.return_value = None
    await push._async_periodic_check()
    assert push.health.check_ok and push.health.check_failures == 0 and issues == {}
    account.async_start_reauth.assert_not_called()


async def test_channel_check_auth_failure_starts_reauth(hass, monkeypatch):
    account, push, issues = _push(hass, monkeypatch)
    monkeypatch.setattr(doorbell_mod, "async_ensure_channel",
                        AsyncMock(side_effect=ComelitAuthError("expired")))
    await push._async_periodic_check()
    account.async_start_reauth.assert_called_once_with(hass)
    assert not push.health.check_ok and issues == {}


async def test_snapshot_auth_failure_starts_reauth(hass, monkeypatch):
    client = AsyncMock()
    client.access_token.side_effect = ComelitAuthError("expired")
    account, push, _ = _push(hass, monkeypatch, client)
    monkeypatch.setattr(doorbell_mod, "async_get_clientsession", Mock())
    await push._handle_snapshot({"snapshot_url": "https://x.comelitgroup.com/s.jpg"})
    account.async_start_reauth.assert_called_once_with(hass)


async def test_long_disconnection_raises_issue_until_reconnected(hass, monkeypatch):
    from datetime import timedelta

    account, push, issues = _push(hass, monkeypatch)
    published = Mock()
    monkeypatch.setattr(push, "_publish", published)
    push.health.connected = True
    push._fcm.connected = False
    push._poll_connection()
    assert push.health.connected is False and issues == {}
    published.assert_called_once()
    push.health.disconnected_since -= timedelta(minutes=31)
    push._poll_connection()
    assert f"push_disconnected_{account.entry_id}" in issues
    push._fcm.connected = True
    push._poll_connection()
    assert issues == {} and push.health.connected and push.health.disconnected_since is None


async def _poll(push, advance=None):
    """One poll, `advance` later than the previous one; waits for the restart it starts."""
    if advance and push._last_restart:
        push._last_restart -= advance
    if advance and push.health.disconnected_since:
        push.health.disconnected_since -= advance
    push._poll_connection()
    if push._restart_task:
        await push._restart_task


async def test_push_restarts_with_backoff_after_the_library_gives_up(hass, monkeypatch):
    from datetime import timedelta

    _, push, _ = _push(hass, monkeypatch)
    fcm = push._fcm
    fcm.connected, fcm.gave_up = False, True
    fcm.async_restart.side_effect = OSError("offline")
    await _poll(push)
    assert fcm.async_restart.await_count == 1          # at once, without waiting
    await _poll(push)
    assert fcm.async_restart.await_count == 1          # backing off
    for count, minutes in enumerate((1, 2, 4, 8, 15, 15), start=2):
        await _poll(push, timedelta(minutes=minutes, seconds=-5))
        assert fcm.async_restart.await_count == count - 1
        await _poll(push, timedelta(seconds=5))
        assert fcm.async_restart.await_count == count  # never stops trying
    assert [c.kwargs["register"] for c in fcm.async_restart.await_args_list[:4]] == [
        False, False, False, True]
    fcm.connected, fcm.gave_up = True, False
    await _poll(push)
    fcm.connected, fcm.gave_up = False, True
    await _poll(push)
    assert push._restarts == 1                         # starts over after a recovery


async def test_push_restarts_when_stuck_but_not_while_retrying(hass, monkeypatch):
    from datetime import timedelta

    _, push, _ = _push(hass, monkeypatch)
    push._fcm.connected = False
    await _poll(push)
    await _poll(push, timedelta(minutes=4))
    push._fcm.async_restart.assert_not_awaited()
    await _poll(push, timedelta(minutes=1))
    push._fcm.async_restart.assert_awaited_once()


async def test_push_restart_with_new_token_updates_the_channel(hass, monkeypatch):
    _, push, _ = _push(hass, monkeypatch)
    ensure = AsyncMock(side_effect=[ComelitError("offline"), None])
    monkeypatch.setattr(doorbell_mod, "async_ensure_channel", ensure)
    monkeypatch.setattr(doorbell_mod.asyncio, "sleep", AsyncMock())
    push._fcm.async_restart.return_value = "NEW"
    await push._async_restart(4)
    assert ensure.await_count == 2 and ensure.await_args.args[-1] == "NEW"
    assert push.health.check_ok


async def test_stopping_cancels_a_running_restart(hass, monkeypatch):
    import asyncio

    _, push, _ = _push(hass, monkeypatch)
    fcm = push._fcm
    fcm.connected, fcm.gave_up = False, True
    fcm.async_restart = lambda register: asyncio.sleep(3600)
    push._poll_connection()
    task = push._restart_task
    await push.async_stop()
    assert task.cancelled()
    fcm.async_stop.assert_awaited_once()


async def test_any_push_updates_last_push(hass, monkeypatch):
    _, push, _ = _push(hass, monkeypatch)
    push._on_push()
    await hass.async_block_till_done()
    assert push.health.last_push is not None


async def test_ensure_channel_reports_expiry(hass):
    account = _channel_entry(hass, channel_id="ours", client_id="cid")
    ours = {**PHONE, "channelId": "ours", "token": "FCM", "enabled": True,
            "expiresAt": "2099-01-01T00:00:00.000Z"}
    client = AsyncMock()
    client.list_channels.return_value = [ours]
    expires = await doorbell_mod.async_ensure_channel(hass, account, client, [], "FCM")
    assert expires.year == 2099
    expires = await doorbell_mod.async_ensure_channel(hass, account, client, [], "NEW")
    assert expires.year >= 2027        # freshly registered: about a year from now
