import asyncio
import html
import logging
import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.mailer import send_email
from backend.database import async_session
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
        "agent withdrawal": "agent withdrawal",
    }
    label = labels.get(normalized, normalized or "transaction")
    if direction == "receive" and label == "transfer":
        return "transfer received"
    if direction == "send" and label == "transfer":
        return "transfer sent"
    return label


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
        result = await send_email(
            subject,
            [email],
            (
                '<div style="margin:0 auto;max-width:560px;padding:24px 18px;'
                'font-family:Arial,sans-serif;color:#172033;line-height:1.55">'
                '<p style="margin:0 0 18px;color:#0b7a63;font-weight:700">CyberCash</p>'
                f'<h1 style="margin:0 0 12px;font-size:20px">{html.escape(str(subject))}</h1>'
                f'<p style="margin:0 0 22px">{html.escape(str(message))}</p>'
                '<hr style="border:0;border-top:1px solid #e5eaf0">'
                '<p style="margin:14px 0 0;color:#657080;font-size:12px">'
                'Please keep your account details private. Cyber Cash Technologies Ltd.</p></div>'
            ),
            idempotency_key=idempotency_key,
        )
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
        idempotency_key: str | None = None,
        reference: str | None = None,
    ) -> dict:
        try:
            amount_value = Decimal(str(amount or 0)).quantize(Decimal("0.01"))
            if not amount_value.is_finite():
                raise InvalidOperation
        except (InvalidOperation, TypeError, ValueError):
            logger.warning("Transaction notification skipped for user_id=%s: invalid amount", user.id)
            return {"status": "error", "provider": "email", "detail": "Invalid transaction amount."}
        label = _humanize_transaction_type(transaction_type, direction=direction)
        currency_text = str(currency or "GHS").strip().upper()[:8]
        amount_text = f"{currency_text} {abs(amount_value):.2f}"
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

        def _safe_field(value: str | None) -> str:
            return " ".join(str(value or "").split())[:100]

        sender = _safe_field(sender_name)
        sender_phone = _safe_field(sender_number)
        receiver = _safe_field(receiver_name)
        receiver_phone = _safe_field(receiver_number)
        if label in {"transfer sent", "transfer received"}:
            party_details = []
            for party_label, party_name, party_number in (
                ("Sender", sender, sender_phone),
                ("Receiver", receiver, receiver_phone),
            ):
                if party_name or party_number:
                    party = party_name or "CyberCash user"
                    if party_number:
                        party = f"{party} ({party_number})"
                    party_details.append(f"{party_label}: {party}.")
            if party_details:
                message += " " + " ".join(party_details)
        if fee is not None:
            try:
                fee_value = Decimal(str(fee)).quantize(Decimal("0.01"))
                if not fee_value.is_finite() or fee_value < 0:
                    raise InvalidOperation
                message += f" Fee: {currency_text} {fee_value:.2f}."
            except (InvalidOperation, TypeError, ValueError):
                logger.warning("Transaction notification fee omitted for user_id=%s: invalid fee", user.id)
        clean_reference = " ".join(str(reference or "").split())[:100]
        if clean_reference:
            message += f" Reference: {clean_reference}."
        return await self.send_to_user(
            user,
            message,
            subject=subject,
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
        result = await db.execute(select(User).filter(User.id == user_id))
        user = result.scalars().one_or_none()
        if not user:
            logger.warning("Email notification unavailable: user_id=%s was not found", user_id)
            return {"status": "error", "provider": "email", "detail": "Notification account not found."}
        return await self.send_to_user(user, message, subject=subject)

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

    async def send_sms(
        self,
        phone: str,
        message: str,
        sms_type: str | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> dict:
        normalized_phone = str(phone or "").strip()
        if not normalized_phone:
            return {"status": "error", "provider": "email", "detail": "Account phone number is required."}
        async with async_session() as db:
            result = await db.execute(
                select(User).where(or_(User.momo_number == normalized_phone, User.phone_number == normalized_phone))
            )
            user = result.scalars().first()
            if not user:
                return {"status": "error", "provider": "email", "detail": "No CyberCash account matches this notification."}
            return await self.send_to_user(
                user,
                message,
                subject="CyberCash account notification",
                idempotency_key=idempotency_key,
            )

    async def send_bulk_sms(self, *args, **kwargs) -> dict:
        return {
            "status": "error",
            "provider": "email",
            "detail": "SMS notifications are disabled. Use the account email notification flow.",
        }
