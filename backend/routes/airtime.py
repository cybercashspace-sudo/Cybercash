import json
import hashlib
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal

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
from utils.network import normalize_ghana_number


router = APIRouter(prefix="/api/airtime", tags=["Airtime"])
notification_service = NotificationService()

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


@router.post("/purchase", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def purchase_airtime(
    request: AirtimePurchaseRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        network = request.network.strip().upper()
        if network == "TELECEL":
            network = "VODAFONE"
        if network not in SUPPORTED_NETWORKS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unsupported network. Use MTN, VODAFONE, or AIRTELTIGO.",
            )
        phone = normalize_ghana_number(request.phone)
        if not phone or len(phone) != 10 or not phone.isdigit():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter a valid 10-digit phone number.")
        amount = Decimal(str(request.amount)).quantize(Decimal("0.01"))

        client_key = str(http_request.headers.get("Idempotency-Key") or "").strip()
        if len(client_key) > 200:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid order request key.")
        idempotency_key = (
            hashlib.sha256(f"airtime:{current_user.id}:{client_key}".encode("utf-8")).hexdigest()
            if client_key
            else uuid.uuid4().hex
        )
        existing_result = await db.execute(
            select(Transaction).where(Transaction.idempotency_key == idempotency_key)
        )
        existing_transaction = existing_result.scalars().first()
        if existing_transaction is not None:
            existing_metadata = _parse_metadata_json(existing_transaction.metadata_json)
            if (
                existing_transaction.user_id != current_user.id
                or Decimal(str(existing_transaction.amount)).quantize(Decimal("0.01")) != amount
                or str(existing_metadata.get("phone") or "") != phone
                or str(existing_metadata.get("network") or "") != network
            ):
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This order key was already used for a different request.")
            return existing_transaction

        result = await db.execute(select(Wallet).filter(Wallet.user_id == current_user.id).with_for_update())
        wallet = result.scalars().first()
        if not wallet:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
        # Re-check after locking the wallet so concurrent retries cannot create two holds.
        existing_result = await db.execute(
            select(Transaction).where(Transaction.idempotency_key == idempotency_key)
        )
        existing_transaction = existing_result.scalars().first()
        if existing_transaction is not None:
            existing_metadata = _parse_metadata_json(existing_transaction.metadata_json)
            if (
                Decimal(str(existing_transaction.amount)).quantize(Decimal("0.01")) != amount
                or str(existing_metadata.get("phone") or "") != phone
                or str(existing_metadata.get("network") or "") != network
            ):
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This order key was already used for a different request.")
            return existing_transaction
        if wallet.balance < amount:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Insufficient wallet balance.")

        # Reserve the customer funds until operations manually completes the order.
        wallet.balance -= amount
        transaction = Transaction(
            user_id=current_user.id,
            wallet_id=wallet.id,
            type=TransactionType.AIRTIME,
            entry_type="debit",
            amount=amount,
            currency=wallet.currency or "GHS",
            status="pending",
            idempotency_key=idempotency_key,
            metadata_json=json.dumps(
                {
                    "network": network,
                    "phone": phone,
                    "reference": "pending",
                    "fulfillment": "manual",
                }
            ),
        )
        db.add(wallet)
        db.add(transaction)
        await db.flush()
        transaction.metadata_json = json.dumps(
            {
                "network": network,
                "phone": phone,
                "reference": f"AIR-{transaction.id}",
                "fulfillment": "manual",
            }
        )
        email_job = AirtimeOrderEmailOutbox(
            transaction_id=transaction.id,
            idempotency_key=f"airtime-order:{transaction.id}:operations",
        )
        db.add(email_job)
        await db.flush()
        email_job_id = int(email_job.id)
        await db.commit()
        await db.refresh(transaction)

        from backend.services.airtime_order_email_outbox import schedule_airtime_order_email

        schedule_airtime_order_email(email_job_id)
        return transaction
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
        note = (
            f"CyberCash: Your GHS {sale.amount:.2f} airtime transfer was submitted. "
            "Our team will verify it and complete your MoMo payout manually."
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
                    f"CyberCash: We received your GHS {matched_sale.amount:.2f} airtime transfer. "
                    "Our team is verifying it and will complete your MoMo payout manually."
                )
                notification_subject = "Airtime received for verification"

        await db.commit()
        if matched_sale and notification_message:
            await notification_service.send_to_user_id(
                db,
                matched_sale.user_id,
                notification_message,
                subject=notification_subject,
            )
        return {"status": "ok", "matched_sale_id": matched_sale.id if matched_sale else None}
    finally:
        await db.close()
