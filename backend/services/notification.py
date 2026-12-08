import asyncio
import html
import logging
import re
from collections.abc import Iterable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.mailer import send_email
from backend.core.config import settings
from backend.models.user import User


logger = logging.getLogger(__name__)
_EMAIL_NOTIFICATION_CONCURRENCY = 5


def _humanize_transaction_type(value: str | None, *, direction: str | None = None) -> str:
    normalized = str(value or "").strip().lower().replace("_", " ")
    if not normalized and direction:
        normalized = direction
    labels = {
        "funding": "deposit",
        "deposit": "deposit",
        "withdrawal": "withdrawal",
        "withdraw": "withdrawal",
        "transfer": "transfer",
        "transfer sent": "transfer",
        "transfer received": "transfer",
        "airtime": "airtime purchase",
        "data": "data bundle purchase",
        "data bundle": "data bundle purchase",
        "wallet topup": "wallet top up",
        "topup": "wallet top up",
        "agent withdrawal": "withdrawal",
        "mobile money": "mobile money withdrawal",
        "loan disburse": "loan disbursement",
        "loan repay": "loan repayment",
        "investment create": "investment",
        "investment payout": "investment payout",
        "escrow create": "escrow funding",
        "escrow release": "escrow release",
        "escrow fee": "escrow fee",
        "card load": "card top-up",
        "card withdraw": "card withdrawal",
        "card spend": "card purchase",
        "virtual card issuance fee": "virtual card setup",
        "btc deposit": "crypto deposit",
        "btc withdraw": "crypto withdrawal",
        "btc withdrawal": "crypto withdrawal",
    }
    label = labels.get(normalized, normalized or "transaction")
    if direction == "receive" and label == "transfer":
        return "transfer received"
    if direction == "send" and label == "transfer":
        return "transfer sent"
    return label


def _format_transfer_party(name: str | None, number: str | None, role: str) -> str:
    clean_name = " ".join(str(name or "").split())[:100] or role
    clean_number = " ".join(str(number or "").split())[:32]
    identity = f"{clean_name} ({clean_number})" if clean_number else clean_name
    return identity


def _transaction_receipt_html(
    user: User,
    *,
    message: str,
    label: str,
    amount_text: str,
    reference: str | None,
    fee_text: str | None,
    occurred_at: datetime | None,
    status: str,
    sender: str | None,
    receiver: str | None,
) -> str:
    """Render an app-branded receipt; escape all user/provider supplied values."""
    name = " ".join(str(getattr(user, "full_name", "") or "").split())
    greeting = html.escape(name.split(" ", 1)[0] if name else "there")
    logo_url = str(getattr(settings, "MAIL_LOGO_URL", "") or "").strip()
    logo = (
        f'<img src="{html.escape(logo_url, quote=True)}" width="58" alt="Cyber Cash" '
        'style="display:block;max-width:58px;max-height:52px;width:auto;height:auto;border:0">'
        if logo_url.startswith("https://")
        else '<span style="font-size:20px;font-weight:700;color:#ffffff">CC</span>'
    )
    rows = [("Transaction", label.title()), ("Amount", amount_text), ("Status", status.title())]
    if fee_text is not None:
        rows.append(("Fee", fee_text))
    if sender:
        rows.append(("Sender", sender))
    if receiver:
        rows.append(("Recipient", receiver))
    if reference:
        rows.append(("Reference", reference))
    if occurred_at:
        try:
            date_value = occurred_at.astimezone(timezone.utc) if occurred_at.tzinfo else occurred_at
            rows.append(("Date", date_value.strftime("%d %b %Y, %H:%M UTC")))
        except (AttributeError, OverflowError, ValueError):
            pass
    details = "".join(
        '<tr><td style="padding:11px 0;color:#64748b;border-bottom:1px solid #edf1f5">'
        f'{html.escape(key)}</td><td align="right" style="padding:11px 0;color:#10233f;'
        f'font-weight:600;border-bottom:1px solid #edf1f5">{html.escape(str(value))}</td></tr>'
        for key, value in rows
    )
    return (
        '<!doctype html><html><body style="margin:0;background:#f3f6fa;font-family:Arial,Helvetica,sans-serif;color:#10233f">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#f3f6fa;padding:28px 12px">'
        '<tr><td align="center"><table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
        'style="max-width:560px;background:#ffffff;border:1px solid #e7edf4;border-radius:16px;overflow:hidden">'
        '<tr><td style="background:#10233f;padding:20px 24px"><table role="presentation" cellspacing="0" cellpadding="0">'
        f'<tr><td style="width:62px;height:52px;vertical-align:middle">{logo}</td>'
        '<td style="vertical-align:middle"><div style="font-size:20px;font-weight:700;color:#ffffff">Cyber Cash</div>'
        '<div style="font-size:12px;color:#cbd6e5;margin-top:4px">Transaction receipt</div></td></tr></table></td></tr>'
        '<tr><td style="padding:24px"><p style="margin:0 0 8px;font-size:16px;font-weight:600">'
        f'Hello {greeting},</p><p style="margin:0 0 20px;color:#52647b;line-height:1.55">{html.escape(message)}</p>'
        f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="font-size:14px">{details}</table>'
        '<p style="margin:20px 0 0;color:#728197;font-size:12px;line-height:1.5">Keep this receipt for your records. '
        'Cyber Cash will never ask you to share your PIN or OTP by email.</p></td></tr>'
        '<tr><td style="padding:15px 24px;background:#f8fafc;color:#8290a3;font-size:11px">Cyber Cash Technologies Ltd.</td></tr>'
        '</table></td></tr></table></body></html>'
    )


