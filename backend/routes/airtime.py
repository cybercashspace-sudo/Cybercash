import json
import hashlib
import json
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
from backend.services.idata_wallet_orders import (
    adjust_reserved_amount,
    money as _money,
    notify_order,
    post_completed_airtime,
    read_metadata as _read_idata_metadata,
    reserve_order,
    reverse_airtime_charge,
)
from backend.services.ledger_service import LedgerService
from utils.network import normalize_ghana_number


router = APIRouter(prefix="/api/airtime", tags=["Airtime"])
notification_service = NotificationService()
idata_service = IDataService()

SUPPORTED_NETWORKS = {"MTN", "TELECEL", "VODAFONE", "AIRTELTIGO"}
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
        network = _normalize_cash_network(request.network)
        if network not in SUPPORTED_NETWORKS:
            raise HTTPException(status_code=400, detail="Choose MTN, Telecel, or AirtelTigo.")
        phone = normalize_ghana_number(request.phone)
        if not phone or len(phone) != 10 or not phone.isdigit():
            raise HTTPException(status_code=400, detail="Enter a valid 10-digit phone number.")
        amount = _money(request.amount)
        if amount <= 0:
            raise HTTPException(status_code=400, detail="Enter an amount greater than GHS 0.00.")
        if not idata_service.is_configured():
            raise HTTPException(status_code=503, detail="Airtime is temporarily unavailable. Please try again shortly.")

        client_key = str(http_request.headers.get("Idempotency-Key") or "").strip()
        if len(client_key) > 200:
            raise HTTPException(status_code=400, detail="Invalid order request key.")
        idempotency_key = (
            hashlib.sha256(f"airtime:{current_user.id}:{client_key}".encode("utf-8")).hexdigest()
            if client_key else uuid.uuid4().hex
        )
        client_reference = f"cc-air-{uuid.uuid4().hex}"
        try:
            transaction, _duplicate = await reserve_order(
                db,
                user=current_user,
                agent=None,
                amount=amount,
                transaction_type=TransactionType.AIRTIME,
                idempotency_key=idempotency_key,
                metadata={
                    "network": network,
                    "phone": phone,
                    "client_reference": client_reference,
                    "fulfillment": "idata",
                    "product": "airtime",
                },
            )
        except ValueError as exc:
            message = str(exc)
            code = 409 if "reference" in message.lower() else 400
            raise HTTPException(status_code=code, detail=message) from exc

        metadata = _read_idata_metadata(transaction)
        client_reference = str(metadata.get("client_reference") or client_reference)
        current_status = str(transaction.status or "").lower()
        if current_status in {"completed", "failed"}:
            return _airtime_transaction_response(transaction)
        try:
            receipt = await idata_service.place_airtime_order(
                network="telecel" if network == "VODAFONE" else network.lower(),
                beneficiary=phone,
                amount=float(amount),
                client_reference=client_reference,
            )
        except IDataApiError as exc:
            if exc.outcome_unknown:
                metadata["provider_check_pending"] = True
                transaction.metadata_json = json.dumps(metadata)
                await db.commit()
                return _airtime_transaction_response(transaction)
            await reverse_airtime_charge(db, transaction=transaction, ledger=LedgerService(db))
            await db.commit()
            provider_code = str(exc.provider_code or "").lower()
            provider_http = 400 if provider_code in {"invalid_request", "invalid_network", "invalid_beneficiary", "invalid_amount"} else (
                409 if provider_code in {"duplicate_order", "request_in_progress"} else (
                    503 if provider_code == "api_paused" or exc.status_code in {408, 425, 429, 500, 502, 503, 504} else 424
                )
            )
            raise HTTPException(
                status_code=provider_http,
                detail=_friendly_idata_airtime_error(exc),
            ) from exc

        await _apply_provider_airtime_status(db, transaction, receipt)
        await db.commit()
        await db.refresh(transaction)
        return _airtime_transaction_response(transaction)
    finally:
        await db.close()


def _airtime_transaction_response(transaction: Transaction) -> TransactionResponse:
    metadata = _read_idata_metadata(transaction)
    safe = {
        key: metadata[key]
        for key in ("network", "phone", "provider_reference", "client_reference", "provider_status", "fulfillment")
        if metadata.get(key) not in (None, "")
    }
    return TransactionResponse.model_validate(transaction).model_copy(update={"metadata_json": json.dumps(safe)})


def _friendly_idata_airtime_error(error: IDataApiError) -> str:
    mapping = {
        "invalid_network": "Choose a supported network and try again.",
        "invalid_beneficiary": "Check the recipient number and try again.",
        "invalid_amount": "This amount is outside the provider's current limits.",
        "low_balance": "Airtime is temporarily unavailable. Please try again later.",
        "network_disabled": "Airtime for this network is temporarily unavailable.",
        "duplicate_order": "A matching airtime order is already being processed.",
        "request_in_progress": "The airtime service is busy. Wait a moment and retry.",
        "api_paused": "Airtime is temporarily paused. Please try again later.",
    }
    return mapping.get(str(error.provider_code or "").lower(), str(error))


