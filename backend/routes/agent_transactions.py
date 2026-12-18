from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, or_, select
from typing import Optional, List
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pydantic import BaseModel

from backend.database import get_db
from backend.models import User, Agent, Wallet, Transaction, Loan, UserNotification, Account, LedgerEntry
from backend.schemas.transaction import TransactionResponse
from backend.schemas.agent import AgentCashDepositRequest, AgentCashWithdrawalRequest
from backend.schemas.admin import WalletPayoutRequest
from backend.dependencies.auth import get_current_user
from backend.routes.wallet import _transaction_counterparty_names, _tx_to_dict
from backend.services.ledger_service import LedgerService, get_ledger_service
from backend.services.transaction_engine import TransactionEngine, get_transaction_engine
from backend.services.commission_service import record_commission
from backend.services import loan_service
from backend.core.config import settings
from backend.core.transaction_types import TransactionType
from backend.core.fees import WITHDRAWAL_FEE_RATE
from utils.network import normalize_ghana_number

router = APIRouter(
    prefix="/agent-transactions",
    tags=["Agent Transactions"]
)
async def _repay_agent_loan_from_commission(
    *,
    db: AsyncSession,
    agent: Agent,
    customer_user_id: int,
    commission_earned: Decimal,
    currency: str,
    transaction: Transaction,
    transaction_engine: TransactionEngine,
    source: str,
) -> None:
    """Apply the configured commission deduction after a successful transaction."""
    if commission_earned <= 0:
        return

    result = await db.execute(
        select(Loan)
        .filter(
            Loan.agent_id == agent.id,
            Loan.status.in_(loan_service.OPEN_LOAN_STATUSES),
            Loan.outstanding_balance > 0,
        )
        .with_for_update()
    )
    active_loan = result.scalars().first()
    if not active_loan:
        return

    repayment = (
        commission_earned * Decimal(str(settings.LOAN_REPAYMENT_PERCENTAGE))
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    repayment = min(repayment, Decimal(str(active_loan.outstanding_balance or 0)))
    if repayment <= 0:
        return

    active_loan.outstanding_balance = Decimal(str(active_loan.outstanding_balance or 0)) - repayment
    if active_loan.outstanding_balance <= 0:
        active_loan.outstanding_balance = Decimal("0.00")
        active_loan.status = "repaid"
        active_loan.repayment_date = datetime.now(timezone.utc)
    elif active_loan.repayment_due_date:
        due_date = active_loan.repayment_due_date
        if due_date.tzinfo is None:
            due_date = due_date.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) > due_date:
            active_loan.status = "overdue"

    agent.commission_balance = Decimal(str(agent.commission_balance or 0)) - repayment
    db.add_all([active_loan, agent])
    await loan_service.sync_wallet_loan_balance(db, agent.user_id, active_agent_id=agent.id)
    await record_commission(
        db,
        agent_id=agent.id,
        user_id=customer_user_id,
        amount=-repayment,
        currency=currency,
        commission_type="LOAN_REPAYMENT_OFFSET",
        status="offset",
        transaction=transaction,
        metadata={"source": source},
    )
    await transaction_engine.ledger_service.create_journal_entry(
        description=f"Automatic loan repayment from commission (agent {agent.id})",
        ledger_entries_data=[
            {"account_name": "Commissions Payable (Liability)", "debit": repayment},
            {"account_name": "Loan Principal (Asset)", "credit": repayment},
        ],
        transaction=transaction,
    )
    await db.commit()

RECOVERABLE_AGENT_STATUSES = {"pending", "failed"}
RECOVERABLE_AGENT_TYPES = {TransactionType.AGENT_DEPOSIT, TransactionType.AGENT_WITHDRAWAL}


class AgentWalletStructureResponse(BaseModel):
    agent_id: int
    agent_float_balance: float
    agent_commission_balance: float
    agent_transaction_count: int


def _parse_metadata_json(raw_metadata: Optional[str]) -> dict:
    if not raw_metadata:
        return {}
    try:
        parsed = json.loads(raw_metadata)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _normalize_transaction_for_response(tx: Transaction) -> Transaction:
    """
    Normalizes nullable legacy fields so response-model validation remains stable.
    """
    if tx.commission_earned is None:
        tx.commission_earned = 0.0
    return tx


