from api.client import _sanitize_error_result
from core.message_sanitizer import DEFAULT_FALLBACK_MESSAGE, GENERIC_SERVER_MESSAGE


def test_kivy_api_boundary_hides_raw_database_errors():
    result = _sanitize_error_result({
        "ok": False,
        "status_code": 500,
        "data": {"detail": "OperationalError: postgresql://private-user:secret@db.example/app"},
    })

    assert result["data"]["detail"] == GENERIC_SERVER_MESSAGE
    assert "private-user" not in str(result)
    assert "secret@" not in str(result)


def test_kivy_api_boundary_rejects_corrupted_backend_text():
    result = _sanitize_error_result({
        "ok": False,
        "status_code": 400,
        "data": {"detail": "corrupt-" + chr(224) + "$)"},
    })

    assert result["data"]["detail"] == DEFAULT_FALLBACK_MESSAGE


def test_kivy_api_boundary_does_not_change_success_payloads():
    result = {"ok": True, "status_code": 200, "data": {"message": "Your transfer is complete."}}
    assert _sanitize_error_result(result) is result
