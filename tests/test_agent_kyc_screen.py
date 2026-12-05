from io import BytesIO
from pathlib import Path

from kivy_app import SCREEN_SPECS
from PIL import Image


def test_agent_kyc_screen_has_back_button_four_agent_nav_and_document_uploads():
    source = Path("features/agent/agent_kyc.py").read_text(encoding="utf-8")
    layout = Path("features/agent/agent_kyc.kv").read_text(encoding="utf-8")

    assert SCREEN_SPECS["agent_kyc"] == ("features.agent.agent_kyc", "AgentKycScreen")
    assert "class AgentKycScreen(ResponsiveScreen)" in source
    assert 'text: "Back"' in layout
    assert "on_release: root.go_back()" in layout
    assert layout.count("BottomNavBar:") == 1
    assert 'nav_variant: "user"' in layout
    assert 'active_target: ""' in layout
    assert 'root.choose_photo("front")' in layout
    assert 'root.choose_photo("back")' in layout
    assert 'root.choose_photo("selfie")' in layout
    assert 'root.submit_kyc()' in layout
    assert 'refresh_callback: root.pull_to_refresh' in layout
    assert "def pull_to_refresh(self):" not in source
    assert "form_locked = BooleanProperty(False)" in source
    assert "submitting = BooleanProperty(False)" in source
    assert "disabled: root.form_locked or root.submitting" in layout
    assert "failover=False" in source


def test_kyc_photo_labels_use_supported_centered_shortening():
    layout = Path("features/agent/agent_kyc.kv").read_text(encoding="utf-8")

    assert 'shorten_from: "middle"' not in layout
    assert layout.count('shorten_from: "center"') == 3


def test_kyc_submission_error_popup_does_not_display_backend_response_text():
    from features.agent.agent_kyc import AgentKycScreen

    messages = []

    class _Harness:
        loading = True
        _show_message = lambda self, title, message: messages.append((title, message))

    harness = _Harness()
    AgentKycScreen._apply_submission(
        harness,
        {"ok": False, "status_code": 500, "data": {"detail": "SQL password leaked"}},
    )

    assert harness.loading is False
    assert len(messages) == 1
    assert messages[0][0] == "Submission not sent"
    assert "SQL password" not in messages[0][1]
    assert "try again" in messages[0][1]


def test_successful_kyc_submission_clears_local_identity_form_and_photo_paths():
    from features.agent.agent_kyc import AgentKycScreen

    class _Field:
        text = "private"

    class _Harness:
        loading = True
        can_submit = True
        kyc_status = "not_submitted"
        status_text = ""
        _photo_paths = {"front": "front.jpg", "back": "back.jpg", "selfie": "selfie.jpg"}
        front_photo_name = back_photo_name = selfie_photo_name = "selected.jpg"
        consent_accepted = True
        ids = {"full_name": _Field(), "date_of_birth": _Field(), "ghana_card_number": _Field()}
        _show_message = lambda self, *_args: None

    harness = _Harness()
    AgentKycScreen._apply_submission(
        harness,
        {"ok": True, "data": {"kyc_status": "pending_admin_review", "notification_sent": True}},
    )

    assert harness.loading is False
    assert harness.can_submit is False
    assert harness.kyc_status == "pending_admin_review"
    assert harness._photo_paths == {"front": "", "back": "", "selfie": ""}
    assert harness.front_photo_name == "No front photo selected"
    assert harness.ids["ghana_card_number"].text == ""
    assert harness.consent_accepted is False



def test_kyc_upload_is_not_replayed_to_a_fallback_backend(monkeypatch, tmp_path):
    from features.agent import agent_kyc
    from features.agent.agent_kyc import AgentKycScreen

    paths = {}
    for kind in ("front", "back", "selfie"):
        path = tmp_path / f"{kind}.jpg"
        Image.new("RGB", (96, 96), (30, 90, 160)).save(path, format="JPEG")
        paths[kind] = str(path)

    calls = []
    callbacks = []
    monkeypatch.setattr(
        agent_kyc.api_client,
        "request_multipart",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True, "status_code": 200, "data": {}},
    )
    monkeypatch.setattr(agent_kyc.Clock, "schedule_once", lambda callback, *_args: callbacks.append(callback))

    class _Harness:
        _mime_for_path = staticmethod(AgentKycScreen._mime_for_path)
        _prepare_upload_photo = staticmethod(AgentKycScreen._prepare_upload_photo)

    AgentKycScreen._submit_worker(_Harness(), {"consent": "true"}, paths, 4)

    assert calls[0][0][0:2] == ("POST", "/agents/me/kyc/submit")
    assert calls[0][1]["failover"] is False
    assert len(callbacks) == 1


