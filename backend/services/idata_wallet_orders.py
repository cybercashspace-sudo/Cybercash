from __future__ import annotations

import json
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import settings
from backend.models import Agent, Transaction, User, UserNotification, Wallet
from backend.services.commission_service import record_commission
from backend.services.ledger_service import LedgerService


def money(value: Any) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def read_metadata(transaction: Transaction) -> dict[str, Any]:
    try:
        value = json.loads(transaction.metadata_json or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


async def reserve_order(
    db: AsyncSession,
    *,
    user: User,
    agent: Agent | None,
    amount: Decimal,
    transaction_type: str,
    idempotency_key: str,
    metadata: dict[str, Any],
    use_agent_float: bool = False,
) -> tuple[Transaction, bool]:
    """Persist a wallet/float hold before an external request can spend provider funds."""
    amount = money(amount)
    existing = (await db.execute(
        select(Transaction).where(Transaction.idempotency_key == idempotency_key)
    )).scalars().first()
    if existing:
        existing_meta = read_metadata(existing)
        if existing.user_id != user.id or existing.type != transaction_type:
            raise ValueError("This request reference was already used.")
        if money(existing_meta.get("requested_amount", existing.amount)) != amount:
            raise ValueError("This request reference belongs to a different amount.")
        for key in ("network", "phone", "product", "exam", "request_fingerprint"):
            if metadata.get(key) is not None and str(existing_meta.get(key) or "") != str(metadata.get(key) or ""):
                raise ValueError("This request reference was already used for a different order.")
        return existing, True

    if use_agent_float:
        if agent is None:
            raise ValueError("An active agent account is required.")
        agent = (await db.execute(
            select(Agent).where(Agent.id == agent.id).with_for_update()
        )).scalars().first()
        if not agent or str(agent.status or "").lower() != "active":
            raise ValueError("An active agent account is required.")

    wallet = (await db.execute(
        select(Wallet).where(
            Wallet.user_id == user.id,
            Wallet.currency == "GHS",
            or_(Wallet.is_deleted.is_(False), Wallet.is_deleted.is_(None)),
        ).with_for_update()
    )).scalars().first()
    if not wallet or wallet.is_frozen:
        raise ValueError("Your wallet is unavailable. Please contact support.")

    # Another request with this idempotency key may have committed while this
    # request waited for the wallet row lock. Recheck before reserving funds.
    existing = (await db.execute(
        select(Transaction).where(Transaction.idempotency_key == idempotency_key)
    )).scalars().first()
    if existing:
        existing_meta = read_metadata(existing)
        if existing.user_id != user.id or existing.type != transaction_type:
            raise ValueError("This request reference was already used.")
        if money(existing_meta.get("requested_amount", existing.amount)) != amount:
            raise ValueError("This request reference belongs to a different amount.")
        for key in ("network", "phone", "product", "exam", "request_fingerprint"):
            if metadata.get(key) is not None and str(existing_meta.get(key) or "") != str(metadata.get(key) or ""):
                raise ValueError("This request reference was already used for a different order.")
        await db.rollback()
        await db.refresh(existing)
        if agent is not None:
            await db.refresh(agent)
        return existing, True

    funding_source = "wallet"
    if use_agent_float:
        assert agent is not None
        if money(agent.float_balance) >= amount:
            agent.float_balance = money(agent.float_balance) - amount
            funding_source = "agent_float"
        elif money(wallet.balance) >= amount:
            wallet.balance = money(wallet.balance) - amount
        else:
            raise ValueError("Your available balance is too low for this order.")
        db.add(agent)
    else:
        if money(wallet.balance) < amount:
            raise ValueError("Your wallet balance is too low for this order.")
        wallet.balance = money(wallet.balance) - amount

    clean_metadata = dict(metadata)
    clean_metadata.update({
        "requested_amount": str(amount),
        "funding_source": funding_source,
        "financial_posted": False,
    })
    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        agent_id=agent.id if agent else None,
        type=transaction_type,
        entry_type="debit",
        amount=amount,
        currency="GHS",
        status="pending",
        provider="idata",
        idempotency_key=idempotency_key,
        metadata_json=json.dumps(clean_metadata),
    )
    db.add_all([wallet, transaction])
    await db.flush()
    source_account = "Agent Float (Liability)" if funding_source == "agent_float" else "Customer Wallets (Liability)"
    await LedgerService(db).create_journal_entry(
        description=f"iData order hold {transaction.id}",
        ledger_entries_data=[
            {"account_name": source_account, "debit": amount},
            {"account_name": "Provider Orders Payable (Liability)", "credit": amount},
        ],
        transaction=transaction,
        auto_commit=False,
    )
    await db.commit()
    await db.refresh(transaction)
    return transaction, False


