import json
import hashlib
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import settings
from backend.core.transaction_types import TransactionType
from backend.database import get_db
from backend.dependencies.auth import get_current_user
from backend.models import (
    AirtimeCashReviewOutbox,
    AirtimeCashSale,
    AirtimeCashSmsLog,
    AirtimeOrderEmailOutbox,
    Agent,
    Commission,
    Transaction,
    User,
    Wallet,
)
from backend.schemas.airtime import (
    AirtimeCashConfirmRequest,
    AirtimeCashQuoteRequest,
    AirtimeCashQuoteResponse,
    AirtimeCashSaleResponse,
    AirtimeCashSmsWebhook,
    AirtimePurchaseRequest,
)
from backend.schemas.transaction import TransactionResponse
from backend.services.notification import NotificationService
from backend.services.idata_service import IDataApiError, IDataService
from backend.services.commission_service import record_commission
from utils.network import normalize_ghana_number


router = APIRouter(prefix="/api/airtime", tags=["Airtime"])
notification_service = NotificationService()
idata_service = IDataService()
AGENT_AIRTIME_MARGIN = min(max(Decimal(str(getattr(settings, "AGENT_AIRTIME_COMMISSION_PERCENTAGE", 0.10))), Decimal("0")), Decimal("0.50"))

SUPPORTED_NETWORKS = {"MTN", "VODAFONE", "AIRTELTIGO"}
AIRTIME_CASH_NETWORKS = {"MTN", "TELECEL", "AIRTELTIGO"}
AIRTIME_CASH_PAYOUT_RATE = float(getattr(settings, "AIRTIME_CASH_PAYOUT_RATE", 0.80))
AIRTIME_CASH_MIN_AMOUNT = float(getattr(settings, "AIRTIME_CASH_MIN_AMOUNT", 1.0))
AIRTIME_CASH_MAX_AMOUNT = float(getattr(settings, "AIRTIME_CASH_MAX_AMOUNT", 1000.0))
AIRTIME_CASH_MERCHANT_NUMBERS = {
    "MTN": getattr(settings, "AIRTIME_CASH_MERCHANT_MTN", "0247689184"),
    "TELECEL": getattr(settings, "AIRTIME_CASH_MERCHANT_TELECEL", "0500560074"),
    "AIRTELTIGO": getattr(settings, "AIRTIME_CASH_MERCHANT_AIRTELTIGO", "0279000000"),
}
AIRTIME_CASH_MERCHANT_DEFAULT = getattr(settings, "AIRTIME_CASH_MERCHANT_DEFAULT", "0247689184")


def _normalize_cash_network(network: str) -> str:
    raw = str(network or "").strip().upper()
    if raw in {"VODAFONE", "TELECEL"}:
        return "TELECEL"
    if raw in {"AIRTEL", "TIGO", "AIRTELTIGO", "AIRTEL TIGO"}:
        return "AIRTELTIGO"
    if raw == "MTN":
        return "MTN"
    return raw


def _resolve_cash_merchant(network: str) -> str:
    normalized = _normalize_cash_network(network)
    return AIRTIME_CASH_MERCHANT_NUMBERS.get(normalized, AIRTIME_CASH_MERCHANT_DEFAULT)


def _parse_airtime_sms(message: str) -> tuple[str | None, float | None]:
    text = str(message or "").strip()
    if not text:
        return None, None

    amount_match = re.search(r"(?:GHS|GHc)\s*([0-9]+(?:\.[0-9]{1,2})?)", text, re.IGNORECASE)
    sender_match = re.search(r"from\s+(\+?\d{9,15})", text, re.IGNORECASE)

    amount = float(amount_match.group(1)) if amount_match else None
    sender = normalize_ghana_number(sender_match.group(1)) if sender_match else None
    return sender, amount


def _parse_metadata_json(raw_metadata: str | None) -> dict:
    if not raw_metadata:
        return {}
    try:
        parsed = json.loads(raw_metadata)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


async def _queue_airtime_processing_notification(db: AsyncSession, tx: Transaction, receipt: dict) -> None:
    if str(receipt.get("order_status") or "").strip().lower() != "processing":
        return
    from backend.services.transaction_email_outbox import queue_airtime_processing_email

    await queue_airtime_processing_email(db, tx)


