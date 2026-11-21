import importlib.util, sys
sp = importlib.util.spec_from_file_location("pd", "custom_components/comelit_intercom_wifi/push_decode.py")
pd = importlib.util.module_from_spec(sp); sys.modules["pd"] = pd; sp.loader.exec_module(pd)
import base64

def test_param_finds_by_name():
    assert pd.param("dh=AAAA;p256ecdsa=BBBB", "dh") == "AAAA"
    assert pd.param("p256ecdsa=BBBB; dh=AAAA", "dh") == "AAAA"
    assert pd.param("salt=xyz", "salt") == "xyz"
    assert pd.param("salt=xyz", "dh") is None

def test_pad_roundtrip():
    raw = bytes(range(65))
    unpadded = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    assert base64.urlsafe_b64decode(pd.pad_b64(unpadded)) == raw
