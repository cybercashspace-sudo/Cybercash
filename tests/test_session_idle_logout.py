import ast
from pathlib import Path

import storage
from core.session_lifecycle import (
    SESSION_IDLE_TIMEOUT_SECONDS,
    background_idle_expired,
    previous_process_was_unclean,
    login_required_after_restart,
)


def test_background_session_expires_at_five_minutes():
    paused_at = 1_000.0
    assert not background_idle_expired(
        paused_at,
        now=paused_at + SESSION_IDLE_TIMEOUT_SECONDS - 0.01,
    )
    assert background_idle_expired(
        paused_at,
        now=paused_at + SESSION_IDLE_TIMEOUT_SECONDS,
    )


def test_background_session_does_not_expire_for_invalid_or_reversed_clock():
    assert not background_idle_expired(None, now=1_000.0)
    assert not background_idle_expired("invalid", now=1_000.0)
    assert not background_idle_expired(1_000.0, now=999.0)


def test_unclean_process_marker_requires_fresh_login():
    assert previous_process_was_unclean(True)
    assert not previous_process_was_unclean(False)


def test_lifecycle_markers_persist_without_overwriting_other_state(monkeypatch):
    payload = {"privacy_mode": True}

    monkeypatch.setattr(storage, "_read_secure_data", lambda: dict(payload))

    def write_secure_data(data):
        payload.clear()
        payload.update(data)

    monkeypatch.setattr(storage, "_write_secure_data", write_secure_data)

    storage.save_app_run_marker(True)
    storage.save_app_backgrounded_at(1234.5)

    assert storage.get_app_run_marker() is True
    assert storage.get_app_backgrounded_at() == 1234.5
    assert payload["privacy_mode"] is True

    storage.save_app_backgrounded_at(None)
    storage.save_app_run_marker(False)

    assert storage.get_app_backgrounded_at() is None
    assert storage.get_app_run_marker() is False
    assert payload["privacy_mode"] is True


def test_app_wires_timeout_to_pause_resume_and_unclean_startup():
    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / "kivy_app.py").read_text(encoding="utf-8"))
    app_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "CyberCashApp"
    )
    methods = {
        node.name: node
        for node in app_class.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {"on_pause", "on_resume", "on_stop", "build"} <= methods.keys()

    def call_names(method):
        names = set()
        for node in ast.walk(method):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                names.add(node.func.id)
            elif isinstance(node.func, ast.Attribute):
                names.add(node.func.attr)
        return names

    assert "save_app_backgrounded_at" in call_names(methods["on_pause"])
    assert "background_idle_expired" in call_names(methods["on_resume"])
    assert "_expire_background_session" in call_names(methods["on_resume"])
    assert "get_app_run_marker" in call_names(methods["build"])
    assert "clear_auth" in call_names(methods["build"])
    assert "reset_session_state" in call_names(methods["on_stop"])
    assert "save_force_login_next_start" in call_names(methods["on_stop"])
    assert "login_required_after_restart" in call_names(methods["build"])
    assert "request_startup_route" in call_names(methods["on_start"])


def test_restart_requires_login_after_force_close_even_if_background_was_short():
    paused_at = 20_000.0
    assert login_required_after_restart(True, None, now=paused_at)
    # A process restart cannot be distinguished from Android force-stop. The
    # short-background exception applies only when the same process resumes.
    assert login_required_after_restart(True, paused_at, now=paused_at + 1)
    assert login_required_after_restart(True, paused_at, now=paused_at + 299.9)
    assert login_required_after_restart(True, paused_at, now=paused_at + 300)
    assert not login_required_after_restart(False, None, now=paused_at)


