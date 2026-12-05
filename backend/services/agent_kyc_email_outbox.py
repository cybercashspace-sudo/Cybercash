from __future__ import annotations

import asyncio
import html
import logging
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select

from backend.core.mailer import send_email
from backend.database import async_session
from backend.models import Agent, AgentKycEmailOutbox, AgentProfile, User


logger = logging.getLogger(__name__)
KYC_REVIEW_EMAIL = "Cybercashspace360@gmail.com"
_POLL_SECONDS = 5
_LOCK_SECONDS = 120
_MAX_RETRY_SECONDS = 6 * 60 * 60


def schedule_agent_kyc_email_delivery(outbox_id: int) -> None:
    """Try immediately after commit; the persistent worker retries after outages."""
    if os.environ.get("RUNNING_TESTS") == "true":
        return
    task = asyncio.create_task(process_agent_kyc_email_outbox(outbox_ids=[outbox_id]))

    def report_result(completed: asyncio.Task) -> None:
        try:
            completed.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Agent KYC email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(report_result)


async def process_agent_kyc_email_outbox(*, outbox_ids: list[int] | None = None) -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(AgentKycEmailOutbox.status == "pending", AgentKycEmailOutbox.next_attempt_at <= now),
        and_(AgentKycEmailOutbox.status == "sending", AgentKycEmailOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(AgentKycEmailOutbox).where(due).order_by(AgentKycEmailOutbox.id).limit(40)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(AgentKycEmailOutbox.id.in_(outbox_ids))
        rows = (await db.execute(query.with_for_update(skip_locked=True))).scalars().all()
        claimed = [int(row.id) for row in rows]
        for row in rows:
            row.status = "sending"
            row.attempts = int(row.attempts or 0) + 1
            row.locked_until = now + timedelta(seconds=_LOCK_SECONDS)
            row.last_error = None
        if rows:
            await db.commit()

    async def deliver_safely(outbox_id: int) -> None:
        try:
            await _deliver_one(outbox_id)
        except Exception as exc:
            logger.warning(
                "Agent KYC email delivery failed (outbox_id=%s, error_type=%s)",
                outbox_id,
                type(exc).__name__,
            )
            await _release_for_retry(outbox_id)

    await asyncio.gather(*(deliver_safely(row_id) for row_id in claimed))
    return len(claimed)


async def _deliver_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(AgentKycEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        agent = await db.get(Agent, row.agent_id) if row.agent_id is not None else None
        profile = await db.get(AgentProfile, row.profile_id)
        user = await db.get(User, row.user_id)
        if profile is None or user is None:
            row.status = "failed"
            row.last_error = "kyc_record_unavailable"
            row.locked_until = None
            await db.commit()
            return

        reference = f"KYC-{user.id}-{profile.id}"
        if row.event_kind == "review_requested":
            recipients = [KYC_REVIEW_EMAIL]
            subject = "CyberCash identity review requested"
            body = (
                "<h2>Identity review</h2>"
                "<p>A new identity submission is ready in the CyberCash Admin Dashboard.</p>"
                f"<p>Reference: <strong>{html.escape(reference)}</strong></p>"
                "<p>Identity details and photos are available only through authenticated admin review.</p>"
            )
        elif row.event_kind in {"approved", "rejected"}:
            email = str(user.email or "").strip()
            if not email:
                row.status = "failed"
                row.last_error = "registered_email_unavailable"
                row.locked_until = None
                await db.commit()
                return
            recipients = [email]
            approved = row.event_kind == "approved"
            subject = "Your CyberCash identity review is complete"
            if approved:
                extra = (
                    "Agent access is active."
                    if agent is not None and agent.status == "active"
                    else "Agent enrollment is separate and may be completed later."
                )
                body = (
                    "<h2>Your identity is approved</h2>"
                    "<p>Your identity review is complete.</p>"
                    f"<p>{html.escape(extra)}</p>"
                    f"<p>Reference: <strong>{html.escape(reference)}</strong></p>"
                )
            else:
                body = (
                    "<h2>Update needed for your identity submission</h2>"
                    "<p>Our team could not approve the submitted documents. Please review your details and submit again.</p>"
                    f"<p>Reference: <strong>{html.escape(reference)}</strong></p>"
                )
        else:
            row.status = "failed"
            row.last_error = "unsupported_event"
            row.locked_until = None
            await db.commit()
            return

        try:
            result = await send_email(
                subject,
                recipients,
                body,
                idempotency_key=row.idempotency_key,
            )
        except Exception as exc:
            logger.warning("Agent KYC email provider failed (error_type=%s)", type(exc).__name__)
            _schedule_retry(row)
            await db.commit()
            return

        if isinstance(result, dict) and str(result.get("status", "")).lower() in {"queued", "sent", "delivered"}:
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.last_error = None
        else:
            _schedule_retry(row)
        row.locked_until = None
        await db.commit()


async def _release_for_retry(outbox_id: int) -> None:
    try:
        async with async_session() as db:
            row = await db.get(AgentKycEmailOutbox, outbox_id)
            if row is None or row.status != "sending":
                return
            _schedule_retry(row)
            await db.commit()
    except Exception as exc:
        logger.warning("Agent KYC email retry scheduling failed (error_type=%s)", type(exc).__name__)


def _schedule_retry(row: AgentKycEmailOutbox) -> None:
    delay = min(30 * (2 ** min(max(int(row.attempts or 1) - 1, 0), 10)), _MAX_RETRY_SECONDS)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


async def run_agent_kyc_email_outbox_worker() -> None:
    logger.info("Agent KYC email outbox worker started")
    while True:
        try:
            await process_agent_kyc_email_outbox()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Agent KYC email outbox polling failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)