async def adjust_reserved_amount(
    db: AsyncSession,
    *,
    transaction: Transaction,
    final_amount: Decimal,
) -> None:
    """Align the held amount with a provider-confirmed charge, preserving source."""
    final_amount = money(final_amount)
    metadata = read_metadata(transaction)
    held = money(transaction.amount)
    difference = held - final_amount
    if difference == 0:
        return
    source_account = "Agent Float (Liability)" if metadata.get("funding_source") == "agent_float" else "Customer Wallets (Liability)"
    if difference < 0:
        additional = -difference
        if metadata.get("funding_source") == "agent_float" and transaction.agent_id:
            agent = (await db.execute(
                select(Agent).where(Agent.id == transaction.agent_id).with_for_update()
            )).scalars().first()
            if not agent or money(agent.float_balance) < additional:
                raise ValueError("Provider charge needs review; contact support before retrying.")
            agent.float_balance = money(agent.float_balance) - additional
            db.add(agent)
        else:
            wallet = (await db.execute(
                select(Wallet).where(Wallet.id == transaction.wallet_id).with_for_update()
            )).scalars().first()
            if not wallet or money(wallet.balance) < additional:
                raise ValueError("Provider charge needs review; contact support before retrying.")
            wallet.balance = money(wallet.balance) - additional
            db.add(wallet)
    else:
        if metadata.get("funding_source") == "agent_float" and transaction.agent_id:
            agent = (await db.execute(
                select(Agent).where(Agent.id == transaction.agent_id).with_for_update()
            )).scalars().first()
            if agent:
                agent.float_balance = money(agent.float_balance) + difference
                db.add(agent)
        else:
            wallet = (await db.execute(
                select(Wallet).where(Wallet.id == transaction.wallet_id).with_for_update()
            )).scalars().first()
            if wallet:
                wallet.balance = money(wallet.balance) + difference
                db.add(wallet)
    transaction.amount = final_amount
    db.add(transaction)
    entries = (
        [
            {"account_name": source_account, "debit": -difference},
            {"account_name": "Provider Orders Payable (Liability)", "credit": -difference},
        ]
        if difference < 0
        else [
            {"account_name": "Provider Orders Payable (Liability)", "debit": difference},
            {"account_name": source_account, "credit": difference},
        ]
    )
    await LedgerService(db).create_journal_entry(
        description=f"iData order hold adjustment {transaction.id}",
        ledger_entries_data=entries,
        transaction=transaction,
        auto_commit=False,
    )


async def post_completed_airtime(
    db: AsyncSession,
    *,
    transaction: Transaction,
    ledger: LedgerService,
    provider_charge: Decimal,
    agent_sale: bool,
) -> None:
    """Post the confirmed airtime debit and optional agent commission exactly once."""
    metadata = read_metadata(transaction)
    if metadata.get("financial_posted"):
        return
    paid = money(transaction.amount)
    cost = money(provider_charge)
    entries: list[dict[str, Any]] = [{"account_name": "Provider Orders Payable (Liability)", "debit": paid}]
    entries.append({"account_name": "Cash (External Bank)", "credit": cost})

    commission = Decimal("0.00")
    if agent_sale and transaction.agent_id:
        requested_rate = max(Decimal("0.00"), Decimal(str(getattr(settings, "AGENT_AIRTIME_COMMISSION_PERCENTAGE", 0.10))))
        commission = min(money(paid * requested_rate), max(Decimal("0.00"), paid - cost))
        if commission > 0:
            entries.extend([
                {"account_name": "Commission Expense (Agent)", "debit": commission},
                {"account_name": "Accounts Payable (Agent Commission)", "credit": commission},
            ])
    margin = money(paid - cost - commission)
    if margin > 0:
        entries.append({"account_name": "Revenue - Airtime Margins", "credit": margin})

    await ledger.create_journal_entry(
        description=f"iData airtime order {transaction.id}",
        ledger_entries_data=entries,
        transaction=transaction,
        auto_commit=False,
    )
    metadata["financial_posted"] = True
    metadata["provider_charge"] = str(cost)
    metadata["commission_credited"] = str(commission)
    transaction.metadata_json = json.dumps(metadata)
    if commission > 0 and transaction.agent_id:
        agent = (await db.execute(
            select(Agent).where(Agent.id == transaction.agent_id).with_for_update()
        )).scalars().first()
        if agent:
            agent.commission_balance = money(agent.commission_balance) + commission
            db.add(agent)
            await record_commission(
                db,
                agent_id=agent.id,
                user_id=transaction.user_id,
                amount=commission,
                currency="GHS",
                commission_type="AIRTIME_SALE",
                status="accrued",
                transaction=transaction,
                metadata={"source": "idata_airtime", "provider_charge": str(cost)},
            )
    db.add(transaction)


