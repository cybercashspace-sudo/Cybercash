from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, or_
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
import base64
import binascii
import hashlib
import hmac
import json
import time
import uuid

from backend.core.transaction_types import TransactionType
from backend.services.ledger_service import LedgerService
from backend.services.transaction_engine import TransactionEngine

from .. import models, schemas
from ..core.config import settings
from ..schemas.loan_application import LoanApplicationCreate # Added import
from ..schemas.loan_admin import LoanOverviewResponse, AgentCreditProfileResponse # Added import


USER_LOAN_PERIODS = (1, 7, 14, 30)
AGENT_ONLY_LOAN_PERIODS = (60, 90)
BASE_LOAN_FEE_PERCENTAGE = Decimal("15.00")
LOAN_FEE_BASE_PERIOD_DAYS = 30
LATE_LOAN_FEE_PERCENTAGE = Decimal("20.00")
LATE_FEE_GRACE_HOURS = 24
OPEN_LOAN_STATUSES = ("active", "overdue")
LOAN_ELIGIBILITY_WINDOW_DAYS = 30
LOAN_ELIGIBILITY_MINIMUM_VOLUME = Decimal("500.00")
SELF_SERVICE_LOAN_MAX_AMOUNT = Decimal("200.00")
LOAN_QUOTE_TTL_SECONDS = 180
LOAN_FUNDING_RESERVE_ACCOUNT = "Loan Funding Reserve (Liability)"
LOAN_ELIGIBILITY_TRANSACTION_TYPES = (
    TransactionType.FUNDING,
    TransactionType.AGENT_DEPOSIT,
    TransactionType.AGENT_WITHDRAWAL,
    TransactionType.AIRTIME,
    TransactionType.DATA,
    TransactionType.MOBILE_MONEY,
    TransactionType.CARD_SPEND,
    TransactionType.CARD_LOAD,
    TransactionType.CARD_WITHDRAW,
    TransactionType.VIRTUAL_CARD_ISSUANCE_FEE,
)


def _money(value: Any) -> Decimal:
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def loan_fee_percentage_for_duration(
    duration_days: int,
    base_percentage: Decimal | int | float | str = BASE_LOAN_FEE_PERCENTAGE,
) -> Decimal:
    """Scale the 30-day fee rate to the selected repayment term."""
    days = int(duration_days)
    if days <= 0:
        raise ValueError("Loan duration must be greater than zero.")
    return (Decimal(str(base_percentage)) * Decimal(days) / Decimal(LOAN_FEE_BASE_PERIOD_DAYS)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def _loan_owner_filter(model, user_id: int, active_agent_id: int | None = None):
    filters = [model.user_id == user_id]
    if active_agent_id:
        filters.append(and_(model.user_id.is_(None), model.agent_id == active_agent_id))
    return or_(*filters) if len(filters) > 1 else filters[0]


def _loan_total_fee_amount(loan: models.Loan) -> Decimal:
    return _money(Decimal(str(loan.base_fee_amount or "0.00")) + Decimal(str(loan.late_fee_amount or "0.00")))


def _loan_total_due_amount(loan: models.Loan) -> Decimal:
    return _money(Decimal(str(loan.amount or "0.00")) + _loan_total_fee_amount(loan))


async def get_active_agent_for_user(db: AsyncSession, user_id: int) -> models.Agent | None:
    result = await db.execute(
        select(models.Agent).filter(
            models.Agent.user_id == user_id,
            models.Agent.status == "active",
        )
    )
    return result.scalars().first()


async def get_allowed_periods_for_user(db: AsyncSession, user: models.User) -> tuple[tuple[int, ...], models.Agent | None]:
    active_agent = await get_active_agent_for_user(db, user.id)
    allowed_periods = USER_LOAN_PERIODS
    if active_agent:
        allowed_periods = USER_LOAN_PERIODS + AGENT_ONLY_LOAN_PERIODS
    return allowed_periods, active_agent


def get_allowed_periods_text(allowed_periods: tuple[int, ...] | list[int]) -> str:
    labels = []
    for period in allowed_periods:
        labels.append(f"{int(period)} day" if int(period) == 1 else f"{int(period)} days")
    return ", ".join(labels)


async def _get_recent_loan_transaction_volume(db: AsyncSession, user_id: int) -> Decimal:
    cutoff = datetime.now(timezone.utc) - timedelta(days=LOAN_ELIGIBILITY_WINDOW_DAYS)
    result = await db.execute(
        select(func.coalesce(func.sum(models.Transaction.amount), 0)).where(
            models.Transaction.user_id == user_id,
            models.Transaction.status == "completed",
            func.upper(models.Transaction.currency) == "GHS",
            func.upper(models.Transaction.type).in_(LOAN_ELIGIBILITY_TRANSACTION_TYPES),
            models.Transaction.timestamp >= cutoff,
        )
    )
    return _money(result.scalar_one() or 0)


async def _get_revenue_balances(
    db: AsyncSession, *, lock_accounts: bool = False
) -> tuple[Decimal, list[tuple[str, Decimal]]]:
    stmt = select(models.Account).where(
        models.Account.type == "Revenue",
        models.Account.name.like("Revenue - %"),
    ).order_by(models.Account.id)
    if lock_accounts:
        stmt = stmt.with_for_update()
    accounts = (await db.execute(stmt)).scalars().all()
    total = Decimal("0.00")
    balances: list[tuple[str, Decimal]] = []
    for account in accounts:
        totals = await db.execute(
            select(
                func.coalesce(func.sum(models.LedgerEntry.credit), 0),
                func.coalesce(func.sum(models.LedgerEntry.debit), 0),
            ).where(models.LedgerEntry.account_id == account.id)
        )
        credits, debits = totals.one()
        balance = _money(Decimal(str(credits or 0)) - Decimal(str(debits or 0)))
        total += balance
        balances.append((str(account.name), max(Decimal("0.00"), balance)))
    return max(Decimal("0.00"), _money(total)), balances


async def _reserve_loan_funding_from_revenue(db: AsyncSession, amount: Decimal) -> list[dict[str, str]]:
    required = _money(amount)
    available, balances = await _get_revenue_balances(db, lock_accounts=True)
    if required <= 0 or required > available:
        raise ValueError("Loan funding is temporarily unavailable. Please try again later.")
    remaining = required
    allocations: list[dict[str, str]] = []
    for account_name, balance in balances:
        part = min(remaining, balance)
        if part > 0:
            allocations.append({"account_name": account_name, "amount": str(_money(part))})
            remaining = _money(remaining - part)
        if remaining <= 0:
            break
    if remaining > 0:
        raise ValueError("Loan funding is temporarily unavailable. Please try again later.")
    return allocations


async def _get_self_service_loan_eligibility(
    db: AsyncSession,
    user: models.User,
    *,
    lock_revenue: bool = False,
) -> dict:
    allowed_periods, active_agent = await get_allowed_periods_for_user(db, user)
    wallet_stmt = select(models.Wallet).where(models.Wallet.user_id == user.id)
    if lock_revenue:
        wallet_stmt = wallet_stmt.with_for_update()
    wallet = (await db.execute(wallet_stmt)).scalars().first()

    profile_result = await db.execute(
        select(models.AgentProfile).where(models.AgentProfile.user_id == user.id)
    )
    profile = profile_result.scalars().first()
    profile_approved = bool(profile and str(profile.kyc_status or "").strip().lower() == "approved")
    kyc_approved = int(getattr(user, "kyc_tier", 1) or 1) >= 3
    if active_agent:
        kyc_approved = kyc_approved and profile_approved
    else:
        kyc_approved = kyc_approved or profile_approved

    volume = await _get_recent_loan_transaction_volume(db, user.id)
    revenue, _balances = await _get_revenue_balances(db, lock_accounts=lock_revenue)
    eligible_by_activity = volume > LOAN_ELIGIBILITY_MINIMUM_VOLUME
    eligible_limit = (
        min(SELF_SERVICE_LOAN_MAX_AMOUNT, revenue)
        if kyc_approved and eligible_by_activity
        else Decimal("0.00")
    )

    active_loan = await get_open_loan_for_user(
        db, user.id, active_agent.id if active_agent else None, with_for_update=lock_revenue
    )
    pending_stmt = select(models.LoanApplication).where(
        _loan_owner_filter(models.LoanApplication, user.id, active_agent.id if active_agent else None),
        models.LoanApplication.status.in_(["pending_admin_approval", "approved"]),
    )
    if lock_revenue:
        pending_stmt = pending_stmt.with_for_update()
    pending_application = (await db.execute(pending_stmt)).scalars().first()
    frozen = bool(active_agent and active_agent.is_borrowing_frozen)
    account_usable = bool(
        getattr(user, "is_active", True)
        and not bool(getattr(user, "is_deleted", False))
    )

    if not account_usable:
        message = "This account cannot apply for a loan right now. Please contact support."
    elif not kyc_approved:
        message = "Complete and pass identity verification before applying for a loan."
    elif not eligible_by_activity:
        remaining = max(
            Decimal("0.00"),
            _money(LOAN_ELIGIBILITY_MINIMUM_VOLUME - volume) + Decimal("0.01"),
        )
        message = (
            "Complete more than GHS 500.00 in eligible activity during the last 30 days. "
            f"GHS {remaining:,.2f} more is required."
        )
    elif frozen:
        message = "Loan access is temporarily paused for this agent profile."
    elif active_loan:
        message = "You already have an active loan. Repay it before requesting another one."
    elif pending_application:
        message = "You already have a loan request being processed. Complete that loan first."
    elif eligible_limit <= 0:
        message = "Loan funding is temporarily unavailable. Please try again later."
    elif wallet is None:
        message = "Your wallet is unavailable. Please contact support."
    elif wallet.is_frozen:
        message = "Your wallet is frozen. Contact support before applying for a loan."
    else:
        message = "You are eligible to request a loan. Review the complete repayment terms before confirming."

    can_apply = bool(
        account_usable
        and kyc_approved
        and eligible_by_activity
        and not frozen
        and active_loan is None
        and pending_application is None
        and eligible_limit > 0
        and wallet is not None
        and not bool(wallet.is_frozen)
    )
    return {
        "allowed_periods": allowed_periods,
        "active_agent": active_agent,
        "kyc_approved": kyc_approved,
        "recent_transaction_volume": volume,
        "eligible_amount": eligible_limit,
        "can_apply": can_apply,
        "eligibility_message": message,
        "active_loan": active_loan,
        "pending_application": pending_application,
        "wallet": wallet,
    }


def _encode_loan_quote(
    user_id: int,
    amount: Decimal,
    duration: int,
    fee_percentage: Decimal,
    due_at: datetime,
) -> str:
    secret = str(settings.SECRET_KEY or "").strip()
    if not secret:
        raise RuntimeError("Loan quote signing is not configured.")
    payload = {
        "user_id": int(user_id),
        "amount": str(_money(amount)),
        "duration": int(duration),
        "fee_percentage": str(fee_percentage),
        "due_at": due_at.isoformat(),
        "expires_at": int(time.time()) + LOAN_QUOTE_TTL_SECONDS,
    }
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{base64.urlsafe_b64encode(signature).decode('ascii').rstrip('=')}"


def _decode_loan_quote(token: str, user_id: int) -> dict:
    secret = str(settings.SECRET_KEY or "").strip()
    try:
        encoded, supplied_signature = str(token or "").split(".", 1)
        expected = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        padded_signature = supplied_signature + "=" * (-len(supplied_signature) % 4)
        actual = base64.urlsafe_b64decode(padded_signature.encode("ascii"))
        if not secret or not hmac.compare_digest(expected, actual):
            raise ValueError
        padded_payload = encoded + "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded_payload.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError
        if int(payload.get("user_id")) != int(user_id) or int(payload.get("expires_at", 0)) <= int(time.time()):
            raise ValueError
        return payload
    except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError, binascii.Error):
        raise ValueError("This loan quote has expired or is invalid. Refresh the terms and try again.")


