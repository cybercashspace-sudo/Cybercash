from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend.core.transaction_types import TransactionType
from backend.database import async_session
from backend.models import Transaction
from backend.services.idata_service import IDataApiError, IDataService

logger = logging.getLogger(__name__)

# First check only after the provider has had a minute to publish delivery.
_INITIAL_CHECK_DELAY = timedelta(minutes=1)
# Avoid hammering iData or repeatedly checking one pending order.
_RECHECK_DELAY = timedelta(seconds=30)
_POLL_INTERVAL_SECONDS = 15
_BATCH_SIZE = 30
_CANDIDATE_SCAN_LIMIT = 1000

idata_service = IDataService()


def _metadata(raw: str | None) -> dict:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _last_check_is_recent(metadata: dict, now: datetime) -> bool:
    raw = metadata.get("airtime_status_checked_at")
    if not isinstance(raw, str) or not raw.strip():
        return False
    try:
        checked = datetime.fromisoformat(raw)
    except ValueError:
        return False
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    return now - checked.astimezone(timezone.utc) < _RECHECK_DELAY


async def _claim_due_order(transaction_id: int, *, now: datetime) -> tuple[int, str | None, str | None] | None:
    async with async_session() as db:
        result = await db.execute(
            select(Transaction)
            .where(
                Transaction.id == transaction_id,
                Transaction.type == TransactionType.AIRTIME,
                Transaction.provider == "idata",
                Transaction.status.in_({"pending", "processing"}),
                Transaction.timestamp <= now - _INITIAL_CHECK_DELAY,
            )
            .with_for_update(skip_locked=True)
        )
        transaction = result.scalars().first()
        if transaction is None:
            return None
        metadata = _metadata(transaction.metadata_json)
        if _last_check_is_recent(metadata, now):
            return None

        # Persist a short claim before contacting iData. This prevents overlapping
        # app-status requests and worker instances from repeatedly checking it.
        metadata["airtime_status_checked_at"] = now.isoformat()
        transaction.metadata_json = json.dumps(metadata)
        reference = metadata.get("provider_reference") or transaction.provider_reference
        client_reference = metadata.get("client_reference")
        await db.commit()
        return int(transaction.id), str(reference) if reference else None, str(client_reference) if client_reference else None


async def _reconcile_claimed_order(
    transaction_id: int,
    *,
    reference: str | None,
    client_reference: str | None,
) -> bool:
    try:
        receipt = await idata_service.airtime_status(reference=reference, client_reference=client_reference)
    except IDataApiError as exc:
        logger.info(
            "iData airtime status check deferred (transaction_id=%s, error_type=%s)",
            transaction_id,
            type(exc).__name__,
        )
        return False
    except Exception as exc:
        logger.warning(
            "iData airtime status check failed (transaction_id=%s, error_type=%s)",
            transaction_id,
            type(exc).__name__,
        )
        return False

    outbox_id = None
    async with async_session() as db:
        result = await db.execute(
            select(Transaction)
            .where(
                Transaction.id == transaction_id,
                Transaction.type == TransactionType.AIRTIME,
                Transaction.provider == "idata",
                Transaction.status.in_({"pending", "processing"}),
            )
            .with_for_update(skip_locked=True)
        )
        transaction = result.scalars().first()
        if transaction is None:
            return False

        # Reuse the route's single state-transition implementation so refunds,
        # agent commission reversals and idempotent emails match user-triggered checks.
        from backend.routes.airtime import _apply_provider_airtime_status

        prior_status = str(transaction.status or "").lower()
        outbox_id = await _apply_provider_airtime_status(db, transaction, receipt)
        await db.commit()
        changed_to_terminal = prior_status in {"pending", "processing"} and str(transaction.status or "").lower() in {
            "completed", "failed", "manual_review"
        }

    if outbox_id:
        from backend.services.airtime_order_email_outbox import schedule_airtime_order_email

        schedule_airtime_order_email(outbox_id)
    return changed_to_terminal


async def reconcile_pending_airtime_orders() -> int:
    """Refresh stale pending iData airtime orders; trust only provider-confirmed states."""
    now = datetime.now(timezone.utc)
    async with async_session() as db:
        result = await db.execute(
            select(Transaction.id)
            .where(
                Transaction.type == TransactionType.AIRTIME,
                Transaction.provider == "idata",
                Transaction.status.in_({"pending", "processing"}),
                Transaction.timestamp <= now - _INITIAL_CHECK_DELAY,
            )
            .order_by(Transaction.timestamp.asc(), Transaction.id.asc())
            .limit(_CANDIDATE_SCAN_LIMIT)
        )
        ids = [int(row[0]) for row in result.all()]

    claimed = []
    for transaction_id in ids:
        item = await _claim_due_order(transaction_id, now=now)
        if item:
            claimed.append(item)
            if len(claimed) >= _BATCH_SIZE:
                break

    semaphore = asyncio.Semaphore(5)

    async def check(item: tuple[int, str | None, str | None]) -> bool:
        async with semaphore:
            return await _reconcile_claimed_order(item[0], reference=item[1], client_reference=item[2])

    results = await asyncio.gather(*(check(item) for item in claimed))
    return sum(bool(changed) for changed in results)


async def run_airtime_status_worker() -> None:
    logger.info("iData airtime status worker started")
    while True:
        try:
            await reconcile_pending_airtime_orders()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("iData airtime status worker cycle failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)
