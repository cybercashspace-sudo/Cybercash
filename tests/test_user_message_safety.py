from core.message_sanitizer import (
    DEFAULT_FALLBACK_MESSAGE,
    GENERIC_SERVER_MESSAGE,
    extract_backend_message,
    is_safe_english,
    sanitize_backend_message,
)


def test_corrupted_text_is_replaced_with_safe_fallback():
    assert sanitize_backend_message("no('';lko{]a\\11`1à`$)") == DEFAULT_FALLBACK_MESSAGE


def test_mojibake_and_non_english_unicode_are_blocked():
    assert sanitize_backend_message("Bad encoding: Ã¢â‚¬") == DEFAULT_FALLBACK_MESSAGE
    assert sanitize_backend_message("שלום") == DEFAULT_FALLBACK_MESSAGE


def test_debug_and_exception_details_are_hidden():
    assert sanitize_backend_message("Test OTP: 123456") == GENERIC_SERVER_MESSAGE
    assert sanitize_backend_message("Traceback: database password leaked") == GENERIC_SERVER_MESSAGE


def test_safe_english_is_preserved():
    message = "Your account is ready. Please sign in."
    assert sanitize_backend_message(message) == message


def test_payload_values_are_sanitized():
    assert extract_backend_message({"detail": "שלום"}) == DEFAULT_FALLBACK_MESSAGE


def test_invalid_fallback_cannot_reach_the_ui():
    assert sanitize_backend_message("שלום", fallback="no('';lko{]a111à`$)") == DEFAULT_FALLBACK_MESSAGE


def test_safety_predicate():
    assert is_safe_english("Please try again.")
    assert not is_safe_english("no('';lko{]a111à`$)")
