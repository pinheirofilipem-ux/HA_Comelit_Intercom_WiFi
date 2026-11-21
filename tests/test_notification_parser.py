import importlib.util, json, sys
sp = importlib.util.spec_from_file_location("np", "custom_components/comelit_intercom_wifi/notification_parser.py")
np_ = importlib.util.module_from_spec(sp); sys.modules["np"] = np_; sp.loader.exec_module(np_)
parse = np_.parse

# Synthetic payloads built from the decompiled parser (not captured traffic).
def sdk(event, **kw):
    inner = {"profile-id": 7, "call": {"callId": "c1", "unitId": "u", "callerName": "Door",
                                         "endpointId": "ep"}, **kw}
    return {"comelitPayload": json.dumps(inner), "event": event, "id": "x"}

def test_sdk_call_start():
    n = parse(sdk("call-start"))
    assert (n.kind, n.profile_id, n.call_id, n.endpoint_id) == ("call_start", 7, "c1", "ep")

def test_sdk_call_end_reason():
    n = parse(sdk("call-end", extra={"reason": "NOT_SELECTED"}))
    assert n.kind == "call_end" and n.reason == "NOT_SELECTED"

def cloud(event, data, body="x"):
    return {"notification": json.dumps({"body": body}), "data": json.dumps(data),
            "event": event, "profile-id": "7"}

def test_cloud_legacy_incoming_call():
    n = parse(cloud("incoming-call", {"callId": 5, "friendlyName": "Door", "endpointId": "ep"}))
    assert n.kind == "call_start" and n.call_id == "5" and n.profile_id == 7

def test_cloud_call_event_end_not_selected():
    n = parse(cloud("system-info", {"callId": 5, "extra": {"eventId": 3, "eventParam": 2}},
                    body="call event"))
    assert n.kind == "call_end" and n.reason == "NOT_SELECTED"

def test_garbage():
    assert parse({}) is None
    assert parse({"comelitPayload": "not json"}) is None
