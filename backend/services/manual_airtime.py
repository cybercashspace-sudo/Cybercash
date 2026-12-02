"""Shared persistence helpers for airtime orders completed by operations."""
from __future__ import annotations

import json
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.transaction_types import TransactionType
from backend.models import Agent, AirtimeOrderEmailOutbox, Transaction, User, Wallet


async def create_manual_airtime_order(
    db: AsyncSession,
    *,
    user: User,
    wallet: Wallet,
    amount: Decimal | float,
    phone: str,
    network: str,
    idempotency_key: str | None = None,
    agent: Agent | None = None,
    transaction_type: str = TransactionType.AIRTIME,
    funding_source: str = "wallet",
) -> tuple[Transaction, int]:
    """Reserve funds and atomically create a pending order and its email job."""
    normalized_amount = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if normalized_amount <= 0:
        raise ValueError("Airtime amount must be positive.")

    if idempotency_key:
        existing = (await db.execute(
            select(Transaction).where(Transaction.idempotency_key == idempotency_key)
        )).scalars().first()
        if existing:
            existing_meta = json.loads(existing.metadata_json or "{}")
            if (
                Decimal(str(existing.amount)).quantize(Decimal("0.01")) != normalized_amount
                or str(existing_meta.get("phone") or "") != phone
                or str(existing_meta.get("network") or "") != network
                or existing.user_id != user.id
            ):
                raise ValueError("This order key was already used for a different request.")
            outbox = (await db.execute(
                select(AirtimeOrderEmailOutbox).where(AirtimeOrderEmailOutbox.transaction_id == existing.id)
            )).scalars().first()
            return existing, int(outbox.id) if outbox else 0

    if funding_source == "agent_float":
        if agent is None or Decimal(str(agent.float_balance or 0)) < normalized_amount:
            raise ValueError("Insufficient agent float to reserve this airtime order.")
        agent.float_balance = Decimal(str(agent.float_balance or 0)) - normalized_amount
    else:
        if Decimal(str(wallet.balance or 0)) < normalized_amount:
            raise ValueError("Insufficient wallet balance to reserve this airtime order.")
        wallet.balance = Decimal(str(wallet.balance or 0)) - normalized_amount

    metadata = {
        "network": network,
        "phone": phone,
        "reference": "pending",
        "fulfillment": "manual",
        "funding_source": funding_source,
    }
    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        agent_id=agent.id if agent else None,
        type=transaction_type,
        entry_type="debit",
        amount=normalized_amount,
        currency=wallet.currency or "GHS",
        status="pending",
        idempotency_key=idempotency_key,
        metadata_json=json.dumps(metadata),
    )
    db.add(transaction)
    await db.flush()
    metadata["reference"] = f"AIR-{transaction.id}"
    transaction.metadata_json = json.dumps(metadata)

    outbox = AirtimeOrderEmailOutbox(
        transaction_id=transaction.id,
        idempotency_key=f"airtime-order:{transaction.id}:operations",
    )
    db.add(outbox)
    await db.flush()
    return transaction, int(outbox.id)


def schedule_manual_airtime_email(outbox_id: int) -> None:
    if not outbox_id:
        return
    from backend.services.airtime_order_email_outbox import schedule_airtime_order_email

    schedule_airtime_order_email(outbox_id)
