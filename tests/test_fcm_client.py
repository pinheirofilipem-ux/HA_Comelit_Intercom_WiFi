"""Reconnection of the real firebase_messaging client, with a fake server connection."""

import asyncio
import ssl
from unittest.mock import AsyncMock, Mock

import pytest
from custom_components.comelit_intercom_wifi.fcm_push import ComelitFcmClient, FcmListener
from firebase_messaging import FcmPushClient, FcmPushClientConfig
from firebase_messaging.fcmpushclient import FcmPushClientRunState as State
from firebase_messaging.proto.mcs_pb2 import LoginResponse

CREDS = {"gcm": {"android_id": "1", "security_token": "2"},
         "fcm": {"registration": {"token": "TOKEN"}}}


def _fake_server(client, connect_times):
    """Each connection logs in; closing it leaves the SSL error seen in real logs."""
    readers = []

    async def connect():
        await asyncio.sleep(connect_times[min(len(readers), len(connect_times) - 1)])
        reader = asyncio.StreamReader()
        packet = FcmPushClient._make_packet(LoginResponse(id="x"), True)
        reader.feed_data(packet)
        readers.append(reader)

        async def wait_closed():
            error = ssl.SSLError(1, "application data after close notify")
            reader.set_exception(error)
            raise error

        client.reader = reader
        client.writer = Mock(drain=AsyncMock(), wait_closed=wait_closed)
        return True

    client._connect = connect
    return readers


async def _until(condition, timeout=5):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(("cls", "survives"), [(FcmPushClient, False), (ComelitFcmClient, True)])
async def test_error_of_the_closed_connection_does_not_stop_the_client(cls, survives):
    # The stock client is here to prove that the test reproduces the real failure.
    client = cls(Mock(), Mock(chrome_version="1"), CREDS,
                 config=FcmPushClientConfig(reset_interval=0))
    readers = _fake_server(client, [0, 1.5])     # reconnecting is slower than the 1 s read retry
    await client.start()
    await _until(lambda: client.is_started())
    reset = asyncio.create_task(client._reset())
    await _until(lambda: client.run_state is State.RESETTING or len(readers) == 2
                 or client.run_state is State.STARTING_CONNECTION)
    await asyncio.wait([reset])
    await asyncio.sleep(0.1)
    try:
        assert client.is_started() is survives
        assert client.do_listen is survives
    finally:
        await client.stop()
        await asyncio.wait(client.tasks)


async def test_listener_restarts_after_giving_up(monkeypatch):
    listener = FcmListener(CREDS, Mock(), Mock())
    make = listener._new_client

    passed_ids = []

    def new_client(credentials, persistent_ids):
        client = make(credentials, persistent_ids)
        passed_ids.extend(persistent_ids)      # the library clears them after the login
        _fake_server(client, [0])
        return client

    monkeypatch.setattr(listener, "_new_client", new_client)
    old = listener._client
    _fake_server(old, [0])
    await old.start()
    await _until(lambda: listener.connected)
    assert not listener.gave_up
    old.persistent_ids.append("seen")
    old._terminate()
    assert listener.gave_up and not listener.connected

    assert await listener.async_restart() == "TOKEN"
    await _until(lambda: listener.connected)
    assert not listener.gave_up
    assert listener._client is not old and passed_ids == ["seen"]
    await asyncio.wait(old.tasks, timeout=1)
    assert all(t.done() for t in old.tasks)
    await listener.async_stop()


async def test_listener_can_retry_after_a_failed_registration(monkeypatch):
    listener = FcmListener(CREDS, Mock(), Mock())
    monkeypatch.setattr(ComelitFcmClient, "checkin_or_register",
                        AsyncMock(side_effect=OSError("offline")))
    for _ in range(2):      # the client that never started must not break the next attempt
        with pytest.raises(OSError, match="offline"):
            await listener.async_restart(register=True)
        assert listener.gave_up
    await listener.async_stop()