async def _register_loan_funding_watch(
    db: AsyncSession, user: models.User, amount: Decimal
) -> None:
    amount = _money(amount)
    prefix = f"loan-funding-watch:{int(user.id)}:{amount:.2f}:"
    # Serialize repeated quote submissions for this account so concurrent
    # requests cannot create duplicate reminders for the same amount.
    await db.execute(
        select(models.User.id)
        .where(models.User.id == user.id)
        .with_for_update()
    )
    existing = await db.execute(
        select(models.UserNotification.id).where(
            models.UserNotification.user_id == user.id,
            models.UserNotification.notification_type == "loan_funding_watch",
            models.UserNotification.dedupe_key.like(f"{prefix}%"),
        ).limit(1)
    )
    if existing.scalar_one_or_none() is not None:
        return
    db.add(
        models.UserNotification(
            user_id=user.id,
            notification_type="loan_funding_watch",
            title="Loan funding update",
            message=(
                f"Funding is not currently available for a GHS {amount:,.2f} loan. "
                "We will notify you when enough funding is available."
            ),
            dedupe_key=f"{prefix}{uuid.uuid4().hex}",
        )
    )
    await db.commit()


async def quote_self_service_loan(
    db: AsyncSession, user: models.User, application: LoanApplicationCreate
) -> dict:
    amount = _money(application.amount)
    duration = int(application.repayment_duration or 0)
    if amount <= 0 or amount > SELF_SERVICE_LOAN_MAX_AMOUNT:
        raise ValueError(
            f"Enter a loan amount from GHS 0.01 to GHS {SELF_SERVICE_LOAN_MAX_AMOUNT:,.2f}."
        )

    eligibility = await _get_self_service_loan_eligibility(db, user)
    if duration not in eligibility["allowed_periods"]:
        raise ValueError("Choose one of the repayment periods enabled for your account.")
    can_watch_for_funding = bool(
        eligibility["kyc_approved"]
        and eligibility["recent_transaction_volume"] > LOAN_ELIGIBILITY_MINIMUM_VOLUME
        and eligibility["active_loan"] is None
        and eligibility["pending_application"] is None
        and not bool(eligibility["active_agent"] and eligibility["active_agent"].is_borrowing_frozen)
        and eligibility["wallet"] is not None
        and not bool(eligibility["wallet"].is_frozen)
        and bool(getattr(user, "is_active", True))
        and not bool(getattr(user, "is_deleted", False))
        and amount > eligibility["eligible_amount"]
    )
    if not eligibility["can_apply"] or amount > eligibility["eligible_amount"]:
        if can_watch_for_funding:
            await _register_loan_funding_watch(db, user, amount)
            raise ValueError(
                f"Loan funding is not available for GHS {amount:,.2f} right now. "
                "We will notify you when enough funding is available."
            )
        detail = (
            eligibility["eligibility_message"]
            if not eligibility["can_apply"]
            else "The available loan limit is lower than the amount requested. Refresh your loan options."
        )
        raise ValueError(detail)

    fee_percentage = loan_fee_percentage_for_duration(duration)
    service_fee = _money(amount * fee_percentage / Decimal("100.00"))
    late_fee = _money(amount * LATE_LOAN_FEE_PERCENTAGE / Decimal("100.00"))
    due_at = datetime.now(timezone.utc) + timedelta(days=duration)
    return {
        "quote_token": _encode_loan_quote(user.id, amount, duration, fee_percentage, due_at),
        "principal_amount": float(amount),
        "repayment_duration_days": duration,
        "service_fee_percentage": float(fee_percentage),
        "service_fee_amount": float(service_fee),
        "total_repayment_amount": float(_money(amount + service_fee)),
        "repayment_due_at": due_at,
        "late_fee_percentage": float(LATE_LOAN_FEE_PERCENTAGE),
        "late_fee_amount": float(late_fee),
        "late_fee_grace_hours": LATE_FEE_GRACE_HOURS,
        "total_if_late": float(_money(amount + service_fee + late_fee)),
        "insurance_amount": 0.0,
        "early_repayment_fee": 0.0,
        "max_eligible_loan_amount": float(eligibility["eligible_amount"]),
        "quote_expires_in_seconds": LOAN_QUOTE_TTL_SECONDS,
    }


