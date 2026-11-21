import importlib.util, sys, types
pkg = types.ModuleType("cd"); pkg.__path__ = ["custom_components/comelit_intercom_wifi"]; sys.modules["cd"] = pkg
for n in ("const", "channels"):
    sp = importlib.util.spec_from_file_location(f"cd.{n}", f"custom_components/comelit_intercom_wifi/{n}.py")
    m = importlib.util.module_from_spec(sp); sys.modules[f"cd.{n}"] = m; sp.loader.exec_module(m)
channels = nimbus = sys.modules["cd.channels"]

REQUIRED = {"clientId","appId","appVersion","deviceVendor","deviceType","os","osVersion","modes",
            "channelId","voipToken","expiresAt","token","profileId","enabled","capabilities"}

def body():
    return nimbus.build_channel(fcm_token="TOK", client_id=nimbus.new_firebase_installation_id(),
                                channel_id="cid", profile_id="12")

def test_required_fields_and_worker_values():
    b = body()
    assert REQUIRED <= b.keys()
    assert b["expiresAt"].endswith("Z")
    assert b["voipToken"] == b["token"] == "TOK"        # worker sends the FCM token in both
    assert (b["channelType"], b["context"], b["appVersion"]) == ("PUSH_MOBILE", "VIP", "705000700")
    assert "remoteDevice" not in b

def test_fid_format():
    fid = nimbus.new_firebase_installation_id()
    assert len(fid) == 22 and fid[0] in "cdef"

def test_remote_device_omits_nulls():
    rd = nimbus.build_remote_device(uuid="u", model=None, apartment_id="a")
    assert rd == {"uuid": "u", "family": "VIP", "apartmentId": "a"}

def test_expires_at_has_millis():
    import re
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", nimbus.expires_at_iso())

def test_pick_vip_channel_from_real_shape():
    ch = {"channelId": "x", "context": "VIP", "profileId": "1",
          "remoteDevice": {"uuid": "u", "family": "VIP", "model": "siWP", "apartmentId": "a"}}
    assert nimbus.pick_vip_channel([{"context": "SAFE"}, ch]) is ch
    assert nimbus.pick_vip_channel([]) is None

def test_remote_device_from_endpoint_id():
    # synthetic uuids with the real shape
    apt = "11111111-2222-3333-4444-555555555555"
    dev = "66666666-7777-8888-9999-aaaaaaaaaaaa-00001"
    eid = f"_DA_{apt}_{dev}_VIP#EN#SB100001"
    assert nimbus.remote_device_from_endpoint_id(eid) == {
        "uuid": dev, "family": "VIP", "model": "siWP", "apartmentId": apt}
    assert nimbus.remote_device_from_endpoint_id("garbage") is None
    assert nimbus.remote_device_from_endpoint_ids(["x", eid])

def test_renewal_reason():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 11, 21, tzinfo=timezone.utc)
    def ch(**kw):
        base = {"token": "T", "enabled": True, "expiresAt": "2027-11-17T11:53:36.585Z"}
        return {**base, **kw}
    assert nimbus.renewal_reason(None, "T", now) == "missing"
    assert nimbus.renewal_reason(ch(), "T", now) is None
    assert nimbus.renewal_reason(ch(), "OTHER", now) == "token changed"
    assert nimbus.renewal_reason(ch(enabled=False), "T", now) == "disabled"
    assert nimbus.renewal_reason(ch(expiresAt="2026-12-10T00:00:00.000Z"), "T", now) == "expiring"
    assert nimbus.renewal_reason(ch(expiresAt="garbage"), "T", now) == "expiring"
    assert nimbus.renewal_reason(ch(expiresAt="2027-01-25T00:00:00.000Z"), "T", now) is None
