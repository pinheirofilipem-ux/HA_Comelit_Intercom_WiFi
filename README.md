<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="custom_components/comelit_intercom_wifi/brand/dark_logo.png">
    <img src="custom_components/comelit_intercom_wifi/brand/logo.png" alt="Comelit" width="360">
  </picture>
</p>

# Comelit Intercom Wi-Fi for Home Assistant

One integration for a Comelit ViP Wi-Fi video door entry system (tested on a **PL6741 People
5" Wi-Fi** monitor), signed in with your own Comelit account:

| Feature | Entities / actions |
| --- | --- |
| **Live entrance video** (WebRTC through the monitor, ~4 fps JPEG/MJPEG) | `camera.<endpoint>` per video endpoint, `comelit_intercom_wifi.record` (silent MP4) |
| **Door release / relays** | `button.<endpoint>_activate` per `PowerController` endpoint |
| **Doorbell events** via the Comelit push cloud (no open local port) | `event.comelit_intercom_doorbell`: `ring`, `answered`, `missed_call` |
| **Snapshot of each call** (640x480 JPEG taken by the panel) | `image.comelit_intercom_doorbell_snapshot` |
| **HomeKit doorbell** with the snapshot | `binary_sensor.comelit_intercom_ringing` + `camera.comelit_intercom_snapshot_camera` |

It merges three projects into a single config entry that shares one Comelit login:

- the doorbell integration `comelit_homeassistant_intercom_Doorbell` (push channel, events,
  snapshot, HomeKit entities, tools);
- [jorgefspereira/home_assistant_comelit_intercom](https://github.com/jorgefspereira/home_assistant_comelit_intercom)
  (live video, recording, door release);
- [jorgefspereira/comelit_tools](https://github.com/jorgefspereira/comelit_tools)
  (command-line tools, now in `tools/`).

The domain is `comelit_intercom_wifi`, so it does not clash with the original integrations.
Remove those once this one works, so the account does not get two doorbell channels.

This is an unofficial integration, not affiliated with or supported by Comelit.

## Requirements
- Home Assistant **2026.10 or newer** (2026.10.2 tested).
- A Comelit account that can use the system in the official app.

## Install
HACS: *Custom repositories* → this repository, type **Integration** → download → restart.
Manual: copy `custom_components/comelit_intercom_wifi` into `config/custom_components/` and
restart.

Then **Settings → Devices & services → Add integration → Comelit Intercom Wi-Fi** and sign in.
Setup only discovers devices: it never opens a door or starts video.

You get one **Comelit Intercom** device (doorbell entities) with one device per discovered
endpoint under it (e.g. *Entrada* camera, *Fechadura entrada* release).

## Options
**Settings → Devices & services → Comelit Intercom Wi-Fi → Configure**:

- **Live video** on/off. Off: no WebRTC camera or recording (the doorbell keeps working).
- **Doorbell events** on/off. Off: the integration deletes its push channel from your account.
- **Requested resolution** HD / SD (the tested monitor still sends 320x240 for HD).
- **Camera to open on a ring** / **Door release**: what a display (wall tablet, dashboard)
  should use. Left empty, they default to this integration's own entrance camera and door
  release button. They are attributes (`camera_entity`, `release_entity`) of the doorbell
  event entity.

## Doorbell
On first start the integration registers **one** push channel on your account, bound to the
same monitor as your phone's channel (or derived from device discovery if you have none).
It is checked every 12 h and renewed (delete our own channel by id + recreate) when missing,
the token changed or it has <30 days left. Removing the integration deletes that channel.
Your phone's own channel is never touched.

Automation example (the event entity's state is the time of the last event):
```yaml
triggers:
  - trigger: state
    entity_id: event.comelit_intercom_doorbell
conditions:
  - condition: template
    value_template: "{{ trigger.to_state.attributes.event_type == 'ring' }}"
actions:
  - action: notify.notify
    data:
      message: "Someone is at the door"
```

Each event carries `call_id` (and for `ring`, `endpoint_id`) plus `snapshot_entity`. The
snapshot image entity has the same `call_id`, so a display can wait for the picture of that
exact call. Only the last snapshot is kept (in `.storage`, to survive restarts).

### Is the doorbell working? (diagnostics)
A doorbell that silently stops receiving events is the worst failure, so the integration shows
its push health on the **Comelit Intercom** device (diagnostic entities):

| Entity | Meaning |
| --- | --- |
| **Doorbell push** (connectivity) | ON while events can arrive: connected to the push service and the last channel check (every 12 h) succeeded. Attributes: `fcm_connected`, `channel_check_ok`, `last_channel_check`, `consecutive_check_failures`. |
| **Last push** | When the cloud last delivered anything on our channel (rings, call events). Kept across restarts. |
| **Push channel expires** | Expiry of our channel; it is renewed automatically 30 days before. |

**Settings → Repairs** shows a warning when the channel check fails twice in a row (24 h) or the
push connection has been down for more than 30 minutes; it disappears by itself once things
recover. A lost push connection is re-established automatically (retrying at most every 15
minutes), without reloading the integration. If Comelit rejects the account (for example after a password change), Home Assistant
asks for the new password (reauthentication) instead.

Entity ids get the area as prefix when the device is in an area, e.g.
`event.entry_hallway_comelit_intercom_doorbell`. Check yours under Settings → Entities.

### HomeKit (doorbell notification with the snapshot)
```yaml
homekit:
  - name: Comelit Doorbell
    mode: accessory
    port: 21065
    filter:
      include_entities:
        - camera.comelit_intercom_snapshot_camera
    entity_config:
      camera.comelit_intercom_snapshot_camera:
        linked_doorbell_sensor: binary_sensor.comelit_intercom_ringing
```
The **Ringing** sensor turns on when that call's snapshot has arrived (or after 4 s) and off on
answered / missed call (or after 90 s). The snapshot camera has no video stream.

## Live video, snapshots and recordings
Video connections start on demand, are shared between viewers and recordings, and close
after 10 s without consumers. A cold start can take tens of seconds. If the video fails or stops,
an open live view stays open and the integration reconnects by itself, waiting 1, 3, 8, 15 and
then 30 s between attempts. It stops when the view is closed, or after 2 minutes without an image.

```yaml
type: picture-entity
entity: camera.entrada
camera_view: live
```

Allow a folder in `configuration.yaml` (`homeassistant: allowlist_external_dirs: [/media/comelit]`),
then:
```yaml
action: comelit_intercom_wifi.record
target:
  entity_id: camera.entrada
data:
  filename: /media/comelit/entrada.mp4
  duration: 20          # 1-300 s, counted from the first frame
```
`camera.snapshot` works as usual. The output is written to a temporary file, checked and only
then replaces the destination.

## Door release
Each **Activate** button sends one `value: true` command; the device controls the release
timing. Pressing it opens the real door immediately. Failed commands are never replayed, and
there is no lock-state entity because the API does not report one.

Comelit's cloud sometimes leaves a device out of its list when the integration starts, and the
button (or camera) is then unavailable. **Settings → Repairs** names the missing devices, and the
integration asks again after 1, 2, 5, 15 and then every 30 minutes, restoring the same entities
once they are back. If a device was really removed, delete its entity to stop the warning.

## Command-line tools (`tools/`, run on your own computer, your own account)
- `tools/door_unlock/`: list locks/relays, send a one-shot release (standard library only).
- `tools/video_stream/`: list cameras, record MP4 clips, diagnose WebRTC (own venv:
  `pip install -r tools/video_stream/requirements.txt`).
- `tools/probe_comelit.py`: read-only; structure of discovery and push channels, values masked.
- `tools/register_channel.py`: registers a temporary push channel, prints incoming push
  payload structures, deletes the channel on exit; `--cleanup` removes leftover channels
  created by this project (never your phone's).

Credentials: `cp comelit.env.example comelit.env && chmod 600 comelit.env` at the repository
root (the video/door tools read it), or environment variables `COMELIT_EMAIL` /
`COMELIT_PASSWORD`.

## Limitations
- Cloud-dependent: login, signalling, door release and push go through Comelit's cloud; media
  can stay on the LAN.
- No audio/talkback, no RTSP/HLS, no browser-native WebRTC.
- The floor-door bell (landing button) is wired to the monitor and does not reach the cloud
  on the tested system, so it produces no event.
- Discovery happens at start-up: reload the integration after adding devices.
- If `aiortc` cannot be installed, video is disabled with an error in the log and the doorbell
  still works (and vice versa for `firebase-messaging`).

## Brand images
`custom_components/comelit_intercom_wifi/brand/` holds the icon and logo (light and dark) that
Home Assistant shows for the integration. The Comelit logo and icon come from the Home
Assistant brands repository; Comelit is a trademark of Comelit Group S.p.A.

## Privacy
Use only your own account and devices. Credentials are stored in Home Assistant's config
entry storage; access tokens stay in memory. Tokens, `Authorization` headers, FCM credentials,
SDP and payload values are never logged (only key names). Never post them, or ids from your
account, in issues.

## Development
```bash
pip install -r requirements-test.txt
pytest
pytest -p pytest_homeassistant_custom_component.plugins tests/test_setup.py
```
The second command loads the whole integration in a real Home Assistant core with the Comelit
cloud mocked; it is separate because that plugin blocks the sockets the WebRTC tests use.

GitHub Actions (`.github/workflows/ci.yml`) runs both, plus `hassfest` (Home Assistant's
integration validator) and the HACS validation (skipped while the repository is private: the
HACS action only validates public repositories), on every pull request and push to `main`.

## License
[MIT](LICENSE)