def _airtime_transaction_response(tx: Transaction) -> TransactionResponse:
    metadata = _parse_metadata_json(tx.metadata_json)
    receipt = metadata.get("provider_response") if isinstance(metadata.get("provider_response"), dict) else {}
    safe_receipt = _safe_airtime_receipt(receipt)
    safe = {key: metadata[key] for key in (
        "network","phone","beneficiary","reference","client_reference","provider_reference",
        "recipient_amount","fulfillment","funding_source","agent_sale","commission_percentage",
        "provider_refunded","local_refunded","status_check_required","commission_credited",
    ) if metadata.get(key) not in (None,"")}
    if safe_receipt:
        safe["provider_response"] = safe_receipt
    return TransactionResponse.model_validate(tx).model_copy(update={"metadata_json": json.dumps(safe)})


def _airtime_network_key(value: str) -> str:
    raw = str(value or "").strip().upper()
    return {"MTN":"mtn", "TELECEL":"telecel", "VODAFONE":"telecel", "AIRTELTIGO":"airteltigo"}.get(raw, "")


def _safe_airtime_receipt(receipt: dict) -> dict:
    allowed = ("status","type","reference","client_reference","order_status","network","beneficiary","amount","discount","charged","created_at","updated_at","duplicate","refunded","refund_amount")
    return {k: receipt[k] for k in allowed if receipt.get(k) not in (None, "")}


async def _credit_agent_airtime_commission(db: AsyncSession, tx: Transaction, metadata: dict) -> None:
    if not tx.agent_id or metadata.get("commission_credited"):
        return
    agent = (await db.execute(select(Agent).where(Agent.id == tx.agent_id).with_for_update())).scalars().first()
    if not agent:
        return
    value = (Decimal(str(tx.amount)) * AGENT_AIRTIME_MARGIN).quantize(Decimal("0.01"))
    if value <= 0:
        return
    agent.commission_balance = Decimal(str(agent.commission_balance or 0)) + value
    tx.commission_earned = value
    await record_commission(db, agent_id=agent.id, user_id=tx.user_id, transaction=tx,
        amount=float(value), currency=tx.currency or "GHS",
        commission_type="AGENT_AIRTIME_SALE", status="accrued",
        metadata={"gross_paid": str(tx.amount), "recipient_airtime": metadata.get("recipient_amount")})
    metadata["commission_credited"] = True


async def _reverse_agent_airtime_commission(db: AsyncSession, tx: Transaction, metadata: dict) -> None:
    if not tx.agent_id or not metadata.get("commission_credited"):
        return
    agent = (await db.execute(select(Agent).where(Agent.id == tx.agent_id).with_for_update())).scalars().first()
    row = (await db.execute(select(Commission).where(
        Commission.transaction_id == tx.id,
        Commission.commission_type == "AGENT_AIRTIME_SALE",
        Commission.status == "accrued",
    ).with_for_update())).scalars().first()
    if agent and row:
        # Carry any already spent commission as a negative balance so a refunded
        # provider sale cannot create unbacked agent earnings.
        agent.commission_balance = Decimal(str(agent.commission_balance or 0)) - Decimal(str(row.amount))
        row.status = "reversed"
        tx.commission_earned = Decimal("0.00")
    metadata["commission_credited"] = False


async def _queue_airtime_fallback(db: AsyncSession, tx: Transaction, metadata: dict) -> int:
    result = await db.execute(select(AirtimeOrderEmailOutbox).where(AirtimeOrderEmailOutbox.transaction_id == tx.id))
    existing = result.scalars().first()
    if existing:
        return int(existing.id)
    job = AirtimeOrderEmailOutbox(transaction_id=tx.id, idempotency_key=f"airtime:{tx.id}:failed-provider-fallback")
    db.add(job)
    await db.flush()
    return int(job.id)