def _normalize_transactions_for_response(rows: List[Transaction]) -> List[Transaction]:
    return [_normalize_transaction_for_response(tx) for tx in rows]


async def _resolve_customer_user_id(
    db: AsyncSession,
    user_id: Optional[int],
    customer_email: Optional[str],
    customer_phone: Optional[str],
) -> int:
    if user_id:
        result = await db.execute(select(User).filter(User.id == user_id))
        user = result.scalars().first()
        if not user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found.")
        return user.id

    if customer_email:
        normalized_email = str(customer_email).strip().lower()
        result = await db.execute(select(User).filter(func.lower(User.email) == normalized_email))
        user = result.scalars().first()
        if user:
            return user.id

    if customer_phone:
        normalized_phone = normalize_ghana_number(str(customer_phone).strip())
        phone_candidates = {normalized_phone}
        digits_only = "".join(ch for ch in normalized_phone if ch.isdigit())

        # Accept local, 233, and +233 variants for resilient customer matching.
        if digits_only:
            if digits_only.startswith("0") and len(digits_only) >= 10:
                intl = digits_only[1:]
                phone_candidates.add(f"233{intl}")
                phone_candidates.add(f"+233{intl}")
            elif digits_only.startswith("233") and len(digits_only) >= 12:
                local = f"0{digits_only[3:]}"
                phone_candidates.add(local)
                phone_candidates.add(f"+{digits_only}")

        sanitized_candidates = [candidate for candidate in phone_candidates if candidate]
        result = await db.execute(
            select(User).filter(
                or_(
                    User.phone_number.in_(sanitized_candidates),
                    User.momo_number.in_(sanitized_candidates),
                )
            )
        )
        user = result.scalars().first()
        if user:
            return user.id

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Provide a valid customer identifier (user_id, customer_email, or customer_phone).",
    )

async def get_current_active_agent(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
) -> Agent:
    result = await db.execute(select(Agent).filter(Agent.user_id == current_user.id))
    agent = result.scalars().first()

    if not agent:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not registered as an agent"
        )

    if agent.status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Agent account is not active"
        )
    return agent


