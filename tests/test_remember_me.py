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


def test_phone_input_does_not_save_until_successful_login(monkeypatch):
    saved = []
    monkeypatch.setattr(login.session, "set_remember_me", lambda *args, **kwargs: saved.append(args))

    class _Field:
        text = "0241234567"
    class _Harness:
        _syncing_momo_input = False
        ids = {"momo_input": _Field()}

    login.LoginScreen.on_momo_input(_Harness(), "0241234567")
    assert saved == []


def test_login_restore_uses_saved_number_and_checked_default(monkeypatch):
    class _Field:
        text = ""
    class _Harness:
        remember_me = True
        ids = {"momo_input": _Field()}
        _set_text = login.LoginScreen._set_text

    monkeypatch.setattr(login.session, "get_remember_me_enabled", lambda: True)
    monkeypatch.setattr(login.session, "get_remember_me", lambda: {"momo": "0241234567"})
    screen = _Harness()
    login.LoginScreen._restore_remembered_identity(screen)
    assert screen.remember_me is True
    assert screen.ids["momo_input"].text == "0241234567"


def test_login_restore_defaults_checked_without_saved_number(monkeypatch):
    class _Field:
        text = ""
    class _Harness:
        remember_me = True
        ids = {"momo_input": _Field()}
        _set_text = login.LoginScreen._set_text

    monkeypatch.setattr(login.session, "get_remember_me_enabled", lambda: True)
    monkeypatch.setattr(login.session, "get_remember_me", lambda: {})
    screen = _Harness()
    login.LoginScreen._restore_remembered_identity(screen)
    assert screen.remember_me is True
    assert screen.ids["momo_input"].text == ""


def test_unchecking_remember_me_clears_saved_identity(monkeypatch):
    cleared = []
    monkeypatch.setattr(login.session, "set_remember_me_enabled", lambda enabled: cleared.append(enabled) or True)

    class _Harness:
        remember_me = True
        ids = {}
        _sync_auth_controls = lambda self: None

    screen = _Harness()
    login.LoginScreen.toggle_remember(screen, object(), False)
    assert screen.remember_me is False
    assert cleared == [False]


def test_remember_me_clear_failure_is_logged_without_identity(monkeypatch, caplog):
    monkeypatch.setattr(login.session, "set_remember_me_enabled", lambda _enabled: False)

    class _Harness:
        remember_me = True
        password_visible = False
        ids = {}
        _sync_auth_controls = lambda self: None
        show_message = lambda self, _message: None

    with caplog.at_level("WARNING", logger="cybercash.app"):
        login.LoginScreen.toggle_remember(_Harness(), False)

    assert "preference could not be saved securely" in caplog.text
    assert "024" not in caplog.text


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


def test_remember_me_save_failure_is_logged_without_identity(monkeypatch, caplog):
    monkeypatch.setattr(login.session, "set_remember_me", lambda *args, **kwargs: False)

    class _Harness:
        def _save_remember_me(self, momo, result):
            return login.LoginScreen._save_remember_me(self, momo, result)

    with caplog.at_level("WARNING", logger="cybercash.app"):
        _Harness()._save_remember_me("0241234567", {})

    assert "could not be saved to secure storage" in caplog.text
    assert "0241234567" not in caplog.text



def test_login_does_not_save_number_before_successful_authentication(monkeypatch):
    saved = []
    started = []
    class _Worker:
        def __init__(self, *, target, args, daemon):
            self.args = args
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
        def _login_worker(self, *_args):
            raise AssertionError("worker must not execute synchronously")
        def _set_loading(self, value):
            pass
    monkeypatch.setattr(login, "Thread", _Worker)
    login.LoginScreen.login(_Harness())
    assert saved == []
    assert started == [("0241234567", "1234", 7)]


def test_complete_phone_input_is_not_saved_before_login():
    class _Field:
        text = "0241234567"
    class _Harness:
        _syncing_momo_input = False
        ids = {"momo_input": _Field()}
    login.LoginScreen.on_momo_input(_Harness(), "0241234567")


