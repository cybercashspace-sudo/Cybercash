from __future__ import annotations

import hashlib
import json
import uuid
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.transaction_types import TransactionType
from backend.database import get_db
from backend.dependencies.auth import get_current_user
from backend.models import BillOrderEmailOutbox, Transaction, User, Wallet
from backend.services.ledger_service import LedgerService, get_ledger_service
from backend.schemas.bill_order import ManualBillOrderCreate
from backend.schemas.transaction import TransactionResponse


router = APIRouter(prefix="/api/bills", tags=["Bills"])


@router.post("/orders", response_model=TransactionResponse, status_code=status.HTTP_201_CREATED)
async def create_manual_bill_order(
    request: ManualBillOrderCreate,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    ledger_service: LedgerService = Depends(get_ledger_service),
):
    try:
        biller = " ".join(str(request.biller or "").split())
        account_number = " ".join(str(request.account_number or "").split())
        reference = " ".join(str(request.reference or "").split())[:120]
        if not biller or not account_number:
            raise HTTPException(status_code=400, detail="Enter the biller and account or meter number.")
        amount = Decimal(str(request.amount)).quantize(Decimal("0.01"))
        if amount <= 0:
            raise HTTPException(status_code=400, detail="Enter a valid bill amount.")

        client_key = str(http_request.headers.get("Idempotency-Key") or "").strip()
        if len(client_key) > 200:
            raise HTTPException(status_code=400, detail="Invalid request key.")
        idempotency_key = (
            hashlib.sha256(f"bill:{current_user.id}:{client_key}".encode("utf-8")).hexdigest()
            if client_key
            else uuid.uuid4().hex
        )

        def matches_existing(transaction: Transaction) -> bool:
            try:
                existing_metadata = json.loads(transaction.metadata_json or "{}")
            except (TypeError, ValueError):
                existing_metadata = {}
            return (
                transaction.user_id == current_user.id
                and transaction.type == "BILL_PAYMENT"
                and Decimal(str(transaction.amount)).quantize(Decimal("0.01")) == amount
                and existing_metadata.get("biller") == biller
                and existing_metadata.get("account_number") == account_number
                and (existing_metadata.get("reference") or "") == reference
            )

        existing = (
            await db.execute(select(Transaction).where(Transaction.idempotency_key == idempotency_key))
        ).scalars().first()
        if existing is not None:
            if not matches_existing(existing):
                raise HTTPException(status_code=409, detail="This request key was already used for a different order.")
            return existing

        wallet = (
            await db.execute(select(Wallet).where(Wallet.user_id == current_user.id).with_for_update())
        ).scalars().first()
        if wallet is None:
            raise HTTPException(status_code=404, detail="Wallet not found.")
        # Serialize same-user requests and re-check after the wallet lock.
        existing = (
            await db.execute(select(Transaction).where(Transaction.idempotency_key == idempotency_key))
        ).scalars().first()
        if existing is not None:
            if not matches_existing(existing):
                raise HTTPException(status_code=409, detail="This request key was already used for a different order.")
            return existing
        if wallet.balance < amount:
            raise HTTPException(status_code=400, detail="Insufficient wallet balance for this bill.")

        wallet.balance -= amount
        transaction = Transaction(
            user_id=current_user.id,
            wallet_id=wallet.id,
            type="BILL_PAYMENT",
            entry_type="debit",
            amount=amount,
            currency=wallet.currency or "GHS",
            status="pending",
            idempotency_key=idempotency_key,
            metadata_json=json.dumps({
                "biller": biller,
                "account_number": account_number,
                "reference": reference,
                "fulfillment": "manual",
            }),
        )
        db.add(wallet)
        db.add(transaction)
        await db.flush()
        transaction.metadata_json = json.dumps({
            "biller": biller,
            "account_number": account_number,
            "reference": reference,
            "reference_code": f"BILL-{transaction.id}",
            "fulfillment": "manual",
        })
        await ledger_service.create_journal_entry(
            description=f"Bill order {transaction.id} reserved for manual completion",
            ledger_entries_data=[
                {"account_name": "Customer Wallets (Liability)", "debit": str(amount), "credit": "0"},
                {"account_name": "Provider Orders Payable (Liability)", "debit": "0", "credit": str(amount)},
            ],
            transaction=transaction,
            auto_commit=False,
        )
        outbox = BillOrderEmailOutbox(
            transaction_id=transaction.id,
            idempotency_key=f"bill-order:{transaction.id}:operations",
        )
        db.add(outbox)
        await db.flush()
        outbox_id = int(outbox.id)
        await db.commit()
        await db.refresh(transaction)

        from backend.services.bill_order_email_outbox import schedule_bill_order_email

        schedule_bill_order_email(outbox_id)
        return transaction
    finally:
        await db.close()
