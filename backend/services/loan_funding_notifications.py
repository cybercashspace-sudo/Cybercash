from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from backend.database import async_session
from backend.models import User, UserNotification

logger = logging.getLogger(__name__)
_BATCH_SIZE = 25
_CHECK_INTERVAL_SECONDS = 60
_WATCH_MAX_AGE = timedelta(days=90)
_last_watch_id = 0


def _watch_amount(dedupe_key: str, user_id: int) -> Decimal | None:
    prefix = f"loan-funding-watch:{int(user_id)}:"
    value = str(dedupe_key or "")
    if not value.startswith(prefix):
        return None
    amount_text = value[len(prefix):].split(":", 1)[0]
    try:
        amount = Decimal(amount_text).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return amount if amount > 0 else None


async def run_loan_funding_notification_worker() -> None:
    """Notify users who requested a loan when revenue can now cover that amount."""
    global _last_watch_id
    logger.info("Loan funding notification worker started")
    while True:
        try:
            now = datetime.now(timezone.utc)
            async with async_session() as db:
                base_query = (
                    select(UserNotification)
                    .where(
                        UserNotification.notification_type == "loan_funding_watch",
                        UserNotification.created_at >= now - _WATCH_MAX_AGE,
                        UserNotification.id > _last_watch_id,
                    )
                    .order_by(UserNotification.id.asc())
                    .limit(_BATCH_SIZE)
                    .with_for_update(skip_locked=True)
                )
                watches = (await db.execute(base_query)).scalars().all()
                if not watches and _last_watch_id:
                    _last_watch_id = 0
                    wrapped_query = (
                        select(UserNotification)
                        .where(
                            UserNotification.notification_type == "loan_funding_watch",
                            UserNotification.created_at >= now - _WATCH_MAX_AGE,
                        )
                        .order_by(UserNotification.id.asc())
                        .limit(_BATCH_SIZE)
                        .with_for_update(skip_locked=True)
                    )
                    watches = (await db.execute(wrapped_query)).scalars().all()
                if watches:
                    _last_watch_id = max(int(watch.id) for watch in watches)
                    from backend.services.loan_service import _get_self_service_loan_eligibility

                    for watch in watches:
                        user = await db.get(User, watch.user_id)
                        target_amount = _watch_amount(watch.dedupe_key or "", watch.user_id)
                        if user is None or target_amount is None:
                            watch.notification_type = "loan_funding_watch_closed"
                            watch.is_read = True
                            continue

                        eligibility = await _get_self_service_loan_eligibility(db, user)
                        if (
                            eligibility["can_apply"]
                            and target_amount <= eligibility["eligible_amount"]
                        ):
                            watch.notification_type = "loan_funding_watch_closed"
                            watch.is_read = True
                            db.add(
                                UserNotification(
                                    user_id=user.id,
                                    notification_type="loan_funding_available",
                                    title="Loan funding is available",
                                    message=(
                                        f"Funding is now available for a GHS {target_amount:,.2f} loan. "
                                        "Open Loans to review a fresh quote and confirm your request."
                                    ),
                                    dedupe_key=f"loan-funding-available:{watch.id}",
                                )
                            )
                    await db.commit()
            await asyncio.sleep(_CHECK_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Loan funding notification cycle failed (%s)",
                type(exc).__name__,
            )
            await asyncio.sleep(_CHECK_INTERVAL_SECONDS)
