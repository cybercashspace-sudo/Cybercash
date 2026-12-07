import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from backend.database import async_session
from backend.models import Account, JournalEntry, LedgerEntry, Payment, Transaction, User, Wallet
from backend.routes import wallet_topup
from utils.security import hash_pin


def _create_pending_topup(db_session, reference="topup-ledger-ref", amount=25.0):
    user = User(
        email=f"{reference}@example.test",
        password_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, currency="GHS", balance=0.0)
    db_session.add(wallet)
    db_session.commit()
    payment = Payment(
        user_id=user.id,
        processor="paystack",
        type="wallet_topup",
        amount=amount,
        currency="GHS",
        status="pending",
        our_transaction_id=reference,
        processor_transaction_id=reference,
        metadata_json=json.dumps({"wallet_id": wallet.id, "wallet_credited": False}),
    )
    db_session.add(payment)
    db_session.commit()
    return user, wallet, payment


def test_verified_topup_posts_once_to_wallet_and_admin_ledger(db_session, monkeypatch):
    reference = "topup-ledger-once"
    user, wallet, payment = _create_pending_topup(db_session, reference=reference)
    verify = AsyncMock(return_value={
        "status": True,
        "data": {
            "reference": reference,
            "status": "success",
            "amount": 2500,
            "currency": "GHS",
        },
    })
    monkeypatch.setattr(wallet_topup, "_verify_paystack", verify)

    async def complete():
        async with async_session() as session:
            return await wallet_topup._credit_wallet_from_verified_payment(
                session, reference=reference, current_user=user
            )

    first = asyncio.run(complete())
    second = asyncio.run(complete())

    db_session.refresh(wallet)
    db_session.refresh(payment)
    transaction = db_session.query(Transaction).filter_by(idempotency_key=reference).one()
    journal = db_session.query(JournalEntry).filter_by(transaction_id=transaction.id).one()
    entries = db_session.query(LedgerEntry).filter_by(journal_entry_id=journal.id).all()
    entry_accounts = {db_session.get(Account, entry.account_id).name for entry in entries}

    assert first["status"] == second["status"] == "success"
    assert wallet.balance == 25.0
    assert payment.status == "successful"
    assert transaction.status == "completed"
    assert len(entries) == 2
    assert entry_accounts == {"Cash (External Bank)", "Customer Wallets (Liability)"}
    assert verify.await_count == 1


def test_unconfirmed_topup_never_changes_wallet_or_admin_ledger(db_session, monkeypatch):
    reference = "topup-still-pending"
    user, wallet, _payment = _create_pending_topup(db_session, reference=reference)
    monkeypatch.setattr(
        wallet_topup,
        "_verify_paystack",
        AsyncMock(return_value={"status": True, "data": {"reference": reference, "status": "processing"}}),
    )

    async def check():
        async with async_session() as session:
            return await wallet_topup._credit_wallet_from_verified_payment(
                session, reference=reference, current_user=user
            )

    response = asyncio.run(check())
    db_session.refresh(wallet)

    assert response["status"] == "pending"
    assert wallet.balance == 0.0
    assert db_session.query(Transaction).filter(Transaction.user_id == user.id).count() == 0
    assert db_session.query(JournalEntry).count() == 0
    assert db_session.query(LedgerEntry).count() == 0


def test_topup_amount_mismatch_cannot_credit_or_post_ledger(db_session, monkeypatch):
    reference = "topup-amount-mismatch"
    user, wallet, _payment = _create_pending_topup(db_session, reference=reference, amount=25.0)
    monkeypatch.setattr(
        wallet_topup,
        "_verify_paystack",
        AsyncMock(return_value={
            "status": True,
            "data": {"reference": reference, "status": "success", "amount": 2400, "currency": "GHS"},
        }),
    )

    async def check():
        async with async_session() as session:
            return await wallet_topup._credit_wallet_from_verified_payment(
                session, reference=reference, current_user=user
            )

    with pytest.raises(HTTPException, match="amount did not match"):
        asyncio.run(check())
    db_session.refresh(wallet)

    assert wallet.balance == 0.0
    assert db_session.query(Transaction).filter(Transaction.user_id == user.id).count() == 0
    assert db_session.query(JournalEntry).count() == 0