async def get_loan_policy_for_user(db: AsyncSession, user: models.User) -> dict:
    eligibility = await _get_self_service_loan_eligibility(db, user)
    allowed_periods = eligibility["allowed_periods"]
    active_agent = eligibility["active_agent"]
    return {
        "allowed_periods": [int(period) for period in allowed_periods],
        "is_agent_eligible": bool(active_agent),
        "kyc_approved": bool(eligibility["kyc_approved"]),
        "recent_transaction_volume": float(eligibility["recent_transaction_volume"]),
        "required_transaction_volume": float(LOAN_ELIGIBILITY_MINIMUM_VOLUME),
        "max_eligible_loan_amount": float(eligibility["eligible_amount"]),
        "can_apply": bool(eligibility["can_apply"]),
        "eligibility_message": eligibility["eligibility_message"],
        "auto_deduction_enabled": True,
        "base_fee_percentage": BASE_LOAN_FEE_PERCENTAGE,
        "fee_rate_base_period_days": LOAN_FEE_BASE_PERIOD_DAYS,
        "period_fee_percentages": {
            str(period): loan_fee_percentage_for_duration(period)
            for period in allowed_periods
        },
        "late_fee_percentage": LATE_LOAN_FEE_PERCENTAGE,
        "late_fee_grace_hours": LATE_FEE_GRACE_HOURS,
        "period_help_text": (
            "Choose a repayment period that matches your account. "
            f"Available periods: {get_allowed_periods_text(allowed_periods)}."
        ),
        "fee_help_text": (
            f"Service fee is prorated from {BASE_LOAN_FEE_PERCENTAGE:.0f}% per "
            f"{LOAN_FEE_BASE_PERIOD_DAYS} days based on the selected repayment term. "
            f"If any balance is still unpaid {LATE_FEE_GRACE_HOURS} hours after the due date, "
            f"a one-time {LATE_LOAN_FEE_PERCENTAGE:.0f}% overdue fee is added on the original loan amount; it is not compounded. "
            "Eligible deposits, agent deposits, card withdrawals, investment payouts, transfers, and escrow receipts may be automatically applied to the outstanding balance. "
            "No insurance charge or early repayment fee applies."
        ),
    }


async def get_open_loan_for_user(
    db: AsyncSession,
    user_id: int,
    active_agent_id: int | None = None,
    with_for_update: bool = False
) -> models.Loan | None:
    stmt = select(models.Loan).filter(
        _loan_owner_filter(models.Loan, user_id, active_agent_id),
        models.Loan.status.in_(OPEN_LOAN_STATUSES),
    ).order_by(models.Loan.disbursement_date.desc(), models.Loan.id.desc())
    
    if with_for_update:
        stmt = stmt.with_for_update()
        
    result = await db.execute(stmt)
    return result.scalars().first()


async def sync_wallet_loan_balance(
    db: AsyncSession,
    user_id: int,
    *,
    wallet: models.Wallet | None = None,
    active_agent_id: int | None = None,
) -> models.Wallet:
    if wallet is None:
        result = await db.execute(select(models.Wallet).filter(models.Wallet.user_id == user_id).with_for_update())
        wallet = result.scalars().first()
        if wallet is None:
            raise ValueError(f"Wallet missing for user {user_id}. Manual investigation required.")

    owner_filter = _loan_owner_filter(models.Loan, user_id, active_agent_id)
    result = await db.execute(
        select(models.Loan.outstanding_balance).filter(
            owner_filter,
            models.Loan.status.in_(OPEN_LOAN_STATUSES),
        )
    )
    outstanding_values = result.scalars().all()
    wallet.loan_balance = _money(sum(Decimal(str(value or "0.00")) for value in outstanding_values))
    db.add(wallet)
    return wallet


async def apply_due_loan_updates(db: AsyncSession, loan: models.Loan) -> bool:
    if not loan or str(loan.status or "").strip().lower() == "repaid":
        return False

    now = datetime.now()
    changed = False
    due_date = loan.repayment_due_date
    if due_date is None:
        return False

    if due_date.tzinfo is not None:
        now = datetime.now(due_date.tzinfo)

    if Decimal(str(loan.outstanding_balance or "0.00")) > 0 and now > due_date and str(loan.status or "").strip().lower() != "overdue":
        loan.status = "overdue"
        changed = True

    late_fee_amount = _money(loan.late_fee_amount)
    late_fee_due_at = due_date + timedelta(hours=LATE_FEE_GRACE_HOURS)
    if Decimal(str(loan.outstanding_balance or "0.00")) > 0 and now >= late_fee_due_at and late_fee_amount <= 0:
        late_fee_amount = _money(Decimal(str(loan.amount or "0.00")) * (Decimal(str(loan.late_fee_percentage or LATE_LOAN_FEE_PERCENTAGE)) / Decimal("100.00")))
        if late_fee_amount > 0:
            loan.late_fee_amount = late_fee_amount
            loan.late_fee_applied_at = now
            loan.outstanding_balance = _money(Decimal(str(loan.outstanding_balance or "0.00")) + late_fee_amount)
            loan.status = "overdue"
            changed = True

    if changed:
        db.add(loan)
    return changed


async def _fetch_user_wallet_and_agent(
    db: AsyncSession,
    user_id: int,
    with_for_update: bool = False
) -> tuple[models.User | None, models.Wallet | None, models.Agent | None]:
    user_result = await db.execute(select(models.User).filter(models.User.id == user_id))
    user = user_result.scalars().first()

    stmt = select(models.Wallet).filter(models.Wallet.user_id == user_id)
    if with_for_update:
        stmt = stmt.with_for_update()
    wallet_result = await db.execute(stmt)
    wallet = wallet_result.scalars().first()
    if wallet is None:
        raise ValueError(f"Wallet missing for user {user_id}. Manual investigation required.")

    active_agent = await get_active_agent_for_user(db, user_id)
    return user, wallet, active_agent


async def _get_revenue_backing_for_loan(
    db: AsyncSession, user_id: int, loan_id: int
) -> dict | None:
    result = await db.execute(
        select(models.Transaction.metadata_json).where(
            models.Transaction.user_id == user_id,
            models.Transaction.type == TransactionType.LOAN_DISBURSE,
            models.Transaction.status == "completed",
        ).order_by(models.Transaction.id.desc())
    )
    for raw_metadata in result.scalars().all():
        try:
            metadata = json.loads(raw_metadata or "{}")
            if int(metadata.get("loan_id", 0)) == int(loan_id):
                return metadata if bool(metadata.get("loan_funding_required")) else None
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    return None


