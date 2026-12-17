from fastapi import APIRouter, Depends, HTTPException, status, Header
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List
import json

from backend.database import get_db
from backend.models import User, VirtualCard, Wallet, Transaction
from backend.dependencies.auth import get_current_user
from backend.schemas.virtual_card import (
    VirtualCardCreate,
    VirtualCardLoadFunds,
    VirtualCardUpdateLimit,
    VirtualCardStatusUpdate,
    VirtualCardInDB,
    CardProcessorAuthorizationRequest,
    CardProcessorAuthorizationResponse,
)
from backend.services.virtual_card_service import VirtualCardService, get_virtual_card_service # New Import
from backend.services.transaction_engine import TransactionEngine, get_transaction_engine
from backend.core.transaction_types import TransactionType, normalize_transaction_type
from backend.core.config import settings

router = APIRouter(prefix="/virtualcards", tags=["Virtual Cards"])


async def _get_owned_virtual_card(db: AsyncSession, user_id: int, card_id: int) -> VirtualCard:
    result = await db.execute(
        select(VirtualCard).filter(
            VirtualCard.id == card_id,
            VirtualCard.user_id == user_id,
        )
    )
    card = result.scalars().first()
    if not card:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Virtual card not found or does not belong to user",
        )
    return card


async def _get_card_transactions(
    db: AsyncSession,
    user_id: int,
    card_id: int,
    *,
    limit: int | None = None,
) -> list[Transaction]:
    query = (
        select(Transaction)
        .filter(Transaction.user_id == user_id)
        .order_by(Transaction.timestamp.desc(), Transaction.id.desc())
    )
    # The screen needs recent activity only. Bound this read so card refresh
    # cost stays predictable for accounts with long transaction histories.
    if limit is not None and limit > 0:
        query = query.limit(limit)
    result = await db.execute(query)
    transactions = []
    for tx in result.scalars().all():
        tx_type = normalize_transaction_type(str(tx.type or ""))
        if tx_type not in {"CARD_LOAD", "CARD_SPEND", "CARD_WITHDRAW", "VIRTUAL_CARD_ISSUANCE_FEE"}:
            continue

        metadata = {}
        if tx.metadata_json:
            try:
                metadata = json.loads(tx.metadata_json)
            except Exception:
                metadata = {}

        tx_card_id = metadata.get("card_id") or metadata.get("virtual_card_id")
        if tx_card_id is None:
            continue
        if str(tx_card_id) != str(card_id):
            continue

        transactions.append(tx)

    return transactions

@router.post("/request", response_model=VirtualCardInDB, status_code=status.HTTP_201_CREATED)
async def request_virtual_card(
    card_request: VirtualCardCreate,
    db: AsyncSession = Depends(get_db), # Changed type hint
    current_user: User = Depends(get_current_user),
    virtual_card_service: VirtualCardService = Depends(get_virtual_card_service)
):
    """
    Request a new virtual card for the authenticated user.
    Issuance fee will be deducted from the user's primary wallet.
    """
    try:
        return await virtual_card_service.request_virtual_card(user_id=current_user.id, card_request=card_request)
    finally:
        await db.close()

@router.post("/{card_id}/load", response_model=VirtualCardInDB)
async def load_virtual_card(
    card_id: int,
    load_request: VirtualCardLoadFunds,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    virtual_card_service: VirtualCardService = Depends(get_virtual_card_service)
):
    """
    Load funds onto an existing virtual card from the user's primary wallet.
    """
    try:
        return await virtual_card_service.load_virtual_card_funds(user_id=current_user.id, card_id=card_id, load_request=load_request)
    finally:
        await db.close()

@router.put("/{card_id}/limit", response_model=VirtualCardInDB)
async def update_virtual_card_spending_limit(
    card_id: int,
    limit_request: VirtualCardUpdateLimit,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    virtual_card_service: VirtualCardService = Depends(get_virtual_card_service)
):
    """
    Update the spending limit of an existing virtual card.
    """
    try:
        return await virtual_card_service.update_virtual_card_spending_limit(user_id=current_user.id, card_id=card_id, limit_request=limit_request)
    finally:
        await db.close()


@router.patch("/{card_id}/status", response_model=VirtualCardInDB)
async def update_virtual_card_status(
    card_id: int,
    status_request: VirtualCardStatusUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    virtual_card_service: VirtualCardService = Depends(get_virtual_card_service)
):
    """
    Freeze/Unfreeze a virtual card by changing its status.
    """
    try:
        return await virtual_card_service.update_virtual_card_status(
            user_id=current_user.id,
            card_id=card_id,
            status_value=status_request.status
        )
    finally:
        await db.close()

@router.get("/me", response_model=List[VirtualCardInDB])
async def list_virtual_cards_for_user(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    virtual_card_service: VirtualCardService = Depends(get_virtual_card_service)
):
    """
    Retrieve all virtual cards for the current authenticated user.
    """
    try:
        return await virtual_card_service.get_user_virtual_cards(user_id=current_user.id)
    finally:
        await db.close()


