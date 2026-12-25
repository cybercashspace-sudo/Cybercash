from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError

from backend.core.mailer import send_email
from backend.database import async_engine, async_session
from backend.models import NewYearAnnouncementRun, NewYearEmailOutbox, User, UserNotification

logger = logging.getLogger(__name__)

_EVENT_KEY = "new-year-2027"
# Cyber Cash's customer base is Ghana-based; Accra is UTC+00:00 on this date.
_SCHEDULED_AT = datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
_TITLE = "CYBER CASH NEW YEAR 2027"
_MESSAGE = (
    "Happy New Year 2027! Wishing you a bright and successful year. "
    "Thank you for being part of CYBER CASH."
)
_EMAIL_SUBJECT = "Happy New Year 2027 from CYBER CASH"
_EMAIL_BODY = (
    "<h1 style=\"color:#092f2b;font-size:24px;margin:0 0 18px;\">Happy New Year 2027!</h1>"
    "<p>Wishing you a bright, successful, and rewarding year ahead.</p>"
    "<p>Thank you for being part of CYBER CASH. We look forward to serving you in 2027.</p>"
    "<p style=\"margin-top:24px;\">Warm wishes,<br><strong>The CYBER CASH Team</strong></p>"
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_BATCH_SIZE = 50
_DELIVERY_CONCURRENCY = 5
_LOCK_SECONDS = 120
_MAX_ATTEMPTS = 10


def _valid_email(value: object) -> str:
    email = str(value or "").strip().lower()
    return email if _EMAIL_RE.fullmatch(email) else ""


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


async def _ensure_schedule_row() -> None:
    dialect = str(async_engine.dialect.name or "").lower()
    values = {"event_key": _EVENT_KEY, "scheduled_at": _SCHEDULED_AT}

    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert

        statement = insert(NewYearAnnouncementRun).values(**values).on_conflict_do_nothing(
            index_elements=["event_key"]
        )
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert

        statement = insert(NewYearAnnouncementRun).values(**values).on_conflict_do_nothing(
            index_elements=["event_key"]
        )
    else:
        async with async_session() as db:
            if await db.get(NewYearAnnouncementRun, _EVENT_KEY) is None:
                db.add(NewYearAnnouncementRun(**values))
                try:
                    await db.commit()
                except IntegrityError:
                    await db.rollback()
        return

    async with async_session() as db:
        await db.execute(statement)
        await db.commit()


async def _queue_announcement_if_due() -> tuple[int, int] | None:
    now = datetime.now(timezone.utc)
    async with async_session() as db:
        result = await db.execute(
            select(NewYearAnnouncementRun)
            .where(NewYearAnnouncementRun.event_key == _EVENT_KEY)
            .with_for_update(skip_locked=True)
        )
        run = result.scalar_one_or_none()
        if run is None or run.queued_at is not None:
            return None
        scheduled_at = _utc(run.scheduled_at)
        if scheduled_at is None or scheduled_at > now:
            return None

        users_result = await db.execute(
            select(User)
            .where(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
            )
            .order_by(User.id.asc())
        )
        users = users_result.scalars().all()
        email_count = 0
        for user in users:
            user_id = int(user.id)
            db.add(
                UserNotification(
                    user_id=user_id,
                    notification_type="new_year_2027",
                    title=_TITLE,
                    message=_MESSAGE,
                    dedupe_key=f"{_EVENT_KEY}:user:{user_id}",
                    is_read=False,
                )
            )
            if _valid_email(user.email):
                db.add(
                    NewYearEmailOutbox(
                        event_key=_EVENT_KEY,
                        user_id=user_id,
                        status="pending",
                        attempts=0,
                        next_attempt_at=now,
                    )
                )
                email_count += 1

        run.queued_at = now
        await db.commit()
        return len(users), email_count


def _retry_delay(attempts: int) -> int:
    return min(6 * 60 * 60, 30 * (2 ** min(max(attempts - 1, 0), 10)))


async def _deliver_email(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(NewYearEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        user = await db.get(User, int(row.user_id))
        recipient = _valid_email(user.email if user is not None else "")
        if not recipient:
            row.status = "failed"
            row.last_error = "recipient_unavailable"
            row.locked_until = None
            await db.commit()
            return
        event_key = str(row.event_key)
        user_id = int(row.user_id)
        idempotency_key = f"{event_key}:user:{user_id}:email"

    try:
        result = await send_email(
            _EMAIL_SUBJECT,
            [recipient],
            _EMAIL_BODY,
            idempotency_key=idempotency_key,
        )
    except Exception as exc:
        logger.warning(
            "New Year email attempt failed (outbox_id=%s, error_type=%s)",
            outbox_id,
            type(exc).__name__,
        )
        result = {"status": "error"}

    now = datetime.now(timezone.utc)
    async with async_session() as db:
        row = await db.get(NewYearEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        row.locked_until = None
        if isinstance(result, dict) and result.get("status") == "queued":
            row.status = "sent"
            row.sent_at = now
            row.last_error = None
        elif int(row.attempts or 0) >= _MAX_ATTEMPTS:
            row.status = "failed"
            row.last_error = "delivery_attempts_exhausted"
        else:
            row.status = "pending"
            row.next_attempt_at = now + timedelta(seconds=_retry_delay(int(row.attempts or 0)))
            row.last_error = "provider_unavailable"
        await db.commit()


async def process_new_year_email_outbox() -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(
            NewYearEmailOutbox.status == "pending",
            NewYearEmailOutbox.next_attempt_at <= now,
        ),
        and_(
            NewYearEmailOutbox.status == "sending",
            or_(
                NewYearEmailOutbox.locked_until.is_(None),
                NewYearEmailOutbox.locked_until <= now,
            ),
        ),
    )
    async with async_session() as db:
        rows = (
            await db.execute(
                select(NewYearEmailOutbox)
                .where(NewYearEmailOutbox.event_key == _EVENT_KEY, due)
                .order_by(NewYearEmailOutbox.id.asc())
                .limit(_BATCH_SIZE)
                .with_for_update(skip_locked=True)
            )
        ).scalars().all()
        claimed = []
        for row in rows:
            row.status = "sending"
            row.attempts = int(row.attempts or 0) + 1
            row.locked_until = now + timedelta(seconds=_LOCK_SECONDS)
            row.last_error = None
            claimed.append(int(row.id))
        if rows:
            await db.commit()

    semaphore = asyncio.Semaphore(_DELIVERY_CONCURRENCY)

    async def deliver_safely(outbox_id: int) -> None:
        async with semaphore:
            try:
                await _deliver_email(outbox_id)
            except Exception as exc:
                logger.warning(
                    "New Year email outbox delivery failed (outbox_id=%s, error_type=%s)",
                    outbox_id,
                    type(exc).__name__,
                )
                await _release_for_retry(outbox_id)

    await asyncio.gather(*(deliver_safely(outbox_id) for outbox_id in claimed))
    return len(claimed)


async def _release_for_retry(outbox_id: int) -> None:
    try:
        async with async_session() as db:
            row = await db.get(NewYearEmailOutbox, outbox_id)
            if row is None or row.status != "sending":
                return
            row.locked_until = None
            if int(row.attempts or 0) >= _MAX_ATTEMPTS:
                row.status = "failed"
                row.last_error = "delivery_attempts_exhausted"
            else:
                row.status = "pending"
                row.next_attempt_at = datetime.now(timezone.utc) + timedelta(
                    seconds=_retry_delay(int(row.attempts or 0))
                )
                row.last_error = "provider_unavailable"
            await db.commit()
    except Exception as exc:
        logger.warning(
            "Could not release New Year email claim (outbox_id=%s, error_type=%s)",
            outbox_id,
            type(exc).__name__,
        )


async def _broadcast_finished() -> bool:
    async with async_session() as db:
        run = await db.get(NewYearAnnouncementRun, _EVENT_KEY)
        if run is None or run.queued_at is None:
            return False
        pending = await db.execute(
            select(NewYearEmailOutbox.id)
            .where(
                NewYearEmailOutbox.event_key == _EVENT_KEY,
                NewYearEmailOutbox.status.in_(("pending", "sending")),
            )
            .limit(1)
        )
        return pending.scalar_one_or_none() is None


async def run_new_year_2027_announcement_worker() -> None:
    logger.info("CYBER CASH New Year 2027 announcement scheduler started (Africa/Accra)")
    while True:
        try:
            await _ensure_schedule_row()
            queued = await _queue_announcement_if_due()
            if queued is not None:
                logger.info(
                    "New Year announcement queued (active_users=%s, email_recipients=%s)",
                    queued[0],
                    queued[1],
                )
                from backend.services.push_notifications import wake_push_notification_worker

                wake_push_notification_worker()
            await process_new_year_email_outbox()
            if await _broadcast_finished():
                logger.info("New Year 2027 announcement delivery queue is complete")
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "New Year announcement worker cycle failed (error_type=%s)",
                type(exc).__name__,
            )

        seconds_until_send = (_SCHEDULED_AT - datetime.now(timezone.utc)).total_seconds()
        await asyncio.sleep(min(60.0, max(2.0, seconds_until_send)) if seconds_until_send > 0 else 2.0)
