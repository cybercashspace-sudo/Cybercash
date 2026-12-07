import json
import logging
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import settings
from backend.database import get_db
from backend.dependencies.auth import get_current_user
from backend.core.transaction_types import TransactionType
from backend.models import JournalEntry, Payment, Transaction, User, Wallet
from backend.services.reconciliation_service import log_wallet_audit
from backend.services.ledger_service import LedgerService
from backend.services.transaction_engine import TransactionEngine


router = APIRouter(prefix="/api/wallet/topup/paystack", tags=["Wallet Top-up"])
alias_router = APIRouter(tags=["Wallet Top-up"])

logger = logging.getLogger(__name__)


class PaystackWalletTopupRequest(BaseModel):
    amount: float = Field(..., gt=0)
    email: str | None = Field(default=None, max_length=255)


def _metadata(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _fallback_email(user: User) -> str:
    email = str(getattr(user, "email", "") or "").strip()
    if "@" in email:
        return email
    domain = str(getattr(settings, "PAYSTACK_FALLBACK_EMAIL_DOMAIN", "cybercash.app") or "cybercash.app").strip()
    return f"user{getattr(user, 'id', 'wallet')}@{domain}"


def _paystack_headers() -> dict[str, str]:
    secret_key = str(getattr(settings, "PAYSTACK_SECRET_KEY", "") or "").strip()
    if not secret_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Paystack is not configured. Set PAYSTACK_SECRET_KEY.",
        )
    return {
        "Authorization": f"Bearer {secret_key}",
        "Content-Type": "application/json",
    }


def _paystack_url(path: str) -> str:
    base_url = str(getattr(settings, "PAYSTACK_BASE_URL", "https://api.paystack.co") or "").rstrip("/")
    return f"{base_url}/{path.strip('/')}"


async def _get_or_create_wallet(db: AsyncSession, user_id: int) -> Wallet:
    result = await db.execute(select(Wallet).filter(Wallet.user_id == user_id).with_for_update())
    wallet = result.scalars().first()
    if wallet:
        return wallet
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Wallet missing. Manual investigation required.",
    )


async def _initialize_paystack_payment(*, user: User, amount: float, email: str, reference: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "email": email,
        "amount": int(round(float(amount) * 100)),
        "currency": "GHS",
        "reference": reference,
        "channels": ["card", "mobile_money"],
        "metadata": {
            "user_id": getattr(user, "id", None),
            "purpose": "wallet_topup",
            "wallet_credit_currency": "GHS",
        },
    }
    callback_url = str(getattr(settings, "PAYSTACK_WALLET_CALLBACK_URL", "") or "").strip()
    if callback_url:
        payload["callback_url"] = callback_url

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            response = await client.post(_paystack_url("/transaction/initialize"), json=payload, headers=_paystack_headers())
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Paystack request timed out.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Unable to reach Paystack.") from exc

    try:
        data = response.json() if response.headers.get("content-type", "").lower().startswith("application/json") else {}
    except ValueError:
        data = {}
    if response.status_code >= 400 or not isinstance(data, dict) or not data.get("status"):
        detail = "Unable to initialize Paystack payment."
        if isinstance(data, dict):
            detail = str(data.get("message") or detail)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail)
    return data


async def _verify_paystack(reference: str) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
            response = await client.get(
                _paystack_url(f"/transaction/verify/{reference}"),
                headers=_paystack_headers(),
            )
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="Paystack verification timed out.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Unable to verify Paystack payment.") from exc

    try:
        data = response.json() if response.headers.get("content-type", "").lower().startswith("application/json") else {}
    except ValueError:
        data = {}
    if response.status_code >= 400 or not isinstance(data, dict):
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Paystack verification failed.")
    return data


