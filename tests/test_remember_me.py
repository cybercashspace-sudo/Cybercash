from screens import login
import storage
from core.session import SessionManager


def test_remember_me_opt_out_persists_and_removes_saved_number(monkeypatch):
    data = {}

    monkeypatch.setattr(storage, "_read_secure_data", lambda: dict(data))
    def _write(updated):
        data.clear()
        data.update(updated)
        return True

    monkeypatch.setattr(storage, "_write_secure_data", _write)

    storage.save_remember_me("0241234567", first_name="Ama")
    assert storage.get_remember_me_enabled() is True
    assert storage.get_remember_me()["momo"] == "0241234567"

    storage.save_remember_me_enabled(False)
    assert storage.get_remember_me_enabled() is False
    assert storage.get_remember_me()["momo"] == ""

    storage.save_remember_me_enabled(True)
    assert storage.get_remember_me_enabled() is True


def test_remember_me_saves_phone_only_and_cleans_legacy_pin(monkeypatch):
    data = {"remember_me": {"momo": "0241234567", "pin": "1234"}, "pin": "1234"}

    monkeypatch.setattr(storage, "_read_secure_data", lambda: dict(data))

    def _write(updated):
        data.clear()
        data.update(updated)
        return True

    monkeypatch.setattr(storage, "_write_secure_data", _write)

    storage.save_remember_me("0241234567", first_name="Ama")

    assert storage.get_remember_me() == {"momo": "0241234567", "first_name": "Ama"}
    assert "pin" not in data
    assert "pin" not in data["remember_me"]


def test_remember_me_persists_phone_as_entered_without_pin(monkeypatch):
    saved = []
    monkeypatch.setattr(login.session, "get_remember_me", lambda: {"first_name": "Ama"})
    monkeypatch.setattr(
        login.session,
        "set_remember_me",
        lambda momo, first_name="": saved.append((momo, first_name)),
    )
    monkeypatch.setattr(login.Clock, "schedule_once", lambda callback, _delay: callback(0))

    class _Harness:
        remember_me = True
        _syncing_momo_input = False
        _remember_save_event = None
        _remember_pending_phone = ""
        ids = {}
        on_momo_input = login.LoginScreen.on_momo_input
        _persist_remembered_phone = login.LoginScreen._persist_remembered_phone
        _save_remembered_phone = login.LoginScreen._save_remembered_phone
        _set_remember_storage_feedback = login.LoginScreen._set_remember_storage_feedback

    screen = _Harness()
    login.LoginScreen.on_momo_input(screen, "0241234567")

    assert saved == [("0241234567", "Ama")]


def test_login_restore_obeys_persisted_remember_me_choice(monkeypatch):
    class _Field:
        text = "0241234567"

    class _Harness:
        remember_me = True
        ids = {"momo_input": _Field()}
        _set_text = login.LoginScreen._set_text

    monkeypatch.setattr(login.session, "get_remember_me_enabled", lambda: False)
    monkeypatch.setattr(login.session, "get_remember_me", lambda: {"momo": "0241234567"})
    screen = _Harness()

    login.LoginScreen._restore_remembered_identity(screen)

    assert screen.remember_me is False
    assert screen.ids["momo_input"].text == ""


def test_checkbox_initialization_does_not_overwrite_saved_opt_out(monkeypatch):
    writes = []
    monkeypatch.setattr(login.session, "set_remember_me_enabled", lambda enabled: writes.append(enabled))

    class _Harness:
        remember_me = True
        _remember_controls_ready = False

    login.LoginScreen.toggle_remember(_Harness(), True, True)

    assert writes == []


def test_sign_out_clears_auth_but_keeps_remembered_phone(monkeypatch):
    data = {
        "access_token": "secret-session-token",
        "remember_me_enabled": True,
        "remember_me": {"momo": "0241234567", "first_name": "Ama"},
    }
    monkeypatch.setattr(storage, "_read_secure_data", lambda: dict(data))

    def _write(updated):
        data.clear()
        data.update(updated)

    monkeypatch.setattr(storage, "_write_secure_data", _write)

    SessionManager().clear_auth()

    assert storage.get_token() == ""
    assert storage.get_remember_me_enabled() is True
    assert storage.get_remember_me()["momo"] == "0241234567"



def test_login_persists_number_before_async_request_without_persisting_pin(monkeypatch):
    saved = []
    started = []

    class _Worker:
        def __init__(self, *, target, args, daemon):
            self.target = target
            self.args = args
            self.daemon = daemon

        def start(self):
            started.append(self.args)

    class _Harness:
        remember_me = True
        _login_inflight = False
        _login_generation = 7

        def _get_text(self, name):
            return {"momo_input": "0241234567", "pin_input": "1234"}[name]

        def _save_remember_me(self, momo, result):
            saved.append((momo, result))

        def _set_loading(self, value):
            pass

        def _login_worker(self, *_args):
            raise AssertionError("the fake worker must not run synchronously")

    monkeypatch.setattr(login, "Thread", _Worker)

    login.LoginScreen.login(_Harness())

    assert saved == [("0241234567", {})]
    assert started == [("0241234567", "1234", 7)]