async def complete_provider_product(
    db: AsyncSession,
    *,
    transaction: Transaction,
    ledger: LedgerService,
    provider_reference: str | None,
    provider_charge: Decimal | None = None,
) -> None:
    """Settle a provider purchase and record its double-entry wallet debit once."""
    metadata = read_metadata(transaction)
    if not metadata.get("financial_posted"):
        amount = money(provider_charge if provider_charge is not None else transaction.amount)
        if amount <= 0:
            raise ValueError("Provider returned an invalid purchase amount.")
        await ledger.create_journal_entry(
            description=f"iData {metadata.get('product', 'service')} order {transaction.id}",
            ledger_entries_data=[
                {"account_name": "Provider Orders Payable (Liability)", "debit": amount},
                {"account_name": "Cash (External Bank)", "credit": amount},
            ],
            transaction=transaction,
            auto_commit=False,
        )
        metadata["financial_posted"] = True
        transaction.amount = amount
    if provider_reference:
        transaction.provider_reference = str(provider_reference)[:100]
        metadata["provider_reference"] = str(provider_reference)[:100]
    transaction.status = "completed"
    transaction.metadata_json = json.dumps(metadata)
    db.add(transaction)


async def reverse_airtime_charge(
    db: AsyncSession,
    *,
    transaction: Transaction,
    ledger: LedgerService,
) -> None:
    """Refund only a provider-confirmed reversal and reverse its accounting once."""
    metadata = read_metadata(transaction)
    if metadata.get("refunded"):
        return
    amount = money(transaction.amount)
    if metadata.get("funding_source") == "agent_float" and transaction.agent_id:
        agent = (await db.execute(
            select(Agent).where(Agent.id == transaction.agent_id).with_for_update()
        )).scalars().first()
        if agent:
            agent.float_balance = money(agent.float_balance) + amount
            db.add(agent)
        account = "Agent Float (Liability)"
    else:
        wallet = (await db.execute(
            select(Wallet).where(Wallet.id == transaction.wallet_id).with_for_update()
        )).scalars().first()
        if wallet:
            wallet.balance = money(wallet.balance) + amount
            db.add(wallet)
        account = "Customer Wallets (Liability)"

    if metadata.get("financial_posted"):
        cost = money(metadata.get("provider_charge", amount))
        commission = money(metadata.get("commission_credited", 0))
        margin = money(max(Decimal("0.00"), amount - cost - commission))
        reversal_entries: list[dict[str, Any]] = [
            {"account_name": "Cash (External Bank)", "debit": cost},
        ]
        if commission > 0:
            reversal_entries.extend([
                {"account_name": "Accounts Payable (Agent Commission)", "debit": commission},
                {"account_name": "Commission Expense (Agent)", "credit": commission},
            ])
        if margin > 0:
            reversal_entries.append({"account_name": "Revenue - Airtime Margins", "debit": margin})
        reversal_entries.append({"account_name": account, "credit": amount})
        await ledger.create_journal_entry(
            description=f"iData airtime refund {transaction.id}",
            ledger_entries_data=reversal_entries,
            transaction=transaction,
            auto_commit=False,
        )
        if commission > 0 and transaction.agent_id:
            agent = (await db.execute(
                select(Agent).where(Agent.id == transaction.agent_id).with_for_update()
            )).scalars().first()
            if agent:
                agent.commission_balance = max(Decimal("0.00"), money(agent.commission_balance) - commission)
                db.add(agent)
                await record_commission(
                    db,
                    agent_id=agent.id,
                    user_id=transaction.user_id,
                    amount=-commission,
                    currency="GHS",
                    commission_type="AIRTIME_SALE_REVERSAL",
                    status="reversed",
                    transaction=transaction,
                    metadata={"source": "idata_airtime_refund"},
                )
    else:
        await ledger.create_journal_entry(
            description=f"iData order hold released {transaction.id}",
            ledger_entries_data=[
                {"account_name": "Provider Orders Payable (Liability)", "debit": amount},
                {"account_name": account, "credit": amount},
            ],
            transaction=transaction,
            auto_commit=False,
        )
    metadata["refunded"] = True
    transaction.metadata_json = json.dumps(metadata)
    transaction.status = "failed"
    db.add(transaction)


async def notify_order(
    db: AsyncSession,
    transaction: Transaction,
    *,
    title: str,
    message: str,
    suffix: str,
    notification_type: str = "airtime",
) -> None:
    dedupe_key = f"idata-order:{transaction.id}:{suffix}"
    exists = (await db.execute(
        select(UserNotification.id).where(UserNotification.dedupe_key == dedupe_key)
    )).scalar_one_or_none()
    if not exists:
        db.add(UserNotification(
            user_id=transaction.user_id,
            transaction_id=transaction.id,
            notification_type=notification_type[:40],
            title=title[:160],
            message=message[:500],
            dedupe_key=dedupe_key,
        ))