class NotificationService:
    async def send_to_user(
        self,
        user: User,
        message: str,
        *,
        subject: str = "CyberCash account notification",
        idempotency_key: str | None = None,
    ) -> dict:
        email = str(getattr(user, "email", "") or "").strip().lower()
        if not email or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            logger.warning("Email notification unavailable for user_id=%s: no valid account email", user.id)
            return {
                "status": "error",
                "provider": "email",
                "detail": "A valid account email is required for notifications.",
            }
        try:
            if idempotency_key:
                result = await send_email(
                    subject,
                    [email],
                    f"<p>{html.escape(str(message))}</p>",
                    idempotency_key=idempotency_key,
                )
            else:
                result = await send_email(subject, [email], f"<p>{html.escape(str(message))}</p>")
        except Exception as exc:
            # Email is a side effect: a provider outage must not make a
            # committed transaction appear to have failed in the app.
            logger.warning(
                "Email notification failed for user_id=%s (error_type=%s)",
                user.id,
                type(exc).__name__,
            )
            return {
                "status": "error",
                "provider": "email",
                "detail": "Email is temporarily unavailable. Please try again shortly.",
            }
        if result.get("status") != "queued":
            logger.warning(
                "Email notification failed for user_id=%s: %s",
                user.id,
                result.get("detail") or "email transport did not confirm delivery",
            )
        return result

    async def send_transaction_notification(
        self,
        user: User,
        transaction_type: str,
        amount: Decimal | float | int | str,
        *,
        currency: str = "GHS",
        subject: str | None = None,
        direction: str | None = None,
        sender_name: str | None = None,
        sender_number: str | None = None,
        receiver_name: str | None = None,
        receiver_number: str | None = None,
        fee: Decimal | float | int | str | None = None,
        reference: str | None = None,
        idempotency_key: str | None = None,
        occurred_at: datetime | None = None,
        status: str = "completed",
    ) -> dict:
        currency_code = str(currency or "GHS").upper()
        digits = 8 if currency_code == "BTC" else 6 if currency_code.startswith(("USDT", "USDC")) else 2
        precision = Decimal(1).scaleb(-digits)
        try:
            amount_value = Decimal(str(amount or 0)).quantize(precision)
        except Exception:
            logger.warning("Transaction notification skipped for user_id=%s: invalid amount", user.id)
            return {"status": "error", "provider": "email", "detail": "Invalid transaction amount."}
        label = _humanize_transaction_type(transaction_type, direction=direction)
        subject = subject or f"{label.title()} receipt | Cyber Cash"
        amount_text = f"{currency_code} {abs(amount_value):.{digits}f}"
        if label == "deposit":
            message = f"Your {label} of {amount_text} was completed successfully."
        elif label == "transfer received":
            message = f"You received {amount_text} via transfer."
        elif label == "transfer sent":
            message = f"Your transfer of {amount_text} was sent successfully."
        elif label == "withdrawal":
            message = f"Your withdrawal of {amount_text} was processed successfully."
        else:
            message = f"Your {label} of {amount_text} was completed successfully."
        if label in {"deposit", "withdrawal", "wallet top up"}:
            message = f"Your {label} of {amount_text} was completed successfully."
        sender_text = None
        receiver_text = None
        if label in {"transfer sent", "transfer received"} and any(
            (sender_name, sender_number, receiver_name, receiver_number)
        ):
            sender_text = _format_transfer_party(sender_name, sender_number, "Sender")
            receiver_text = _format_transfer_party(receiver_name, receiver_number, "Receiver")
        fee_text = None
        if fee is not None:
            try:
                fee_value = Decimal(str(fee)).quantize(precision)
                if fee_value < 0:
                    raise ValueError("fee cannot be negative")
                fee_text = f"{currency_code} {fee_value:.{digits}f}"
            except Exception:
                logger.warning("Transaction notification fee omitted for user_id=%s: invalid fee", user.id)
        clean_reference = " ".join(str(reference or "").split())[:100]
        body = _transaction_receipt_html(
            user,
            message=message,
            label=label,
            amount_text=amount_text,
            reference=clean_reference or None,
            fee_text=fee_text,
            occurred_at=occurred_at,
            status=status,
            sender=sender_text,
            receiver=receiver_text,
        )
        email = str(getattr(user, "email", "") or "").strip().lower()
        if not email or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return await self.send_to_user(user, message, subject=subject, idempotency_key=idempotency_key)
        try:
            if idempotency_key:
                return await send_email(subject, [email], body, idempotency_key=idempotency_key)
            return await send_email(subject, [email], body)
        except Exception as exc:
            logger.warning(
                "Transaction receipt email failed for user_id=%s (error_type=%s)",
                user.id,
                type(exc).__name__,
            )
            return {
                "status": "error",
                "provider": "email",
                "detail": "Email is temporarily unavailable. Please try again shortly.",
            }

    async def send_to_user_id(
        self,
        db: AsyncSession,
        user_id: int,
        message: str,
        *,
        subject: str = "CyberCash account notification",
    ) -> dict:
        try:
            result = await db.execute(select(User).filter(User.id == user_id))
            user = result.scalars().one_or_none()
            if not user:
                logger.warning("Email notification unavailable: user_id=%s was not found", user_id)
                return {"status": "error", "provider": "email", "detail": "Notification account not found."}
            return await self.send_to_user(user, message, subject=subject)
        except Exception as exc:
            logger.warning(
                "Email notification failed for user_id=%s (error_type=%s)",
                user_id,
                type(exc).__name__,
            )
            return {
                "status": "error",
                "provider": "email",
                "detail": "Email is temporarily unavailable. Please try again shortly.",
            }

    async def send_to_users(
        self,
        users: Sequence[User] | Iterable[User],
        message: str,
        *,
        subject: str = "CyberCash account notification",
    ) -> dict:
        unique_users: dict[str, User] = {}
        for user in users:
            email = str(getattr(user, "email", "") or "").strip().lower()
            if email and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                unique_users.setdefault(email, user)

        if not unique_users:
            return {
                "status": "error",
                "provider": "email",
                "detail": "No valid account email recipients.",
            }

        semaphore = asyncio.Semaphore(_EMAIL_NOTIFICATION_CONCURRENCY)

        async def send_one(user: User) -> dict:
            try:
                async with semaphore:
                    return await self.send_to_user(user, message, subject=subject)
            except Exception as exc:
                logger.warning(
                    "Email notification failed for user_id=%s (error_type=%s)",
                    getattr(user, "id", "unknown"),
                    type(exc).__name__,
                )
                return {
                    "status": "error",
                    "provider": "email",
                    "detail": "Email delivery failed.",
                }

        results = await asyncio.gather(*(send_one(user) for user in unique_users.values()))
        queued = sum(result.get("status") == "queued" for result in results)
        failed = len(results) - queued
        return {
            "status": "queued" if failed == 0 else ("partial" if queued else "error"),
            "provider": "email",
            "recipient_count": len(unique_users),
            "sent_count": queued,
            "failed_count": failed,
        }

    async def send_sms(self, phone: str, message: str, sms_type: str | None = None) -> dict:
        return {
            "status": "error",
            "provider": "email",
            "detail": "SMS notifications are disabled. Use the account email notification flow.",
        }

    async def send_bulk_sms(self, *args, **kwargs) -> dict:
        return {
            "status": "error",
            "provider": "email",
            "detail": "SMS notifications are disabled. Use the account email notification flow.",
        }
