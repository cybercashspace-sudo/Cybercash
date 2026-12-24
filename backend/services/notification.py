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
from backend.models.user import User
from core.message_sanitizer import sanitize_backend_message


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
    }
    label = labels.get(normalized, normalized or "transaction")
    if direction == "receive" and label == "transfer":
        return "transfer received"
    if direction == "send" and label == "transfer":
        return "transfer sent"
    return label


def _format_transfer_party(name: str | None, number: str | None) -> str:
    clean_name = " ".join(str(name or "").split())[:100]
    clean_number = " ".join(str(number or "").split())[:32]
    return f"{clean_name} ({clean_number})" if clean_number and clean_name else (clean_name or clean_number)


class NotificationService:
    async def _send_user_html(
        self,
        user: User,
        html_body: str,
        *,
        subject: str,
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
                    html_body,
                    idempotency_key=idempotency_key,
                )
            else:
                result = await send_email(subject, [email], html_body)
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

    async def send_to_user(
        self,
        user: User,
        message: str,
        *,
        subject: str = "CyberCash account notification",
        idempotency_key: str | None = None,
    ) -> dict:
        safe_message = sanitize_backend_message(
            message,
            fallback="A CYBER CASH account update is available.",
        )
        safe_subject = sanitize_backend_message(
            subject,
            fallback="CYBER CASH account notification",
        )
        return await self._send_user_html(
            user,
            f"<p>{html.escape(safe_message)}</p>",
            subject=safe_subject,
            idempotency_key=idempotency_key,
        )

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
    ) -> dict:
        try:
            amount_value = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
        except Exception:
            logger.warning("Transaction notification skipped for user_id=%s: invalid amount", user.id)
            return {"status": "error", "provider": "email", "detail": "Invalid transaction amount."}
        label = sanitize_backend_message(
            _humanize_transaction_type(transaction_type, direction=direction),
            fallback="transaction",
        )
        amount_text = f"{currency.upper()} {abs(amount_value):.2f}"
        if label == "transfer received":
            intro = f"You received {amount_text} by transfer."
        elif label == "transfer sent":
            intro = f"Your transfer of {amount_text} was sent successfully."
        elif label == "withdrawal":
            intro = f"Your {label} of {amount_text} was processed successfully."
        else:
            intro = f"Your {label} of {amount_text} was completed successfully."

        requested_subject = " ".join(str(subject or "").split())
        if not requested_subject or requested_subject.lower() in {
            "transaction update",
            "account notification",
            "cybercash account notification",
        }:
            subject_by_type = {
                "deposit": "Deposit completed",
                "withdrawal": "Withdrawal completed",
                "transfer sent": "Transfer sent",
                "transfer received": "Transfer received",
                "wallet top up": "Wallet top up completed",
                "airtime purchase": "Airtime purchase update",
                "data bundle purchase": "Data bundle purchase update",
                "loan disbursement": "Loan disbursed",
                "loan repayment": "Loan repayment update",
                "investment": "Investment confirmed",
                "investment payout": "Investment payout",
                "escrow funding": "Escrow funded",
                "escrow release": "Escrow payment released",
                "escrow fee": "Escrow fee update",
                "card top-up": "Card top up completed",
                "card withdrawal": "Card withdrawal completed",
                "card purchase": "Card purchase update",
                "crypto deposit": "Crypto deposit confirmed",
                "crypto withdrawal": "Crypto withdrawal update",
            }
            requested_subject = subject_by_type.get(label, f"{label.title()} update")

        requested_subject = sanitize_backend_message(
            requested_subject,
            fallback="CYBER CASH transaction update",
        )

        holder_name = " ".join(str(getattr(user, "full_name", "") or "").split())[:100]
        detail_rows = [
            ("Status", "Completed"),
            ("Transaction", label.title()),
            ("Amount", amount_text),
        ]
        if fee is not None:
            try:
                fee_value = Decimal(str(fee)).quantize(Decimal("0.01"))
                if fee_value < 0:
                    raise ValueError("fee cannot be negative")
                detail_rows.append(("Fee", f"{currency.upper()} {fee_value:.2f}"))
            except Exception:
                logger.warning("Transaction notification fee omitted for user_id=%s: invalid fee", user.id)
        if label in {"transfer sent", "transfer received"}:
            if any((sender_name, sender_number)):
                detail_rows.append(("Sender", _format_transfer_party(sender_name, sender_number)))
            if any((receiver_name, receiver_number)):
                detail_rows.append(("Receiver", _format_transfer_party(receiver_name, receiver_number)))
        clean_reference = " ".join(str(reference or "").split())[:100]
        if clean_reference:
            detail_rows.append(("Reference", clean_reference))
        if holder_name:
            greeting = f"<p>Hello {html.escape(holder_name)},</p>"
        else:
            greeting = "<p>Hello,</p>"
        rows_html = "".join(
            "<tr>"
            f'<td style="padding:9px 12px;border-bottom:1px solid #e8edef;color:#64727c;">{html.escape(key)}</td>'
            f'<td style="padding:9px 12px;border-bottom:1px solid #e8edef;color:#18212b;font-weight:600;text-align:right;">{html.escape(value)}</td>'
            "</tr>"
            for key, value in detail_rows
        )
        details_html = (
            '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" '
            'style="border:1px solid #e8edef;border-radius:8px;border-collapse:separate;border-spacing:0;">'
            f"{rows_html}</table>"
        )
        body = f"{greeting}<p>{html.escape(intro)}</p><h2 style=\"font-size:16px;margin:22px 0 10px;\">Transaction details</h2>{details_html}"
        return await self._send_user_html(
            user,
            body,
            subject=requested_subject,
            idempotency_key=idempotency_key,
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
