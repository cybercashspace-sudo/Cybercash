from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, or_, select
from typing import Optional, List
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pydantic import BaseModel, Field, SecretStr
from decimal import InvalidOperation
import hashlib
import hmac
import re

from backend.database import get_db
from backend.models import User, Agent, Wallet, Transaction, Loan, UserNotification, Account, LedgerEntry, AgentCheckerOrder
from backend.schemas.transaction import TransactionResponse
from backend.schemas.agent import AgentCashDepositRequest, AgentCashWithdrawalRequest
from backend.schemas.admin import WalletPayoutRequest
from backend.dependencies.auth import get_current_user
from backend.routes.wallet import _transaction_counterparty_names, _tx_to_dict
from backend.services.ledger_service import LedgerService, get_ledger_service
from backend.services.transaction_engine import TransactionEngine, get_transaction_engine
from backend.services.commission_service import record_commission
from backend.services import loan_service
from backend.services.idata_service import IDataApiError, IDataService
from backend.services.idata_wallet_orders import (
    complete_provider_product,
    money as _idata_money,
    notify_order,
    reserve_order,
    reverse_airtime_charge,
)
from backend.core.config import settings
from backend.core.transaction_types import TransactionType
from backend.core.fees import WITHDRAWAL_FEE_RATE
from utils.network import normalize_ghana_number

router = APIRouter(
    prefix="/agent-transactions",
    tags=["Agent Transactions"]
)
idata_service = IDataService()


class AFARegistrationRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    phone_number: str = Field(..., min_length=6, max_length=20)
    town: str = Field(..., min_length=2, max_length=80)
    occupation: str = Field(..., min_length=2, max_length=80)
    id_type: str = Field(..., min_length=2, max_length=40)
    idnumber: SecretStr = Field(..., min_length=4, max_length=80)
    client_reference: str | None = Field(default=None, min_length=8, max_length=100)


class CheckerOrderRequest(BaseModel):
    exam: str = Field(..., min_length=4, max_length=8)
    phone: str | None = Field(default=None, max_length=20)
    client_reference: str = Field(..., min_length=8, max_length=100)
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


def _idata_local_key(kind: str, user_id: int, reference: str) -> str:
    digest = hashlib.sha256(f"idata:{kind}:{int(user_id)}:{reference}".encode("utf-8")).hexdigest()
    return f"idata-{kind}:{digest}"


def _validate_client_reference(value: str) -> str:
    reference = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{8,100}", reference):
        raise HTTPException(status_code=400, detail="Invalid order reference. Please try again.")
    return reference


def _idata_user_error(exc: IDataApiError, product: str) -> HTTPException:
    code = str(exc.provider_code or "").lower()
    messages = {
        "low_balance": "The provider service is temporarily out of funds. Your Cyber Cash balance was not charged.",
        "invalid_exam": "Choose BECE or WASSCE and try again.",
        "invalid_phone": "Check the phone number and try again.",
        "out_of_stock": "This checker is out of stock. Nothing was charged.",
        "request_in_progress": "The service is busy. Wait a few seconds and retry the same request.",
        "api_paused": "This service is temporarily paused. Please try again later.",
        "invalid_request": "Check the submitted details and try again.",
    }
    fallback = f"We couldn't submit the {product} request. Please check the details and try again."
    status_code = 400 if code in {"invalid_exam", "invalid_phone", "invalid_request"} else (
        409 if code == "out_of_stock" else (
            503 if code == "api_paused" or exc.outcome_unknown or exc.status_code in {408, 425, 429, 500, 502, 503, 504} else 424
        )
    )
    return HTTPException(status_code=status_code, detail=messages.get(code, fallback))