async def _apply_provider_airtime_status(db: AsyncSession, tx: Transaction, receipt: dict) -> int | None:
    metadata = _parse_metadata_json(tx.metadata_json)
    metadata["provider_response"] = _safe_airtime_receipt(receipt)
    if receipt.get("reference"):
        tx.provider_reference = str(receipt["reference"])[:120]
        metadata["provider_reference"] = tx.provider_reference
    state = str(receipt.get("order_status") or "").strip().lower()
    if state in {"processing", "delivered"}:
        tx.status = "completed" if state == "delivered" else "pending"
        metadata["fulfillment"] = "idata"
        # The provider accepted the paid sale. Commission is accrued once; a later
        # confirmed provider refund reverses it and holds the commission balance.
        await _credit_agent_airtime_commission(db, tx, metadata)
    elif state == "failed" and bool(receipt.get("refunded")):
        await _reverse_agent_airtime_commission(db, tx, metadata)
        tx.status = "manual_review"
        metadata["provider_refunded"] = True
        metadata["fulfillment"] = "manual_after_provider_refund"
        metadata["failure_reason"] = str(receipt.get("failure_reason") or "Provider delivery failed")[:180]
        tx.metadata_json = json.dumps(metadata)
        db.add(tx)
        return await _queue_airtime_fallback(db, tx, metadata)
    elif state == "cancelled":
        await _reverse_agent_airtime_commission(db, tx, metadata)
        tx.status = "failed"
        if not metadata.get("local_refunded"):
            amount = Decimal(str(tx.amount))
            if metadata.get("funding_source") == "agent_float" and tx.agent_id:
                agent = (await db.execute(select(Agent).where(Agent.id == tx.agent_id).with_for_update())).scalars().first()
                if agent:
                    agent.float_balance = Decimal(str(agent.float_balance or 0)) + amount
            else:
                wallet = (await db.execute(select(Wallet).where(Wallet.id == tx.wallet_id).with_for_update())).scalars().first()
                if wallet:
                    wallet.balance = Decimal(str(wallet.balance or 0)) + amount
            metadata["local_refunded"] = True
        metadata["fulfillment"] = "cancelled"
    else:
        tx.status = "pending"
    tx.metadata_json = json.dumps(metadata)
    db.add(tx)
    return None


