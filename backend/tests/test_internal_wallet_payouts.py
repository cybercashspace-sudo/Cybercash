from backend.core.security import create_access_token
from backend.models import Account, Agent, JournalEntry, LedgerEntry, Transaction, User, Wallet


def _credit_ledger(db_session, account_name: str, amount: float, *, debit: float = 0.0) -> None:
    account = db_session.query(Account).filter_by(name=account_name).one()
    journal = JournalEntry(description="Payout test seed")
    db_session.add(journal)
    db_session.flush()
    if amount:
        db_session.add(LedgerEntry(
            journal_entry_id=journal.id, account_id=account.id,
            credit=amount, debit=0.0, description="Seed credit",
        ))
    if debit:
        db_session.add(LedgerEntry(
            journal_entry_id=journal.id, account_id=account.id,
            credit=0.0, debit=debit, description="Seed debit",
        ))
    account.balance = float(account.balance or 0.0) - amount + debit
    db_session.commit()


def test_admin_can_move_only_net_revenue_to_wallet_once(client, admin_user, admin_auth_headers, db_session):
    _credit_ledger(db_session, "Revenue - Transaction Fees", 100.0, debit=20.0)

    response = client.post(
        "/admin/revenue/withdraw-to-wallet",
        headers=admin_auth_headers,
        json={"amount": 55.0, "idempotency_key": "admin-payout-test-001"},
    )
    assert response.status_code == 200
    assert response.json()["wallet_balance"] == 555.0
    assert response.json()["available_revenue"] == 55.0

    duplicate = client.post(
        "/admin/revenue/withdraw-to-wallet",
        headers=admin_auth_headers,
        json={"amount": 55.0, "idempotency_key": "admin-payout-test-001"},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    db_session.refresh(admin_user.wallet)
    assert float(admin_user.wallet.balance) == 555.0
    assert db_session.query(Transaction).filter_by(type="ADMIN_REVENUE_TO_WALLET").count() == 1

    too_much = client.post(
        "/admin/revenue/withdraw-to-wallet",
        headers=admin_auth_headers,
        json={"amount": 26.0, "idempotency_key": "admin-payout-test-002"},
    )
    assert too_much.status_code == 400


def test_agent_can_move_commission_to_own_wallet_once(client, db_session):
    user = User(
        email="commission-agent@example.com", password_hash="hash",
        is_active=True, is_verified=True, is_agent=True, role="agent",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    wallet = Wallet(user_id=user.id, currency="GHS", balance=15.0)
    agent = Agent(user_id=user.id, status="active", commission_balance=40.0)
    db_session.add_all([wallet, agent])
    db_session.commit()
    db_session.refresh(wallet)
    db_session.refresh(agent)
    _credit_ledger(db_session, "Accounts Payable (Agent Commission)", 40.0)

    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': user.email})}"}
    response = client.post(
        "/agent-transactions/me/commission-to-wallet",
        headers=headers,
        json={"amount": 10.0, "idempotency_key": "agent-payout-test-001"},
    )
    assert response.status_code == 200
    assert response.json()["wallet_balance"] == 25.0
    assert response.json()["commission_balance"] == 30.0

    duplicate = client.post(
        "/agent-transactions/me/commission-to-wallet",
        headers=headers,
        json={"amount": 10.0, "idempotency_key": "agent-payout-test-001"},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    db_session.refresh(wallet)
    db_session.refresh(agent)
    assert float(wallet.balance) == 25.0
    assert float(agent.commission_balance) == 30.0
    assert db_session.query(Transaction).filter_by(type="AGENT_COMMISSION_TO_WALLET").count() == 1


def test_agent_commission_wallet_transfer_requires_agent_role(client, db_session):
    user = User(email="customer@example.com", password_hash="hash", is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    token = create_access_token(data={"sub": user.email})
    response = client.post(
        "/agent-transactions/me/commission-to-wallet",
        headers={"Authorization": f"Bearer {token}"},
        json={"amount": 1.0, "idempotency_key": "customer-payout-test-01"},
    )
    assert response.status_code == 403