@router.post("/afa-registration")
async def submit_afa_registration(
    request: AFARegistrationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    agent: Agent = Depends(get_current_active_agent),
):
    """Submit AFA registration; identity fields are sent upstream but never stored."""
    try:
        if not idata_service.is_configured():
            raise HTTPException(status_code=503, detail="MTN AFA registration is temporarily unavailable.")
        reference = _validate_client_reference(request.client_reference or uuid.uuid4().hex)
        phone = normalize_ghana_number(request.phone_number)
        if not phone or len(phone) != 10 or not phone.isdigit():
            raise HTTPException(status_code=400, detail="Enter a valid 10-digit Ghana phone number.")
        price = _idata_money(getattr(settings, "IDATA_AFA_PRICE_GHS", 5.0))
        fingerprint_payload = json.dumps({
            "full_name": request.full_name.strip(), "phone_number": phone,
            "town": request.town.strip(), "occupation": request.occupation.strip(),
            "id_type": request.id_type.strip(), "idnumber": request.idnumber.get_secret_value().strip(),
        }, sort_keys=True, ensure_ascii=False).encode("utf-8")
        fingerprint_key = str(settings.SECRET_KEY or settings.IDATA_API_KEY or "").encode("utf-8")
        request_fingerprint = hmac.new(fingerprint_key, fingerprint_payload, hashlib.sha256).hexdigest()
        transaction, duplicate = await reserve_order(
            db,
            user=current_user,
            agent=agent,
            amount=price,
            transaction_type="AFA_REGISTRATION",
            idempotency_key=_idata_local_key("afa", current_user.id, reference),
            metadata={"product": "afa", "client_reference": reference, "request_fingerprint": request_fingerprint},
        )
        metadata = json.loads(transaction.metadata_json or "{}")
        if duplicate:
            if transaction.status == "completed":
                return {
                    "status": "success", "type": "AFA",
                    "order_id": metadata.get("provider_reference") or transaction.provider_reference or transaction.id,
                    "amount": float(transaction.amount), "duplicate": True,
                    "full_name": request.full_name, "phone_number": phone,
                }
            # The AFA endpoint has no documented idempotency field. Never issue a
            # second provider POST while the original result is uncertain.
            return {
                "status": "processing", "type": "AFA", "order_id": transaction.id,
                "amount": float(transaction.amount), "duplicate": True,
                "message": "The registration is being checked. Please check recent activity before retrying.",
            }

        try:
            receipt = await idata_service.afa_order(fields={
                "full_name": request.full_name,
                "phone_number": phone,
                "town": request.town,
                "occupation": request.occupation,
                "id_type": request.id_type,
                "idnumber": request.idnumber.get_secret_value().strip(),
            })
        except IDataApiError as exc:
            if exc.outcome_unknown:
                metadata["provider_check_pending"] = True
                transaction.metadata_json = json.dumps(metadata)
                await db.commit()
                return {
                    "status": "processing", "type": "AFA", "order_id": transaction.id,
                    "amount": float(transaction.amount),
                    "message": "We are confirming the registration. Check recent activity before retrying.",
                }
            await reverse_airtime_charge(db, transaction=transaction, ledger=LedgerService(db))
            await db.commit()
            raise _idata_user_error(exc, "AFA registration") from exc

        order_id = str(receipt.get("order_id") or "").strip()
        if not order_id:
            metadata["provider_check_pending"] = True
            transaction.metadata_json = json.dumps(metadata)
            await db.commit()
            return {"status": "processing", "type": "AFA", "order_id": transaction.id, "amount": float(transaction.amount)}
        try:
            provider_amount = _idata_money(receipt.get("amount", transaction.amount))
            if provider_amount != _idata_money(transaction.amount):
                from backend.services.idata_wallet_orders import adjust_reserved_amount
                await adjust_reserved_amount(db, transaction=transaction, final_amount=provider_amount)
            await complete_provider_product(
                db, transaction=transaction, ledger=LedgerService(db),
                provider_reference=order_id, provider_charge=provider_amount,
            )
        except ValueError:
            metadata["provider_check_pending"] = True
            transaction.metadata_json = json.dumps(metadata)
            await db.commit()
            return {"status": "processing", "type": "AFA", "order_id": order_id, "amount": float(transaction.amount)}
        metadata = json.loads(transaction.metadata_json or "{}")
        metadata.pop("provider_check_pending", None)
        transaction.metadata_json = json.dumps(metadata)
        await notify_order(
            db, transaction, title="AFA registration submitted",
            message=f"Your MTN AFA registration was submitted. Reference: {order_id}.",
            suffix="accepted", notification_type="afa",
        )
        await db.commit()
        return {
            "status": "success", "type": "AFA", "order_id": order_id,
            "amount": float(transaction.amount), "full_name": str(receipt.get("full_name") or request.full_name)[:120],
            "phone_number": str(receipt.get("phone_number") or phone)[:20],
        }
    except HTTPException:
        await db.rollback()
        raise
    except ValueError as exc:
        await db.rollback()
        code = 402 if "balance" in str(exc).lower() else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    finally:
        await db.close()