async def _apply_provider_airtime_status(db: AsyncSession, transaction: Transaction, receipt: dict) -> int | None:
    """Apply provider-confirmed airtime status and reverse only confirmed refunds."""
    from decimal import InvalidOperation

    ledger = LedgerService(db)
    metadata = _read_idata_metadata(transaction)
    provider_status = str(receipt.get("order_status") or receipt.get("status") or "").strip().lower()
    if not provider_status:
        raise IDataApiError("The provider has not confirmed an order status yet.", outcome_unknown=True)
    metadata["provider_status"] = provider_status[:40]
    reference = str(receipt.get("reference") or "").strip()
    if reference:
        metadata["provider_reference"] = reference[:100]
        transaction.provider_reference = reference[:100]
    client_reference = str(receipt.get("client_reference") or metadata.get("client_reference") or "").strip()
    if client_reference:
        metadata["client_reference"] = client_reference[:100]
    try:
        provider_charge = _money(receipt.get("charged", transaction.amount))
    except (InvalidOperation, TypeError, ValueError):
        raise IDataApiError("The provider returned an invalid airtime charge.", outcome_unknown=True)
    requested = _money(metadata.get("requested_amount", transaction.amount))
    if provider_charge <= 0 or provider_charge > requested:
        raise IDataApiError("The provider charge needs review. Your order remains protected.", outcome_unknown=True)

    current = str(transaction.status or "").lower()
    if current in {"completed", "failed"}:
        return None
    if provider_status in {"delivered", "completed"}:
        charged_to_customer = requested if transaction.agent_id else provider_charge
        await adjust_reserved_amount(db, transaction=transaction, final_amount=charged_to_customer)
        transaction.status = "completed"
        await post_completed_airtime(
            db, transaction=transaction, ledger=ledger,
            provider_charge=provider_charge, agent_sale=bool(transaction.agent_id),
        )
        delivered_amount = receipt.get("amount") or provider_charge
        await notify_order(
            db, transaction, title="Airtime delivered",
            message=f"Your GHS {float(delivered_amount):.2f} airtime was delivered to {metadata.get('phone', 'your recipient')}. Reference: {reference or f'AIR-{transaction.id}'}.",
            suffix="completed",
        )
    elif provider_status in {"failed", "refunded", "cancelled", "canceled"}:
        confirmed_refund = bool(receipt.get("refunded")) or provider_status in {"cancelled", "canceled", "refunded"}
        if confirmed_refund:
            await reverse_airtime_charge(db, transaction=transaction, ledger=ledger)
            await notify_order(
                db, transaction, title="Airtime order refunded",
                message=f"The provider could not complete the order. GHS {float(transaction.amount):.2f} has been returned to your available balance. Reference: {reference or f'AIR-{transaction.id}'}.",
                suffix="refunded",
            )
        else:
            transaction.status = "processing"
            metadata["requires_review"] = True
    else:
        transaction.status = "processing" if provider_status == "processing" else "pending"
        if not metadata.get("financial_posted"):
            charged_to_customer = requested if transaction.agent_id else provider_charge
            await adjust_reserved_amount(db, transaction=transaction, final_amount=charged_to_customer)
            await post_completed_airtime(
                db, transaction=transaction, ledger=ledger,
                provider_charge=provider_charge, agent_sale=bool(transaction.agent_id),
            )
        await notify_order(
            db, transaction, title="Airtime order processing",
            message=f"Your airtime order is being delivered. Reference: {reference or f'AIR-{transaction.id}'}.",
            suffix="processing",
        )
    transaction.metadata_json = json.dumps(metadata)
    db.add(transaction)
    return None


@router.get("/info")
async def airtime_info():
    if not idata_service.is_configured():
        raise HTTPException(status_code=503, detail="Live airtime options are temporarily unavailable.")
    try:
        result = await idata_service.airtime_info()
        networks = []
        for item in result.get("networks", []):
            if not isinstance(item, dict):
                continue
            network = str(item.get("network") or "").strip().lower()
            if network not in {"mtn", "telecel", "airteltigo"}:
                continue
            networks.append({"network": network, "name": str(item.get("name") or network.title())[:32], "discount": item.get("discount")})
        return {
            "status": "success", "currency": str(result.get("currency") or "GHS")[:8],
            "min_amount": result.get("min_amount"), "max_amount": result.get("max_amount"),
            "networks": networks,
        }
    except IDataApiError as exc:
        raise HTTPException(status_code=503, detail="Live airtime options are temporarily unavailable. Please refresh shortly.") from exc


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
        await db.commit()
        await db.refresh(sale)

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
            ).with_for_update()
        )
        sale = result.scalars().first()
        if not sale:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Airtime sale not found.")

        if sale.status in {"paid", "payout_pending", "verified"}:
            return sale

        metadata = _parse_metadata_json(sale.metadata_json)
        metadata["confirmed_at"] = datetime.now(timezone.utc).isoformat()
        sale.status = "manual_review"
        sale.metadata_json = json.dumps(metadata)
        db.add(sale)
        from backend.services.airtime_cash_review_outbox import ensure_airtime_cash_review_email_job

        review_email_id, review_email_created = await ensure_airtime_cash_review_email_job(db, sale)
        await db.commit()
        await db.refresh(sale)
        if review_email_created:
            from backend.services.airtime_cash_review_outbox import schedule_airtime_cash_review_email

            schedule_airtime_cash_review_email(review_email_id)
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

        review_email_id = None
        review_email_created = False
        if matched_sale and notification_message:
            from backend.services.airtime_cash_review_outbox import ensure_airtime_cash_review_email_job

            review_email_id, review_email_created = await ensure_airtime_cash_review_email_job(db, matched_sale)

        await db.commit()
        if review_email_created:
            from backend.services.airtime_cash_review_outbox import schedule_airtime_cash_review_email

            schedule_airtime_cash_review_email(review_email_id)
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



