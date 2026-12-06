import json
from datetime import datetime, timezone

from utils.formatter import safe_float


def _clean(value, fallback="Not available", limit=96):
    cleaned = " ".join(str(value or "").split())
    return cleaned[:limit] if cleaned else fallback


def _metadata(tx):
    raw = tx.get("metadata_json")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _timestamp(value):
    raw = str(value or "").strip()
    if not raw:
        return "Date unavailable"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone().strftime("%d %b %Y, %I:%M %p")
    except (TypeError, ValueError, OverflowError):
        return _clean(raw.replace("T", " "), "Date unavailable", 40)


def transaction_detail_message(tx, title, default_currency="GHS"):
    """Format safe, compact details for a live transaction record."""
    tx = tx if isinstance(tx, dict) else {}
    metadata = _metadata(tx)
    currency = _clean(tx.get("currency") or metadata.get("currency"), default_currency, 8).upper()
    amount = abs(safe_float(tx.get("amount")))
    fee = tx.get("fee")
    if fee is None:
        fee = metadata.get("fee", metadata.get("transfer_fee"))
    fee_text = f"{currency} {abs(safe_float(fee)):,.2f}" if fee is not None else "Not provided"

    reference = _clean(
        tx.get("reference") or tx.get("ref") or tx.get("transaction_reference")
        or metadata.get("reference") or metadata.get("ref"),
        "Not available",
        80,
    )
    status = _clean(tx.get("status") or metadata.get("status"), "Pending", 32).replace("_", " ").title()

    sender = _clean(tx.get("sender_name") or metadata.get("sender_name"), "", 60)
    sender_number = _clean(
        tx.get("sender_number") or metadata.get("sender_number") or metadata.get("sender_phone"), "", 32
    )
    receiver = _clean(tx.get("receiver_name") or metadata.get("receiver_name"), "", 60)
    receiver_number = _clean(
        tx.get("receiver_number") or metadata.get("receiver_number") or metadata.get("recipient_phone"), "", 32
    )
    username = _clean(tx.get("username") or metadata.get("username"), "", 60)
    momo_number = _clean(
        tx.get("momo_number") or metadata.get("momo_number") or metadata.get("phone_number"), "", 32
    )

    lines = [
        f"Type: {_clean(title, 'Transaction', 64)}",
        f"Amount: {currency} {amount:,.2f}",
        f"Fees: {fee_text}",
    ]
    if sender or sender_number:
        lines.append(f"Sender: {sender or 'Cyber Cash user'}{f' ({sender_number})' if sender_number else ''}")
    if receiver or receiver_number:
        lines.append(f"Receiver: {receiver or 'Cyber Cash user'}{f' ({receiver_number})' if receiver_number else ''}")
    if not sender and not receiver and (username or momo_number):
        lines.append(f"Account: {username or 'Cyber Cash user'}{f' ({momo_number})' if momo_number else ''}")
    lines.extend([
        f"Date: {_timestamp(tx.get('timestamp') or tx.get('created_at'))}",
        f"Reference: {reference}",
        f"Status: {status}",
    ])
    return "\n".join(lines)