def test_remember_me_reports_encrypted_storage_write_failure(monkeypatch):
    monkeypatch.setattr(storage, "_read_secure_data", lambda: {})
    monkeypatch.setattr(storage, "_write_secure_data", lambda _data: False)

    assert storage.save_remember_me("0241234567") is False


def test_remember_preference_write_failure_does_not_claim_opt_out(monkeypatch):
    from core import session as session_module

    manager = SessionManager()
    manager.remember_me_enabled = True
    manager.remember_me = {"momo": "0241234567"}
    monkeypatch.setattr(session_module._storage, "save_remember_me_enabled", lambda _enabled: False)

    assert manager.set_remember_me_enabled(False) is False
    assert manager.remember_me_enabled is True
    assert manager.remember_me == {"momo": "0241234567"}


def test_checkbox_toggle_does_not_clear_saved_identity_when_enabled(monkeypatch):
    cleared = []
    monkeypatch.setattr(login.session, "clear_remember_me", lambda: cleared.append(True))
    class _Harness:
        remember_me = False
        ids = {}
        _sync_auth_controls = lambda self: None
    screen = _Harness()
    login.LoginScreen.toggle_remember(screen, True)
    assert screen.remember_me is True
    assert cleared == []


def test_partial_phone_edit_does_not_write_remembered_number(monkeypatch):
    writes = []
    monkeypatch.setattr(login.session, "set_remember_me", lambda *args, **kwargs: writes.append(args))
    class _Field:
        text = "0241234"
    class _Harness:
        _syncing_momo_input = False
        ids = {"momo_input": _Field()}
    login.LoginScreen.on_momo_input(_Harness(), "0241234")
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



def test_restore_respects_persisted_remember_me_opt_out(monkeypatch):
    class _Field:
        text = "stale-number"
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


def test_restore_keeps_number_when_preference_is_enabled(monkeypatch):
    class _Field:
        text = ""
    class _Harness:
        remember_me = False
        ids = {"momo_input": _Field()}
        _set_text = login.LoginScreen._set_text

    monkeypatch.setattr(login.session, "get_remember_me_enabled", lambda: True)
    monkeypatch.setattr(login.session, "get_remember_me", lambda: {"momo": "0241234567"})
    screen = _Harness()
    login.LoginScreen._restore_remembered_identity(screen)

    assert screen.remember_me is True
    assert screen.ids["momo_input"].text == "0241234567"


def test_toggle_persists_enabled_preference_without_clearing_number(monkeypatch):
    saved = []
    class _Harness:
        remember_me = False
        ids = {}
        _sync_auth_controls = lambda self: None

    monkeypatch.setattr(login.session, "set_remember_me_enabled", lambda enabled: saved.append(enabled) or True)
    screen = _Harness()
    login.LoginScreen.toggle_remember(screen, True)

    assert screen.remember_me is True
    assert saved == [True]


def test_toggle_storage_failure_restores_durable_preference(monkeypatch):
    class _Harness:
        remember_me = True
        password_visible = False
        ids = {}
        _sync_auth_controls = lambda self: None
        show_message = lambda self, _message: None

    monkeypatch.setattr(login.session, "set_remember_me_enabled", lambda _enabled: False)
    monkeypatch.setattr(login.session, "get_remember_me_enabled", lambda: True)
    screen = _Harness()
    login.LoginScreen.toggle_remember(screen, False)

    assert screen.remember_me is True


def test_programmatic_toggle_sync_does_not_write_preference(monkeypatch):
    saved = []
    class _Toggle:
        active = True
    class _Harness:
        remember_me = False
        password_visible = False
        _syncing_remember_toggle = False
        ids = {"remember_me_toggle": _Toggle()}

    monkeypatch.setattr(login.session, "set_remember_me_enabled", lambda enabled: saved.append(enabled) or True)
    screen = _Harness()
    login.LoginScreen._sync_auth_controls(screen)

    assert screen.ids["remember_me_toggle"].active is False
    assert saved == []