def test_kyc_photo_is_oriented_resized_and_compressed_before_upload(tmp_path):
    from features.agent.agent_kyc import AgentKycScreen, MAX_KYC_UPLOAD_BYTES

    path = tmp_path / "large-source.png"
    Image.new("RGB", (2400, 1600), (80, 120, 160)).save(path, format="PNG", compress_level=0)
    assert path.stat().st_size > MAX_KYC_UPLOAD_BYTES

    prepared = AgentKycScreen._prepare_upload_photo(str(path))
    with Image.open(BytesIO(prepared)) as photo:
        assert photo.format == "JPEG"
        assert max(photo.size) <= 1800
    assert len(prepared) <= MAX_KYC_UPLOAD_BYTES


def test_kyc_photo_with_huge_dimensions_is_rejected_before_decode(monkeypatch):
    from features.agent import agent_kyc
    from features.agent.agent_kyc import AgentKycScreen

    class _Image:
        size = (5000, 5000)
        format = "JPEG"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def load(self):
            raise AssertionError("Oversized image should be rejected before decoding")

    monkeypatch.setattr(agent_kyc.Image, "open", lambda *_args, **_kwargs: _Image())
    try:
        AgentKycScreen._prepare_upload_photo("huge.jpg")
    except ValueError as exc:
        assert "too large" in str(exc)
    else:
        raise AssertionError("Oversized image dimensions should be rejected")


def test_leaving_kyc_dismisses_photo_picker_without_leaking_overlay():
    from types import SimpleNamespace

    from features.agent.agent_kyc import AgentKycScreen

    class _Popup:
        dismissed = False

        def dismiss(self):
            self.dismissed = True

    popup = _Popup()
    screen = SimpleNamespace(_screen_active=True, _request_generation=1, loading=True, _file_popup=popup)
    AgentKycScreen._on_leave(screen)

    assert screen._screen_active is False
    assert screen._file_popup is None
    assert popup.dismissed is True

def test_leaving_kyc_invalidates_pending_refresh_response():
    from types import SimpleNamespace

    from features.agent.agent_kyc import AgentKycScreen

    messages = []
    screen = SimpleNamespace(
        _screen_active=True,
        _request_generation=8,
        loading=True,
        _file_popup=None,
        kyc_status="loading",
        can_submit=False,
        status_text="Checking status...",
        manager=None,
        _show_message=lambda _self, title, message: messages.append((title, message)),
    )
    AgentKycScreen._on_leave(screen)

    assert screen._request_generation == 9
    assert screen.loading is False
    AgentKycScreen._apply_status(
        screen,
        {"ok": True, "data": {"kyc_status": "approved"}},
        generation=8,
    )
    assert screen.kyc_status == "loading"
    assert screen.can_submit is False
    assert messages == []



def test_kyc_response_finishes_loading_without_showing_popup_on_another_screen():
    from features.agent.agent_kyc import AgentKycScreen

    messages = []

    class _Manager:
        current_screen = object()

    class _Harness:
        loading = True
        manager = _Manager()
        _show_message = lambda self, *args: messages.append(args)

    harness = _Harness()
    AgentKycScreen._apply_submission(harness, {"ok": False, "status_code": 500}, 1)
    assert harness.loading is False
    assert messages == []


def test_kyc_malformed_success_responses_show_friendly_state_without_crashing():
    from features.agent.agent_kyc import AgentKycScreen

    messages = []

    class _Harness:
        loading = True
        can_submit = True
        kyc_status = "not_submitted"
        status_text = ""
        manager = None
        _screen_active = True
        _show_message = lambda self, title, message: messages.append((title, message))

    status_harness = _Harness()
    AgentKycScreen._apply_status(status_harness, {"ok": True, "data": ["unexpected"]})
    assert status_harness.loading is False
    assert status_harness.can_submit is False
    assert status_harness.kyc_status == "unavailable"
    assert "Refresh" in messages[-1][1]

    submit_harness = _Harness()
    submit_harness._photo_paths = {"front": "front.jpg", "back": "back.jpg", "selfie": "selfie.jpg"}
    submit_harness.front_photo_name = "Front selected"
    submit_harness.back_photo_name = "Back selected"
    submit_harness.selfie_photo_name = "Selfie selected"
    submit_harness.consent_accepted = True
    AgentKycScreen._apply_submission(submit_harness, {"ok": True, "data": "unexpected"})
    assert submit_harness.loading is False
    assert submit_harness.can_submit is False
    assert submit_harness._photo_paths["front"] == "front.jpg"
    assert "before retrying" in messages[-1][1]


