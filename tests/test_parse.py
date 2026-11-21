import importlib.util, sys, types
pkg = types.ModuleType("cd"); pkg.__path__ = ["custom_components/comelit_intercom_wifi"]; sys.modules["cd"] = pkg
fb = types.ModuleType("firebase_messaging"); fb.FcmPushClient = fb.FcmRegisterConfig = object
sys.modules["firebase_messaging"] = fb
for n in ("const", "notification_parser", "fcm_push"):
    sp = importlib.util.spec_from_file_location(f"cd.{n}", f"custom_components/comelit_intercom_wifi/{n}.py")
    m = importlib.util.module_from_spec(sp); sys.modules[f"cd.{n}"] = m; sp.loader.exec_module(m)
parse_doorbell = sys.modules["cd.fcm_push"].parse_doorbell

def test_legacy_ring():
    assert parse_doorbell({"event": "incoming-call"})["event_type"] == "ring"

def test_floor_call_is_not_supported():
    assert parse_doorbell({"event": "incoming-event"}) is None

def test_other():
    assert parse_doorbell({"event": "system-info"}) is None
    assert parse_doorbell({}) is None

def test_call_end_answered_vs_missed():
    import json
    def end(param):
        return {"notification": json.dumps({"body": "call event"}), "event": "system-info",
                "profile-id": "1",
                "data": json.dumps({"callId": 5, "extra": {"eventId": 3, "eventParam": param}})}
    assert parse_doorbell(end(2))["event_type"] == "answered"
    assert parse_doorbell(end(1))["event_type"] == "missed_call"

def test_eventparam_0_is_missed():
    import json
    d = {"notification": json.dumps({"body": "call event"}), "event": "system-info",
         "profile-id": "1",
         "data": json.dumps({"callId": 5, "extra": {"eventId": 3, "eventParam": 0}})}
    assert parse_doorbell(d)["event_type"] == "missed_call"
