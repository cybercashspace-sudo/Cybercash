from __future__ import annotations

import re
from typing import Any

DEFAULT_FALLBACK_MESSAGE = "Please try again."
GENERIC_SERVER_MESSAGE = "Something went wrong on the server. Please try again."
GENERIC_CONNECTION_MESSAGE = "We could not reach the server. Check your connection and try again."
GENERIC_TIMEOUT_MESSAGE = "The request took too long. Please try again."
GENERIC_BACKEND_UNAVAILABLE_MESSAGE = "The service is temporarily unavailable. Please try again later."
PAYSTACK_UNAVAILABLE_MESSAGE = "The payment service is temporarily unavailable. Please try again later."

_ALLOWED_TEXT = re.compile(r"^[A-Za-z0-9 .,!?;:'\"()/_+%#@&=\-\n]+$")
_MOJIBAKE_MARKERS = ("Ã", "Â", "â€", "ï¿½", "�")


def is_safe_english(text: str) -> bool:
    """Accept short, plain English UI copy and reject corrupted/diagnostic text."""
    if not isinstance(text, str) or not text or len(text) > 320:
        return False
    if not _ALLOWED_TEXT.fullmatch(text):
        return False
    if any(marker in text for marker in _MOJIBAKE_MARKERS):
        return False
    visible = [char for char in text if not char.isspace()]
    if not visible or not any(char.isalpha() for char in visible):
        return False
    if sum(not char.isalnum() for char in visible) / len(visible) > 0.42:
        return False
    if re.search(r"(.)\1{5,}", text):
        return False
    lowered = text.lower()
    if any(marker in lowered for marker in ("traceback", "stack trace", "sqlstate", "errno")):
        return False
    # User-facing copy must never reveal credentials, connection strings,
    # internal URLs, or SQL details. Wallet amounts and references stay in
    # structured success fields and are not passed through this message filter.
    if re.search(
        r"authorization\s*:|bearer\s+\S+|(?:api[_ -]?key|password|secret)\s*[:=]|"
        r"postgres(?:ql)?://|https?://|\bselect\b.+\bfrom\b|\binsert\b.+\binto\b",
        lowered,
    ):
        return False
    return True


_LIST_ITEM_KEYS = ("msg", "detail", "message", "error")

_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Provider-specific messages must be handled before broader network rules.
    (re.compile(r"paystack authentication failed|paystack secret key is not configured|paystack network error|paystack service unavailable|unable to start paystack checkout right now|unable to verify paystack payment right now", re.I), PAYSTACK_UNAVAILABLE_MESSAGE),
    (re.compile(r"\b(?:invalid|incorrect) pin\b", re.I), "Incorrect PIN. Check your PIN and try again."),
    (re.compile(r"could not validate credentials|invalid credentials", re.I), "The details you entered do not match an account. Please try again."),
    (re.compile(r"account not verified|complete otp verification|verification required", re.I), "Please verify your account with the OTP code before signing in."),
    (re.compile(r"invalid otp|otp expired|otp session expired", re.I), "That OTP is not correct or has expired. Request a new code and try again."),
    (re.compile(r"\b(?:test|debug)\s*otp\b", re.I), GENERIC_SERVER_MESSAGE),
    (re.compile(r"number already registered|phone number already registered", re.I), "This MoMo number already has an account. Please sign in instead."),
    (re.compile(r"email already registered|email already exists", re.I), "This email is already linked to an account. Sign in or use a different email address."),
    (re.compile(r"invalid (?:phone|mobile|momo|beneficiary)(?: number)?|phone number is required|beneficiary is required|phone number must", re.I), "Check the phone number and try again."),
    (re.compile(r"account not found|user not found|no account was found|unknown user", re.I), "No account was found. Check your details and try again."),
    (re.compile(r"insufficient available balance|insufficient balance|low balance", re.I), "Your available balance is too low for this amount. Add funds or enter a smaller amount and try again."),
    (re.compile(r"pending admin approval|pending approval", re.I), "Your account is pending approval. Please try again after review is complete."),
    (re.compile(r"temporarily locked|failed pin attempts", re.I), "Too many incorrect PIN attempts were entered. Please wait a few minutes and try again."),
    (re.compile(r"agent registration requires", re.I), "To open an agent account, add your business name, Ghana Card ID, and agent location."),
    (re.compile(r"unauthorized|forbidden", re.I), "Please sign in again to continue."),
    (re.compile(r"no internet|internet connection is not available|offline|device is offline|network (?:connection )?is unavailable", re.I), "No internet connection. Check your connection and try again."),
    (re.compile(r"poor connection|slow connection|unstable connection|weak connection|bad network|poor network|slow network|unstable network|weak network|connection is (?:slow|unstable|poor|weak|bad)|network is (?:slow|unstable|poor|weak|bad)", re.I), "Your connection is slow or unstable. Please wait and try again."),
    (re.compile(r"request in progress|too many requests|rate limit|try again in a few seconds", re.I), "Please wait for the current request to finish, then try again."),
    (re.compile(r"unable to connect to the remote server|could not connect to host|connection refused|max retries exceeded|connection reset|connection aborted|name resolution|dns lookup|network is unreachable|no route to host", re.I), GENERIC_CONNECTION_MESSAGE),
    (re.compile(r"timed out|timeout|request took too long", re.I), GENERIC_TIMEOUT_MESSAGE),
    (re.compile(r"database system is starting up|cannot connect now|could not connect to server|provider could not complete|provider returned an error|endpoint unavailable", re.I), GENERIC_BACKEND_UNAVAILABLE_MESSAGE),
    (re.compile(r"service unavailable|http 503|maintenance|temporarily unavailable", re.I), GENERIC_BACKEND_UNAVAILABLE_MESSAGE),
    (re.compile(r"internal server error|http 500|http 502", re.I), GENERIC_SERVER_MESSAGE),
    (re.compile(r"traceback|unboundlocalerror|attributeerror|keyerror|typeerror|valueerror|runtimeerror", re.I), GENERIC_SERVER_MESSAGE),
    (re.compile(r"\b(?:operationalerror|integrityerror|programmingerror|databaseerror|psycopgerror|connectionerror)\b|sqlalchemy|psycopg|sqlstate|stack trace", re.I), GENERIC_SERVER_MESSAGE),
)