@router.post("/me/commission-to-wallet")
async def move_agent_commission_to_wallet(
    request: WalletPayoutRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Move earned agent commissions into the agent's own GHS wallet atomically."""
    amount = Decimal(str(request.amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Enter an amount greater than GHS 0.00.")

    try:
        existing_result = await db.execute(
            select(Transaction).where(Transaction.idempotency_key == request.idempotency_key)
        )
        existing = existing_result.scalars().first()
        if existing:
            if existing.user_id != current_user.id or existing.type != "AGENT_COMMISSION_TO_WALLET":
                raise HTTPException(status_code=409, detail="This request reference was already used.")
            if Decimal(str(existing.amount or 0)).quantize(Decimal("0.01")) != amount:
                raise HTTPException(status_code=409, detail="This request reference belongs to a different amount.")
            wallet_result = await db.execute(select(Wallet).where(Wallet.id == existing.wallet_id))
            wallet = wallet_result.scalars().first()
            return {
                "status": "completed", "amount": float(existing.amount),
                "wallet_balance": float(wallet.balance if wallet else 0),
                "reference": f"TRX-{existing.id}", "duplicate": True,
            }

        agent_result = await db.execute(
            select(Agent).where(Agent.user_id == current_user.id).with_for_update()
        )
        agent = agent_result.scalars().first()
        if not agent or str(agent.status or "").lower() != "active":
            raise HTTPException(status_code=403, detail="An active agent account is required.")

        wallet_result = await db.execute(
            select(Wallet).where(
                Wallet.user_id == current_user.id,
                Wallet.currency == "GHS",
                or_(Wallet.is_deleted.is_(False), Wallet.is_deleted.is_(None)),
            ).with_for_update()
        )
        wallet = wallet_result.scalars().first()
        if not wallet:
            raise HTTPException(status_code=404, detail="Your GHS wallet is not available. Contact support.")
        if wallet.is_frozen:
            raise HTTPException(status_code=403, detail="Your wallet is temporarily restricted.")

        commission = Decimal(str(agent.commission_balance or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if amount > commission:
            raise HTTPException(status_code=400, detail=f"Available commission is GHS {commission:,.2f}.")

        transaction = Transaction(
            user_id=current_user.id, wallet_id=wallet.id, agent_id=agent.id,
            type="AGENT_COMMISSION_TO_WALLET", entry_type="credit", amount=amount,
            currency="GHS", status="completed", provider="internal_ledger",
            idempotency_key=request.idempotency_key,
            metadata_json=json.dumps({"source": "agent_commission", "destination": "agent_wallet"}),
        )
        db.add(transaction)
        await db.flush()

        agent.commission_balance = commission - amount
        wallet.balance = Decimal(str(wallet.balance or 0)) + amount
        db.add_all([agent, wallet])

        # Commission accruals in legacy flows used either payable account name.
        # Debit both in proportion to their outstanding credit-normal balances.
        payable_names = ("Commissions Payable (Liability)", "Accounts Payable (Agent Commission)")
        account_result = await db.execute(select(Account).where(Account.name.in_(payable_names)).with_for_update())
        payable_accounts = account_result.scalars().all()
        journal_lines = []
        remaining = amount
        for account in payable_accounts:
            totals = await db.execute(
                select(
                    func.coalesce(func.sum(LedgerEntry.credit), 0),
                    func.coalesce(func.sum(LedgerEntry.debit), 0),
                ).where(LedgerEntry.account_id == account.id)
            )
            credits, debits = totals.one()
            available = max(Decimal("0.00"), Decimal(str(credits or 0)) - Decimal(str(debits or 0)))
            debit = min(remaining, available).quantize(Decimal("0.01"))
            if debit > 0:
                journal_lines.append({"account_name": account.name, "debit": debit})
                remaining -= debit
            if remaining <= 0:
                break
        # Some historical commission credits were stored only on Agent rows.
        # Keep the transfer auditable while the operational commission balance
        # remains the authoritative per-agent available amount.
        if remaining > 0:
            journal_lines.append({"account_name": "Commissions Payable (Liability)", "debit": remaining})
        journal_lines.append({"account_name": "Customer Wallets (Liability)", "credit": amount})
        await LedgerService(db).create_journal_entry(
            description=f"Agent commission transferred to wallet (agent {agent.id})",
            ledger_entries_data=journal_lines,
            transaction=transaction,
            auto_commit=False,
        )
        db.add(UserNotification(
            user_id=current_user.id, transaction_id=transaction.id,
            notification_type="commission", title="Commission transferred",
            message=f"GHS {amount:,.2f} in agent commission was added to your wallet. Reference: TRX-{transaction.id}.",
            dedupe_key=f"transaction:{transaction.id}:commission-wallet:{current_user.id}",
        ))
        await db.commit()
        return {
            "status": "completed", "amount": float(amount),
            "wallet_balance": float(wallet.balance),
            "commission_balance": float(agent.commission_balance),
            "reference": f"TRX-{transaction.id}", "duplicate": False,
        }
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=503, detail="Could not transfer commission right now. Your balances were not changed; please try again.")

@router.post("/cash-deposit", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def agent_cash_deposit(
    request: AgentCashDepositRequest,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_active_agent),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    if request.amount <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Amount must be positive.")

    gross_amount = round(float(request.amount), 2)
    topup_fee_rate = float(getattr(request, "topup_fee_rate", 0.0) or 0.0)
    topup_fee = round(gross_amount * topup_fee_rate, 2)
    credited_amount = round(gross_amount - topup_fee, 2)
    if credited_amount <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Top-up fee leaves no credit to apply.")

    customer_user_id = await _resolve_customer_user_id(
        db=db,
        user_id=request.user_id,
        customer_email=request.customer_email,
        customer_phone=request.customer_phone,
    )
    result = await db.execute(select(User).filter(User.id == customer_user_id))
    customer_user = result.scalars().first()
    if not customer_user or not customer_user.is_active or not customer_user.is_verified:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer account not found.")

    commission_earned = round(gross_amount * float(agent.commission_rate or 0.0), 2)

    try:
        transaction = await transaction_engine.process_transaction(
            user_id=customer_user_id,
            transaction_type=TransactionType.AGENT_DEPOSIT,
            amount=credited_amount,
            agent_id=agent.id,
            metadata={
                "customer_user_id": customer_user_id,
                "customer_email": request.customer_email,
                "customer_phone": request.customer_phone,
                "gross_amount": gross_amount,
                "topup_fee_rate": topup_fee_rate,
                "topup_fee": topup_fee,
                "net_amount": credited_amount,
                "fee": topup_fee,
                "commission": commission_earned,
                "funding_source": "agent_float",
                "transaction_kind": "user_topup",
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await _repay_agent_loan_from_commission(
        db=db,
        agent=agent,
        customer_user_id=customer_user_id,
        commission_earned=Decimal(str(commission_earned)),
        currency=request.currency,
        transaction=transaction,
        transaction_engine=transaction_engine,
        source="agent_cash_deposit_auto_repayment",
    )

    return transaction

@router.post("/cash-withdrawal", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def agent_cash_withdrawal(
    request: AgentCashWithdrawalRequest,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_active_agent),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine)
):
    if request.amount <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Amount must be positive.")

    customer_user_id = await _resolve_customer_user_id(
        db=db,
        user_id=request.user_id,
        customer_email=request.customer_email,
        customer_phone=request.customer_phone,
    )

    # 1. Calculate Commission
    commission_earned = (
        Decimal(str(request.amount)) * Decimal(str(agent.commission_rate or 0))
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    
    # Process the withdrawal first so failed withdrawals do not trigger repayment.
    # Withdrawal Fee logic:
    # Usually customer pays a fee.
    # e.g., Request 100. Fee 2. Wallet deducted 102. Agent gives 100.
    # Metadata "fee" is handled by engine.
    withdrawal_fee = (
        Decimal(str(request.amount)) * WITHDRAWAL_FEE_RATE
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    
    try:
        transaction = await transaction_engine.process_transaction(
            user_id=customer_user_id,
            transaction_type=TransactionType.AGENT_WITHDRAWAL,
            amount=request.amount,
            agent_id=agent.id,
            metadata={
                "commission": float(commission_earned),
                "fee": float(withdrawal_fee),
                "pin_verified": True,
                "customer_email": request.customer_email,
                "customer_phone": request.customer_phone,
            }
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await _repay_agent_loan_from_commission(
        db=db,
        agent=agent,
        customer_user_id=customer_user_id,
        commission_earned=commission_earned,
        currency=request.currency,
        transaction=transaction,
        transaction_engine=transaction_engine,
        source="agent_cash_withdrawal_auto_repayment",
    )

    return transaction


@router.get("/me/wallet-structure", response_model=AgentWalletStructureResponse, status_code=status.HTTP_200_OK)
async def get_agent_wallet_structure(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_active_agent),
):
    result = await db.execute(select(Transaction).filter(Transaction.agent_id == agent.id))
    tx_count = len(result.scalars().all())
    return AgentWalletStructureResponse(
        agent_id=agent.id,
        agent_float_balance=agent.float_balance,
        agent_commission_balance=agent.commission_balance,
        agent_transaction_count=tx_count,
    )


@router.get("/me/history", response_model=List[dict], status_code=status.HTTP_200_OK)
async def get_agent_transaction_history(
    before_id: int | None = Query(None, ge=1),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    agent: Agent = Depends(get_current_active_agent),
):
    query = select(Transaction).filter(Transaction.agent_id == agent.id)
    if before_id is not None:
        query = query.filter(Transaction.id < before_id)
    result = await db.execute(query.order_by(Transaction.id.desc()).limit(limit))
    transactions = result.scalars().all()
    counterparties = await _transaction_counterparty_names(db, transactions, current_user)
    return [
        _tx_to_dict(
            transaction,
            current_user,
            sender_name=counterparties.get(int(transaction.id), ("", "", "", ""))[0],
            receiver_name=counterparties.get(int(transaction.id), ("", "", "", ""))[1],
            sender_number=counterparties.get(int(transaction.id), ("", "", "", ""))[2],
            receiver_number=counterparties.get(int(transaction.id), ("", "", "", ""))[3],
        )
        for transaction in transactions
    ]


@router.get("/me/recovery-candidates", response_model=List[TransactionResponse], status_code=status.HTTP_200_OK)
async def get_agent_recovery_candidates(
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_active_agent),
):
    """
    Lists agent-owned cash transactions that are eligible for recovery.
    """
    result = await db.execute(
        select(Transaction)
        .filter(
            Transaction.agent_id == agent.id,
            Transaction.type.in_(tuple(RECOVERABLE_AGENT_TYPES)),
            func.lower(Transaction.status).in_(tuple(RECOVERABLE_AGENT_STATUSES)),
        )
        .order_by(Transaction.timestamp.desc())
    )
    return _normalize_transactions_for_response(result.scalars().all())


@router.post("/me/recover/{transaction_id}", response_model=TransactionResponse, status_code=status.HTTP_200_OK)
async def recover_agent_transaction(
    transaction_id: int,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_active_agent),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    """
    Recovers a failed/pending agent cash transaction.
    - pending/failed: replays a fresh transaction with original payload, preserving
      validation/limits, then marks original as recovered.
    """
    result = await db.execute(
        select(Transaction).filter(
            Transaction.id == transaction_id,
            Transaction.agent_id == agent.id,
        )
    )
    source_tx = result.scalars().first()

    if not source_tx:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent transaction not found.")

    if source_tx.type not in RECOVERABLE_AGENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only agent cash deposit/withdrawal transactions can be recovered.",
        )

    source_metadata = _parse_metadata_json(source_tx.metadata_json)

    # Idempotent recovery: return previously created recovery transaction when available.
    existing_recovery_id = source_metadata.get("recovery_created_transaction_id")
    if existing_recovery_id:
        try:
            recovery_id = int(existing_recovery_id)
        except (TypeError, ValueError):
            recovery_id = 0
        if recovery_id > 0:
            existing_result = await db.execute(
                select(Transaction).filter(
                    Transaction.id == recovery_id,
                    Transaction.agent_id == agent.id,
                )
            )
            existing_recovery = existing_result.scalars().first()
            if existing_recovery:
                return _normalize_transaction_for_response(existing_recovery)

    status_normalized = str(source_tx.status or "").strip().lower()
    if status_normalized not in RECOVERABLE_AGENT_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Transaction cannot be recovered from status '{source_tx.status}'.",
        )

    # Replay as a new transaction (for both pending and failed source statuses).
    replay_metadata = dict(source_metadata)
    replay_metadata["pin_verified"] = bool(replay_metadata.get("pin_verified", True))
    replay_metadata["recovered_from_transaction_id"] = source_tx.id
    replay_metadata["recovery_attempted_at"] = datetime.now(timezone.utc).isoformat()

    try:
        recovered_tx = await transaction_engine.process_transaction(
            user_id=source_tx.user_id,
            transaction_type=source_tx.type,
            amount=float(source_tx.amount),
            agent_id=source_tx.agent_id,
            metadata=replay_metadata,
        )
    except ValueError as exc:
        # Preserve failure metadata for future debugging/retry.
        source_metadata["last_recovery_error"] = str(exc)
        source_metadata["last_recovery_attempt_at"] = datetime.now(timezone.utc).isoformat()
        source_tx.metadata_json = json.dumps(source_metadata)
        db.add(source_tx)
        await db.commit()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    source_metadata["recovery_created_transaction_id"] = recovered_tx.id
    source_metadata["recovered_at"] = datetime.now(timezone.utc).isoformat()
    source_tx.status = "recovered"
    source_tx.metadata_json = json.dumps(source_metadata)
    db.add(source_tx)
    await db.commit()

    return _normalize_transaction_for_response(recovered_tx)
