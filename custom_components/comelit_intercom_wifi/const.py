"""Constants for the unified Comelit Intercom Wi-Fi integration."""
from __future__ import annotations

DOMAIN = "comelit_intercom_wifi"
MANUFACTURER = "Comelit"

# --- Comelit cloud (OAuth2 authorization code + PKCE, same public app constants) ---------
BASE_URL = "https://api.comelitgroup.com"
CLIENT_ID = "kgDV0WRlQcSF4jPsz887lOTPyVVtP7Oh"
REDIRECT_URI = "https://app.comelitgroup.com/oauth_redirect/comelit"

# --- Video (WebRTC through the monitor) ---------------------------------------------------
ICE_SERVERS = (
    "stun:stun1.l.google.com:19302",
    "stun:stun2.l.google.com:19302",
    "stun:stun.cloud.comelitgroup.com:3478",
)
IDLE_TIMEOUT = 10
STARTUP_TIMEOUT = 60
FRAME_TIMEOUT = 10
RETRY_DELAYS = (1, 3, 8, 15, 30)   # s between video connections after consecutive failures
AUTH_RETRY_DELAY = 30              # s: never insist with rejected credentials
STABLE_AFTER = 30                  # s of video after which earlier failures are forgotten
FAILURES_EXPIRE = 180              # s after which an earlier failure no longer counts
STREAM_GIVE_UP = 120               # s without any image before a live view is ended

# --- Config entry data / options ---------------------------------------------------------
CONF_FCM_CREDENTIALS = "fcm_credentials"  # stored by HA, never logged
CONF_CHANNEL_ID = "channel_id"
CONF_CLIENT_ID = "client_id"
CONF_RESOLUTION = "resolution"
DEFAULT_RESOLUTION = "HD"
CONF_ENABLE_VIDEO = "enable_video"          # live camera + record action
CONF_ENABLE_DOORBELL = "enable_doorbell"    # push channel: event, snapshot, ringing
CONF_CAMERA_ENTITY = "camera_entity"        # override: camera a display opens on a ring
CONF_RELEASE_ENTITY = "release_entity"      # override: entity that opens the door

# --- Firebase project of the official app (app config, not account data) ----------------
FCM_PROJECT_ID = "friend-home-55eb5"
FCM_APP_ID = "1:140273510303:android:ecb227a626746c69"
FCM_API_KEY = "AIzaSyDPANoOl3vYKoGPk3CqjDjIbJHrhJUzz7M"
FCM_SENDER_ID = "140273510303"
FCM_ANDROID_PACKAGE = "com.comelit.bigapp"
APP_VERSION_NAME = "7.5.0-7"
APP_VERSION_CODE = "705000700"

# ChannelType PUSH_MOBILE; ChannelContext VIP (video door entry)
CHANNEL_TYPE_PUSH_MOBILE = "PUSH_MOBILE"
CHANNEL_CONTEXT = "VIP"

# --- Doorbell events ---------------------------------------------------------------------
EVENT_RING = "ring"
EVENT_MISSED_CALL = "missed_call"
EVENT_ANSWERED = "answered"
EVENT_TYPES = [EVENT_RING, EVENT_ANSWERED, EVENT_MISSED_CALL]

SIGNAL_DOORBELL = f"{DOMAIN}_doorbell"
SIGNAL_SNAPSHOT = f"{DOMAIN}_snapshot"
SIGNAL_HEALTH = f"{DOMAIN}_health"

# Push health: Repairs issues
CHANNEL_FAILURES_ISSUE = 2        # consecutive failed channel checks (12 h apart)
DISCONNECTED_ISSUE_AFTER = 1800   # s: FCM connection down this long
ISSUE_CHANNEL = "push_channel_failing"
ISSUE_DISCONNECTED = "push_disconnected"

# Known endpoints (door, camera) absent from the device list: Repairs issue
ISSUE_MISSING = "devices_missing"

# "Ringing" binary sensor (the one to link to HomeKit)
SNAPSHOT_WAIT = 4    # s: wait for this call's snapshot before turning on, then turn on anyway
RING_MAX = 90        # s: switch off even if no answered/missed event arrives (a ring lasts 60 s)