async def _loan_funding_release_allocations(
    db: AsyncSession,
    user_id: int,
    loan_id: int,
    original_allocations: list,
    release_amount: Decimal,
) -> list[dict[str, str]]:
    previously_released: dict[str, Decimal] = {}
    result = await db.execute(
        select(models.Transaction.metadata_json).where(
            models.Transaction.user_id == user_id,
            models.Transaction.type == TransactionType.LOAN_REPAY,
            models.Transaction.status == "completed",
        )
    )
    for raw_metadata in result.scalars().all():
        try:
            metadata = json.loads(raw_metadata or "{}")
            if int(metadata.get("loan_id", 0)) != int(loan_id):
                continue
            allocations = metadata.get("loan_funding_revenue_release_allocations")
            if not isinstance(allocations, list):
                continue
            for allocation in allocations:
                if not isinstance(allocation, dict):
                    continue
                name = str(allocation.get("account_name") or "").strip()
                amount = _money(allocation.get("amount", 0))
                if name and amount > 0:
                    previously_released[name] = _money(
                        previously_released.get(name, Decimal("0.00")) + amount
                    )
        except (TypeError, ValueError, json.JSONDecodeError):
            continue

    remaining = _money(release_amount)
    if remaining <= 0:
        return []
    if not isinstance(original_allocations, list):
        raise ValueError("Loan funding records need administrator review before repayment can continue.")

    release_allocations: list[dict[str, str]] = []
    for allocation in original_allocations:
        if not isinstance(allocation, dict):
            raise ValueError("Loan funding records need administrator review before repayment can continue.")
        name = str(allocation.get("account_name") or "").strip()
        reserved = _money(allocation.get("amount", 0))
        if not name.startswith("Revenue - ") or reserved <= 0:
            raise ValueError("Loan funding records need administrator review before repayment can continue.")
        available = max(
            Decimal("0.00"),
            _money(reserved - previously_released.get(name, Decimal("0.00"))),
        )
        part = min(remaining, available)
        if part > 0:
            release_allocations.append({"account_name": name, "amount": str(part)})
            remaining = _money(remaining - part)
        if remaining <= 0:
            break

    if remaining > 0:
        raise ValueError("Loan funding records need administrator review before repayment can continue.")
    return release_allocations

async def repay_loan_for_user(
    db: AsyncSession,
    user_id: int,
    loan_id: int,
    repayment_amount: Decimal | float,
    *,
    trigger: str = "manual",
) -> models.Loan | None:
    user, wallet, active_agent = await _fetch_user_wallet_and_agent(db, user_id, with_for_update=True)
    if user is None or wallet is None:
        return None

    result = await db.execute(select(models.Loan).filter(models.Loan.id == loan_id).with_for_update())
    db_loan = result.scalars().first()
    if not db_loan or str(db_loan.status or "").strip().lower() == "repaid":
        return None

    owner_filter = _loan_owner_filter(models.Loan, user_id, active_agent.id if active_agent else None)
    owned_result = await db.execute(select(models.Loan.id).filter(owner_filter, models.Loan.id == loan_id))
    if owned_result.scalar_one_or_none() is None:
        return None

    if wallet.is_frozen:
        raise ValueError("Wallet is frozen.")

    await apply_due_loan_updates(db, db_loan)

    if str(trigger or "").strip().lower() == "manual" and not bool(getattr(db_loan, "manual_repayment_allowed", True)):
        raise ValueError(
            str(getattr(db_loan, "manual_repayment_message", "") or "").strip()
            or "Manual repayment is unavailable for this loan right now."
        )

    capped_amount = min(_money(repayment_amount), _money(wallet.balance), _money(db_loan.outstanding_balance))
    if capped_amount <= 0:
        raise ValueError("No repayable loan balance is available from your wallet right now.")

    total_fee = _loan_total_fee_amount(db_loan)
    total_due = _loan_total_due_amount(db_loan)
    paid_so_far = max(Decimal("0.00"), _money(total_due - Decimal(str(db_loan.outstanding_balance or "0.00"))))
    fee_paid_so_far = min(total_fee, paid_so_far)
    remaining_fee = max(Decimal("0.00"), _money(total_fee - fee_paid_so_far))
    fee_component = min(capped_amount, remaining_fee)
    principal_component = _money(capped_amount - fee_component)
    revenue_backing = await _get_revenue_backing_for_loan(db, user.id, db_loan.id)
    funding_release_allocations = []
    if revenue_backing and principal_component > 0:
        funding_release_allocations = await _loan_funding_release_allocations(
            db,
            user.id,
            db_loan.id,
            revenue_backing.get("loan_funding_revenue_allocations"),
            principal_component,
        )

    ledger_service = LedgerService(db)
    transaction_engine = TransactionEngine(db, ledger_service)
    await transaction_engine.process_transaction(
        user_id=user.id,
        transaction_type=TransactionType.LOAN_REPAY,
        amount=capped_amount,
        agent_id=db_loan.agent_id,
        metadata={
            "loan_id": db_loan.id,
            "application_id": db_loan.application_id,
            "interest_amount": fee_component,
            "loan_funding_revenue_release_amount": str(principal_component if revenue_backing else Decimal("0.00")),
            "loan_funding_revenue_release_allocations": funding_release_allocations,
            "repayment_trigger": trigger,
        },
    )

    db_loan.outstanding_balance = _money(Decimal(str(db_loan.outstanding_balance or "0.00")) - capped_amount)
    if db_loan.outstanding_balance <= 0:
        db_loan.outstanding_balance = Decimal("0.00")
        db_loan.status = "repaid"
        db_loan.repayment_date = datetime.now()
    elif db_loan.repayment_due_date and datetime.now() > db_loan.repayment_due_date:
        db_loan.status = "overdue"
    else:
        db_loan.status = "active"

    db.add(db_loan)
    await sync_wallet_loan_balance(
        db,
        user.id,
        wallet=wallet,
        active_agent_id=active_agent.id if active_agent else None,
    )
    await db.commit()
    await db.refresh(db_loan)
    return db_loan


async def run_loan_maintenance_for_user(
    db: AsyncSession,
    user_id: int,
    *,
    allow_auto_deduction: bool = False,
) -> dict:
    user, wallet, active_agent = await _fetch_user_wallet_and_agent(db, user_id, with_for_update=allow_auto_deduction)
    if user is None or wallet is None:
        return {"loan": None, "wallet": None, "auto_deducted_amount": Decimal("0.00"), "late_fee_applied": False}

    active_agent_id = active_agent.id if active_agent else None
    loan = await get_open_loan_for_user(db, user.id, active_agent_id, with_for_update=allow_auto_deduction)
    if loan is None:
        await sync_wallet_loan_balance(db, user.id, wallet=wallet, active_agent_id=active_agent_id)
        await db.commit()
        await db.refresh(wallet)
        return {"loan": None, "wallet": wallet, "auto_deducted_amount": Decimal("0.00"), "late_fee_applied": False}

    late_fee_applied = await apply_due_loan_updates(db, loan)

    auto_deducted_amount = Decimal("0.00")
    if allow_auto_deduction and Decimal(str(wallet.balance or "0.00")) > 0 and Decimal(str(loan.outstanding_balance or "0.00")) > 0:
        payable_amount = min(_money(wallet.balance), _money(loan.outstanding_balance))
        if payable_amount > 0:
            loan = await repay_loan_for_user(
                db,
                user.id,
                loan.id,
                payable_amount,
                trigger="auto_wallet_sweep",
            )
            auto_deducted_amount = payable_amount
            result = await db.execute(select(models.Wallet).filter(models.Wallet.user_id == user.id))
            wallet = result.scalars().first()
            return {
                "loan": loan,
                "wallet": wallet,
                "auto_deducted_amount": auto_deducted_amount,
                "late_fee_applied": late_fee_applied,
            }

    await sync_wallet_loan_balance(db, user.id, wallet=wallet, active_agent_id=active_agent_id)
    await db.commit()
    await db.refresh(loan)
    await db.refresh(wallet)
    return {
        "loan": loan,
        "wallet": wallet,
        "auto_deducted_amount": auto_deducted_amount,
        "late_fee_applied": late_fee_applied,
    }