async def _credit_wallet_from_verified_payment(db: AsyncSession, *, reference: str, current_user: User | None = None) -> dict[str, Any]:
    reference = str(reference or "").strip()
    if not reference:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Payment reference is required.")

    payment_result = await db.execute(
        select(Payment).where(Payment.our_transaction_id == reference)
    )
    payment = payment_result.scalars().first()
    if not payment or str(payment.processor or "").strip().lower() != "paystack" or str(payment.type or "").strip().lower() != "wallet_topup":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet deposit reference was not found.")
    if current_user and int(payment.user_id) != int(current_user.id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This payment belongs to another account.")

    user_id = int(payment.user_id)
    existing_result = await db.execute(
        select(Transaction).where(
            Transaction.user_id == user_id,
            or_(Transaction.idempotency_key == reference, Transaction.provider_reference == reference),
        )
    )
    existing = existing_result.scalars().first()
    if existing and existing.status == "completed":
        if existing.type not in {TransactionType.FUNDING, "wallet_topup"}:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This reference is already used by another transaction.")
        wallet = await _get_or_create_wallet(db, user_id)
        metadata = _metadata(payment.metadata_json)
        if existing.type == "wallet_topup" and payment.status == "successful" and metadata.get("wallet_credited") is True:
            journal_result = await db.execute(select(JournalEntry).where(JournalEntry.transaction_id == existing.id).limit(1))
            if journal_result.scalars().first() is None:
                ledger_service = LedgerService(db)
                amount = round(float(existing.amount or 0.0), 2)
                await ledger_service.create_journal_entry(
                    description=f"Confirmed Paystack wallet deposit for user {user_id}",
                    ledger_entries_data=[
                        {"account_name": "Cash (External Bank)", "debit": amount, "credit": 0.0},
                        {"account_name": "Customer Wallets (Liability)", "debit": 0.0, "credit": amount},
                    ],
                    transaction=existing,
                    payment=payment,
                    auto_commit=False,
                )
                await db.commit()
        metadata.update({"wallet_credited": True, "wallet_credit_amount": round(float(existing.amount or 0.0), 2)})
        payment.status = "successful"
        payment.metadata_json = json.dumps(metadata)
        db.add(payment)
        await db.commit()
        return {
            "status": "success",
            "message": "Your deposit is already confirmed.",
            "reference": reference,
            "amount": round(float(existing.amount or 0.0), 2),
            "wallet_balance": round(float(wallet.balance or 0.0), 2),
        }

    verify_payload = await _verify_paystack(reference)
    paystack_data = verify_payload.get("data") if isinstance(verify_payload.get("data"), dict) else {}
    paid_status = str(paystack_data.get("status") or "").strip().lower()
    if paid_status != "success":
        if paid_status in {"failed", "reversed", "cancelled"}:
            payment.status = "failed"
            db.add(payment)
            await db.commit()
            return {
                "status": "failed",
                "message": "Paystack did not complete this deposit. Your wallet was not changed.",
                "reference": reference,
            }
        return {
            "status": "pending",
            "message": "Paystack is still confirming this deposit. Your wallet will update after confirmation.",
            "reference": reference,
        }

    processor_reference = str(paystack_data.get("reference") or "").strip()
    if processor_reference != reference:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Paystack reference did not match this deposit.")
    provider_currency = str(paystack_data.get("currency") or "").strip().upper()
    if provider_currency != "GHS":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Paystack currency did not match GHS.")
    try:
        amount = round(float(paystack_data.get("amount") or 0) / 100.0, 2)
        expected_amount = round(float(payment.amount or 0.0), 2)
    except (TypeError, ValueError, OverflowError):
        amount = expected_amount = 0.0
    if amount <= 0 or amount != expected_amount:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Paystack amount did not match this deposit.")

    # Serialize concurrent callback/refresh attempts on the payment record,
    # then recheck whether another request already completed it.
    locked_result = await db.execute(
        select(Payment).where(Payment.id == payment.id).with_for_update().execution_options(populate_existing=True)
    )
    payment = locked_result.scalars().first()
    if payment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet deposit reference was not found.")
    existing_result = await db.execute(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.type == TransactionType.FUNDING,
            or_(Transaction.idempotency_key == reference, Transaction.provider_reference == processor_reference),
        ).with_for_update().execution_options(populate_existing=True)
    )
    transaction = existing_result.scalars().first()
    wallet = await _get_or_create_wallet(db, int(user_id))
    if transaction and transaction.status == "completed":
        payment.status = "successful"
        metadata = _metadata(payment.metadata_json)
        metadata.update({"wallet_credited": True, "wallet_credit_amount": amount, "paystack_reference": processor_reference})
        payment.metadata_json = json.dumps(metadata)
        payment.processor_transaction_id = processor_reference
        await db.commit()
        return {
            "status": "success",
            "message": "Your deposit is already confirmed.",
            "reference": reference,
            "amount": amount,
            "wallet_balance": round(float(wallet.balance or 0.0), 2),
        }

    if transaction and (transaction.user_id != user_id or transaction.wallet_id != wallet.id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This deposit is already linked to a different wallet.")
    if transaction is None:
        transaction = Transaction(
            user_id=user_id,
            wallet_id=wallet.id,
            type=TransactionType.FUNDING,
            entry_type="credit",
            amount=amount,
            currency="GHS",
            status="pending",
            provider="paystack",
            provider_reference=processor_reference,
            idempotency_key=reference,
            metadata_json=json.dumps({"payment_id": payment.id, "paystack_reference": processor_reference}),
        )
        db.add(transaction)
        await db.flush()
    elif transaction.status == "failed":
        transaction.status = "pending"
        db.add(transaction)

    metadata = _metadata(payment.metadata_json)
    payment.status = "successful"
    payment.processor_transaction_id = processor_reference
    metadata.update(
        {
            "wallet_credited": True,
            "wallet_credit_amount": amount,
            "paystack_status": paid_status,
            "paystack_reference": processor_reference,
        }
    )
    payment.metadata_json = json.dumps(metadata)
    db.add(payment)
    await db.flush()

    await log_wallet_audit(
        db,
        user_id=user_id,
        action="WALLET_TOPUP",
        transaction_id=transaction.id,
        before_balance=round(float(wallet.balance or 0.0), 2),
        after_balance=round(float(wallet.balance or 0.0) + amount, 2),
        amount_changed=amount,
        description=f"Wallet topped up via Paystack: {amount} GHS",
        metadata_json=json.dumps({"processor": "paystack", "processor_reference": processor_reference, "payment_id": payment.id}),
    )

    engine = TransactionEngine(db, LedgerService(db))
    await engine.confirm_transaction(transaction.id)
    await db.refresh(wallet)

    return {
        "status": "success",
        "message": "Deposit confirmed and added to your wallet.",
        "reference": reference,
        "amount": amount,
        "wallet_balance": round(float(wallet.balance or 0.0), 2),
    }


@router.post("/initialize", status_code=status.HTTP_201_CREATED)
async def initialize_wallet_topup(
    request: PaystackWalletTopupRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        amount = round(float(request.amount), 2)
        min_amount = float(getattr(settings, "PAYSTACK_MIN_WALLET_TOPUP_GHS", 1.0) or 1.0)
        max_amount = float(getattr(settings, "PAYSTACK_MAX_WALLET_TOPUP_GHS", 10000.0) or 10000.0)
        if amount < min_amount:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Minimum wallet top-up is GHS {min_amount:.2f}.")
        if amount > max_amount:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Maximum wallet top-up is GHS {max_amount:.2f}.")

        wallet = await _get_or_create_wallet(db, current_user.id)
        reference = f"CC_WALLET_{current_user.id}_{uuid.uuid4().hex[:18]}"
        email = str(request.email or "").strip() or _fallback_email(current_user)

        init_payload = await _initialize_paystack_payment(
            user=current_user,
            amount=amount,
            email=email,
            reference=reference,
        )
        paystack_data = init_payload.get("data") if isinstance(init_payload.get("data"), dict) else {}

        payment = Payment(
            user_id=current_user.id,
            processor="paystack",
            type="wallet_topup",
            amount=amount,
            currency="GHS",
            status="pending",
            our_transaction_id=reference,
            processor_transaction_id=str(paystack_data.get("reference") or reference),
            metadata_json=json.dumps(
                {
                    "wallet_id": wallet.id,
                    "wallet_credited": False,
                    "authorization_url": paystack_data.get("authorization_url"),
                    "access_code": paystack_data.get("access_code"),
                    "paystack_initialize_response": init_payload,
                }
            ),
        )
        db.add(payment)
        await db.commit()

        return {
            "status": "pending",
            "message": "Open the secure Paystack checkout to complete your wallet top-up.",
            "reference": reference,
            "amount": amount,
            "currency": "GHS",
            "authorization_url": paystack_data.get("authorization_url"),
            "access_code": paystack_data.get("access_code"),
        }
    finally:
        await db.close()


@router.get("/verify/{reference}")
async def verify_wallet_topup(
    reference: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        return await _credit_wallet_from_verified_payment(db, reference=reference.strip(), current_user=current_user)
    finally:
        await db.close()


@router.get("/verify")
async def verify_wallet_topup_by_query(
    reference: str = Query(..., min_length=6),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await verify_wallet_topup(reference=reference, db=db, current_user=current_user)


@router.get("/callback", response_class=HTMLResponse)
async def wallet_topup_callback(
    reference: str = Query(..., min_length=6),
    db: AsyncSession = Depends(get_db),
):
    try:
        result = await _credit_wallet_from_verified_payment(db, reference=reference.strip(), current_user=None)
        success = result.get("status") == "success"
        title = "Wallet top-up complete" if success else "Payment pending"
        message = result.get("message") or "Return to CyberCash to continue."
        balance = result.get("wallet_balance")
        balance_html = f"<p><strong>Wallet balance:</strong> GHS {balance:,.2f}</p>" if isinstance(balance, (int, float)) else ""
        return HTMLResponse(
            f"""
            <!doctype html>
            <html>
              <head>
                <meta name="viewport" content="width=device-width, initial-scale=1" />
                <title>{title}</title>
                <style>
                  body {{ font-family: Arial, sans-serif; background: #080b0f; color: #f3f5f7; margin: 0; padding: 24px; }}
                  main {{ max-width: 520px; margin: 12vh auto; }}
                  h1 {{ color: #efc96f; font-size: 28px; }}
                  p {{ color: #c9ced6; line-height: 1.5; }}
                </style>
              </head>
              <body>
                <main>
                  <h1>{title}</h1>
                  <p>{message}</p>
                  {balance_html}
                  <p>You can return to the CyberCash app now.</p>
                </main>
              </body>
            </html>
            """
        )
    finally:
        await db.close()


@alias_router.post("/api/paystack/wallet/initialize", status_code=status.HTTP_201_CREATED)
@alias_router.post("/api/paystack/wallet-topup/initialize", status_code=status.HTTP_201_CREATED)
@alias_router.post("/api/paystack/initialize-wallet-topup", status_code=status.HTTP_201_CREATED)
async def initialize_wallet_topup_alias(
    request: PaystackWalletTopupRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await initialize_wallet_topup(request=request, db=db, current_user=current_user)


@alias_router.get("/api/paystack/wallet/verify/{reference}")
@alias_router.get("/api/paystack/wallet-topup/verify/{reference}")
@alias_router.get("/api/paystack/verify-wallet-topup/{reference}")
async def verify_wallet_topup_alias(
    reference: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await verify_wallet_topup(reference=reference, db=db, current_user=current_user)


@alias_router.get("/api/paystack/wallet/verify")
@alias_router.get("/api/paystack/wallet-topup/verify")
@alias_router.get("/api/paystack/verify-wallet-topup")
async def verify_wallet_topup_query_alias(
    reference: str = Query(..., min_length=6),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await verify_wallet_topup(reference=reference, db=db, current_user=current_user)


@alias_router.get("/api/paystack/wallet/callback", response_class=HTMLResponse)
@alias_router.get("/api/paystack/wallet-topup/callback", response_class=HTMLResponse)
async def wallet_topup_callback_alias(
    reference: str = Query(..., min_length=6),
    db: AsyncSession = Depends(get_db),
):
    return await wallet_topup_callback(reference=reference, db=db)