def _normalize_text(value: Any) -> str:
    text = str(value or "").replace("\\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    return text


def _extract_first_message_from_list(items: list[Any]) -> str:
    values: list[str] = []
    for item in items:
        if isinstance(item, dict):
            values.append(_normalize_text(next((item.get(key) for key in _LIST_ITEM_KEYS if item.get(key)), item)))
        else:
            values.append(_normalize_text(item))
    return ", ".join(value for value in values if value)


def _safe_fallback(fallback: Any) -> str:
    candidate = str(fallback or DEFAULT_FALLBACK_MESSAGE).strip()
    return candidate if is_safe_english(candidate) else DEFAULT_FALLBACK_MESSAGE


def sanitize_backend_message(message: Any, fallback: str = DEFAULT_FALLBACK_MESSAGE) -> str:
    text = _normalize_text(message)
    if not text:
        return _safe_fallback(fallback)

    collapsed = re.sub(r"\s+", " ", text).strip()
    lower = collapsed.lower()

    if lower.startswith("paystack rejected request:"):
        remainder = text.split(":", 1)[1].strip()
        return sanitize_backend_message(remainder, fallback=PAYSTACK_UNAVAILABLE_MESSAGE)

    for pattern, replacement in _RULES:
        if pattern.search(lower):
            return replacement

    if lower.startswith("request failed (") or lower.startswith("agent profile sync unavailable (") or lower.startswith("summary sync unavailable (") or lower.startswith("history sync unavailable ("):
        return GENERIC_CONNECTION_MESSAGE

    if "httpconnectionpool" in lower or "urllib3" in lower:
        return GENERIC_CONNECTION_MESSAGE

    if "exception" in lower or "error:" in lower:
        return GENERIC_SERVER_MESSAGE

    if re.search(
        r"authorization\s*:|bearer\s+\S+|(?:api[_ -]?key|password|secret)\s*[:=]|"
        r"postgres(?:ql)?://|https?://|\bselect\b.+\bfrom\b|\binsert\b.+\binto\b",
        lower,
    ):
        return GENERIC_SERVER_MESSAGE

    if is_safe_english(collapsed):
        return collapsed
    return _safe_fallback(fallback)



def message_subject(message: Any, fallback: str = "Request Update") -> str:
    """Return one short, safe English subject for a user-facing response."""
    detail = sanitize_backend_message(message)
    lowered = detail.casefold()

    if "incorrect pin" in lowered or "invalid pin" in lowered:
        return "Wrong PIN"
    if "please sign in again" in lowered:
        return "Sign In Required"
    if "no internet connection" in lowered:
        return "No Internet"
    if "slow or unstable" in lowered or "poor connection" in lowered:
        return "Poor Connection"
    if "could not reach the server" in lowered:
        return "Check Connection"
    if "took too long" in lowered:
        return "Service Timeout"
    if "phone number" in lowered or "momo number" in lowered:
        return "Check Number"
    if "no account was found" in lowered:
        return "Invalid User"
    if "details you entered do not match" in lowered:
        return "Check Login Details"
    if "please wait" in lowered or "current request" in lowered:
        return "Please Wait"
    if "balance is too low" in lowered:
        return "Low Balance"
    if "otp" in lowered:
        return "OTP Verification"
    if "temporarily unavailable" in lowered:
        return "Try Again Later"
    if "something went wrong on the server" in lowered:
        return "Service Error"

    candidate = re.sub(r"\s+", " ", str(fallback or "Request Update")).strip()
    if len(candidate) > 64 or not is_safe_english(candidate):
        return "Request Update"
    return candidate


def extract_backend_message(payload: Any, fallback: str = DEFAULT_FALLBACK_MESSAGE) -> str:
    if isinstance(payload, dict):
        for key in ("detail", "message", "error", "msg"):
            value = payload.get(key)
            if value:
                if isinstance(value, list):
                    return sanitize_backend_message(_extract_first_message_from_list(value), fallback=fallback)
                if isinstance(value, dict):
                    nested = next((value.get(key) for key in _LIST_ITEM_KEYS if value.get(key)), value)
                    return sanitize_backend_message(nested, fallback=fallback)
                return sanitize_backend_message(value, fallback=fallback)
        return sanitize_backend_message(fallback, fallback=fallback)

    if isinstance(payload, list):
        return sanitize_backend_message(_extract_first_message_from_list(payload), fallback=fallback)

    return sanitize_backend_message(payload, fallback=fallback)
