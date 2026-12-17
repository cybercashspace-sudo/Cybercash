from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import hashlib
from typing import List

from backend.database import get_db
from backend.models import User, Transaction, Wallet, UserNotification
from backend.dependencies.auth import get_current_user
from backend.schemas.transaction import TransactionResponse
from backend.schemas.transaction_operations import (
    AirtimePurchaseRequest,
    DataPurchaseRequest,
    EscrowCreateRequest,
    EscrowReleaseRequest,
    EscrowReleaseApprovalRequest,
    InvestmentCreateRequest,
    InvestmentOTPRequest,
    InvestmentPayoutRequest,
    CardSpendRequest,
)
from backend.services.transaction_engine import TransactionEngine, get_transaction_engine
from backend.services.manual_airtime import create_manual_airtime_order, schedule_manual_airtime_email
from backend.services.otp_service import OTPService, get_otp_service
from backend.services.investment_funding import allocate_investment_profit_from_revenue
from backend.services.ledger_service import LedgerService
from backend.routes.otp import _enforce_rate_limit
from backend.core.transaction_types import TransactionType
from backend.core.config import settings
from utils.network import normalize_ghana_number
from utils.security import verify_pin


router = APIRouter(prefix="/transactions", tags=["Transactions"])
ESCROW_MIN_DEAL_AMOUNT_GHS = float(getattr(settings, "ESCROW_MIN_DEAL_AMOUNT_GHS", 20.0))
ESCROW_CREATE_FEE_GHS = float(getattr(settings, "ESCROW_CREATE_FEE_GHS", 5.0))
ESCROW_RELEASE_FEE_GHS = float(getattr(settings, "ESCROW_RELEASE_FEE_GHS", 5.0))
INVESTMENT_MIN_AMOUNT_GHS = float(getattr(settings, "INVESTMENT_MIN_AMOUNT_GHS", 10.0))
INVESTMENT_MIN_DAYS = int(getattr(settings, "INVESTMENT_MIN_DAYS", 7))
INVESTMENT_MAX_DAYS = int(getattr(settings, "INVESTMENT_MAX_DAYS", 365))
INVESTMENT_RISK_FREE_ANNUAL_RATE = float(getattr(settings, "INVESTMENT_RISK_FREE_ANNUAL_RATE", 12.0))
INVESTMENT_PROFIT_FEE_RATE = 0.10
INVESTMENT_ALLOWED_DURATIONS_DAYS = (7, 14, 30, 60, 90, 180, 365)


def _security_metadata(payload) -> dict:
    return {
        "pin_verified": payload.pin_verified,
        "biometric_verified": payload.biometric_verified,
        "device_fingerprint": payload.device_fingerprint,
        "ip_address": payload.ip_address,
        "channel": payload.channel,
        "daily_limit": payload.daily_limit,
        "biometric_threshold": payload.biometric_threshold,
        "risk_override": payload.risk_override,
    }


def _parse_metadata(raw_metadata: str | None) -> dict:
    if not raw_metadata:
        return {}
    try:
        parsed = json.loads(raw_metadata)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _normalize_investment_duration_days(duration_days: int | None) -> int:
    days = int(duration_days or 30)
    return days


def _allowed_investment_periods_text() -> str:
    return ", ".join(str(item) for item in INVESTMENT_ALLOWED_DURATIONS_DAYS)


def _compute_investment_profit(amount: float, duration_days: int, annual_rate_pct: float) -> tuple[float, float, float]:
    gross_profit = round(float(amount) * (float(annual_rate_pct) / 100.0) * (float(duration_days) / 365.0), 2)
    profit_fee = round(max(gross_profit, 0.0) * INVESTMENT_PROFIT_FEE_RATE, 2)
    net_profit = round(max(gross_profit - profit_fee, 0.0), 2)
    return gross_profit, profit_fee, net_profit


def _investment_otp_context(user_id: int, request_id: str, amount: float, duration_days: int) -> tuple[str, str]:
    identity = f"investment:{int(user_id)}:{request_id}"
    canonical = f"{int(user_id)}:{request_id}:{int(round(float(amount) * 100))}:{int(duration_days)}"
    return identity, hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _as_aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_iso_utc(dt_raw: str | None) -> datetime | None:
    if not dt_raw:
        return None
    try:
        dt = datetime.fromisoformat(str(dt_raw).replace("Z", "+00:00"))
        return _as_aware_utc(dt)
    except Exception:
        return None