@router.get("/checker-info")
async def get_checker_info(
    _agent: Agent = Depends(get_current_active_agent),
):
    if not idata_service.is_configured():
        raise HTTPException(status_code=503, detail="Live checker prices are temporarily unavailable.")
    try:
        data = await idata_service.checker_info()
    except IDataApiError as exc:
        raise HTTPException(status_code=503, detail="Live checker prices are temporarily unavailable. Please refresh shortly.") from exc
    exams = []
    for item in data.get("exams", []):
        if not isinstance(item, dict):
            continue
        exam = str(item.get("exam") or "").strip().lower()
        if exam not in {"bece", "wassce"}:
            continue
        try:
            price = float(item.get("price") or 0)
        except (TypeError, ValueError):
            continue
        exams.append({
            "exam": exam,
            "name": "BECE" if exam == "bece" else "WASSCE",
            "price": max(0.0, price),
            "in_stock": item.get("in_stock") is True or str(item.get("in_stock") or "").lower() in {"1", "true", "yes", "available"},
            "website": "https://eresults.waecgh.org/" if exam == "bece" else "https://ghana.waecdirect.org/",
        })
    return {"status": "success", "currency": str(data.get("currency") or "GHS")[:8], "exams": exams}


@router.post("/checker-order")
async def purchase_checker(
    request: CheckerOrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    agent: Agent = Depends(get_current_active_agent),
):
    try:
        if not idata_service.is_configured():
            raise HTTPException(status_code=503, detail="Results checker purchases are temporarily unavailable.")
        exam = str(request.exam or "").strip().lower()
        if exam not in {"bece", "wassce"}:
            raise HTTPException(status_code=400, detail="Choose BECE or WASSCE.")
        reference = _validate_client_reference(request.client_reference)
        phone = normalize_ghana_number(request.phone) if request.phone else ""
        if request.phone and (len(phone) != 10 or not phone.isdigit()):
            raise HTTPException(status_code=400, detail="Enter a valid 10-digit Ghana phone number or leave it blank.")
        info = await idata_service.checker_info()
        offer = next((item for item in info["exams"] if str(item.get("exam") or "").lower() == exam), None)
        if not offer:
            raise HTTPException(status_code=503, detail="Live price for this checker is unavailable. Please refresh.")
        in_stock = offer.get("in_stock") is True or str(offer.get("in_stock") or "").lower() in {"1", "true", "yes", "available"}
        if not in_stock:
            raise HTTPException(status_code=409, detail="This exam is out of stock. Nothing was charged.")
        price = _idata_money(offer.get("price"))
        if price <= 0:
            raise HTTPException(status_code=503, detail="Live price for this checker is unavailable. Please refresh.")
        transaction, duplicate = await reserve_order(
            db,
            user=current_user,
            agent=agent,
            amount=price,
            transaction_type="RESULTS_CHECKER",
            idempotency_key=_idata_local_key("checker", current_user.id, reference),
            metadata={
                "product": "checker", "exam": exam, "client_reference": reference,
                "request_fingerprint": hashlib.sha256(f"{exam}:{phone}".encode("utf-8")).hexdigest(),
            },
        )
        order_row = (await db.execute(
            select(AgentCheckerOrder).where(AgentCheckerOrder.client_reference == reference)
        )).scalars().first()
        if order_row and (order_row.user_id != current_user.id or order_row.agent_id != agent.id):
            raise HTTPException(status_code=409, detail="This order reference belongs to another account.")
        if not order_row:
            order_row = AgentCheckerOrder(
                user_id=current_user.id, agent_id=agent.id,
                client_reference=reference, exam=exam,
            )
            db.add(order_row)
            await db.commit()

        if duplicate and str(transaction.status or "").lower() == "failed":
            raise HTTPException(status_code=409, detail="This purchase was not completed. Start a new request and try again.")
        try:
            receipt = await idata_service.checker_order(exam=exam, phone=phone or None, client_reference=reference)
        except IDataApiError as exc:
            if exc.outcome_unknown:
                metadata = json.loads(transaction.metadata_json or "{}")
                metadata["provider_check_pending"] = True
                transaction.metadata_json = json.dumps(metadata)
                await db.commit()
                return {
                    "status": "processing", "type": "checker", "client_reference": reference,
                    "message": "Purchase is being confirmed. Retry safely with the same request reference.",
                }
            await reverse_airtime_charge(db, transaction=transaction, ledger=LedgerService(db))
            await db.commit()
            raise _idata_user_error(exc, "results checker") from exc

        order_id = str(receipt.get("order_id") or "").strip()
        pin = str(receipt.get("pin") or "").strip()
        serial = str(receipt.get("serial") or "").strip()
        if not order_id or not pin or not serial:
            metadata = json.loads(transaction.metadata_json or "{}")
            metadata.update({"provider_check_pending": True, "provider_order_id": order_id[:80]})
            transaction.metadata_json = json.dumps(metadata)
            if order_id:
                order_row.provider_order_id = order_id[:80]
            await db.commit()
            return {
                "status": "processing", "type": "checker", "order_id": order_id,
                "client_reference": reference,
                "message": "The order was accepted, but credentials are still loading. Retrieve it again shortly.",
            }
        try:
            actual_price = _idata_money(receipt.get("amount", price))
            if actual_price != _idata_money(transaction.amount):
                from backend.services.idata_wallet_orders import adjust_reserved_amount
                await adjust_reserved_amount(db, transaction=transaction, final_amount=actual_price)
            await complete_provider_product(
                db, transaction=transaction, ledger=LedgerService(db),
                provider_reference=order_id, provider_charge=actual_price,
            )
        except ValueError as exc:
            metadata = json.loads(transaction.metadata_json or "{}")
            metadata.update({"provider_check_pending": True, "provider_order_id": order_id[:80]})
            transaction.metadata_json = json.dumps(metadata)
            order_row.provider_order_id = order_id[:80]
            await db.commit()
            return {
                "status": "processing", "type": "checker", "order_id": order_id,
                "client_reference": reference,
                "message": "Order accepted. We are confirming its payment; retrieve it again shortly.",
            }
        order_row.provider_order_id = order_id[:80]
        await notify_order(
            db, transaction, title="Results checker ready",
            message=f"Your {exam.upper()} results checker is ready. Order: {order_id}.",
            suffix="completed", notification_type="results_checker",
        )
        await db.commit()
        website = "https://eresults.waecgh.org/" if exam == "bece" else "https://ghana.waecdirect.org/"
        return {
            "status": "success", "type": "checker", "order_id": order_id,
            "client_reference": reference, "exam": exam.upper(), "pin": pin[:64],
            "serial": serial[:64], "amount": float(transaction.amount), "website": website,
            "duplicate": bool(duplicate),
        }
    except HTTPException:
        await db.rollback()
        raise
    except IDataApiError as exc:
        await db.rollback()
        raise HTTPException(status_code=503, detail="Live checker information is temporarily unavailable.") from exc
    except ValueError as exc:
        await db.rollback()
        code = 402 if "balance" in str(exc).lower() else 400
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    finally:
        await db.close()


