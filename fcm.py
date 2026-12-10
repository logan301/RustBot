"""Android FCM registration + push listener for Rust+ pairing notifications.

Rust+ sends pairing / alarm notifications as Android FCM pushes (via Expo).
We pretend to be the Rust+ Android app: register with Firebase as that app,
swap the FCM token for an Expo token, then hand the Expo token to Facepunch.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import uuid
from typing import Any, Callable

import aiohttp
from firebase_messaging import FcmPushClient, FcmRegisterConfig
from firebase_messaging.fcmregister import FcmRegister

log = logging.getLogger("fcm")

# Public config baked into the Rust+ Android app.
API_KEY = "AIzaSyB5y2y-Tzqb4-I4Qnlsh_9naYv_TD8pCvY"
PROJECT_ID = "rust-companion-app"
GCM_SENDER_ID = "976529667804"
GMS_APP_ID = "1:976529667804:android:d6f1ddeb4403b338fea619"
ANDROID_PACKAGE = "com.facepunch.rust.companion"
ANDROID_CERT = "E28D05345FB78A7A1A63D70F4A302DBF426CA5AD"
EXPO_PROJECT_ID = "49451aca-a822-41e6-ad59-955718d0ff9c"

FIREBASE_CLIENT = (
    "android-min-sdk/23 fire-core/20.0.0 device-name/a21snnxx device-brand/samsung "
    "device-model/a21s android-installer/com.android.vending fire-android/30 "
    "fire-installations/17.0.0 fire-fcm/22.0.0 android-platform/ kotlin/1.9.23 "
    "android-target-sdk/34"
)

REG_CONFIG = FcmRegisterConfig(
    project_id=PROJECT_ID,
    app_id=GMS_APP_ID,
    api_key=API_KEY,
    messaging_sender_id=GCM_SENDER_ID,
)


def _make_fid() -> str:
    b = bytearray(os.urandom(17))
    b[0] = 0x70 | (b[0] & 0x0F)
    return base64.urlsafe_b64encode(bytes(b)).decode().rstrip("=")[:22]


async def _firebase_install(s: aiohttp.ClientSession) -> str:
    url = f"https://firebaseinstallations.googleapis.com/v1/projects/{PROJECT_ID}/installations"
    headers = {
        "X-Android-Package": ANDROID_PACKAGE,
        "X-Android-Cert": ANDROID_CERT,
        "x-firebase-client": FIREBASE_CLIENT,
        "x-firebase-client-log-type": "3",
        "x-goog-api-key": API_KEY,
        "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 11; SM-A217F Build/RP1A.200720.012)",
    }
    body = {"fid": _make_fid(), "appId": GMS_APP_ID, "authVersion": "FIS_v2", "sdkVersion": "a:17.0.0"}
    async with s.post(url, json=body, headers=headers) as r:
        data = await r.json(content_type=None)
        if r.status != 200:
            raise RuntimeError(f"Firebase install failed ({r.status}): {data}")
        return data["authToken"]["token"]


async def _gcm_register(s: aiohttp.ClientSession, android_id: str, security_token: str, fis_token: str) -> str:
    form = {
        "device": android_id,
        "app": ANDROID_PACKAGE,
        "cert": ANDROID_CERT,
        "app_ver": "1",
        "X-subtype": GCM_SENDER_ID,
        "X-app_ver": "1",
        "X-osv": "29",
        "X-cliv": "fiid-21.1.1",
        "X-gmsv": "220217001",
        "X-scope": "*",
        "X-Goog-Firebase-Installations-Auth": fis_token,
        "X-gms_app_id": GMS_APP_ID,
        "X-Firebase-Client": FIREBASE_CLIENT,
        "X-Firebase-Client-Log-Type": "1",
        "X-app_ver_name": "1",
        "target_ver": "31",
        "sender": GCM_SENDER_ID,
    }
    headers = {"Authorization": f"AidLogin {android_id}:{security_token}"}
    for attempt in range(5):
        async with s.post("https://android.clients.google.com/c2dm/register3", data=form, headers=headers) as r:
            text = await r.text()
        if text.startswith("token="):
            return text.split("=", 1)[1].strip()
        log.warning("GCM register attempt %d failed: %s", attempt + 1, text)
        await asyncio.sleep(1 + attempt)
    raise RuntimeError(f"GCM register failed: {text}")


async def android_register() -> dict[str, Any]:
    """Check in as an Android device and get an FCM token for the Rust+ app."""
    reg = FcmRegister(REG_CONFIG)
    try:
        checkin = await reg.gcm_check_in()
    finally:
        await reg.close()
    if not checkin:
        raise RuntimeError("GCM check-in failed")
    android_id = str(checkin["androidId"])
    security_token = str(checkin["securityToken"])
    async with aiohttp.ClientSession() as s:
        fis_token = await _firebase_install(s)
        token = await _gcm_register(s, android_id, security_token, fis_token)
    return {"gcm": {"android_id": android_id, "security_token": security_token,
                    "app_id": GMS_APP_ID, "token": token}}


async def get_expo_token(fcm_token: str) -> str:
    body = {
        "type": "fcm",
        "deviceId": str(uuid.uuid4()),
        "development": False,
        "appId": ANDROID_PACKAGE,
        "deviceToken": fcm_token,
        "projectId": EXPO_PROJECT_ID,
    }
    async with aiohttp.ClientSession() as s:
        async with s.post("https://exp.host/--/api/v2/push/getExpoPushToken", json=body) as r:
            data = await r.json(content_type=None)
            if r.status != 200:
                raise RuntimeError(f"Expo token failed ({r.status}): {data}")
            return data["data"]["expoPushToken"]


async def register_with_rustplus(auth_token: str, expo_token: str) -> None:
    body = {"AuthToken": auth_token, "DeviceId": "rustbot-py", "PushKind": 3, "PushToken": expo_token}
    async with aiohttp.ClientSession() as s:
        async with s.post("https://companion-rust.facepunch.com:443/api/push/register", json=body) as r:
            if r.status != 200:
                raise RuntimeError(f"Rust+ push register failed ({r.status}): {await r.text()}")


def parse_notification(app_data: dict[str, str]) -> dict[str, Any]:
    """Flatten a Rust+ push. `body` holds the JSON payload (server/entity pairing info)."""
    out: dict[str, Any] = dict(app_data)
    raw = app_data.get("body")
    if raw:
        try:
            out["data"] = json.loads(raw)
        except json.JSONDecodeError:
            out["data"] = {}
    else:
        out["data"] = {}
    return out


class RustPlusPushListener(FcmPushClient):
    """FcmPushClient that accepts plain (unencrypted) Android data messages."""

    def __init__(self, credentials: dict, on_push: Callable[[dict], None], persistent_ids: list[str] | None = None):
        super().__init__(self._cb, REG_CONFIG, credentials, received_persistent_ids=persistent_ids or [])
        self._on_push = on_push

    def _cb(self, *_: Any) -> None:  # unused; we bypass the web-push decrypt path
        pass

    def _handle_data_message(self, msg) -> None:  # type: ignore[override]
        app_data = {d.key: d.value for d in msg.app_data}
        if app_data.get("message_type") == "deleted_messages":
            return
        try:
            self._on_push(parse_notification(app_data))
        except Exception:
            log.exception("push handler failed")
