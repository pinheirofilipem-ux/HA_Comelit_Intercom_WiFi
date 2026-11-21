#!/usr/bin/env python3
"""End-to-end test on YOUR OWN account. THIS WRITES to your Comelit account (one push channel).

What it does, in order:
  1. logs in and reads your existing push channels (read-only);
  2. shows what it is about to register and asks you to type REGISTER;
  3. gets an FCM token from the Comelit app's Firebase project and registers it as a NEW
     PUSH_MOBILE channel bound to the same monitor as your phone's channel;
  4. waits for push messages: ring your doorbell and watch the output;
  5. on exit (Ctrl+C) it DELETES the channel it created, unless you pass --keep.

Your phone's own channel is never modified or deleted. Nothing is written to disk and
tokens are never printed. Run from the root of the repository:

    pip install aiohttp firebase-messaging
    python tools/register_channel.py

Snapshot test: when a push carries a call snapshot URL, the script tries to download it and
prints the host, content type and size (never the URL). Add --save-snapshots to also write
the images to the current folder (they show whoever rang your bell).
"""
import asyncio, base64, getpass, importlib.util, json, logging, os, sys, time, types
import aiohttp

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
PKG = os.path.join(ROOT, "custom_components", "comelit_intercom_wifi")
pkg = types.ModuleType("cd"); pkg.__path__ = [PKG]; sys.modules["cd"] = pkg
mods = {}
for name in ("const", "api", "notification_parser", "push_decode", "channels", "snapshot",
             "fcm_push"):
    spec = importlib.util.spec_from_file_location(f"cd.{name}", os.path.join(PKG, f"{name}.py"))
    mods[name] = importlib.util.module_from_spec(spec)
    sys.modules[f"cd.{name}"] = mods[name]
    spec.loader.exec_module(mods[name])
api, nimbus, fcm_push = mods["api"], mods["channels"], mods["fcm_push"]