@router.get("/checker-order/{order_id}")
async def retrieve_checker(
    order_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    agent: Agent = Depends(get_current_active_agent),
):
    try:
        value = str(order_id or "").strip()
        if not value.isdigit():
            raise HTTPException(status_code=400, detail="Enter a valid checker order number.")
        owned = (await db.execute(
            select(AgentCheckerOrder).where(
                AgentCheckerOrder.provider_order_id == value,
                AgentCheckerOrder.user_id == current_user.id,
                AgentCheckerOrder.agent_id == agent.id,
            )
        )).scalars().first()
        if not owned:
            raise HTTPException(status_code=404, detail="That checker order was not found in your account.")
        result = await idata_service.checker_retrieve(order_id=value)
        pin = str(result.get("pin") or "").strip()
        serial = str(result.get("serial") or "").strip()
        if not pin or not serial:
            raise HTTPException(status_code=503, detail="Checker credentials are temporarily unavailable. Please try again.")
        exam = str(result.get("exam") or owned.exam).lower()
        website = "https://eresults.waecgh.org/" if exam == "bece" else "https://ghana.waecdirect.org/"
        return {
            "status": "success", "type": "checker", "order_id": value,
            "client_reference": owned.client_reference, "exam": exam.upper(),
            "pin": pin[:64], "serial": serial[:64], "amount": result.get("amount"),
            "website": website, "order_status": str(result.get("order_status") or "Completed")[:32],
        }
    except HTTPException:
        raise
    except IDataApiError as exc:
        raise HTTPException(status_code=503, detail="Checker credentials are temporarily unavailable. Please try again.") from exc
    finally:
        await db.close()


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


