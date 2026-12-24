import unittest

from core.message_sanitizer import (
    DEFAULT_FALLBACK_MESSAGE,
    GENERIC_SERVER_MESSAGE,
    extract_backend_message,
    sanitize_backend_message,
)


class TestMessageSanitizer(unittest.TestCase):
    def test_redacts_debug_otp_text(self):
        self.assertEqual(
            sanitize_backend_message("Test OTP: 123456"),
            GENERIC_SERVER_MESSAGE,
        )
        self.assertEqual(
            sanitize_backend_message("debug otp 654321"),
            GENERIC_SERVER_MESSAGE,
        )

    def test_extract_backend_message_redacts_debug_otp_detail(self):
        payload = {"detail": "Test OTP: 123456"}
        self.assertEqual(extract_backend_message(payload), GENERIC_SERVER_MESSAGE)

    def test_corrupted_ascii_text_is_replaced(self):
        self.assertEqual(
            sanitize_backend_message("no('';lko{]a11`1à`$)"),
            "Please try again.",
        )

    def test_mojibake_and_non_english_scripts_are_replaced(self):
        for value in ("Bad encoding: Ã¢â‚¬", "שלום"):
            with self.subTest(value=value):
                self.assertEqual(sanitize_backend_message(value), "Please try again.")

    def test_raw_connection_credentials_and_sql_are_hidden(self):
        values = (
            "postgresql://user:secret@db.example/app",
            "Authorization: Bearer abc.def.ghi",
            "api_key=abc123",
            "SELECT * FROM users",
        )
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(sanitize_backend_message(value), GENERIC_SERVER_MESSAGE)

    def test_english_wallet_message_is_preserved(self):
        message = "Wallet balance could not be refreshed. Please try again."
        self.assertEqual(sanitize_backend_message(message), message)

    def test_mojibake_found_in_wallet_and_service_copy_is_blocked(self):
        for value in (
            "Balance unavailable Â· Tap Refresh",
            "Weâ€™ll update the order when delivery is confirmed.",
            "Checking agent registration statusâ€¦",
        ):
            with self.subTest(value=value):
                self.assertEqual(sanitize_backend_message(value), DEFAULT_FALLBACK_MESSAGE)


if __name__ == "__main__":
    unittest.main()