def shape(value, key=""):
    """Structure of a push payload: keys and value kinds; only short enum-like values shown."""
    if isinstance(value, dict):
        return {k: shape(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(v, key) for v in value]
    if isinstance(value, str):
        if key in ("event", "reason", "family", "type") and len(value) < 40:
            return value
        try:
            inner = json.loads(value)
            if isinstance(inner, (dict, list)):
                return {"<json string>": shape(inner, key)}
        except ValueError:
            pass
        return f"<str len {len(value)}>"
    return value


async def cleanup():
    """Delete push channels created by this project (Android, appId com.comelit.bigapp).
    Your phone's channel (iOS) is never listed for deletion."""
    email = input("Comelit email: ")
    password = getpass.getpass("Password: ")
    async with aiohttp.ClientSession() as session:
        client = api.ComelitClient(session, email, password)
        channels = await client.list_channels()
        ours = [c for c in channels if c.get("os") == "android"
                and c.get("appId") == mods["const"].FCM_ANDROID_PACKAGE]
        print(f"{len(channels)} channel(s) on the account; {len(ours)} created by this project.")
        if not ours or input("Type DELETE to remove those %d channel(s): " % len(ours)) != "DELETE":
            return
        for c in ours:
            try:
                await client.delete_channel(c["channelId"])
                print("deleted a channel (id ends ...%s)" % c["channelId"][-6:])
            except api.ComelitError as err:
                print("could not delete:", err)


async def main():
    print("register_channel.py version: tolerant-fcm-v4 (snapshot test 2)")
    if "--cleanup" in sys.argv:
        return await cleanup()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("cd.fcm_push").setLevel(logging.INFO)
    keep = "--keep" in sys.argv
    email = input("Comelit email: ")
    password = getpass.getpass("Password: ")
    async with aiohttp.ClientSession() as session:
        client = api.ComelitClient(session, email, password)
        token = await client.access_token()
        template = nimbus.pick_vip_channel(await client.list_channels())
        if template is None:
            sys.exit("No existing VIP push channel found on this account (open the phone app "
                     "once so it registers one). Nothing was written.")
        rd = template["remoteDevice"]
        print(f"\nFound your phone's VIP channel (profileId={template['profileId']}, "
              f"model={rd.get('model')}). Will register ONE new channel for this computer.")
        if input("Type REGISTER to continue (anything else aborts): ").strip() != "REGISTER":
            sys.exit("Aborted. Nothing was written.")

        channel_id = nimbus.new_channel_id()
        loop = asyncio.get_running_loop()

        save = "--save-snapshots" in sys.argv
        counter = [0]
        ring_at = [None]   # monotonic time of the last incoming-call push
        urls = {}          # callId -> snapshot URL seen in the push (kept in memory only)

        def save_file(prefix, body, ctype):
            counter[0] += 1
            ext = "jpg" if "jpeg" in ctype else (ctype.split("/")[-1] or "bin")
            name = f"{prefix}_{counter[0]}.{ext}"
            with open(name, "wb") as fh:
                fh.write(body)
            print("saved to", os.path.abspath(name))

        async def try_other_snapshots(call_id, ids):
            """End-of-call push lists the call's snapshot ids. If the URL we got at ring time
            contains one of them, derive the URL pattern and try the others."""
            url = urls.get(str(call_id))
            if not url:
                print("no snapshot URL was seen for this call; cannot derive the others")
                return
            known = [i for i in ids if i in url]
            if not known:
                print("the snapshot URL does not contain any listed snapshot id; "
                      "URL shape:", mods["snapshot"].url_shape(url))
                return
            template = url.replace(known[0], "{id}")
            print(f"URL pattern derived from snapshot id; trying all {len(ids)} listed ids")
            for n, sid in enumerate(ids, 1):
                try:
                    body, ctype, info = await mods["snapshot"].async_fetch_snapshot(
                        session, template.replace("{id}", sid), token)
                except mods["snapshot"].SnapshotError as err:
                    print(f"  snapshot {n}: failed: {err}")
                    continue
                size = mods["snapshot"].image_size(body)
                print(f"  snapshot {n}: ok bytes={len(body)} pixels={size and f'{size[0]}x{size[1]}'}")
                if save:
                    save_file("call_snapshot", body, ctype)

        async def handle_snapshot(url, arrived_after, index):
            """Try to download the call snapshot; report host/status/size, never the URL."""
            started = time.monotonic()
            try:
                body, ctype, info = await mods["snapshot"].async_fetch_snapshot(session, url, token)
            except mods["snapshot"].SnapshotError as err:
                print("snapshot download failed:", err)
                return
            size = mods["snapshot"].image_size(body)
            print(f"snapshot downloaded: host={info['host']} content-type={ctype} "
                  f"bytes={len(body)} pixels={size and f'{size[0]}x{size[1]}'} "
                  f"needed-login={info['authenticated']}")
            print("image-index in push:", index)
            print("timing: snapshot push arrived "
                  + (f"{arrived_after:.1f}s after the ring push" if arrived_after is not None
                     else "(no ring push seen before it)")
                  + f"; download took {time.monotonic() - started:.1f}s")
            print("url shape:", mods["snapshot"].url_shape(url))
            if save:
                save_file("snapshot", body, ctype)

        def on_message(notification, persistent_id, obj=None):
            data = notification.get("data", notification) if isinstance(notification, dict) else {}
            if data.get("event") == "incoming-call":
                ring_at[0] = time.monotonic()
            inner = data.get("data")
            if isinstance(inner, str):
                try:
                    inner = json.loads(inner)
                except ValueError:
                    inner = None
            extra = inner.get("extra", {}) if isinstance(inner, dict) else {}
            call_id = inner.get("callId") if isinstance(inner, dict) else None
            url = mods["snapshot"].image_url_from_push(data)
            if url:
                urls[str(call_id)] = url
                delta = time.monotonic() - ring_at[0] if ring_at[0] else None
                asyncio.get_running_loop().create_task(
                    handle_snapshot(url, delta, extra.get("image-index")))
            if isinstance(extra.get("snapshots"), list):   # end-of-call push
                ids = [x["id"] for x in extra["snapshots"] if isinstance(x, dict) and x.get("id")]
                print(f"end of call lists {len(ids)} snapshot id(s)")
                if ids:
                    asyncio.get_running_loop().create_task(try_other_snapshots(call_id, ids))
            thumb = extra.get("image")
            if isinstance(thumb, str) and len(thumb) > 100:   # video-memo thumbnail
                raw = mods["snapshot"].decode_b64_image(thumb)
                if raw is None:
                    print("video-memo thumbnail present but not a decodable image "
                          f"(starts with {thumb[:12]!r})")
                else:
                    size = mods["snapshot"].image_size(raw)
                    print(f"video-memo thumbnail: bytes={len(raw)} pixels={size and f'{size[0]}x{size[1]}'}")
                    if save:
                        save_file("memo_thumbnail", raw, "image/jpeg")
            print("\n--- push received ---")
            print("payload structure:", json.dumps(shape(data), indent=2))
            print("parsed as:", fcm_push.parse_doorbell(data))

        cfg = mods["fcm_push"].FcmRegisterConfig(
            project_id=mods["const"].FCM_PROJECT_ID, app_id=mods["const"].FCM_APP_ID,
            api_key=mods["const"].FCM_API_KEY, messaging_sender_id=mods["const"].FCM_SENDER_ID,
            bundle_id=mods["const"].FCM_ANDROID_PACKAGE)
        push = mods["fcm_push"].ComelitFcmClient(on_message, cfg, None, lambda creds: None)
        fcm_token = await push.checkin_or_register()
        print("FCM token obtained (length", len(fcm_token), ")")

        body = nimbus.build_channel(
            fcm_token=fcm_token, client_id=nimbus.new_firebase_installation_id(),
            channel_id=channel_id, profile_id=template["profileId"], remote_device=rd)
        try:
            await client.register_channel(body)
            print("Channel registered. Ring the doorbell now; Ctrl+C to stop.")
            await push.start()
            await asyncio.Event().wait()
        except api.ComelitError as err:
            print("Registration failed:", err)
        finally:
            await push.stop()
            if keep:
                print("--keep given: channel left registered (id ends ...%s)" % channel_id[-6:])
            else:
                try:
                    await client.delete_channel(channel_id)
                    print("Channel deleted.")
                except api.ComelitError as err:
                    print("Could not delete the channel:", err, "(delete it from the app/cloud)")


try:
    asyncio.run(main())
except KeyboardInterrupt:
    pass
