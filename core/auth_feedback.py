from __future__ import annotations

from core.message_sanitizer import extract_backend_message, message_subject


def classify_auth_error(payload, fallback: str = "Unable to sign in right now.") -> tuple[str, str]:
    """Return a short, actionable title and safe message for login failures."""
    message = extract_backend_message(payload, fallback=fallback)
    lowered = message.casefold()

    if "incorrect pin" in lowered or "invalid pin" in lowered:
        return "Wrong PIN", "Wrong PIN. Check your 4-digit PIN and try again."

    if any(
        marker in lowered
        for marker in (
            "account not found",
            "invalid user",
            "does not match an account",
            "no account was found",
        )
    ):
        return (
            "Invalid User",
            "No account was found for that MoMo number. Check the number or create an account.",
        )

    if "temporarily locked" in lowered or "too many incorrect pin" in lowered:
        return "Account Locked", "Too many incorrect PIN attempts. Wait a few minutes, then try again."

    if "no internet connection" in lowered:
        return "No Internet", message

    if "slow or unstable" in lowered or "poor connection" in lowered:
        return "Poor Connection", message

    if "took too long" in lowered:
        return "Service Timeout", "Sign-in took too long. Check your connection and try again."

    return message_subject(message, fallback="Sign-in Failed"), message