def test_complete_phone_is_saved_immediately_for_force_close(monkeypatch):
    saved = []
    monkeypatch.setattr(login.session, "get_remember_me", lambda: {"first_name": "Ama"})
    monkeypatch.setattr(
        login.session,
        "set_remember_me",
        lambda momo, first_name="": saved.append((momo, first_name)),
    )

    def unexpected_debounce(*_args):
        raise AssertionError("a complete phone must be persisted immediately")

    monkeypatch.setattr(login.Clock, "schedule_once", unexpected_debounce)

    class _Harness:
        remember_me = True
        _remember_save_event = None
        _remember_pending_phone = ""
        _save_remembered_phone = login.LoginScreen._save_remembered_phone
        _set_remember_storage_feedback = login.LoginScreen._set_remember_storage_feedback

    screen = _Harness()
    login.LoginScreen._persist_remembered_phone(screen, "0241234567")

    assert saved == [("0241234567", "Ama")]
    assert screen._remember_save_event is None


def test_remember_me_reports_encrypted_storage_write_failure(monkeypatch):
    monkeypatch.setattr(storage, "_read_secure_data", lambda: {})
    monkeypatch.setattr(storage, "_write_secure_data", lambda _data: False)

    assert storage.save_remember_me("0241234567") is False


def test_login_shows_safe_feedback_when_remember_me_cannot_persist():
    class _Harness:
        feedback_text = ""
        feedback_color = (0.74, 0.76, 0.80, 1)

    screen = _Harness()
    login.LoginScreen._set_remember_storage_feedback(screen, False)

    assert "securely save your number" in screen.feedback_text.lower()
    assert "0241234567" not in screen.feedback_text
    assert "1234" not in screen.feedback_text


def test_login_clears_storage_warning_after_successful_retry():
    class _Harness:
        feedback_text = "Could not securely save your number on this device. Keep Remember Me on and try again."
        feedback_color = (0.95, 0.58, 0.42, 1)

    screen = _Harness()
    login.LoginScreen._set_remember_storage_feedback(screen, True)

    assert screen.feedback_text == ""

def test_remember_preference_write_failure_does_not_claim_opt_out(monkeypatch):
    from core import session as session_module

    manager = SessionManager()
    manager.remember_me_enabled = True
    manager.remember_me = {"momo": "0241234567"}
    monkeypatch.setattr(session_module._storage, "save_remember_me_enabled", lambda _enabled: False)

    assert manager.set_remember_me_enabled(False) is False
    assert manager.remember_me_enabled is True
    assert manager.remember_me == {"momo": "0241234567"}


def test_toggle_reverts_when_secure_preference_write_fails(monkeypatch):
    monkeypatch.setattr(login.session, "set_remember_me_enabled", lambda _enabled: False)

    class _Harness:
        remember_me = False
        _remember_persisted_enabled = True
        _remember_controls_ready = True
        _remember_save_event = None

        def _sync_auth_controls(self):
            self.synced = self.remember_me

        def _set_remember_storage_feedback(self, persisted):
            self.persisted = persisted

    screen = _Harness()
    login.LoginScreen.toggle_remember(screen, True)

    assert screen.remember_me is True
    assert screen.synced is True
    assert screen.persisted is False


def test_partial_phone_edit_does_not_replace_last_saved_number(monkeypatch):
    writes = []
    monkeypatch.setattr(login.session, "set_remember_me", lambda *args, **kwargs: writes.append(args))

    class _Harness:
        remember_me = True
        _remember_save_event = None
        _remember_pending_phone = ""
        _save_remembered_phone = login.LoginScreen._save_remembered_phone
        _set_remember_storage_feedback = lambda self, _result: None

    login.LoginScreen._persist_remembered_phone(_Harness(), "0241234")
    assert writes == []

def test_clear_auth_reports_secure_store_failure_and_clears_memory(monkeypatch):
    from core import session as session_module

    manager = SessionManager()
    manager.token = "in-memory-token"
    manager.refresh_token = "in-memory-refresh"
    manager.user = {"id": 12}
    monkeypatch.setattr(session_module._storage, "clear_auth_data", lambda: False)

    assert manager.clear_auth() is False
    assert manager.token == ""
    assert manager.refresh_token == ""
    assert manager.user is None



def test_remembered_number_cache_changes_only_after_secure_write(monkeypatch):
    from core import session as session_module

    manager = SessionManager()
    manager.remember_me_enabled = False
    manager.remember_me = None
    monkeypatch.setattr(
        session_module._storage,
        "save_remember_me",
        lambda *_args, **_kwargs: False,
    )

    assert manager.set_remember_me("0241234567", first_name="Ama") is False
    assert manager.remember_me_enabled is False
    assert manager.remember_me is None