async def _submit_idata_airtime(db: AsyncSession, user: User, *, network: str, phone: str,
                                amount: Decimal, idempotency_key: str, agent_sale: bool = False) -> Transaction:
    provider_network = _airtime_network_key(network)
    if not provider_network:
        raise HTTPException(status_code=400, detail="Choose MTN, Telecel, or AirtelTigo.")
    if not idata_service.is_configured():
        raise HTTPException(status_code=503, detail="Airtime purchases are temporarily unavailable. Please try again shortly.")
    existing = (await db.execute(select(Transaction).where(Transaction.idempotency_key == idempotency_key))).scalars().first()
    if existing:
        old = _parse_metadata_json(existing.metadata_json)
        if (existing.user_id != user.id or old.get("phone") != phone or old.get("network") != network
                or Decimal(str(old.get("gross_paid") or existing.amount)).quantize(Decimal("0.01")) != amount):
            raise HTTPException(status_code=409, detail="This order key was already used for a different request.")
        if existing.provider_reference or existing.status in {"completed", "failed", "manual_review"}:
            prior_receipt = old.get("provider_response") if isinstance(old.get("provider_response"), dict) else {}
            if existing.status == "pending":
                await _queue_airtime_processing_notification(db, existing, prior_receipt)
                await db.commit()
            return _airtime_transaction_response(existing)
        tx = existing
        metadata = old
    else:
        info = await idata_service.airtime_info()
        min_value, max_value = Decimal(str(info.get("min_amount") or 0)), Decimal(str(info.get("max_amount") or 0))
        recipient_amount = (amount * (Decimal("1") - AGENT_AIRTIME_MARGIN)).quantize(Decimal("0.01")) if agent_sale else amount
        network_rows = info.get("networks") if isinstance(info.get("networks"), list) else []
        available = {str(n.get("network") or "").lower() for n in network_rows if isinstance(n,dict) and n.get("enabled", True)}
        if available and provider_network not in available:
            raise HTTPException(status_code=503, detail="Airtime for this network is temporarily unavailable.")
        if min_value and recipient_amount < min_value:
            floor = (min_value / (Decimal("1") - AGENT_AIRTIME_MARGIN)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if agent_sale else min_value
            raise HTTPException(status_code=400, detail=f"Minimum top-up is GHS {floor:.2f}.")
        if max_value and recipient_amount > max_value:
            ceiling = (max_value / (Decimal("1") - AGENT_AIRTIME_MARGIN)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if agent_sale else max_value
            raise HTTPException(status_code=400, detail=f"Maximum top-up is GHS {ceiling:.2f}.")
        agent = None
        if agent_sale:
            agent = (await db.execute(select(Agent).where(Agent.user_id == user.id).with_for_update())).scalars().first()
            if not agent:
                raise HTTPException(status_code=404, detail="Agent profile not found.")
            if str(agent.status or "").lower() != "active":
                raise HTTPException(status_code=403, detail="Agent airtime sales are available after identity approval.")
        wallet = (await db.execute(select(Wallet).where(Wallet.user_id == user.id).with_for_update())).scalars().first()
        if not wallet:
            raise HTTPException(status_code=404, detail="Wallet not found.")
        funding = "agent_float" if agent_sale and Decimal(str(agent.float_balance or 0)) >= amount else "wallet"
        available_balance = Decimal(str(agent.float_balance or 0)) if funding == "agent_float" else Decimal(str(wallet.balance or 0))
        if available_balance < amount:
            raise HTTPException(status_code=400, detail="Insufficient wallet or agent float balance.")
        if funding == "agent_float":
            agent.float_balance = available_balance - amount
        else:
            wallet.balance = available_balance - amount
        tx = Transaction(user_id=user.id, wallet_id=wallet.id, agent_id=agent.id if agent else None,
            type=TransactionType.AIRTIME, entry_type="debit", amount=amount, currency=wallet.currency or "GHS",
            status="pending", provider="idata", idempotency_key=idempotency_key, metadata_json="{}")
        db.add(tx)
        await db.flush()
        client_ref = f"CC-AIR-{tx.id}-{idempotency_key[:20]}"[:100]
        metadata = {"network":network,"phone":phone,"beneficiary":phone,"reference":f"AIR-{tx.id}",
            "client_reference":client_ref,"gross_paid":str(amount),"recipient_amount":str(recipient_amount),
            "funding_source":funding,"fulfillment":"idata","provider":"idata","agent_sale":agent_sale}
        tx.metadata_json = json.dumps(metadata)
        await db.commit()
        await db.refresh(tx)
    client_ref = str(metadata.get("client_reference") or f"CC-AIR-{tx.id}-{idempotency_key[:20]}")[:100]
    recipient_amount = Decimal(str(metadata.get("recipient_amount") or tx.amount))
    try:
        receipt = await idata_service.place_airtime_order(network=provider_network, beneficiary=phone,
            amount=float(recipient_amount), client_reference=client_ref)
    except IDataApiError as exc:
        if exc.outcome_unknown:
            metadata["status_check_required"] = True
            tx.metadata_json = json.dumps(metadata)
            db.add(tx)
            await db.commit()
            return _airtime_transaction_response(tx)
        if metadata.get("funding_source") == "agent_float" and tx.agent_id:
            agent = (await db.execute(select(Agent).where(Agent.id == tx.agent_id).with_for_update())).scalars().first()
            if agent:
                agent.float_balance = Decimal(str(agent.float_balance or 0)) + Decimal(str(tx.amount))
        else:
            wallet = (await db.execute(select(Wallet).where(Wallet.id == tx.wallet_id).with_for_update())).scalars().first()
            if wallet:
                wallet.balance = Decimal(str(wallet.balance or 0)) + Decimal(str(tx.amount))
        tx.status = "failed"
        metadata["local_refunded"] = True
        metadata["provider_error"] = "rejected"
        tx.metadata_json = json.dumps(metadata)
        await db.commit()
        raise HTTPException(status_code=400 if exc.status_code and exc.status_code < 500 else 502, detail=str(exc)) from exc
    outbox_id = await _apply_provider_airtime_status(db, tx, receipt)
    await _queue_airtime_processing_notification(db, tx, receipt)
    await db.commit()
    await db.refresh(tx)
    if outbox_id:
        from backend.services.airtime_order_email_outbox import schedule_airtime_order_email
        schedule_airtime_order_email(outbox_id)
    return _airtime_transaction_response(tx)


@router.get("/info")
async def airtime_purchase_info(current_user: User = Depends(get_current_user)):
    try:
        info = await idata_service.airtime_info()
    except IDataApiError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"status":"success","currency":str(info.get("currency") or "GHS"),
        "min_amount":info.get("min_amount"),"max_amount":info.get("max_amount"),
        "networks":[{k:v for k,v in {"network":str(n.get("network") or "").lower(),
        "name":str(n.get("name") or n.get("network") or "")[:32],"discount":n.get("discount"),
        "enabled":bool(n.get("enabled",True))}.items()} for n in info.get("networks",[]) if isinstance(n,dict)],
        "discount":info.get("discount") if isinstance(info.get("discount"),dict) else {}}


@router.post("/purchase", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def purchase_airtime(request: AirtimePurchaseRequest, http_request: Request,
                           db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    try:
        network = str(request.network or "").strip().upper()
        if network not in {"MTN","TELECEL","VODAFONE","AIRTELTIGO"}:
            raise HTTPException(status_code=400, detail="Choose MTN, Telecel, or AirtelTigo.")
        phone = normalize_ghana_number(request.phone)
        if not phone or len(phone) != 10 or not phone.isdigit():
            raise HTTPException(status_code=400, detail="Enter a valid 10-digit phone number.")
        amount = Decimal(str(request.amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        key = str(http_request.headers.get("Idempotency-Key") or uuid.uuid4().hex).strip()
        if len(key) > 200:
            raise HTTPException(status_code=400, detail="Invalid order request key.")
        stable_key = hashlib.sha256(f"airtime:{current_user.id}:{key}".encode()).hexdigest()
        return await _submit_idata_airtime(db,current_user,network=network,phone=phone,amount=amount,idempotency_key=stable_key)
    except IDataApiError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        await db.close()


@router.get("/purchase/{transaction_id}/status", response_model=TransactionResponse)
async def check_airtime_purchase_status(transaction_id: int, db: AsyncSession = Depends(get_db),
                                        current_user: User = Depends(get_current_user)):
    try:
        tx = (await db.execute(select(Transaction).where(Transaction.id == transaction_id,
            Transaction.user_id == current_user.id, Transaction.type == TransactionType.AIRTIME,
            Transaction.provider == "idata"))).scalars().first()
        if tx is None:
            raise HTTPException(status_code=404, detail="Airtime order not found.")
        metadata = _parse_metadata_json(tx.metadata_json)
        if tx.status in {"completed","failed"} and not metadata.get("provider_refunded"):
            return _airtime_transaction_response(tx)
        receipt = await idata_service.airtime_status(reference=metadata.get("provider_reference") or tx.provider_reference,
            client_reference=metadata.get("client_reference"))
        outbox_id = await _apply_provider_airtime_status(db,tx,receipt)
        await _queue_airtime_processing_notification(db, tx, receipt)
        await db.commit()
        await db.refresh(tx)
        if outbox_id:
            from backend.services.airtime_order_email_outbox import schedule_airtime_order_email
            schedule_airtime_order_email(outbox_id)
        return _airtime_transaction_response(tx)
    except IDataApiError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    finally:
        await db.close()


@router.post("/cash/quote", response_model=AirtimeCashQuoteResponse, status_code=status.HTTP_201_CREATED)
async def create_airtime_cash_quote(
    request: AirtimeCashQuoteRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        phone = normalize_ghana_number(request.phone)
        if not phone or len(phone) != 10 or not phone.isdigit():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter a valid 10-digit phone number.")

        network = _normalize_cash_network(request.network)
        if network == "AIRTELTIGO" and not bool(getattr(settings, "AIRTIME_CASH_AIRTELTIGO_ENABLED", False)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="AirtelTigo Airtime2Cash is temporarily unavailable. Please choose MTN or Telecel.",
            )
        if network not in AIRTIME_CASH_NETWORKS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsupported network. Use MTN, Telecel, or AirtelTigo.",
            )

        amount = float(request.amount)
        if amount < AIRTIME_CASH_MIN_AMOUNT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Minimum airtime amount is GHS {AIRTIME_CASH_MIN_AMOUNT:.2f}.",
            )
        if amount > AIRTIME_CASH_MAX_AMOUNT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Maximum airtime amount is GHS {AIRTIME_CASH_MAX_AMOUNT:.2f}.",
            )

        client_key = str(http_request.headers.get("Idempotency-Key") or "").strip()
        if len(client_key) > 200:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid order request key.")
        if client_key:
            existing_result = await db.execute(
                select(AirtimeCashSale).where(AirtimeCashSale.idempotency_key == client_key)
            )
            existing_sale = existing_result.scalars().first()
            if existing_sale is not None:
                if existing_sale.user_id != current_user.id:
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This request key was already used.")
                if (
                    existing_sale.phone != phone
                    or existing_sale.network != network
                    or round(float(existing_sale.amount), 2) != round(amount, 2)
                ):
                    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This request key was already used for a different order.")
                existing_payout = float(existing_sale.payout_amount)
                existing_rate = float(existing_sale.payout_rate)
                return AirtimeCashQuoteResponse(
                    sale_id=existing_sale.id,
                    merchant_number=existing_sale.merchant_number,
                    payout_rate=existing_rate,
                    payout_amount=existing_payout,
                    fee_amount=round(float(existing_sale.amount) - existing_payout, 2),
                    status=existing_sale.status,
                    instructions=(
                        f"Send GHS {float(existing_sale.amount):,.2f} airtime from {phone} to {existing_sale.merchant_number}. "
                        f"Our team will manually verify receipt and complete the estimated GHS {existing_payout:,.2f} MoMo payout."
                    ),
                )

        payout_rate = max(0.5, min(float(AIRTIME_CASH_PAYOUT_RATE), 0.95))
        payout_amount = round(amount * payout_rate, 2)
        fee_amount = round(amount - payout_amount, 2)
        merchant_number = _resolve_cash_merchant(network)

        # Airtime2Cash payouts are always handled by operations; no provider API is configured.
        requires_review = True
        status_value = "pending"
        metadata = {
            "requires_manual_review": requires_review,
            "fee_amount": fee_amount,
            "payout_rate": payout_rate,
        }

        sale = AirtimeCashSale(
            user_id=current_user.id,
            phone=phone,
            network=network,
            idempotency_key=client_key or None,
            amount=amount,
            payout_amount=payout_amount,
            payout_rate=payout_rate,
            currency=request.currency or "GHS",
            status=status_value,
            merchant_number=merchant_number,
            metadata_json=json.dumps(metadata),
        )
        db.add(sale)
        await db.flush()
        review_email = AirtimeCashReviewOutbox(
            sale_id=sale.id,
            idempotency_key=f"airtime-cash:{sale.id}:operations-review",
        )
        db.add(review_email)
        await db.flush()
        review_email_id = int(review_email.id)
        await db.commit()
        await db.refresh(sale)

        from backend.services.airtime_cash_review_outbox import schedule_airtime_cash_review_email

        schedule_airtime_cash_review_email(review_email_id)

        instructions = (
            f"Send GHS {amount:,.2f} airtime from {phone} to {merchant_number}. "
            f"Our team will manually verify receipt and complete the estimated GHS {payout_amount:,.2f} MoMo payout."
        )

        return AirtimeCashQuoteResponse(
            sale_id=sale.id,
            merchant_number=merchant_number,
            payout_rate=payout_rate,
            payout_amount=payout_amount,
            fee_amount=fee_amount,
            status=sale.status,
            instructions=instructions,
        )
    finally:
        await db.close()


@router.post("/cash/confirm", response_model=AirtimeCashSaleResponse, status_code=status.HTTP_200_OK)
async def confirm_airtime_cash_transfer(
    request: AirtimeCashConfirmRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        result = await db.execute(
            select(AirtimeCashSale).filter(
                AirtimeCashSale.id == request.sale_id,
                AirtimeCashSale.user_id == current_user.id,
            )
        )
        sale = result.scalars().first()
        if not sale:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Airtime sale not found.")

        if sale.status in {"paid", "payout_pending"}:
            return sale

        metadata = _parse_metadata_json(sale.metadata_json)
        metadata["confirmed_at"] = datetime.now(timezone.utc).isoformat()
        sale.status = "manual_review"
        sale.metadata_json = json.dumps(metadata)
        db.add(sale)
        await db.commit()
        await db.refresh(sale)
        reference = f"A2C-{sale.id}"
        note = (
            f"Cyber Cash Airtime2Cash update: your {sale.network} airtime transfer from "
            f"{sale.phone} for GHS {sale.amount:.2f} is awaiting manual verification. "
            f"Estimated payout: GHS {sale.payout_amount:.2f}. Reference: {reference}. "
            "We will update you after verification."
        )
        await notification_service.send_to_user(
            current_user,
            note,
            subject="Airtime sale update",
            idempotency_key=f"airtime-sale:{sale.id}:status:{sale.status}:user:{current_user.id}",
        )
        return sale
    finally:
        await db.close()


@router.post("/cash/sms", status_code=status.HTTP_202_ACCEPTED)
async def receive_airtime_cash_sms(
    payload: AirtimeCashSmsWebhook,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    try:
        expected_token = str(getattr(settings, "AIRTIME_CASH_SMS_WEBHOOK_TOKEN", "") or "").strip()
        if expected_token:
            provided = request.headers.get("X-Airtime-Webhook-Token") or request.query_params.get("token")
            if not provided or provided != expected_token:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid SMS webhook token.")

        parsed_sender, parsed_amount = _parse_airtime_sms(payload.message)
        if payload.sender:
            parsed_sender = normalize_ghana_number(payload.sender) or parsed_sender

        matched_sale = None
        if parsed_sender and parsed_amount:
            amount_min = float(parsed_amount) - 0.01
            amount_max = float(parsed_amount) + 0.01
            result = await db.execute(
                select(AirtimeCashSale)
                .filter(
                    AirtimeCashSale.phone == parsed_sender,
                    AirtimeCashSale.amount >= amount_min,
                    AirtimeCashSale.amount <= amount_max,
                    AirtimeCashSale.status.in_(
                        ("pending", "submitted", "manual_review", "verified")
                    ),
                )
                .order_by(AirtimeCashSale.created_at.desc())
            )
            matched_sale = result.scalars().first()

        sms_log = AirtimeCashSmsLog(
            sender=payload.sender or parsed_sender,
            message=payload.message,
            parsed_sender=parsed_sender,
            parsed_amount=parsed_amount,
            matched_sale_id=matched_sale.id if matched_sale else None,
        )
        if payload.received_at:
            sms_log.received_at = payload.received_at
        db.add(sms_log)

        notification_message = None
        notification_subject = "Airtime sale update"
        previous_sale_status = str(matched_sale.status or "").strip().lower() if matched_sale else ""
        if matched_sale and matched_sale.status not in {"paid", "payout_pending"}:
            metadata = _parse_metadata_json(matched_sale.metadata_json)
            metadata["sms_message"] = payload.message
            metadata["sms_received_at"] = (
                payload.received_at.isoformat()
                if payload.received_at
                else datetime.now(timezone.utc).isoformat()
            )

            matched_sale.status = "manual_review"
            matched_sale.verified_at = datetime.now(timezone.utc)
            metadata["payout_fulfillment"] = "manual"
            matched_sale.metadata_json = json.dumps(metadata)
            db.add(matched_sale)
            if previous_sale_status != "manual_review":
                notification_message = (
                    f"Cyber Cash Airtime2Cash update: we received your {matched_sale.network} airtime "
                    f"transfer from {matched_sale.phone} for GHS {matched_sale.amount:.2f}. "
                    f"Estimated payout: GHS {matched_sale.payout_amount:.2f}. "
                    f"Reference: A2C-{matched_sale.id}. Our team is verifying it."
                )
                notification_subject = "Airtime received for verification"

        await db.commit()
        if matched_sale and notification_message:
            await notification_service.send_to_user_id(
                db,
                matched_sale.user_id,
                notification_message,
                subject=notification_subject,
                idempotency_key=f"airtime-sale:{matched_sale.id}:status:{matched_sale.status}:user:{matched_sale.user_id}",
            )
        return {"status": "ok", "matched_sale_id": matched_sale.id if matched_sale else None}
    finally:
        await db.close()