async def create_self_service_loan(
    db: AsyncSession,
    user: models.User,
    application: LoanApplicationCreate,
    transaction_metadata: dict | None = None,
) -> models.LoanApplication:
    amount = _money(application.amount)
    duration = int(application.repayment_duration or 0)
    token = str(getattr(application, "quote_token", "") or "").strip()
    if not token:
        raise ValueError("Review a fresh loan quote before submitting your request.")
    claims = _decode_loan_quote(token, user.id)
    try:
        quoted_amount = _money(claims.get("amount"))
        quoted_duration = int(claims.get("duration"))
        quoted_fee = _money(claims.get("fee_percentage"))
        repayment_due_date = datetime.fromisoformat(str(claims.get("due_at")))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("This loan quote is invalid. Refresh the terms and try again.")
    if amount != quoted_amount or duration != quoted_duration:
        raise ValueError("The requested amount or period changed. Review a fresh quote and try again.")

    quote_key = "loan-quote:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
    wallet_result = await db.execute(
        select(models.Wallet).where(models.Wallet.user_id == user.id).with_for_update()
    )
    wallet = wallet_result.scalars().first()
    if wallet is None:
        raise ValueError("Your wallet is unavailable. Please contact support.")
    if wallet.is_frozen:
        raise ValueError("Your wallet is frozen. Contact support before applying for a loan.")

    duplicate_result = await db.execute(
        select(models.Transaction.id).where(models.Transaction.idempotency_key == quote_key).with_for_update()
    )
    if duplicate_result.scalar_one_or_none() is not None:
        raise ValueError("This loan quote has already been used. Refresh the terms to request again.")

    eligibility = await _get_self_service_loan_eligibility(db, user, lock_revenue=True)
    if not eligibility["can_apply"]:
        raise ValueError(eligibility["eligibility_message"])
    if duration not in eligibility["allowed_periods"]:
        raise ValueError("Choose one of the repayment periods enabled for your account.")
    if amount <= 0 or amount > SELF_SERVICE_LOAN_MAX_AMOUNT or amount > eligibility["eligible_amount"]:
        raise ValueError(
            f"The requested amount exceeds your current eligible limit of GHS {eligibility['eligible_amount']:,.2f}."
        )

    fee_percentage = loan_fee_percentage_for_duration(duration)
    if quoted_fee != fee_percentage:
        raise ValueError("Loan pricing changed after this quote. Refresh the terms before submitting.")
    if repayment_due_date.tzinfo is None:
        repayment_due_date = repayment_due_date.replace(tzinfo=timezone.utc)
    if repayment_due_date <= datetime.now(timezone.utc):
        raise ValueError("This loan quote has expired. Refresh the terms and try again.")

    base_fee_amount = _money(amount * fee_percentage / Decimal("100.00"))
    total_due = _money(amount + base_fee_amount)
    now = datetime.now(timezone.utc)
    active_agent = eligibility["active_agent"]
    risk_score = 75
    if active_agent:
        risk_result = await db.execute(
            select(models.AgentRiskProfile.credit_score).where(
                models.AgentRiskProfile.agent_id == active_agent.id
            )
        )
        stored_score = risk_result.scalar_one_or_none()
        if stored_score is not None:
            try:
                risk_score = max(0, min(100, int(stored_score)))
            except (TypeError, ValueError):
                risk_score = 75
    funding_allocations = await _reserve_loan_funding_from_revenue(db, amount)

    db_application = models.LoanApplication(
        user_id=user.id,
        agent_id=active_agent.id if active_agent else None,
        amount=amount,
        repayment_duration=duration,
        purpose=str(application.purpose or "").strip()[:200] or None,
        approved_amount=amount,
        fee_percentage=fee_percentage,
        offered_repayment_duration=duration,
        status="disbursed",
        approved_date=now,
        reviewed_at=now,
        review_note="Instant approval under the revenue-backed self-service loan policy.",
        risk_score=risk_score,
    )
    db.add(db_application)
    await db.flush()

    db_loan = models.Loan(
        user_id=user.id,
        agent_id=active_agent.id if active_agent else None,
        application_id=db_application.id,
        amount=amount,
        repayment_duration=duration,
        base_fee_percentage=fee_percentage,
        base_fee_amount=base_fee_amount,
        late_fee_percentage=LATE_LOAN_FEE_PERCENTAGE,
        late_fee_amount=Decimal("0.00"),
        outstanding_balance=total_due,
        repayment_due_date=repayment_due_date,
        status="active",
    )
    db.add(db_loan)
    await db.flush()

    ledger_service = LedgerService(db)
    transaction_engine = TransactionEngine(db, ledger_service)
    loan_metadata = dict(transaction_metadata or {})
    loan_metadata.update(
        {
            "loan_id": db_loan.id,
            "application_id": db_application.id,
            "fee_percentage": str(fee_percentage),
            "base_fee_amount": str(base_fee_amount),
            "wallet_loan_balance_increase": str(total_due),
            "repayment_due_date": repayment_due_date.isoformat(),
            "repayment_duration": duration,
            "loan_funding_required": True,
            "loan_funding_reserve_amount": str(amount),
            "loan_funding_revenue_allocations": funding_allocations,
            "idempotency_key": quote_key,
        }
    )
    await transaction_engine.process_transaction(
        user_id=user.id,
        transaction_type=TransactionType.LOAN_DISBURSE,
        amount=amount,
        agent_id=active_agent.id if active_agent else None,
        metadata=loan_metadata,
    )

    result = await db.execute(select(models.Wallet).filter(models.Wallet.user_id == user.id))
    wallet = result.scalars().first()
    if wallet:
        await sync_wallet_loan_balance(
            db,
            user.id,
            wallet=wallet,
            active_agent_id=active_agent.id if active_agent else None,
        )
        await db.commit()

    await db.refresh(db_application)
    return db_application


async def _get_agent_transactions_data(db: AsyncSession, agent_id: int, days_back: int = 30):
    """Helper to fetch recent transaction data for scoring."""
    start_date = datetime.now() - timedelta(days=days_back)
    
    result = await db.execute(
        select(models.Transaction).filter(
            and_(
                models.Transaction.agent_id == agent_id,
                models.Transaction.timestamp >= start_date,
                models.Transaction.status == "completed"
            )
        )
    )
    transactions = result.scalars().all()
    
    return transactions