@router.get("/{card_id}/statement")
async def get_virtual_card_statement(
    card_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Generate a PDF statement for a specific virtual card.
    """
    try:
        from backend.services.statement_service import StatementService

        card = await _get_owned_virtual_card(db, current_user.id, card_id)
        transactions = await _get_card_transactions(db, current_user.id, card_id)
        statement_service = StatementService()
        pdf_url = statement_service.generate_pdf(current_user, card, transactions)
        return {"url": pdf_url}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Failed to generate statement: {exc}")
    finally:
        await db.close()

@router.get("/{card_id}", response_model=VirtualCardInDB)
async def get_virtual_card_details(
    card_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    virtual_card_service: VirtualCardService = Depends(get_virtual_card_service)
):
    """
    Retrieve details of a specific virtual card for the current authenticated user.
    """
    try:
        return await virtual_card_service.get_virtual_card_details(user_id=current_user.id, card_id=card_id)
    finally:
        await db.close()


@router.get("/{card_id}/transactions", response_model=List[dict])
async def get_virtual_card_transactions(
    card_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Retrieve transaction history related to a specific virtual card.
    """
    try:
        await _get_owned_virtual_card(db, current_user.id, card_id)
        transactions = await _get_card_transactions(db, current_user.id, card_id, limit=300)
        filtered = []
        for tx in transactions:
            filtered.append({
                "id": tx.id,
                "type": tx.type,
                "amount": tx.amount,
                "currency": tx.currency,
                "status": tx.status,
                "timestamp": tx.timestamp.isoformat() if tx.timestamp else None,
                "metadata_json": tx.metadata_json,
            })

        return filtered
    finally:
        await db.close()


@router.post("/{card_id}/replace", response_model=VirtualCardInDB)
async def replace_virtual_card(
    card_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    virtual_card_service: VirtualCardService = Depends(get_virtual_card_service),
):
    """
    Reissue a card in place so the user keeps one live card row.
    """
    try:
        await _get_owned_virtual_card(db, current_user.id, card_id)
        return await virtual_card_service.replace_virtual_card(user_id=current_user.id, card_id=card_id)
    finally:
        await db.close()


@router.post("/processor/authorize", response_model=CardProcessorAuthorizationResponse, status_code=status.HTTP_200_OK)
async def authorize_virtual_card_spend(
    request: CardProcessorAuthorizationRequest,
    db: AsyncSession = Depends(get_db),
    transaction_engine: TransactionEngine = Depends(get_transaction_engine),
    x_card_processor_key: str | None = Header(default=None),
):
    try:
        configured_key = str(getattr(settings, "CARD_PROCESSOR_WEBHOOK_KEY", "") or "").strip()
        if not configured_key or x_card_processor_key != configured_key:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid processor key.")

        if not request.provider_card_id and not request.card_number:
            return CardProcessorAuthorizationResponse(
                approved=False,
                status="denied",
                reason="provider_card_id or card_number is required.",
            )

        query = select(VirtualCard)
        if request.provider_card_id:
            query = query.filter(VirtualCard.provider_card_id == request.provider_card_id)
        else:
            query = query.filter(VirtualCard.card_number == request.card_number)

        result = await db.execute(query.with_for_update())
        card = result.scalars().first()
        if not card:
            return CardProcessorAuthorizationResponse(approved=False, status="denied", reason="Card not found.")

        if str(card.status or "").strip().lower() != "active":
            return CardProcessorAuthorizationResponse(approved=False, status="denied", reason="Card is not active.")

        total_spend = request.amount + request.fee + request.fx_margin
        if card.spending_limit > 0 and total_spend > card.spending_limit:
            return CardProcessorAuthorizationResponse(
                approved=False,
                status="denied",
                reason="Card spending limit exceeded.",
            )

        wallet_result = await db.execute(select(Wallet).filter(Wallet.user_id == card.user_id))
        wallet = wallet_result.scalars().first()
        if not wallet:
            return CardProcessorAuthorizationResponse(approved=False, status="denied", reason="Wallet not found.")

        if wallet.balance < total_spend:
            return CardProcessorAuthorizationResponse(
                approved=False,
                status="denied",
                reason="Insufficient wallet balance.",
                wallet_balance_after=wallet.balance,
            )

        try:
            tx = await transaction_engine.process_transaction(
                user_id=card.user_id,
                transaction_type=TransactionType.CARD_SPEND,
                amount=request.amount,
                metadata={
                    "pin_verified": True,
                    "card_id": card.id,
                    "merchant_name": request.merchant_name,
                    "merchant_country": request.merchant_country,
                    "fee": request.fee,
                    "fx_margin": request.fx_margin,
                    "use_card_balance": False,
                    "channel": "CARD_NETWORK",
                    "provider_card_id": card.provider_card_id,
                    "processor_reference": request.processor_reference,
                },
            )
        except ValueError as exc:
            return CardProcessorAuthorizationResponse(approved=False, status="denied", reason=str(exc))

        await db.refresh(wallet)
        return CardProcessorAuthorizationResponse(
            approved=True,
            status="approved",
            transaction_id=tx.id,
            wallet_balance_after=wallet.balance,
        )
    finally:
        await db.close()
