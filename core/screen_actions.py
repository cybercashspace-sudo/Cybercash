from __future__ import annotations

import hashlib
import math
import threading

from kivy.clock import Clock
from kivy.properties import ColorProperty, StringProperty
from kivymd.app import MDApp

from api.client import api_client
from core.event_bus import AppEvents
from core.navigation import navigate
from core.popup_manager import show_message_dialog
from core.message_sanitizer import extract_backend_message
from core.responsive_screen import ResponsiveScreen
from core.session import session
from storage import get_token, token_is_expired


AUTH_FAILURE_DETAIL = "Session expired. Please sign in again to continue."


class ActionScreen(ResponsiveScreen):
    feedback_text = StringProperty("")
    feedback_color = ColorProperty([0.74, 0.76, 0.80, 1])

    def _set_feedback(self, message: str, level: str = "info") -> None:
        palette = {
            "info": [0.74, 0.76, 0.80, 1],
            "success": [0.54, 0.82, 0.67, 1],
            "warning": [0.94, 0.79, 0.46, 1],
            "error": [0.96, 0.47, 0.42, 1],
        }
        message = str(message or "").strip()
        normalized_level = str(level or "info").strip().lower()
        self.feedback_color = palette.get(normalized_level, palette["info"])
        if normalized_level in {"success", "warning", "error"} and message:
            self.feedback_text = ""
            pending = getattr(self, "_feedback_popup_event", None)
            if pending is not None:
                pending.cancel()
            generation = int(getattr(self, "_feedback_popup_generation", 0)) + 1
            self._feedback_popup_generation = generation
            self._feedback_popup_event = Clock.schedule_once(
                lambda _dt, gen=generation, msg=message, lvl=normalized_level: self._show_feedback_popup(gen, msg, lvl)
            )
            return
        self.feedback_text = message

    def _show_feedback_popup(self, generation: int, message: str, level: str) -> None:
        if generation != getattr(self, "_feedback_popup_generation", 0):
            return
        self._feedback_popup_event = None
        title = {"success": "Completed", "warning": "Please check", "error": "Unable to complete"}.get(level, "Update")
        self._show_popup(title, message)

    def _cancel_feedback_popup(self) -> None:
        event = getattr(self, "_feedback_popup_event", None)
        if event is not None:
            try:
                event.cancel()
            except Exception:
                pass
        self._feedback_popup_event = None
        self._feedback_popup_generation = int(getattr(self, "_feedback_popup_generation", 0)) + 1

    def _show_popup(self, title: str, message: str, on_close=None) -> None:
        self._cancel_feedback_popup()
        show_message_dialog(
            self,
            title=str(title or "Notice"),
            message=str(message or "").strip() or "Please review this message.",
            close_label="Close",
            on_close=on_close,
        )

    @staticmethod
    def _extract_detail(payload: object) -> str:
        return extract_backend_message(payload)

    @staticmethod
    def _is_auth_failure(status_code: object, payload: object) -> bool:
        try:
            code = int(status_code or 0)
        except Exception:
            code = 0
        if code == 401:
            return True

        detail = extract_backend_message(payload).lower()
        return any(
            marker in detail
            for marker in (
                "not authenticated",
                "invalid token",
                "token expired",
                "session expired",
                "could not validate credentials",
            )
        )

    @staticmethod
    def _clear_saved_session() -> None:
        app = MDApp.get_running_app()
        if app is not None:
            app.access_token = ""
        session.clear_auth()

    def _auth_required_payload(self) -> dict:
        return {"detail": AUTH_FAILURE_DETAIL, "_auth_required": True, "_status_code": 401}

    def _show_auth_required(self, message: str = AUTH_FAILURE_DETAIL) -> None:
        self._clear_saved_session()
        self._set_feedback(message, "warning")

        def _go_login(*_args):
            if self.manager:
                navigate(self.manager, "login", fallback="", transition_style="fade")

        self._show_popup("Sign In Required", message, on_close=_go_login)

    def _auth_headers(self) -> dict | None:
        app = MDApp.get_running_app()
        token = str(getattr(app, "access_token", "") or "").strip()
        if token and token_is_expired(token):
            self._clear_saved_session()
            return None
        if not token:
            token = get_token().strip()
            if token:
                app.access_token = token
        if not token:
            return None
        return {"Authorization": f"Bearer {token}"}

    def _request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        params: dict | None = None,
        *,
        extra_headers: dict | None = None,
        requires_auth: bool = True,
        timeout=None,
        failover: bool = True,
        clear_session_on_auth_failure: bool = True,
    ) -> tuple[bool, object]:
        headers = {}
        if requires_auth:
            auth_headers = self._auth_headers()
            if not auth_headers:
                return False, {"detail": "Please sign in to continue.", "_auth_required": True}
            headers.update(auth_headers)
        if isinstance(extra_headers, dict):
            headers.update({str(key): str(value) for key, value in extra_headers.items() if key and value is not None})

        request_token = str(headers.get("Authorization", "") or "").removeprefix("Bearer ").strip()
        self._begin_request_activity()
        try:
            result = api_client.request(
                method=method,
                path=path,
                payload=payload,
                params=params,
                headers=headers,
                timeout=timeout,
                failover=failover,
            )
        finally:
            self._end_request_activity()
        payload = result.get("data", {})
        status_code = result.get("status_code", 0)
        if isinstance(payload, dict):
            payload.setdefault("_status_code", status_code)
        if requires_auth and self._is_auth_failure(status_code, payload):
            if clear_session_on_auth_failure:
                self._clear_saved_session()
                return False, self._auth_required_payload()
            if isinstance(payload, dict):
                payload["_auth_warning"] = True
            return False, payload

        succeeded = bool(result.get("ok"))
        if succeeded and str(method or "").upper() in {"POST", "PUT", "PATCH"}:
            balance = self._confirmed_wallet_balance(payload, method=method, path=path)
            if balance is not None and request_token:
                Clock.schedule_once(
                    lambda _dt, value=balance, token=request_token: self._publish_wallet_balance_reflection(value, token),
                    0,
                )
        return succeeded, payload

    def _request_async(
        self,
        method: str,
        path: str,
        *,
        on_complete,
        callback_args: tuple = (),
        **request_kwargs,
    ) -> bool:
        """Run network I/O off the Kivy thread and return results on the UI thread."""
        if not callable(on_complete):
            raise TypeError("on_complete must be callable")

        def _worker():
            try:
                result = self._request(method, path, **request_kwargs)
                if not isinstance(result, tuple) or len(result) != 2:
                    result = (False, {"detail": "The server returned an invalid response. Please try again."})
            except Exception:
                result = (False, {"detail": "Connection issue. Check your internet and try again."})

            try:
                Clock.schedule_once(
                    lambda _dt, response=result, args=callback_args: on_complete(*response, *args),
                    0,
                )
            except Exception:
                return

        try:
            threading.Thread(target=_worker, name="cybercash-api-request", daemon=True).start()
            return True
        except Exception:
            return False

    @staticmethod
    def _confirmed_wallet_balance(payload: object, *, method: str = "", path: str = "") -> float | None:
        if not isinstance(payload, dict):
            return None
        raw = payload.get("wallet_balance")
        if raw is None or raw == "":
            normalized_path = str(path or "").split("?", 1)[0].rstrip("/")
            is_wallet_transfer = str(method or "").upper() == "POST" and normalized_path.endswith("/wallet/transfer")
            if is_wallet_transfer:
                raw = payload.get("balance")
        if raw is None or raw == "":
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return None
        return value if math.isfinite(value) else None

    @staticmethod
    def _publish_wallet_balance_reflection(balance: float, request_token: str) -> None:
        app = MDApp.get_running_app()
        current_token = str(getattr(app, "access_token", "") or "").strip() if app else ""
        if app is None or not request_token or current_token != request_token:
            return

        event_payload = {
            "balance": float(balance),
            "session_fingerprint": hashlib.sha256(request_token.encode("utf-8")).hexdigest(),
            "confirmed": True,
        }
        app_state = getattr(app, "app_state", None)
        if app_state is not None and hasattr(app_state, "set_wallet"):
            wallet = dict(getattr(app_state, "wallet", {}) or {})
            wallet["balance"] = float(balance)
            app_state.set_wallet(wallet)

        event_bus = getattr(app, "event_bus", None)
        if event_bus is not None and hasattr(event_bus, "publish"):
            event_bus.publish(AppEvents.WALLET_UPDATED, event_payload)

    def go_back(self) -> bool:
        return super().go_back()
