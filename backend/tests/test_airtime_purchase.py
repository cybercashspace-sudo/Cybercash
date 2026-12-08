import asyncio
from unittest.mock import AsyncMock, patch

from backend.models import Agent, AirtimeOrderEmailOutbox, Commission, Transaction, TransactionEmailOutbox, User, Wallet


def _airtime_user(db_session, email="airtime_user@test.com", balance=100.0):
    user = User(email=email, password_hash="hash", is_active=True, is_verified=True, full_name="Airtime Customer")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    wallet = Wallet(user_id=user.id, balance=balance, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    from backend.core.security import create_access_token
    return user, wallet, {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}


def _provider_mocks(monkeypatch, receipt=None):
    from backend.routes import airtime
    info = {"status":"success","currency":"GHS","min_amount":1,"max_amount":500,
        "networks":[{"network":"mtn"},{"network":"telecel"},{"network":"airteltigo"}]}
    monkeypatch.setattr(airtime.idata_service, "is_configured", lambda: True)
    monkeypatch.setattr(airtime.idata_service, "airtime_info", AsyncMock(return_value=info))
    placed = AsyncMock(return_value=receipt or {"status":"success","type":"airtime",
        "reference":"ANT-TEST-REF","client_reference":"CC-AIR-1-test",
        "order_status":"processing","network":"mtn","beneficiary":"0240000000",
        "amount":10,"charged":9.75})
    monkeypatch.setattr(airtime.idata_service, "place_airtime_order", placed)
    return placed


def test_user_airtime_calls_idata_and_does_not_queue_manual_email(client, db_session, monkeypatch):
    user, wallet, headers = _airtime_user(db_session)
    headers["Idempotency-Key"] = "airtime-order-001"
    placed = _provider_mocks(monkeypatch)
    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email") as schedule:
        response = client.post("/api/airtime/purchase",
            json={"network":"MTN","phone":"0240000000","amount":20},headers=headers)
        retry = client.post("/api/airtime/purchase",
            json={"network":"MTN","phone":"0240000000","amount":20},headers=headers)
    assert response.status_code == retry.status_code == 201
    assert retry.json()["id"] == response.json()["id"]
    assert response.json()["status"] == "pending"
    placed.assert_awaited_once()
    assert placed.await_args.kwargs["network"] == "mtn"
    assert placed.await_args.kwargs["amount"] == 20.0
    assert placed.await_args.kwargs["client_reference"]
    db_session.refresh(wallet)
    assert float(wallet.balance) == 80.0
    tx = db_session.query(Transaction).filter_by(user_id=user.id).one()
    assert tx.provider == "idata"
    assert tx.provider_reference == "ANT-TEST-REF"
    assert db_session.query(AirtimeOrderEmailOutbox).count() == 0
    receipt = db_session.query(TransactionEmailOutbox).filter_by(
        transaction_id=tx.id, user_id=user.id, event_kind="airtime_processing"
    ).one()
    assert receipt.status == "pending"
    assert receipt.idempotency_key.endswith(":airtime_processing")
    assert db_session.query(TransactionEmailOutbox).filter_by(
        transaction_id=tx.id, user_id=user.id, event_kind="airtime_processing"
    ).count() == 1
    schedule.assert_not_called()


def test_agent_airtime_delivers_90_percent_and_accrues_ten_percent_once(client, db_session, monkeypatch):
    from backend.core.security import create_access_token
    user, wallet, _headers = _airtime_user(db_session,email="agent-airtime@test.com")
    agent = Agent(user_id=user.id,status="active",float_balance=50,commission_balance=0)
    db_session.add(agent); db_session.commit(); db_session.refresh(agent)
    headers={"Authorization":f"Bearer {create_access_token(data={'sub':str(user.id)})}","Idempotency-Key":"agent-air-1"}
    placed = _provider_mocks(monkeypatch,{"status":"success","reference":"ANT-AGENT","order_status":"processing","refunded":False})
    response=client.post("/agents/me/sell-airtime",json={
        "phone_number":"0240000000","amount":10,"currency":"GHS","network_provider":"MTN"
    },headers=headers)
    assert response.status_code==201
    assert placed.await_args.kwargs["amount"]==9.0
    db_session.refresh(agent)
    assert float(agent.float_balance)==40.0
    assert float(agent.commission_balance)==1.0
    tx=db_session.query(Transaction).filter_by(user_id=user.id).one()
    assert float(tx.commission_earned)==1.0
    assert db_session.query(Commission).filter_by(transaction_id=tx.id,commission_type="AGENT_AIRTIME_SALE").count()==1
    assert db_session.query(AirtimeOrderEmailOutbox).count()==0


def test_failed_refunded_provider_order_queues_manual_email_only_once(client, db_session, monkeypatch):
    user, wallet, headers = _airtime_user(db_session,email="airtime-failed@test.com")
    headers["Idempotency-Key"]="airtime-fail-1"
    _provider_mocks(monkeypatch,{"status":"success","reference":"ANT-FAIL","order_status":"failed",
        "refunded":True,"refund_amount":9.75,"failure_reason":"Provider declined"})
    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email") as schedule:
        first=client.post("/api/airtime/purchase",json={"network":"MTN","phone":"0240000000","amount":10},headers=headers)
        second=client.post("/api/airtime/purchase",json={"network":"MTN","phone":"0240000000","amount":10},headers=headers)
    assert first.status_code==second.status_code==201
    assert first.json()["id"]==second.json()["id"]
    job=db_session.query(AirtimeOrderEmailOutbox).one()
    assert job.status=="pending"
    schedule.assert_called_once_with(job.id)
    db_session.refresh(wallet)
    assert float(wallet.balance)==90.0


def test_legacy_airtime_route_also_uses_idata_without_manual_email(client, db_session, monkeypatch):
    user,wallet,headers=_airtime_user(db_session,email="legacy-airtime@test.com")
    headers["Idempotency-Key"]="legacy-air-1"
    placed=_provider_mocks(monkeypatch)
    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email") as schedule:
        response=client.post("/transactions/airtime",json={
            "network":"MTN","phone_number":"0240000000","amount":15
        },headers=headers)
    assert response.status_code==201
    placed.assert_awaited_once()
    assert db_session.query(AirtimeOrderEmailOutbox).count()==0
    schedule.assert_not_called()
    db_session.refresh(wallet)
    assert float(wallet.balance)==85.0
