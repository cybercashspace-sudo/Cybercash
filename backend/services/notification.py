import asyncio
import html
import logging
import re
from collections.abc import Iterable
from decimal import Decimal
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.mailer import send_email
from backend.core.config import settings
from backend.models.user import User


logger = logging.getLogger(__name__)

def _brand_subject(subject: str) -> str:
    clean = " ".join(str(subject or "Account notification").split())[:140]
    lowered = clean.lower()
    if lowered.startswith("cyber cash |"):
        return clean
    if lowered.startswith("cybercash account notification"):
        return "Cyber Cash | Account notification"
    if lowered.startswith("cyber cash"):
        return clean.replace("CyberCash", "Cyber Cash", 1)
    return f"Cyber Cash | {clean}"


def _branded_notification_html(message: str) -> str:
    """Render plain account updates using the app's compact, logo-backed email style."""
    safe_message = html.escape(str(message or ""))
    logo_url = str(settings.MAIL_LOGO_URL or "").strip()
    logo = (
        f'<img src="{html.escape(logo_url, quote=True)}" alt="Cyber Cash" width="48" height="48" '
        'style="display:block;width:48px;height:48px;object-fit:contain">'
        if logo_url.startswith("https://")
        else '<span style="color:#ffffff;font-size:19px;font-weight:700">CC</span>'
    )
    return (
        '<div style="margin:0;padding:24px 12px;background:#f5f7fb;font-family:Arial,Helvetica,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #eaecf0;'
        'border-radius:16px;overflow:hidden">'
        '<div style="padding:20px 24px;background:#063b35;color:#ffffff">'
        '<table role="presentation" cellpadding="0" cellspacing="0"><tr>'
        '<td style="vertical-align:middle">' + logo + '</td>'
        '<td style="padding-left:12px;vertical-align:middle"><div style="font-size:18px;font-weight:700">'
        'Cyber Cash</div><div style="margin-top:3px;font-size:12px;color:#d0e5df">Account notification</div>'
        '</td></tr></table></div><div style="padding:24px;color:#344054;line-height:1.6">'
        '<p style="margin:0">' + safe_message + '</p>'
        '<p style="margin:20px 0 0;color:#667085;font-size:12px">For your security, Cyber Cash staff will '
        'never ask you to share your PIN or verification code. If you do not recognize this update, '
        'contact support through the app.</p></div></div></div>'
    )

def _transaction_receipt_html(
    user: User,
    label: str,
    amount_text: str,
    message: str,
    *,
    sender: str | None = None,
    receiver: str | None = None,
    fee_text: str | None = None,
    reference: str | None = None,
    details: dict[str, str] | None = None,
) -> str:
    """Render a compact, accessible Cyber Cash receipt with escaped transaction data."""
    logo_url = str(settings.MAIL_LOGO_URL or "").strip()
    logo = (
        f'<img src="{html.escape(logo_url, quote=True)}" alt="Cyber Cash" '
        'width="52" height="52" style="display:block;width:52px;height:52px;object-fit:contain">'
        if logo_url.startswith("https://")
        else '<span style="font-size:20px;font-weight:700;color:#ffffff">CC</span>'
    )
    rows = [
        ("Transaction", label),
        ("Amount", amount_text),
        ("Status", "Completed"),
    ]
    if sender:
        rows.append(("Sender", sender))
    if receiver:
        rows.append(("Receiver", receiver))
    if fee_text:
        rows.append(("Fee", fee_text))
    if reference:
        rows.append(("Reference", reference))
    for key, value in list((details or {}).items())[:8]:
        clean_key = " ".join(str(key or "").split())[:40]
        clean_value = " ".join(str(value or "").split())[:160]
        if clean_key and clean_value:
            rows.append((clean_key, clean_value))
    detail_rows = "".join(
        '<tr><th align="left" style="padding:9px 12px;color:#667085;font-size:13px;font-weight:500;'
        'border-bottom:1px solid #eaecf0">'
        + html.escape(key)
        + '</th><td align="right" style="padding:9px 12px;color:#101828;font-size:13px;'
        'font-weight:600;border-bottom:1px solid #eaecf0;word-break:break-word">'
        + html.escape(str(value))
        + "</td></tr>"
        for key, value in rows
    )
    name = html.escape(" ".join(str(getattr(user, "full_name", "") or "").split())[:100])
    greeting = f"<p style='margin:0 0 12px;color:#344054'>Hello {name},</p>" if name else ""
    return (
        '<div style="margin:0;padding:24px 12px;background:#f5f7fb;font-family:Arial,Helvetica,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #eaecf0;'
        'border-radius:16px;overflow:hidden">'
        '<div style="padding:20px 24px;background:#063b35;color:#ffffff">'
        '<table role="presentation" cellpadding="0" cellspacing="0"><tr><td style="vertical-align:middle">'
        + logo
        + '</td><td style="padding-left:12px;vertical-align:middle"><div style="font-size:18px;'
        'font-weight:700">Cyber Cash</div><div style="margin-top:3px;font-size:12px;color:#d0e5df">'
        'Transaction receipt</div></td></tr></table></div>'
        '<div style="padding:24px">'
        + greeting
        + '<p style="margin:0 0 18px;color:#344054;line-height:1.5">'
        + html.escape(message)
        + '</p><table role="presentation" style="width:100%;border-collapse:collapse">'
        + detail_rows
        + '</table><p style="margin:18px 0 0;color:#667085;font-size:12px;line-height:1.5">'
        "This receipt confirms a transaction completed in your Cyber Cash account. "
        "If you do not recognize it, contact support through the app.</p></div></div></div>"
    )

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
        "agent float credit": "agent float credit",
        "agent data bundle sale": "data bundle purchase",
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
    return f"{role}: {identity}."


