import asyncio
from decimal import Decimal

import pytest

from backend.core.security import create_access_token
from backend.models import Account, AgentProfile, JournalEntry, LedgerEntry, Loan, Transaction, User, UserNotification, Wallet
from backend.services.loan_service import loan_fee_percentage_for_duration
from backend.database import async_session
from backend.services.ledger_service import LedgerService
from utils.security import hash_pin


def _qualify_for_user_loan(db_session, user, wallet, *, volume=501, revenue=5000):
    user.kyc_tier = 3
    profile = AgentProfile(user_id=user.id, kyc_status="approved")
    db_session.add(profile)
    db_session.add(Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        type="TRANSFER",
        entry_type="debit",
        amount=volume,
        currency="GHS",
        status="completed",
    ))
    revenue_account = db_session.query(Account).filter_by(name="Revenue - Transaction Fees").one()
    journal = JournalEntry(description="Test revenue funding")
    db_session.add(journal)
    db_session.commit()
    db_session.add(LedgerEntry(
        journal_entry_id=journal.id,
        account_id=revenue_account.id,
        debit=0,
        credit=revenue,
    ))
    db_session.commit()


@pytest.mark.parametrize(
    ("days", "expected_rate"),
    [(1, "0.50"), (7, "3.50"), (14, "7.00"), (30, "15.00"), (60, "30.00"), (90, "45.00")],
)
def test_loan_fee_rate_is_prorated_from_thirty_day_base(days, expected_rate):
    assert loan_fee_percentage_for_duration(days) == Decimal(expected_rate)


def test_loan_policy_returns_fee_rate_for_each_available_term(client, db_session):
    user = User(
        email="loan-policy@example.test",
        password_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, currency="GHS", balance=0)
    db_session.add(wallet)
    db_session.commit()
    _qualify_for_user_loan(db_session, user, wallet)
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}

    response = client.get("/loans/my-policy", headers=headers)

    assert response.status_code == 200, response.text
    policy = response.json()
    assert policy["fee_rate_base_period_days"] == 30
    assert policy["period_fee_percentages"] == {"1": 0.5, "7": 3.5, "14": 7.0, "30": 15.0}


@pytest.mark.parametrize(("days", "expected_fee"), [(1, "0.50"), (7, "3.50"), (14, "7.00"), (30, "15.00")])
def test_disbursed_loan_uses_selected_term_fee_rate(client, db_session, days, expected_fee):
    user = User(
        email=f"loan-{days}-day@example.test",
        password_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, currency="GHS", balance=0)
    db_session.add(wallet)
    db_session.commit()
    _qualify_for_user_loan(db_session, user, wallet)
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}

    response = client.post(
        "/loans/apply",
        json={"amount": 100, "repayment_duration": days, "purpose": "test"},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    loan = db_session.query(Loan).filter_by(user_id=user.id).one()
    assert Decimal(str(loan.base_fee_percentage)) == Decimal(expected_fee)
    assert Decimal(str(loan.base_fee_amount)) == Decimal(expected_fee)
    assert Decimal(str(loan.outstanding_balance)) == Decimal("100.00") + Decimal(expected_fee)


def test_self_service_loan_requires_approved_kyc(client, db_session):
    user = User(email="loan-kyc-required@example.test", password_hash=hash_pin("1234"), is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    db_session.add(Wallet(user_id=user.id, currency="GHS", balance=0))
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}

    response = client.post("/loans/apply", json={"amount": 100, "repayment_duration": 7}, headers=headers)

    assert response.status_code == 400
    assert "identity check must be approved" in response.json()["detail"]


def test_self_service_loan_requires_more_than_500_recent_transactions(client, db_session):
    user = User(email="loan-volume-required@example.test", password_hash=hash_pin("1234"), is_active=True, is_verified=True, kyc_tier=3)
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, currency="GHS", balance=0)
    db_session.add(wallet)
    db_session.flush()
    db_session.add(AgentProfile(user_id=user.id, kyc_status="approved"))
    db_session.add(Transaction(user_id=user.id, wallet_id=wallet.id, type="TRANSFER", entry_type="debit", amount=500, currency="GHS", status="completed"))
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}

    response = client.post("/loans/apply", json={"amount": 100, "repayment_duration": 7}, headers=headers)

    assert response.status_code == 400
    assert "more than GHS 500" in response.json()["detail"]


def test_loan_is_capped_at_200(client, db_session):
    user = User(email="loan-cap@example.test", password_hash=hash_pin("1234"), is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, currency="GHS", balance=0)
    db_session.add(wallet)
    db_session.commit()
    _qualify_for_user_loan(db_session, user, wallet)
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}

    response = client.post("/loans/apply", json={"amount": 200.01, "repayment_duration": 7}, headers=headers)

    assert response.status_code == 400
    assert "maximum self-service loan request is GHS 200.00" in response.json()["detail"]


def test_insufficient_revenue_saves_request_and_notifies_when_reapply_is_ready(client, db_session):
    user = User(email="loan-funding@example.test", password_hash=hash_pin("1234"), is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, currency="GHS", balance=0)
    db_session.add(wallet)
    db_session.commit()
    _qualify_for_user_loan(db_session, user, wallet, revenue=100)
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}

    response = client.post("/loans/apply", json={"amount": 150, "repayment_duration": 7}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "waiting_for_funds"
    waiting_policy = client.get("/loans/my-policy", headers=headers)
    assert waiting_policy.status_code == 200, waiting_policy.text
    assert waiting_policy.json()["request_waiting_for_funds"] is True
    db_session.refresh(wallet)
    assert Decimal(str(wallet.balance)) == Decimal("0.00")

    async def add_revenue_and_notify():
        async with async_session() as session:
            service = LedgerService(session)
            await service.create_journal_entry(
                description="Additional test revenue funding",
                ledger_entries_data=[
                    {"account_name": "Cash (External Bank)", "debit": 100, "credit": 0},
                    {"account_name": "Revenue - Transaction Fees", "debit": 0, "credit": 100},
                ],
            )

    asyncio.run(add_revenue_and_notify())

    policy = client.get("/loans/my-policy", headers=headers)
    assert policy.status_code == 200, policy.text
    assert policy.json()["reapply_available"] is True
    notice = db_session.query(UserNotification).filter_by(
        user_id=user.id, dedupe_key=f"loan-funds-ready:{response.json()['id']}"
    ).one()
    assert notice.title == "Loan funds available"

    reapplied = client.post("/loans/apply", json={"amount": 150, "repayment_duration": 7}, headers=headers)
    assert reapplied.status_code == 200, reapplied.text
    assert reapplied.json()["status"] == "disbursed"
    db_session.refresh(wallet)
    assert Decimal(str(wallet.balance)) == Decimal("150.00")
