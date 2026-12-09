from __future__ import annotations

import json
import time
from pathlib import Path

try:
    from kivy.utils import platform as kivy_platform
except Exception:  # pragma: no cover
    kivy_platform = ""


_registered_token = None
_FIREBASE_CONFIG = Path(__file__).resolve().parent.parent / "android" / "google-services.json"
_PACKAGE_NAME = "org.cybercash.cybercash"


def _firebase_options():
    if not _FIREBASE_CONFIG.is_file():
        return None
    try:
        data = json.loads(_FIREBASE_CONFIG.read_text(encoding="utf-8"))
        project = data.get("project_info") or {}
        for client in data.get("client") or []:
            info = client.get("client_info") or {}
            android = info.get("android_client_info") or {}
            if android.get("package_name") != _PACKAGE_NAME:
                continue
            app_id = str(info.get("mobilesdk_app_id") or "").strip()
            api_keys = client.get("api_key") or []
            api_key = str((api_keys[0] or {}).get("current_key") or "").strip() if api_keys else ""
            options = {
                "api_key": api_key,
                "app_id": app_id,
                "project_id": str(project.get("project_id") or "").strip(),
                "sender_id": str(project.get("project_number") or "").strip(),
            }
            if all(options.values()) and not any(v.startswith("REPLACE_") for v in options.values()):
                return options
    except (OSError, ValueError, TypeError):
        return None
    return None


def register_push_token(post_json) -> bool:
    """Register a Firebase token after login; silently no-op until Firebase is configured."""
    global _registered_token
    if str(kivy_platform or "").lower() != "android":
        return False
    options = _firebase_options()
    if not options:
        return False
    try:
        from jnius import autoclass

        bridge = autoclass("org.cybercash.notifications.CyberCashPushBridge")
        bridge.initialize(
            options["api_key"], options["app_id"], options["project_id"], options["sender_id"]
        )
        bridge.requestToken()
        token = str(bridge.getToken() or "").strip()
        if not token:
            # The notification screen loads on a worker thread; allow Firebase time to
            # generate an installation token without blocking the UI thread.
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not token:
                time.sleep(0.25)
                token = str(bridge.getToken() or "").strip()
        if not token or token == _registered_token:
            return bool(token)
        response = post_json(
            "/notifications/device-token",
            payload={"token": token, "platform": "android"},
        )
        if isinstance(response, dict) and response.get("registered"):
            _registered_token = token
            return True
    except Exception:
        return False
    return False