def _calculate_volume_score(transactions: list) -> float:
    """Calculate Volume Score based on transaction count and growth."""
    daily_counts = {}
    for tx in transactions:
        date_key = tx.timestamp.date()
        daily_counts[date_key] = daily_counts.get(date_key, 0) + 1
    
    total_tx_count = len(transactions)
    
    # Simple growth: compare first half vs second half of the period
    mid_point_date = datetime.now() - timedelta(days=len(daily_counts.keys()) // 2)
    first_half_tx = [tx for tx in transactions if tx.timestamp.date() < mid_point_date.date()]
    second_half_tx = [tx for tx in transactions if tx.timestamp.date() >= mid_point_date.date()]

    growth_factor = 1.0
    if len(first_half_tx) > 0:
        growth_factor = len(second_half_tx) / len(first_half_tx)
    
    # Example scoring: more transactions, better score; positive growth, better score
    score = (total_tx_count / 100.0) * 50 + (growth_factor * 10) # Max 50 for volume, 10 for growth
    return min(100.0, max(0.0, score))


def _calculate_consistency_score(transactions: list) -> float:
    """Calculate Consistency Score based on cash-in vs cash-out balance and average size."""
    cash_in = Decimal(sum(
        tx.amount
        for tx in transactions
        if tx.type in [TransactionType.AGENT_DEPOSIT, "cash_deposit", "topup"]
    ))
    cash_out = Decimal(sum(
        tx.amount
        for tx in transactions
        if tx.type in [TransactionType.AGENT_WITHDRAWAL, TransactionType.AIRTIME, "cash_withdrawal", "airtime_resale"]
    ))
    
    balance_ratio_score = 50.0 # Default
    if (cash_in + cash_out) > 0:
        if cash_in > cash_out:
            balance_ratio_score = 50 + float(min(Decimal("50.00"), (cash_in - cash_out) / (cash_in + cash_out) * 100))
        else:
            balance_ratio_score = 50 - float(min(Decimal("50.00"), (cash_out - cash_in) / (cash_in + cash_out) * 100))
            
    avg_tx_size = float(sum(tx.amount for tx in transactions) / len(transactions)) if transactions else 0
    avg_tx_size_score = min(50.0, avg_tx_size / 100.0 * 20) # Max 50 for average size

    return min(100.0, max(0.0, (balance_ratio_score + avg_tx_size_score) / 2))

async def _calculate_repayment_score(db: AsyncSession, agent_id: int) -> float:
    """Calculate Repayment Score based on previous loan repayment history."""
    result = await db.execute(select(models.Loan).filter(models.Loan.agent_id == agent_id))
    loans = result.scalars().all()
    
    if not loans:
        return 100.0 # Perfect score if no history

    repaid_on_time = 0
    total_repaid = 0
    for loan in loans:
        if loan.status == "repaid":
            total_repaid += 1
            if loan.repayment_date and loan.repayment_date <= loan.repayment_due_date:
                repaid_on_time += 1
    
    if total_repaid == 0:
        return 50.0 # Neutral score if no loans fully repaid yet

    score = (repaid_on_time / total_repaid) * 100.0
    return min(100.0, max(0.0, score))

async def _calculate_trust_score(db: AsyncSession, agent: models.Agent, transactions: list) -> float:
    """Calculate Trust Score based on account age, KYC, device/location consistency."""
    result = await db.execute(select(models.User).filter(models.User.id == agent.user_id))
    user = result.scalars().first()
    
    account_age_days = (datetime.now() - user.created_at).days if user else 0
    account_age_score = min(50.0, account_age_days / 365 * 20) # Max 50 for 1 year old account

    kyc_score = 50.0 if user and user.is_verified else 0.0 # Max 50 for KYC verified

    # For now, device/location consistency are conceptual
    # In a real system, transaction metadata would include device IDs and precise locations
    # and historical analysis would be performed.
    location_consistency_score = 10.0 # Placeholder
    device_consistency_score = 10.0 # Placeholder
    
    return min(100.0, max(0.0, account_age_score + kyc_score + location_consistency_score + device_consistency_score))


async def _calculate_risk_signals_score(db: AsyncSession, agent_id: int, transactions: list) -> float:
    """Calculate Risk Signals Score (lower is better, then inverse to 0-100)."""
    risk_score = 100.0 # Start with perfect, deduct for risk signals

    # Dormancy periods (conceptual) - would compare activity to historical
    # Suspicious transaction spikes (conceptual) - would analyze std dev of volume/amount
    
    # Check for recent risk events logged by the system
    recent_risk_events = (await db.execute(select(func.count()).filter(
        and_(
            models.RiskEvent.agent_id == agent_id,
            models.RiskEvent.timestamp >= datetime.now() - timedelta(days=7),
            models.RiskEvent.severity.in_(["high", "critical"])
        )
    ))).scalar_one()

    if recent_risk_events > 0:
        risk_score -= (recent_risk_events * 20) # Deduct 20 for each recent high/critical event
    
    # Example: If agent has high float balance, reduce perceived risk
    result = await db.execute(select(models.Agent).filter(models.Agent.id == agent_id))
    agent = result.scalars().first()
    if agent and agent.float_balance < 50: # Very low float, higher risk
        risk_score -= 10

    return min(100.0, max(0.0, risk_score))


async def calculate_credit_score(db: AsyncSession, agent_id: int) -> int:
    """
    Calculates the agent's overall credit score based on the Enterprise Risk Model formula.
    """
    result = await db.execute(select(models.Agent).filter(models.Agent.id == agent_id))
    agent = result.scalars().first()
    if not agent:
        return 0 # Cannot score non-existent agent

    recent_transactions = await _get_agent_transactions_data(db, agent.id)

    volume_score_val = _calculate_volume_score(recent_transactions)
    consistency_score_val = _calculate_consistency_score(recent_transactions)
    repayment_score_val = await _calculate_repayment_score(db, agent.id)
    trust_score_val = await _calculate_trust_score(db, agent, recent_transactions)
    risk_signals_score_val = await _calculate_risk_signals_score(db, agent.id, recent_transactions)
    
    # Invert Risk Signals Score for formula (as it's a deduction)
    risk_component_score = 100 - risk_signals_score_val # Higher risk signals = lower component score

    # Apply formula weights
    credit_score = int(
        (volume_score_val * 0.25) +
        (consistency_score_val * 0.20) +
        (repayment_score_val * 0.25) +
        (trust_score_val * 0.15) +
        (risk_component_score * 0.15) # Use the inverted score here
    )
    
    # Ensure score is within 0-100
    credit_score = min(100, max(0, credit_score))
    
    # Store or update AgentRiskProfile
    result = await db.execute(select(models.AgentRiskProfile).filter(models.AgentRiskProfile.agent_id == agent_id))
    risk_profile = result.scalars().first()
    if not risk_profile:
        risk_profile = models.AgentRiskProfile(agent_id=agent_id)
        db.add(risk_profile)
    
    risk_profile.credit_score = credit_score
    risk_profile.risk_level = _interpret_score_to_risk_level(credit_score)
    risk_profile.recommended_limit = await auto_loan_limit_calculator(db, agent.id, credit_score, recent_transactions)
    risk_profile.last_calculated = datetime.now()
    
    await db.commit()
    await db.refresh(risk_profile)

    return credit_score

def _interpret_score_to_risk_level(score: int) -> str:
    if score >= 85:
        return "Very Safe"
    elif score >= 70:
        return "Safe"
    elif score >= 55:
        return "Medium"
    elif score >= 40:
        return "Risky"
    else:
        return "Dangerous"

async def auto_loan_limit_calculator(db: AsyncSession, agent_id: int, credit_score: int, transactions: list) -> Decimal:
    """
    Calculates the eligible loan limit for an agent based on their credit score and average daily volume.
    """
    # Calculate Average Daily Volume (ADV)
    total_volume = Decimal(sum(tx.amount for tx in transactions))
    # Assume scoring period is 30 days, as per _get_agent_transactions_data
    avg_daily_volume = total_volume / Decimal("30.00") if total_volume > 0 else Decimal("0.00")

    trust_multiplier = Decimal("0.00")
    if credit_score >= 85:
        trust_multiplier = Decimal("1.5")
    elif credit_score >= 70:
        trust_multiplier = Decimal("1.0")
    else: # For scores below 70, use a lower multiplier
        trust_multiplier = Decimal("0.5")
    
    eligible_loan = (avg_daily_volume * Decimal("7.00")) * trust_multiplier
    
    # Ensure it does not exceed the global maximum loan amount per agent
    return min(eligible_loan, Decimal(str(settings.MAX_LOAN_AMOUNT_PER_AGENT)))


async def create_loan_application(db: AsyncSession, agent_id: int, application: LoanApplicationCreate):
    result = await db.execute(select(models.Agent).filter(models.Agent.id == agent_id))
    agent = result.scalars().first()
    risk_score = await calculate_risk_score(db, agent_id, application)
    db_application = models.LoanApplication(
        **application.model_dump(),
        user_id=agent.user_id if agent else None,
        agent_id=agent_id,
        risk_score=risk_score,
        status="pending_admin_approval",
    )
    db.add(db_application)
    await db.commit()
    await db.refresh(db_application)
    return db_application

async def approve_loan_application(
    db: AsyncSession,
    application_id: int,
    admin_user_id: int,
    approved_amount: float | None = None,
    fee_percentage: float | None = None,
    offered_repayment_duration: int | None = None,
    review_note: str | None = None,
):
    result = await db.execute(select(models.LoanApplication).filter(models.LoanApplication.id == application_id))
    db_application = result.scalars().first()
    if not db_application:
        return None

    result = await db.execute(select(models.Agent).filter(models.Agent.id == db_application.agent_id))
    agent = result.scalars().first()
    if not agent:
        # Should not happen if application has a valid agent_id
        db_application.status = "rejected"
        db_application.rejected_date = datetime.now()
        await db.commit()
        await db.refresh(db_application)
        return db_application

    result = await db.execute(select(models.User).filter(models.User.id == agent.user_id))
    user = result.scalars().first()
    if not user or not user.is_verified:
        db_application.status = "rejected"
        db_application.rejected_date = datetime.now()
        await db.commit()
        await db.refresh(db_application)
        return db_application

    # Risk engine output is advisory; admin decision is final.
    credit_score = await calculate_credit_score(db, db_application.agent_id)
    db_application.risk_score = credit_score

    recent_transactions = await _get_agent_transactions_data(db, db_application.agent_id)
    recommended_limit = await auto_loan_limit_calculator(db, db_application.agent_id, credit_score, recent_transactions)
    risk_level = _interpret_score_to_risk_level(credit_score)

    default_fee = Decimal("3.00") if risk_level == "Very Safe" else Decimal("5.00") if risk_level == "Safe" else Decimal("8.00")
    final_amount = Decimal(str(approved_amount)) if approved_amount is not None else min(Decimal(str(db_application.amount)), recommended_limit)
    final_duration = offered_repayment_duration if offered_repayment_duration is not None else db_application.repayment_duration
    if int(final_duration or 0) not in USER_LOAN_PERIODS + AGENT_ONLY_LOAN_PERIODS:
        raise ValueError("Choose a supported loan repayment period.")
    base_fee = Decimal(str(fee_percentage)) if fee_percentage is not None else default_fee
    final_fee = loan_fee_percentage_for_duration(final_duration, base_fee)

    if final_amount <= 0:
        db_application.status = "rejected"
        db_application.rejected_date = datetime.now()
        db_application.reviewed_at = datetime.now()
        db_application.reviewed_by_admin_id = admin_user_id
        db_application.review_note = review_note or "Rejected: approved amount must be positive."
        await db.commit()
        await db.refresh(db_application)
        return db_application

    db_application.status = "approved"
    db_application.approved_amount = min(final_amount, recommended_limit)
    db_application.fee_percentage = final_fee
    db_application.offered_repayment_duration = final_duration
    db_application.approved_date = datetime.now()
    db_application.reviewed_at = datetime.now()
    db_application.reviewed_by_admin_id = admin_user_id
    db_application.review_note = review_note
    await db.commit()
    await db.refresh(db_application)
    return db_application


async def reject_loan_application(
    db: AsyncSession,
    application_id: int,
    admin_user_id: int,
    review_note: str | None = None,
):
    result = await db.execute(select(models.LoanApplication).filter(models.LoanApplication.id == application_id))
    db_application = result.scalars().first()
    if not db_application:
        return None

    db_application.status = "rejected"
    db_application.rejected_date = datetime.now()
    db_application.reviewed_at = datetime.now()
    db_application.reviewed_by_admin_id = admin_user_id
    db_application.review_note = review_note
    await db.commit()
    await db.refresh(db_application)
    return db_application

async def disburse_loan(db: AsyncSession, application_id: int):
    result = await db.execute(
        select(models.LoanApplication).filter(models.LoanApplication.id == application_id).with_for_update()
    )
    db_application = result.scalars().first()
    if not db_application or db_application.status != "approved" or not db_application.approved_amount:
        return None

    existing_loan_result = await db.execute(
        select(models.Loan).where(models.Loan.application_id == db_application.id).with_for_update()
    )
    if existing_loan_result.scalars().first():
        raise ValueError("This loan has already been disbursed.")

    result = await db.execute(select(models.Agent).filter(models.Agent.id == db_application.agent_id))
    agent = result.scalars().first()
    if not agent:
        return None

    result = await db.execute(select(models.User).filter(models.User.id == agent.user_id))
    user = result.scalars().first()
    if not user:
        return None
    if not bool(getattr(user, "is_active", True)) or bool(getattr(user, "is_deleted", False)):
        raise ValueError("This account cannot receive a loan right now.")
    if str(agent.status or "").strip().lower() != "active":
        raise ValueError("Only an active agent can receive an agent loan.")
    if bool(agent.is_borrowing_frozen):
        raise ValueError("Agent borrowing is currently paused by administration.")

    profile_result = await db.execute(
        select(models.AgentProfile).where(models.AgentProfile.user_id == user.id)
    )
    profile = profile_result.scalars().first()
    profile_approved = bool(profile and str(profile.kyc_status or "").strip().lower() == "approved")
    kyc_approved = int(getattr(user, "kyc_tier", 1) or 1) >= 3 and profile_approved
    if not kyc_approved:
        raise ValueError("Complete and pass identity verification before loan disbursement.")
    recent_volume = await _get_recent_loan_transaction_volume(db, user.id)
    if recent_volume <= LOAN_ELIGIBILITY_MINIMUM_VOLUME:
        raise ValueError(
            "The user needs more than GHS 500.00 in eligible activity during the last 30 days."
        )

    wallet_result = await db.execute(
        select(models.Wallet).where(models.Wallet.user_id == user.id).with_for_update()
    )
    wallet = wallet_result.scalars().first()
    if wallet is None or wallet.is_frozen:
        raise ValueError("The user's wallet is unavailable for loan disbursement.")

    active_loan = await get_open_loan_for_user(db, user.id, agent.id, with_for_update=True)
    if active_loan:
        raise ValueError("The user already has an active loan.")
    if db_application.user_id is None:
        db_application.user_id = user.id

    offered_duration = int(db_application.offered_repayment_duration or db_application.repayment_duration or 0)
    if offered_duration <= 0:
        raise ValueError("The approved repayment period is invalid.")
    repayment_due_date = datetime.now(timezone.utc) + timedelta(days=offered_duration)
    loan_principal = _money(db_application.approved_amount)
    if loan_principal <= 0 or loan_principal > SELF_SERVICE_LOAN_MAX_AMOUNT:
        raise ValueError(
            f"Approved loan principal must be between GHS 0.01 and GHS {SELF_SERVICE_LOAN_MAX_AMOUNT:,.2f}."
        )
    loan_fee_percentage = Decimal(str(db_application.fee_percentage or "0.00"))
    loan_fee_amount = _money(loan_principal * (loan_fee_percentage / Decimal("100.00")))
    total_outstanding = _money(loan_principal + loan_fee_amount)
    funding_allocations = await _reserve_loan_funding_from_revenue(db, loan_principal)

    db_loan = models.Loan(
        user_id=user.id,
        agent_id=agent.id,
        application_id=db_application.id,
        amount=loan_principal,
        repayment_duration=offered_duration,
        base_fee_percentage=loan_fee_percentage,
        base_fee_amount=loan_fee_amount,
        late_fee_percentage=LATE_LOAN_FEE_PERCENTAGE,
        late_fee_amount=Decimal("0.00"),
        outstanding_balance=total_outstanding,
        repayment_due_date=repayment_due_date,
        status="active",
    )
    db.add(db_loan)
    await db.flush()

    ledger_service = LedgerService(db)
    transaction_engine = TransactionEngine(db, ledger_service)
    await transaction_engine.process_transaction(
        user_id=user.id,
        transaction_type=TransactionType.LOAN_DISBURSE,
        amount=loan_principal,
        agent_id=agent.id,
        metadata={
            "loan_id": db_loan.id,
            "application_id": db_application.id,
            "fee_percentage": str(loan_fee_percentage),
            "base_fee_amount": str(loan_fee_amount),
            "wallet_loan_balance_increase": str(total_outstanding),
            "repayment_due_date": repayment_due_date.isoformat(),
            "repayment_duration": offered_duration,
            "loan_funding_required": True,
            "loan_funding_reserve_amount": str(loan_principal),
            "loan_funding_revenue_allocations": funding_allocations,
            "idempotency_key": f"admin-loan-disburse:{db_application.id}",
        },
    )

    db_application.status = "disbursed"
    db.add(db_application)
    await sync_wallet_loan_balance(
        db,
        user.id,
        wallet=wallet,
        active_agent_id=agent.id,
    )
    await db.commit()
    await db.refresh(db_application)
    await db.refresh(db_loan)
    return db_loan


async def repay_loan(db: AsyncSession, loan_id: int, repayment_amount: float):
    result = await db.execute(select(models.Loan).filter(models.Loan.id == loan_id))
    db_loan = result.scalars().first()
    if not db_loan:
        return None

    owner_user_id = db_loan.user_id
    if owner_user_id is None and db_loan.agent_id:
        result = await db.execute(select(models.Agent).filter(models.Agent.id == db_loan.agent_id))
        agent = result.scalars().first()
        owner_user_id = agent.user_id if agent else None
    if owner_user_id is None:
        return None

    return await repay_loan_for_user(
        db,
        owner_user_id,
        loan_id,
        repayment_amount,
        trigger="manual",
    )


async def calculate_risk_score(db: AsyncSession, agent_id: int, application: LoanApplicationCreate | None = None) -> int:
    return await calculate_credit_score(db, agent_id)


async def get_max_eligible_loan(db: AsyncSession, risk_score: int) -> Decimal:
    max_limit = Decimal(str(settings.MAX_LOAN_AMOUNT_PER_AGENT))
    if risk_score >= 85:
        return max_limit
    if risk_score >= 70:
        return max_limit * Decimal("0.75")
    if risk_score >= 55:
        return max_limit * Decimal("0.5")
    return max_limit * Decimal("0.25")

async def get_agent_loan_applications(db: AsyncSession, agent_id: int):
    result = await db.execute(select(models.LoanApplication).filter(models.LoanApplication.agent_id == agent_id))
    return result.scalars().all()

async def get_agent_loans(db: AsyncSession, agent_id: int):
    result = await db.execute(select(models.Loan).filter(models.Loan.agent_id == agent_id))
    return result.scalars().all()

async def get_loan_overview(db: AsyncSession) -> LoanOverviewResponse:
    total_active_loans = (
        await db.execute(
            select(func.count(models.Loan.id)).filter(models.Loan.status.in_(OPEN_LOAN_STATUSES))
        )
    ).scalar_one()
    total_exposure = (
        await db.execute(
            select(func.sum(models.Loan.outstanding_balance)).filter(models.Loan.status.in_(OPEN_LOAN_STATUSES))
        )
    ).scalar_one()
    
    if total_exposure is None:
        total_exposure = Decimal("0.00")

    # Placeholder for default risk % and repayment rate - these would require more complex logic and data
    default_risk_percentage = 0.0 # To be calculated based on historical defaults
    repayment_rate = 0.0 # To be calculated based on historical repayment vs. disbursed

    return schemas.LoanOverviewResponse(
        total_active_loans=total_active_loans,
        total_exposure=total_exposure,
        default_risk_percentage=default_risk_percentage,
        repayment_rate=repayment_rate
    )

async def get_agent_credit_profile(db: AsyncSession, agent_id: int) -> AgentCreditProfileResponse:
    result = await db.execute(select(models.Agent).filter(models.Agent.id == agent_id))
    agent = result.scalars().first()
    if not agent:
        return None

    result = await db.execute(select(models.User).filter(models.User.id == agent.user_id))
    user = result.scalars().first()
    
    # Calculate credit score (re-use existing logic or refine)
    # For now, let's assume a dummy risk score (e.g., from a recent application if available)
    result = await db.execute(select(models.LoanApplication).filter(
        models.LoanApplication.agent_id == agent.id
    ).order_by(models.LoanApplication.application_date.desc()))
    latest_application = result.scalars().first()
    
    credit_score = latest_application.risk_score if latest_application else None
    if credit_score is None:
        # If no applications, provide a default or calculate a basic one
        credit_score = await calculate_credit_score(db, agent.id) # Use the new comprehensive score

    # max_eligible_loan calculation now uses the auto_loan_limit_calculator directly
    recent_transactions = await _get_agent_transactions_data(db, agent.id)
    max_eligible_loan = await auto_loan_limit_calculator(db, agent.id, credit_score, recent_transactions)

    result = await db.execute(select(models.Loan).filter(
        models.Loan.agent_id == agent.id,
        models.Loan.status.in_(OPEN_LOAN_STATUSES)
    ))
    current_loan = result.scalars().first()

    current_loan_id = current_loan.id if current_loan else None
    current_loan_amount = current_loan.amount if current_loan else None
    current_loan_outstanding_balance = current_loan.outstanding_balance if current_loan else None

    repayment_progress_percentage = None
    total_loan_with_fees = 0.0
    if current_loan and current_loan.amount > 0:
        total_loan_with_fees = _loan_total_due_amount(current_loan)

        if total_loan_with_fees > 0:
            repayment_progress_percentage = ((total_loan_with_fees - current_loan.outstanding_balance) / total_loan_with_fees) * 100
            repayment_progress_percentage = max(0, min(100, repayment_progress_percentage)) # Ensure it's between 0 and 100
    
    # Placeholder for risk flags
    risk_flags = []
    # Ensure current_loan is not None before accessing its attributes
    if current_loan and current_loan.repayment_due_date < datetime.now() and current_loan.status in OPEN_LOAN_STATUSES:
        risk_flags.append("loan_overdue")
    if agent.is_borrowing_frozen:
        risk_flags.append("borrowing_frozen")
    # Ensure user is not None before accessing its attributes
    if user and user.email and user.email.endswith("example.com"): # Example: email domain based flag (check if user exists)
        risk_flags.append("suspicious_email_domain")
    
    # Also check risk events
    result = await db.execute(select(models.AgentRiskProfile).filter(models.AgentRiskProfile.agent_id == agent.id))
    agent_risk_profile = result.scalars().first()
    if agent_risk_profile:
        risk_flags.append(f"Risk Level: {agent_risk_profile.risk_level}")


    return AgentCreditProfileResponse(
        agent_id=agent.id,
        user_id=agent.user_id,
        full_name=user.full_name if user else "N/A",
        email=user.email if user else "N/A",
        credit_score=credit_score,
        max_eligible_loan_amount=max_eligible_loan,
        current_loan_id=current_loan_id,
        current_loan_amount=current_loan_amount,
        current_loan_outstanding_balance=current_loan_outstanding_balance,
        repayment_progress_percentage=repayment_progress_percentage,
        risk_flags=risk_flags
    )