class NotificationService:
    async def send_to_user(
        self,
        user: User,
        message: str,
        *,
        subject: str = "CyberCash account notification",
        idempotency_key: str | None = None,
        html_body: str | None = None,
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
            email_subject = _brand_subject(subject)
            email_body = html_body or _branded_notification_html(message)
            if idempotency_key:
                result = await send_email(
                    email_subject,
                    [email],
                    email_body,
                    idempotency_key=idempotency_key,
                )
            else:
                result = await send_email(email_subject, [email], email_body)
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
        subject: str = "Transaction update",
        direction: str | None = None,
        sender_name: str | None = None,
        sender_number: str | None = None,
        receiver_name: str | None = None,
        receiver_number: str | None = None,
        fee: Decimal | float | int | str | None = None,
        reference: str | None = None,
        details: dict[str, str] | None = None,
        status: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        try:
            amount_value = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
        except Exception:
            logger.warning("Transaction notification skipped for user_id=%s: invalid amount", user.id)
            return {"status": "error", "provider": "email", "detail": "Invalid transaction amount."}
        label = _humanize_transaction_type(transaction_type, direction=direction)
        precision = 8 if currency.upper() == "BTC" else (6 if currency.upper() in {"USDT", "USDC"} else 2)
        amount_value = Decimal(str(amount or 0)).quantize(Decimal(1).scaleb(-precision))
        amount_text = f"{currency.upper()} {abs(amount_value):.{precision}f}"
        normalized_status = str(status or "").strip().lower()
        if label == "airtime purchase" and normalized_status in {"processing", "pending"}:
            message = (
                f"Cyber Cash: Your airtime order for {amount_text} was accepted and is being processed. "
                "We’ll send another email when delivery is confirmed."
            )
        elif label == "deposit":
            message = f"CyberCash: Your {label} of {amount_text} was completed successfully."
        elif label == "transfer received":
            message = f"CyberCash: You received {amount_text} via transfer."
        elif label == "transfer sent":
            message = f"CyberCash: Your transfer of {amount_text} was sent successfully."
        elif label == "withdrawal":
            message = f"CyberCash: Your withdrawal of {amount_text} was processed successfully."
        else:
            message = f"CyberCash: Your {label} of {amount_text} was completed successfully."
        if label in {"deposit", "withdrawal", "wallet top up"}:
            message = f"CyberCash: Your {label} of {amount_text} was completed successfully."
        if label in {"transfer sent", "transfer received"} and any(
            (sender_name, sender_number, receiver_name, receiver_number)
        ):
            sender = _format_transfer_party(sender_name, sender_number, "Sender")
            receiver = _format_transfer_party(receiver_name, receiver_number, "Receiver")
            message = f"{message} {sender} {receiver}"
        if fee is not None:
            try:
                fee_value = Decimal(str(fee)).quantize(Decimal(1).scaleb(-precision))
                if fee_value < 0:
                    raise ValueError("fee cannot be negative")
                message = f"{message} Fees: {currency.upper()} {fee_value:.{precision}f}."
            except Exception:
                logger.warning("Transaction notification fee omitted for user_id=%s: invalid fee", user.id)
        clean_reference = " ".join(str(reference or "").split())[:100]
        if clean_reference:
            message = f"{message} Reference: {clean_reference}."
        sender = (
            f"{' '.join(str(sender_name or '').split())[:100]} ({' '.join(str(sender_number or '').split())[:32]})"
            if sender_name or sender_number else None
        )
        receiver = (
            f"{' '.join(str(receiver_name or '').split())[:100]} ({' '.join(str(receiver_number or '').split())[:32]})"
            if receiver_name or receiver_number else None
        )
        fee_text = None
        if fee is not None:
            try:
                fee_value = Decimal(str(fee)).quantize(Decimal(1).scaleb(-precision))
                if fee_value >= 0:
                    fee_text = f"{currency.upper()} {fee_value:.{precision}f}"
            except Exception:
                pass
        receipt_subject = subject if subject.lower().startswith("cyber cash") else f"Cyber Cash | {subject}"
        receipt = _transaction_receipt_html(
            user, label, amount_text, message,
            sender=sender, receiver=receiver, fee_text=fee_text, reference=clean_reference or None,
            details=details,
        )
        return await self.send_to_user(
            user, message, subject=receipt_subject, idempotency_key=idempotency_key, html_body=receipt,
        )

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