async def _verify_investment_pin(db: AsyncSession, user_id: int, pin: str) -> None:
    pin = str(pin or "").strip()
    if len(pin) != 4 or not pin.isdigit():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter your 4-digit transaction PIN.")

    result = await db.execute(select(User).filter(User.id == user_id).with_for_update())
    pin_user = result.scalars().first()
    if not pin_user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Please sign in again.")

    locked_until = pin_user.pin_locked_until
    if locked_until is not None:
        if locked_until.tzinfo is None:
            locked_until = locked_until.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) < locked_until:
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail="PIN verification is temporarily locked. Please try again later.",
            )

    stored_pin = pin_user.pin_hash or pin_user.password_hash
    if not verify_pin(pin, stored_pin):
        pin_user.failed_pin_attempts = int(pin_user.failed_pin_attempts or 0) + 1
        if pin_user.failed_pin_attempts >= 3:
            pin_user.pin_locked_until = datetime.utcnow() + timedelta(minutes=5)
        db.add(pin_user)
        await db.commit()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Transaction PIN was not accepted.")

    pin_user.failed_pin_attempts = 0
    pin_user.pin_locked_until = None
    db.add(pin_user)


@router.post("/airtime", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def purchase_airtime(
    request: AirtimePurchaseRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    try:
        phone = normalize_ghana_number(request.phone_number)
        if not phone or len(phone) != 10 or not phone.isdigit():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter a valid 10-digit phone number.")
        network = str(request.network or "").strip().upper()
        if network == "TELECEL":
            network = "VODAFONE"
        if network not in {"MTN", "VODAFONE", "AIRTELTIGO"}:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose MTN, Telecel, or AirtelTigo.")
        wallet = (await db.execute(
            select(Wallet).where(Wallet.user_id == current_user.id).with_for_update()
        )).scalars().first()
        if wallet is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
        transaction, outbox_id = await create_manual_airtime_order(
            db,
            user=current_user,
            wallet=wallet,
            amount=request.amount,
            phone=phone,
            network=network,
            idempotency_key=idempotency_key,
        )
        await db.commit()
        await db.refresh(transaction)
        schedule_manual_airtime_email(outbox_id)
        return transaction
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    finally:
        await db.close()


@router.post("/data", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def purchase_data_bundle(
    request: DataPurchaseRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    try:
        normalized_phone = normalize_ghana_number(request.phone_number)
        if not normalized_phone or len(normalized_phone) != 10 or not normalized_phone.isdigit():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter a valid 10-digit phone number.")
        metadata = _security_metadata(request)
        metadata.update(
            {
                "network": request.network,
                "phone_number": normalized_phone,
                "bundle_code": request.bundle_code,
                "provider": request.provider,
                "cost_price": request.cost_price,
            }
        )
        return await transaction_engine.process_transaction(
            user_id=current_user.id,
            transaction_type=TransactionType.DATA,
            amount=request.amount,
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    finally:
        await db.close()


@router.post("/escrow/create", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def create_escrow(
    request: EscrowCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    try:
        await _verify_investment_pin(db, current_user.id, request.pin.get_secret_value())
        recipient_wallet_id = normalize_ghana_number(request.recipient_wallet_id or "").strip()
        if not recipient_wallet_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="recipient_wallet_id (registered number) is required.",
            )
        if len(recipient_wallet_id) != 10 or not recipient_wallet_id.isdigit():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="recipient_wallet_id must be a valid 10-digit registered number.",
            )
        if request.amount < ESCROW_MIN_DEAL_AMOUNT_GHS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Minimum escrow deal amount is GHS {ESCROW_MIN_DEAL_AMOUNT_GHS:.2f}.",
            )
        if request.amount <= ESCROW_RELEASE_FEE_GHS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Deal amount must exceed GHS {ESCROW_RELEASE_FEE_GHS:.2f} so receiver net remains positive.",
            )

        recipient_result = await db.execute(
            select(User).filter(
                (User.momo_number == recipient_wallet_id) | (User.phone_number == recipient_wallet_id)
            )
        )
        recipient = recipient_result.scalars().first()
        if not recipient or not recipient.is_active or not recipient.is_verified:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Recipient not found. Use an active verified registered number.",
            )
        if recipient.id == current_user.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Recipient must be a different user.",
            )

        resolved_recipient_number = normalize_ghana_number(
            str(recipient.momo_number or recipient.phone_number or recipient_wallet_id)
        )

        # Security assertions and risk limits are owned by the server.
        metadata = {
            "pin_verified": True,
            "biometric_verified": False,
            "channel": "APP",
            "daily_limit": 10000.0,
            "biometric_threshold": 2500.0,
            "risk_override": False,
        }
        metadata.update(
            {
                "recipient_id": recipient.id,
                "recipient_wallet_id": resolved_recipient_number,
                "description": request.description,
                "fee": ESCROW_CREATE_FEE_GHS,
                "release_fee": ESCROW_RELEASE_FEE_GHS,
                "receiver_net_amount": max(float(request.amount) - ESCROW_RELEASE_FEE_GHS, 0.0),
                "deal_status": "active",
                "release_approvals": {"sender": False, "recipient": False},
                "deal_created_at": datetime.utcnow().isoformat(),
                "escrow_fee_currency": "GHS",
            }
        )
        return await transaction_engine.process_transaction(
            user_id=current_user.id,
            transaction_type=TransactionType.ESCROW_CREATE,
            amount=request.amount,
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    finally:
        await db.close()


@router.post("/escrow/release", response_model=dict, status_code=status.HTTP_200_OK)
async def release_escrow(
    request: EscrowReleaseRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    if not request.escrow_deal_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Escrow deal ID is required. Use /transactions/escrow/{deal_id}/release.",
        )
    return await release_escrow_deal(
        deal_id=request.escrow_deal_id,
        request=EscrowReleaseApprovalRequest(pin=request.pin),
        db=db,
        current_user=current_user,
        transaction_engine=transaction_engine,
    )


@router.get("/escrow/deals", response_model=List[dict], status_code=status.HTTP_200_OK)
async def get_escrow_deals(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List only deals where the signed-in user is the sender or recipient."""
    try:
        tx_result = await db.execute(
            select(Transaction)
            .filter(
                Transaction.type == TransactionType.ESCROW_CREATE,
                (Transaction.user_id == current_user.id)
                | Transaction.metadata_json.like(f'%"recipient_id"%{int(current_user.id)}%'),
            )
            .order_by(Transaction.timestamp.desc())
            .limit(100)
        )
        all_deals = tx_result.scalars().all()
        participant_ids = set()
        parsed = []
        for deal in all_deals:
            metadata = _parse_metadata(deal.metadata_json)
            try:
                recipient_id = int(metadata.get("recipient_id"))
            except (TypeError, ValueError):
                continue
            if int(deal.user_id) != int(current_user.id) and recipient_id != int(current_user.id):
                continue
            participant_ids.update((int(deal.user_id), recipient_id))
            parsed.append((deal, metadata, recipient_id))
        users_result = await db.execute(select(User).filter(User.id.in_(participant_ids))) if participant_ids else None
        participants = {
            int(user.id): user
            for user in (users_result.scalars().all() if users_result is not None else [])
        }

        output = []
        for deal, metadata, recipient_id in parsed:
            deal_status = metadata.get("deal_status", "active")
            sender = participants.get(int(deal.user_id))
            recipient = participants.get(recipient_id)
            role = "sender" if int(deal.user_id) == int(current_user.id) else "recipient"
            approvals = metadata.get("release_approvals")
            if not isinstance(approvals, dict):
                approvals = {"sender": False, "recipient": False}
            sender_name = str(getattr(sender, "full_name", None) or "Sender")
            recipient_name = str(getattr(recipient, "full_name", None) or "Recipient")
            sender_number = normalize_ghana_number(str(
                getattr(sender, "momo_number", None) or getattr(sender, "phone_number", None) or ""
            ))
            recipient_number = normalize_ghana_number(str(
                metadata.get("recipient_wallet_id")
                or getattr(recipient, "momo_number", None)
                or getattr(recipient, "phone_number", None)
                or ""
            ))
            masked_number = lambda number: f"••••{number[-4:]}" if len(number) >= 4 else "Not available"
            output.append(
                {
                    "deal_id": deal.id,
                    "amount": float(deal.amount or 0.0),
                    "fee": float(metadata.get("fee", 0.0) or 0.0),
                    "create_fee": float(metadata.get("fee", 0.0) or 0.0),
                    "release_fee": float(metadata.get("release_fee", ESCROW_RELEASE_FEE_GHS) or 0.0),
                    "receiver_net_amount": float(metadata.get(
                        "receiver_net_amount",
                        max(float(deal.amount or 0.0) - ESCROW_RELEASE_FEE_GHS, 0.0),
                    )),
                    "currency": deal.currency,
                    "status": deal_status,
                    "role": role,
                    "sender_user_id": int(deal.user_id),
                    "sender_name": sender_name,
                    "sender_number": masked_number(sender_number),
                    "recipient_user_id": recipient_id,
                    "recipient_name": recipient_name,
                    "recipient_wallet_id": masked_number(recipient_number),
                    "release_approvals": {
                        "sender": bool(approvals.get("sender")),
                        "recipient": bool(approvals.get("recipient")),
                    },
                    "my_release_approved": bool(approvals.get(role)),
                    "description": metadata.get("description") or f"Escrow Deal #{deal.id}",
                    "created_at": deal.timestamp.isoformat() if deal.timestamp else None,
                    "released_at": metadata.get("released_at"),
                    "disputed_at": metadata.get("disputed_at"),
                    "dispute_reason": metadata.get("dispute_reason"),
                    "resolved_at": metadata.get("resolved_at"),
                    "resolution_winner": metadata.get("resolution_winner"),
                    "release_transaction_id": metadata.get("release_transaction_id"),
                }
            )
        return output
    finally:
        await db.close()


@router.post("/escrow/{deal_id}/release", response_model=dict, status_code=status.HTTP_200_OK)
@router.post("/escrow/{deal_id}/approve-release", response_model=dict, status_code=status.HTTP_200_OK)
async def release_escrow_deal(
    deal_id: int,
    request: EscrowReleaseApprovalRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    """Record one participant's release approval; release only after both approve."""
    try:
        deal_result = await db.execute(
            select(Transaction).filter(
                Transaction.id == deal_id,
                Transaction.type == TransactionType.ESCROW_CREATE,
            ).with_for_update()
        )
        deal_tx = deal_result.scalars().first()
        if not deal_tx:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Escrow deal not found.")

        metadata = _parse_metadata(deal_tx.metadata_json)
        recipient_id = metadata.get("recipient_id")
        try:
            recipient_id_int = int(recipient_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Escrow deal recipient is invalid.")
        sender_id = int(deal_tx.user_id)
        if int(current_user.id) == sender_id:
            role = "sender"
        elif int(current_user.id) == recipient_id_int:
            role = "recipient"
        else:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Escrow deal not found.")

        deal_status = str(metadata.get("deal_status", "active") or "active").lower()
        if deal_status == "released":
            release_id = metadata.get("release_transaction_id")
            release_result = await db.execute(
                select(Transaction).filter(
                    Transaction.id == release_id,
                    Transaction.type == TransactionType.ESCROW_RELEASE,
                )
            ) if release_id else None
            release_tx = release_result.scalars().first() if release_result is not None else None
            return {
                "deal_id": deal_id,
                "status": "released",
                "release_transaction_id": int(release_tx.id) if release_tx else None,
                "amount": float(deal_tx.amount or 0.0),
                "release_fee": float(metadata.get("release_fee", ESCROW_RELEASE_FEE_GHS) or 0.0),
                "receiver_net_amount": float(metadata.get("receiver_net_amount", 0.0) or 0.0),
                "message": "This escrow deal has already been released.",
            }
        if deal_status == "disputed":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Escrow deal is under dispute.")
        if deal_status not in {"active", "release_pending"}:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Escrow deal is not available for approval.")

        approvals = metadata.get("release_approvals")
        if not isinstance(approvals, dict):
            approvals = {"sender": False, "recipient": False}
        if approvals.get(role):
            return {
                "deal_id": deal_id,
                "status": "release_pending",
                "my_release_approved": True,
                "release_approvals": approvals,
                "amount": float(deal_tx.amount or 0.0),
                "release_fee": float(metadata.get("release_fee", ESCROW_RELEASE_FEE_GHS) or 0.0),
                "receiver_net_amount": float(metadata.get("receiver_net_amount", 0.0) or 0.0),
                "message": "Your approval is recorded. The other participant must also approve.",
            }

        # Verify only after participant authorization so unrelated users cannot
        # cause a PIN lockout through guessed escrow identifiers.
        await _verify_investment_pin(db, current_user.id, request.pin.get_secret_value())

        approvals[role] = True
        metadata["release_approvals"] = approvals
        metadata["deal_status"] = "release_pending"
        metadata["last_approval_at"] = datetime.utcnow().isoformat()
        deal_tx.metadata_json = json.dumps(metadata)
        db.add(deal_tx)

        amount = float(deal_tx.amount or 0.0)
        release_fee = float(metadata.get("release_fee", ESCROW_RELEASE_FEE_GHS) or 0.0)
        receiver_net = float(metadata.get("receiver_net_amount", max(amount - release_fee, 0.0)) or 0.0)
        if not (bool(approvals.get("sender")) and bool(approvals.get("recipient"))):
            await db.commit()
            return {
                "deal_id": deal_id,
                "status": "release_pending",
                "my_release_approved": True,
                "release_approvals": approvals,
                "amount": amount,
                "release_fee": release_fee,
                "receiver_net_amount": receiver_net,
                "message": "Your approval is recorded. Funds will release after the other participant approves.",
            }

        recipient_result = await db.execute(select(User).filter(User.id == recipient_id_int))
        recipient = recipient_result.scalars().first()
        if not recipient or not recipient.is_active or not recipient.is_verified:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Escrow recipient user is inactive, unverified, or missing.",
            )

        recipient_wallet_id = normalize_ghana_number(
            str(metadata.get("recipient_wallet_id") or recipient.momo_number or recipient.phone_number or "")
        )
        if len(recipient_wallet_id) != 10 or not recipient_wallet_id.isdigit():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Escrow recipient registered number is invalid.",
            )

        release_tx = await transaction_engine.process_transaction(
            user_id=sender_id,
            transaction_type=TransactionType.ESCROW_RELEASE,
            amount=float(deal_tx.amount),
            metadata={
                "recipient_id": recipient_id_int,
                "recipient_wallet_id": recipient_wallet_id,
                "release_note": f"Released from escrow deal #{deal_id}",
                "escrow_deal_id": deal_id,
                "fee": ESCROW_RELEASE_FEE_GHS,
                "escrow_fee_currency": "GHS",
                "pin_verified": True,
                "biometric_verified": False,
                "channel": "APP",
                "daily_limit": 100000.0,
                "biometric_threshold": 2500.0,
            },
        )

        return {
            "deal_id": deal_id,
            "status": "released",
            "release_transaction_id": int(release_tx.id),
            "amount": amount,
            "release_fee": release_fee,
            "receiver_net_amount": receiver_net,
            "message": "Both participants approved. Funds were released to the recipient.",
        }
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    finally:
        await db.close()


@router.post("/escrow/{deal_id}/dispute", response_model=dict, status_code=status.HTTP_200_OK)
async def dispute_escrow_deal(
    deal_id: int,
    reason: str = "Dispute raised by user",
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Allow either participant to freeze the deal for review."""
    try:
        deal_result = await db.execute(
            select(Transaction).filter(
                Transaction.id == deal_id,
                Transaction.type == TransactionType.ESCROW_CREATE,
            ).with_for_update()
        )
        deal_tx = deal_result.scalars().first()
        if not deal_tx:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Escrow deal not found.")

        metadata = _parse_metadata(deal_tx.metadata_json)
        try:
            participant_ids = {int(deal_tx.user_id), int(metadata.get("recipient_id"))}
        except (TypeError, ValueError):
            participant_ids = {int(deal_tx.user_id)}
        if int(current_user.id) not in participant_ids:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Escrow deal not found.")

        deal_status = str(metadata.get("deal_status", "active") or "active").lower()
        if deal_status == "released":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Cannot dispute a released deal.")
        if deal_status == "disputed":
            return {"deal_id": deal_id, "status": "disputed", "message": "This deal is already under review."}

        sender_wallet = (await db.execute(
            select(Wallet).where(Wallet.user_id == int(deal_tx.user_id)).with_for_update()
        )).scalars().first()
        if not sender_wallet or float(sender_wallet.escrow_balance or 0) < float(deal_tx.amount or 0):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This escrow balance needs support review before the dispute can be frozen.",
            )

        metadata["deal_status"] = "disputed"
        metadata["disputed_at"] = datetime.utcnow().isoformat()
        metadata["dispute_reason"] = " ".join(str(reason or "Dispute raised by participant").split())[:240]
        metadata["dispute_hold_account"] = "dispute_review"
        deal_tx.metadata_json = json.dumps(metadata)
        db.add(deal_tx)
        await LedgerService(db).create_journal_entry(
            description=f"Escrow deal #{deal_id} segregated for admin dispute review",
            ledger_entries_data=[
                {"account_name": "Customer Escrow (Liability)", "debit": float(deal_tx.amount or 0)},
                {"account_name": "Escrow Dispute Review (Liability)", "credit": float(deal_tx.amount or 0)},
            ],
            auto_commit=False,
        )
        admins = (await db.execute(
            select(User).where(or_(
                User.is_admin.is_(True),
                User.role.in_(["admin", "super_admin"]),
            ))
        )).scalars().all()
        for admin in admins:
            db.add(UserNotification(
                user_id=admin.id,
                transaction_id=deal_tx.id,
                notification_type="escrow_dispute",
                title="Escrow dispute requires review",
                message=f"Escrow deal #{deal_id} for GHS {float(deal_tx.amount or 0):,.2f} was frozen for admin review.",
                dedupe_key=f"escrow-dispute:{deal_id}:admin:{admin.id}",
            ))
        await db.commit()
        return {"deal_id": deal_id, "status": "disputed", "message": "Deal frozen for review."}
    finally:
        await db.close()


@router.post("/investment/otp")
async def send_investment_otp(
    request: InvestmentOTPRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    otp_service: OTPService = Depends(get_otp_service),
):
    try:
        _enforce_rate_limit(
            "investment_otp",
            str(current_user.id),
            http_request.client.host if http_request.client else None,
        )
        request_id = str(request.request_id or "").strip()
        if not request_id.isalnum():
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid investment request reference.")
        duration_days = _normalize_investment_duration_days(request.duration_days)
        if duration_days not in INVESTMENT_ALLOWED_DURATIONS_DAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Choose an available investment period: {_allowed_investment_periods_text()} days.",
            )
        if request.amount < INVESTMENT_MIN_AMOUNT_GHS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Minimum investment amount is GHS {INVESTMENT_MIN_AMOUNT_GHS:.2f}.",
            )
        pin = request.pin.get_secret_value().strip()
        await _verify_investment_pin(db, current_user.id, pin)

        wallet = (await db.execute(
            select(Wallet).where(Wallet.user_id == current_user.id).with_for_update()
        )).scalars().first()
        if wallet is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
        if float(wallet.balance or 0) < float(request.amount):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Insufficient available balance for this investment.")
        if not str(current_user.email or "").strip():
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Add a verified email to your account before investing.")

        # Release the wallet row lock before contacting the email provider. The
        # create endpoint locks and rechecks the balance immediately before debit.
        await db.commit()
        identity, binding = _investment_otp_context(
            current_user.id, request_id, request.amount, duration_days
        )
        _, send_result = await otp_service.issue_otp(
            identity,
            purpose="investment",
            recipient_email=current_user.email,
            allow_refresh=False,
            binding=binding,
        )
        dispatch_status = str((send_result or {}).get("status", "") or "").strip().lower()
        if dispatch_status not in {"queued", "already_sent"}:
            detail = str((send_result or {}).get("detail", "") or "").strip()
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail or "We could not send your investment code. Please try again.")
        return {
            "message": "A 6-digit investment code was sent to your registered email. It expires in 2 minutes.",
            "already_sent": dispatch_status == "already_sent",
        }
    finally:
        await db.close()


@router.post("/investment/create", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def create_investment(
    request: InvestmentCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
    otp_service: OTPService = Depends(get_otp_service),
):
    try:
        request_id = str(request.request_id or "").strip()
        if request_id:
            if not request_id.isalnum():
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid investment request reference.")
            duplicate_result = await db.execute(
                select(Transaction)
                .filter(
                    Transaction.user_id == current_user.id,
                    Transaction.type == TransactionType.INVESTMENT_CREATE,
                    Transaction.metadata_json.contains(f'"client_request_id": "{request_id}"'),
                )
                .order_by(Transaction.id.desc())
                .limit(1)
            )
            duplicate_transaction = duplicate_result.scalars().first()
            if duplicate_transaction:
                await db.commit()
                await db.refresh(duplicate_transaction)
                return duplicate_transaction

        if request.amount < INVESTMENT_MIN_AMOUNT_GHS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Minimum investment amount is GHS {INVESTMENT_MIN_AMOUNT_GHS:.2f}.",
            )

        duration_days = _normalize_investment_duration_days(request.duration_days)
        if duration_days < INVESTMENT_MIN_DAYS or duration_days > INVESTMENT_MAX_DAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Investment duration must be between {INVESTMENT_MIN_DAYS} and {INVESTMENT_MAX_DAYS} days.",
            )
        if duration_days not in INVESTMENT_ALLOWED_DURATIONS_DAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Unsupported investment period selected. "
                    f"Choose one of: {_allowed_investment_periods_text()} days."
                ),
            )

        pin = request.pin.get_secret_value().strip() if request.pin else ""
        await _verify_investment_pin(db, current_user.id, pin)
        wallet = (await db.execute(
            select(Wallet).where(Wallet.user_id == current_user.id).with_for_update()
        )).scalars().first()
        if wallet is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found.")
        if float(wallet.balance or 0) < float(request.amount):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Insufficient available balance for this investment.")
        if not request_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Refresh the investment request and try again.")
        identity, binding = _investment_otp_context(
            current_user.id, request_id, request.amount, duration_days
        )
        if not await otp_service.verify_otp(
            identity,
            request.otp,
            purpose="investment",
            recipient_email=current_user.email,
            binding=binding,
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="That investment code is invalid, expired, or belongs to different investment details. Request a new code.",
            )

        annual_rate_pct = INVESTMENT_RISK_FREE_ANNUAL_RATE
        gross_profit, profit_fee, net_profit = _compute_investment_profit(
            amount=float(request.amount),
            duration_days=duration_days,
            annual_rate_pct=annual_rate_pct,
        )
        maturity_at = (datetime.utcnow() + timedelta(days=duration_days)).isoformat()

        metadata = _security_metadata(request)
        # The client cannot assert PIN verification: only the server-side check above can.
        metadata["pin_verified"] = True
        metadata.update(
            {
                "plan_name": request.plan_name or f"Standard {duration_days}D Plan",
                "duration_days": duration_days,
                "expected_rate": annual_rate_pct,
                "projected_gross_profit": gross_profit,
                "projected_profit_fee": profit_fee,
                "projected_net_profit": net_profit,
                "profit_fee_rate": INVESTMENT_PROFIT_FEE_RATE,
                "investment_status": "active",
                "investment_created_at": datetime.utcnow().isoformat(),
                "maturity_at": maturity_at,
                "investment_currency": "GHS",
                "client_request_id": request_id or None,
            }
        )
        # Reserve whatever admin revenue is available now. The principal can
        # still be invested when revenue is low; any unreserved profit must be
        # backed by new revenue before the maturity payout is released.
        allocations = await allocate_investment_profit_from_revenue(
            db, net_profit, allow_partial=True
        )
        reserved_profit = sum(
            (Decimal(str(item.get("amount", 0) or 0)) for item in allocations),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        metadata["profit_reserve_amount"] = float(reserved_profit)
        metadata["profit_reserve_allocations"] = allocations
        return await transaction_engine.process_transaction(
            user_id=current_user.id,
            transaction_type=TransactionType.INVESTMENT_CREATE,
            amount=request.amount,
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    finally:
        await db.close()


@router.post("/investment/payout", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def payout_investment(
    request: InvestmentPayoutRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    try:
        if not request.investment_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Investment ID is required to process payout.",
            )

        pin = request.pin.get_secret_value().strip() if request.pin else ""
        await _verify_investment_pin(db, current_user.id, pin)

        investment_result = await db.execute(
            select(Transaction).filter(
                Transaction.id == request.investment_id,
                Transaction.user_id == current_user.id,
                Transaction.type == TransactionType.INVESTMENT_CREATE,
            ).with_for_update()
        )
        investment_tx = investment_result.scalars().first()
        if not investment_tx:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Investment plan not found.")

        investment_metadata = _parse_metadata(investment_tx.metadata_json)
        investment_status = str(investment_metadata.get("investment_status", "active")).strip().lower()
        if investment_status in {"paid_out", "closed"}:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Investment has already been paid out.")
        if investment_status != "active":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Investment is not active for payout.")

        duration_days = _normalize_investment_duration_days(investment_metadata.get("duration_days"))
        if duration_days < INVESTMENT_MIN_DAYS or duration_days > INVESTMENT_MAX_DAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Stored investment duration is invalid ({duration_days} days).",
            )
        if duration_days not in INVESTMENT_ALLOWED_DURATIONS_DAYS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Stored investment period is invalid ({duration_days} days). "
                    f"Allowed periods: {_allowed_investment_periods_text()} days."
                ),
            )

        maturity_at_dt = _parse_iso_utc(investment_metadata.get("maturity_at"))
        if maturity_at_dt is None:
            created_at = _as_aware_utc(investment_tx.timestamp)
            if created_at is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Investment timestamp is missing. Cannot calculate maturity.",
                )
            maturity_at_dt = created_at + timedelta(days=duration_days)
        now_utc = datetime.now(timezone.utc)
        if now_utc < maturity_at_dt:
            days_left = max((maturity_at_dt.date() - now_utc.date()).days, 0)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Investment not yet mature. {days_left} day(s) remaining (matures {maturity_at_dt.date().isoformat()}).",
            )

        principal_amount = float(investment_tx.amount or 0.0)
        annual_rate_pct = float(investment_metadata.get("expected_rate", INVESTMENT_RISK_FREE_ANNUAL_RATE) or INVESTMENT_RISK_FREE_ANNUAL_RATE)
        gross_profit, profit_fee, net_profit = _compute_investment_profit(
            amount=principal_amount,
            duration_days=duration_days,
            annual_rate_pct=annual_rate_pct,
        )

        metadata = _security_metadata(request)
        metadata["pin_verified"] = True
        metadata.update(
            {
                "investment_id": investment_tx.id,
                "plan_name": investment_metadata.get("plan_name") or request.plan_name or f"Standard {duration_days}D Plan",
                "duration_days": duration_days,
                "expected_rate": annual_rate_pct,
                "gross_profit": gross_profit,
                "fee": profit_fee,
                "profit_fee_rate": INVESTMENT_PROFIT_FEE_RATE,
                "gain": net_profit,
                "maturity_at": maturity_at_dt.isoformat(),
                "payout_currency": "GHS",
            }
        )
        net_profit_cents = Decimal(str(net_profit)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        reserved_amount = Decimal(str(investment_metadata.get("profit_reserve_amount", 0) or 0)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        reserve_allocations = investment_metadata.get("profit_reserve_allocations")
        reserve_total = sum(
            (Decimal(str(item.get("amount", 0) or 0)) for item in reserve_allocations if isinstance(item, dict)),
            Decimal("0.00"),
        ) if isinstance(reserve_allocations, list) else Decimal("0.00")
        if reserve_total.quantize(Decimal("0.01")) != reserved_amount or reserved_amount > net_profit_cents:
            raise HTTPException(status_code=400, detail="Investment profit reserve is invalid. Contact support.")
        metadata["profit_reserve_amount"] = float(reserved_amount)
        metadata["profit_reserve_allocations"] = reserve_allocations if isinstance(reserve_allocations, list) else []
        remaining_profit = (net_profit_cents - reserved_amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if remaining_profit > 0:
            # Reserve any still-unfunded amount from current admin revenue before
            # paying the customer. The transaction engine journals both sources.
            metadata["profit_direct_revenue_allocations"] = await allocate_investment_profit_from_revenue(
                db, float(remaining_profit)
            )
        # Persist the closed state in the same transaction as the wallet credit.
        # TransactionEngine commits both together, preventing a retry from paying twice.
        investment_metadata["investment_status"] = "paid_out"
        investment_metadata["paid_out_at"] = datetime.utcnow().isoformat()
        investment_metadata["realized_gross_profit"] = gross_profit
        investment_metadata["realized_profit_fee"] = profit_fee
        investment_metadata["realized_net_profit"] = net_profit
        # TransactionEngine commits the payout transaction and wallet credit.
        # Persist the closed investment state before calling it so both changes
        # land in that same commit. A retry after a timeout can then never pay
        # out an investment whose credit already succeeded.
        investment_tx.metadata_json = json.dumps(investment_metadata)
        db.add(investment_tx)
        payout_tx = await transaction_engine.process_transaction(
            user_id=current_user.id,
            transaction_type=TransactionType.INVESTMENT_PAYOUT,
            amount=principal_amount,
            metadata=metadata,
        )

        investment_metadata["payout_transaction_id"] = payout_tx.id
        investment_tx.metadata_json = json.dumps(investment_metadata)
        db.add(investment_tx)
        await db.commit()
        await db.refresh(payout_tx)
        return payout_tx
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    finally:
        await db.close()


@router.post("/card/spend", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def spend_with_virtual_card(
    request: CardSpendRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
):
    try:
        metadata = _security_metadata(request)
        metadata.update(
            {
                "card_id": request.card_id,
                "merchant_name": request.merchant_name,
                "merchant_country": request.merchant_country,
                "fee": request.fee,
                "fx_margin": request.fx_margin,
                "use_card_balance": request.use_card_balance,
                "extra_metadata": request.extra_metadata,
            }
        )
        return await transaction_engine.process_transaction(
            user_id=current_user.id,
            transaction_type=TransactionType.CARD_SPEND,
            amount=request.amount,
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    finally:
        await db.close()