def test_kyc_status_mapping_only_allows_submission_for_retryable_states():
    from features.agent.agent_kyc import AgentKycScreen

    expected = {
        "not_submitted": True,
        "rejected": True,
        "kyc_failed": True,
        "pending_admin_review": False,
        "approved": False,
    }
    for status, can_submit in expected.items():
        class _Harness:
            loading = True
            can_submit = False
            kyc_status = "loading"
            status_text = ""
            manager = None
            _screen_active = True
            _show_message = lambda *_args: None

        harness = _Harness()
        AgentKycScreen._apply_status(harness, {"ok": True, "data": {"kyc_status": status}})
        assert harness.kyc_status == status
        assert harness.can_submit is can_submit
        assert harness.loading is False


def test_kyc_missing_or_unknown_status_never_enables_submission():
    from features.agent.agent_kyc import AgentKycScreen

    messages = []

    class _Harness:
        loading = True
        can_submit = True
        kyc_status = "not_submitted"
        status_text = ""
        manager = None
        _screen_active = True
        _show_message = lambda self, title, message: messages.append((title, message))

    for payload in ({}, {"kyc_status": "unexpected"}, {"kyc_status": None}):
        harness = _Harness()
        AgentKycScreen._apply_status(harness, {"ok": True, "data": payload})
        assert harness.kyc_status == "unavailable"
        assert harness.can_submit is False
        assert "Refresh" in harness.status_text
    assert len(messages) == 3


def test_kyc_success_without_pending_status_preserves_form_for_status_refresh():
    from features.agent.agent_kyc import AgentKycScreen

    messages = []

    class _Field:
        text = "private"

    class _Harness:
        loading = True
        can_submit = True
        kyc_status = "not_submitted"
        status_text = ""
        manager = None
        _screen_active = True
        _photo_paths = {"front": "front.jpg", "back": "back.jpg", "selfie": "selfie.jpg"}
        front_photo_name = back_photo_name = selfie_photo_name = "selected.jpg"
        consent_accepted = True
        ids = {"full_name": _Field(), "date_of_birth": _Field(), "ghana_card_number": _Field()}
        _show_message = lambda self, title, message: messages.append((title, message))

    harness = _Harness()
    AgentKycScreen._apply_submission(harness, {"ok": True, "data": {}})

    assert harness.kyc_status == "unavailable"
    assert harness.can_submit is False
    assert harness._photo_paths["front"] == "front.jpg"
    assert harness.ids["ghana_card_number"].text == "private"
    assert "before retrying" in harness.status_text
    assert messages[0][0] == "Check verification status"



def test_kyc_screen_copy_and_status_are_not_gated_by_agent_registration():
    from features.agent.agent_kyc import AgentKycScreen

    screen = type("Harness", (), {
        "loading": True,
        "manager": None,
        "_screen_active": True,
        "_request_generation": 1,
        "_show_message": lambda *_args: None,
    })()
    AgentKycScreen._apply_status(
        screen,
        {"ok": True, "data": {"kyc_status": "not_submitted", "agent_id": None}},
        generation=1,
    )
    assert screen.can_submit is True
    assert "Agent enrollment is optional" in screen.status_text

def test_kyc_pull_refresh_accepts_shared_completion_callback():
    from core.pull_refresh import PullToRefreshMixin
    from features.agent.agent_kyc import AgentKycScreen

    assert AgentKycScreen.pull_to_refresh is PullToRefreshMixin.pull_to_refresh

    refreshed = []
    completed = []

    class _KycRefreshHarness(PullToRefreshMixin):
        name = "agent_kyc"
        loading = False

        def __init__(self):
            self._pull_refresh_busy = False
            self._pull_refresh_event = None
            self._pull_refresh_done_callback = None

        def load_kyc_status(self):
            refreshed.append(True)

    screen = _KycRefreshHarness()
    screen.pull_to_refresh(lambda: completed.append(True))
    assert refreshed == [True]

    PullToRefreshMixin._finish_pull_refresh(screen)
    assert completed == [True]

def test_kyc_form_locks_only_for_pending_or_approved_status():
    from features.agent.agent_kyc import AgentKycScreen

    expected_locked = {
        "not_submitted": False,
        "rejected": False,
        "kyc_failed": False,
        "pending_admin_review": True,
        "approved": True,
    }
    for status, locked in expected_locked.items():
        class _Harness:
            loading = True
            submitting = False
            form_locked = False
            can_submit = False
            kyc_status = "loading"
            status_text = ""
            manager = None
            _screen_active = True
            _show_message = lambda *_args: None

        harness = _Harness()
        AgentKycScreen._apply_status(harness, {"ok": True, "data": {"kyc_status": status}})
        assert harness.form_locked is locked
        assert harness.can_submit is (not locked)
\n