"""Load the whole integration in a real Home Assistant core (Comelit cloud and FCM mocked)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")
if not any(
    name.endswith("pytest_homeassistant_custom_component.plugins")
    for name in __import__("sys").modules
):
    pytest.skip(
        "run with: pytest -p pytest_homeassistant_custom_component.plugins tests/test_setup.py",
        allow_module_level=True,
    )

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import restore_state
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

import custom_components.comelit_intercom_wifi as integration
from custom_components.comelit_intercom_wifi import doorbell
from custom_components.comelit_intercom_wifi.api import ComelitAuthError, ComelitError, Endpoint
from custom_components.comelit_intercom_wifi.const import DOMAIN

ENDPOINTS = [
    Endpoint("camera#1", "Entrada", ("RTCSessionController",), ("CAMERA",)),
    Endpoint("lock#1", "Fechadura entrada", ("PowerController",), ()),
]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def cloud():
    client = AsyncMock()
    client.discover.return_value = ENDPOINTS
    push = AsyncMock()
    push.health = doorbell.PushHealth(
        connected=True,
        channel_expires=datetime(2027, 11, 17, 11, 53, 36, tzinfo=timezone.utc))
    push.async_remove_issues = Mock()
    video = AsyncMock()
    media = Mock()
    media.VideoManager.return_value = video
    real_import = integration.async_import_module

    async def fake_import(hass, name):
        return media if name.endswith(".media") else await real_import(hass, name)

    with (
        patch.object(integration, "ComelitClient", Mock(return_value=client)),
        patch.object(integration, "async_import_module", fake_import),
        patch.object(doorbell, "DoorbellPush", Mock(return_value=push)),
    ):
        yield client, push


def add_entry(hass, **options):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.invalid",
        data={"email": "user@example.invalid", "password": "fake"},
        options=options,
    )
    entry.add_to_hass(hass)
    return entry


async def test_full_setup_creates_video_release_and_doorbell_entities(hass, cloud):
    client, push = cloud
    entry = add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    push.async_start.assert_awaited_once()

    ids = {e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert ids == {
        "camera.entrada",
        "button.fechadura_entrada_activate",
        "event.comelit_intercom_doorbell",
        "image.comelit_intercom_doorbell_snapshot",
        "binary_sensor.comelit_intercom_ringing",
        "camera.comelit_intercom_snapshot_camera",
        "binary_sensor.comelit_intercom_doorbell_push",
        "sensor.comelit_intercom_last_push",
        "sensor.comelit_intercom_push_channel_expires",
    }
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    hub = next(d for d in devices if d.name == "Comelit Intercom")
    assert {d.name for d in devices if d.via_device_id == hub.id} == {
        "Entrada", "Fechadura entrada"}

    # Push health (diagnostic)
    assert hass.states.get("binary_sensor.comelit_intercom_doorbell_push").state == "on"
    assert hass.states.get("sensor.comelit_intercom_push_channel_expires").state == (
        "2027-11-17T11:53:36+00:00")
    assert hass.states.get("sensor.comelit_intercom_last_push").state == "unknown"
    push.health.last_push = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
    push.health.check_ok = False
    async_dispatcher_send(hass, f"{DOMAIN}_health_{entry.entry_id}")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.comelit_intercom_last_push").state == (
        "2026-12-07T18:00:00+00:00")
    assert hass.states.get("binary_sensor.comelit_intercom_doorbell_push").state == "off"

    # A display reads these to open the camera / door on a ring.
    attrs = hass.states.get("event.comelit_intercom_doorbell").attributes
    assert attrs["camera_entity"] == "camera.entrada"
    assert attrs["release_entity"] == "button.fechadura_entrada_activate"

    async_dispatcher_send(hass, f"{DOMAIN}_doorbell_{entry.entry_id}",
                          {"event_type": "ring", "call_id": "42"})
    await hass.async_block_till_done()
    attrs = hass.states.get("event.comelit_intercom_doorbell").attributes
    assert (attrs["event_type"], attrs["call_id"]) == ("ring", "42")
    assert attrs["snapshot_entity"] == "image.comelit_intercom_doorbell_snapshot"

    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.fechadura_entrada_activate"},
                                   blocking=True)
    client.release.assert_awaited_once_with(ENDPOINTS[1])

    assert await hass.config_entries.async_unload(entry.entry_id)
    push.async_stop.assert_awaited_once()
    push.async_remove_issues.assert_called_once()


async def test_options_can_switch_off_doorbell(hass, cloud):
    _, push = cloud
    entry = add_entry(hass, enable_doorbell=False)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    push.async_start.assert_not_awaited()
    assert hass.states.get("event.comelit_intercom_doorbell") is None
    assert hass.states.get("camera.entrada") is not None
    assert hass.services.has_service(DOMAIN, "record")


async def test_fcm_credential_updates_do_not_reload_but_options_do(hass, cloud):
    client, push = cloud
    entry = add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, data={**entry.data, "fcm_credentials": {}})
    await hass.async_block_till_done()
    assert push.async_start.await_count == 1
    hass.config_entries.async_update_entry(entry, options={"resolution": "SD"})
    await hass.async_block_till_done()
    assert push.async_start.await_count == 2
    assert entry.state is ConfigEntryState.LOADED


# --- Known endpoints left out of the device list -----------------------------------------
BUTTON = "button.fechadura_entrada_activate"


async def _advance(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def _issue(hass, entry):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"devices_missing_{entry.entry_id}")


async def _set_up_then_reload_with(hass, client, endpoints):
    entry = add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _issue(hass, entry) is None
    client.discover.return_value = endpoints
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize("incomplete", [
    ENDPOINTS[:1],                                               # the lock is not listed
    [ENDPOINTS[0], Endpoint("lock#1", "Fechadura entrada", (), ())],   # it cannot open
])
async def test_missing_lock_is_reported_and_restored(hass, cloud, freezer, incomplete):
    client, _ = cloud
    entry = await _set_up_then_reload_with(hass, client, incomplete)
    assert hass.states.get(BUTTON).state == "unavailable"
    assert _issue(hass, entry).translation_placeholders["devices"] == "Fechadura entrada"

    client.discover.side_effect = ComelitError("offline")        # keeps trying
    await _advance(hass, freezer, 61)
    assert hass.states.get(BUTTON).state == "unavailable" and _issue(hass, entry)
    client.discover.side_effect = None
    client.discover.return_value = ENDPOINTS
    await _advance(hass, freezer, 121)
    assert hass.states.get(BUTTON).state == "unknown"            # back, never pressed
    assert _issue(hass, entry) is None
    client.release.assert_not_awaited()                          # recovery never opens the door

    calls = client.discover.await_count
    await _advance(hass, freezer, 3600)
    assert client.discover.await_count == calls                  # and stops asking


async def test_missing_devices_do_not_replace_others_that_work(hass, cloud, freezer):
    client, _ = cloud
    entry = await _set_up_then_reload_with(hass, client, ENDPOINTS[:1])
    client.discover.return_value = ENDPOINTS[1:]                 # the lock, but no camera
    await _advance(hass, freezer, 61)
    assert hass.states.get("camera.entrada").state != "unavailable"
    assert _issue(hass, entry)


async def test_deleting_a_removed_device_clears_the_issue(hass, cloud, freezer):
    client, _ = cloud
    entry = await _set_up_then_reload_with(hass, client, ENDPOINTS[:1])
    er.async_get(hass).async_remove(BUTTON)
    await _advance(hass, freezer, 61)
    assert _issue(hass, entry) is None


async def test_unloading_stops_asking_for_missing_devices(hass, cloud, freezer):
    client, _ = cloud
    entry = await _set_up_then_reload_with(hass, client, ENDPOINTS[:1])
    calls = client.discover.await_count
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert _issue(hass, entry) is None
    await _advance(hass, freezer, 3600)
    assert client.discover.await_count == calls


async def test_rejected_account_while_waiting_starts_reauth_once(hass, cloud, freezer):
    client, _ = cloud
    entry = await _set_up_then_reload_with(hass, client, ENDPOINTS[:1])
    client.discover.side_effect = ComelitAuthError("rejected")
    for _ in range(2):
        calls = client.discover.await_count
        await _advance(hass, freezer, 3600)
    assert client.discover.await_count == calls                  # do not lock the account
    assert any(entry.async_get_active_flows(hass, {"reauth"}))


async def test_last_push_is_stored_when_home_assistant_stops(hass, cloud, caplog):
    _, push = cloud
    entry = add_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    push.health.last_push = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
    await entry.runtime_data.close()                             # what the stop event does
    stored = {s.state.entity_id: s for s in restore_state.async_get(hass).async_get_stored_states()}
    data = stored["sensor.comelit_intercom_last_push"].extra_data.as_dict()
    assert data["native_value"]["isoformat"] == "2026-12-07T18:00:00+00:00"
    assert "Error getting extra restore state data" not in caplog.text
