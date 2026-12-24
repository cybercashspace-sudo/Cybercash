from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from kivy.clock import Clock
from kivy.properties import ColorProperty, StringProperty
from kivymd.app import MDApp

from api.client import api_client
from core.navigation import navigate
from core.popup_manager import show_message_dialog
from core.message_sanitizer import extract_backend_message, sanitize_backend_message
from core.responsive_screen import ResponsiveScreen
from core.session import session
from storage import get_token, token_is_expired


AUTH_FAILURE_DETAIL = "Session expired. Please sign in again to continue."
_REQUEST_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cybercash-api")


def submit_background(function, *args, **kwargs):
    """Submit a network task to the shared bounded worker pool."""
    return _REQUEST_EXECUTOR.submit(function, *args, **kwargs)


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
        message = sanitize_backend_message(message)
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
            title=sanitize_backend_message(title, fallback="Notice"),
            message=sanitize_backend_message(message, fallback="Please review this message."),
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
        return bool(result.get("ok")), payload

    def _request_async(self, method: str, path: str, *, callback, payload=None, params=None, **kwargs):
        """Run a backend request off the UI thread and deliver its result on Kivy's clock."""
        def worker():
            try:
                ok, response_payload = self._request(
                    method, path, payload=payload, params=params, **kwargs
                )
            except Exception:
                ok, response_payload = False, {
                    "detail": "The request could not be completed. Please try again."
                }
            Clock.schedule_once(
                lambda _dt: callback(ok, response_payload), 0
            )

        return submit_background(worker)

    def go_back(self) -> bool:
        return super().go_back()
