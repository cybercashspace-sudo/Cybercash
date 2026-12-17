import json

from backend.database import SessionLocal
from backend.core.security import create_access_token
from backend.core.transaction_types import TransactionType
from backend.models import Transaction, User, Wallet
from utils.security import hash_pin


def _auth_headers(user_id: int) -> dict:
    token = create_access_token(data={"sub": str(user_id)})
    return {"Authorization": f"Bearer {token}"}


def _build_escrow_payload(amount: float, recipient_wallet_id: str, fee: float = 0.0) -> dict:
    return {
        "amount": amount,
        "recipient_wallet_id": recipient_wallet_id,
        "fee": fee,
        "description": "Test escrow deal",
        "pin_verified": True,
        "biometric_verified": False,
        "channel": "APP",
        "daily_limit": 100000.0,
        "biometric_threshold": 2500.0,
        "risk_override": False,
        "pin": "1234",
    }


def _build_release_payload(
    amount: float,
    recipient_user_id: int | None = None,
    fee: float = 0.0,
    escrow_deal_id: int | None = None,
) -> dict:
    payload = {
        "amount": amount,
        "fee": fee,
        "release_note": "Release test",
        "pin_verified": True,
        "biometric_verified": True,
        "channel": "APP",
        "daily_limit": 100000.0,
        "biometric_threshold": 2500.0,
        "risk_override": False,
        "pin": "1234",
    }
    if recipient_user_id is not None:
        payload["recipient_user_id"] = recipient_user_id
    if escrow_deal_id is not None:
        payload["escrow_deal_id"] = escrow_deal_id
    return payload


def test_escrow_create_charges_fixed_ghs5_fee(client, db_session):
    sender = User(
        email="escrow_sender@test.com",
        momo_number="0243000001",
        phone_number="0243000001",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    recipient = User(
        email="escrow_recipient@test.com",
        momo_number="0243000002",
        phone_number="0243000002",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([sender, recipient])
    db_session.commit()
    db_session.refresh(sender)
    db_session.refresh(recipient)

    sender_wallet = Wallet(user_id=sender.id, balance=100.0, escrow_balance=0.0, currency="GHS")
    recipient_wallet = Wallet(user_id=recipient.id, balance=5.0, escrow_balance=0.0, currency="GHS")
    db_session.add_all([sender_wallet, recipient_wallet])
    db_session.commit()
    sender_id = sender.id
    recipient_id = recipient.id
    db_session.close()

    response = client.post(
        "/transactions/escrow/create",
        json=_build_escrow_payload(amount=20.0, recipient_wallet_id=recipient.momo_number or "", fee=0.0),
        headers=_auth_headers(sender_id),
    )

    assert response.status_code == 201
    data = response.json()
    assert data["type"] == TransactionType.ESCROW_CREATE
    assert data["amount"] == 20.0

    verify_db = SessionLocal()
    try:
        updated_sender_wallet = verify_db.query(Wallet).filter(Wallet.user_id == sender_id).first()
        assert updated_sender_wallet is not None
        assert updated_sender_wallet.balance == 75.0
        assert updated_sender_wallet.escrow_balance == 20.0

        created_tx = verify_db.query(Transaction).filter(Transaction.id == data["id"]).first()
        assert created_tx is not None
        metadata = json.loads(created_tx.metadata_json or "{}")
        assert float(metadata.get("fee", 0.0)) == 5.0
        assert metadata.get("recipient_id") == recipient_id
        assert metadata.get("recipient_wallet_id") == "0243000002"
    finally:
        verify_db.close()


def test_escrow_create_rejects_self_recipient(client, db_session):
    sender = User(
        email="escrow_self@test.com",
        momo_number="0243000010",
        phone_number="0243000010",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add(sender)
    db_session.commit()
    db_session.refresh(sender)

    sender_wallet = Wallet(user_id=sender.id, balance=100.0, escrow_balance=0.0, currency="GHS")
    db_session.add(sender_wallet)
    db_session.commit()
    sender_id = sender.id
    db_session.close()

    response = client.post(
        "/transactions/escrow/create",
        json=_build_escrow_payload(amount=20.0, recipient_wallet_id=sender.momo_number or "", fee=0.0),
        headers=_auth_headers(sender_id),
    )

    assert response.status_code == 400
    assert "different user" in response.json()["detail"].lower()


def test_escrow_create_fee_cannot_be_bypassed_with_zero_fee_payload(client, db_session):
    sender = User(
        email="escrow_strict_sender@test.com",
        momo_number="0243000021",
        phone_number="0243000021",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    recipient = User(
        email="escrow_strict_recipient@test.com",
        momo_number="0243000022",
        phone_number="0243000022",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([sender, recipient])
    db_session.commit()
    db_session.refresh(sender)
    db_session.refresh(recipient)

    sender_wallet = Wallet(user_id=sender.id, balance=30.0, escrow_balance=0.0, currency="GHS")
    recipient_wallet = Wallet(user_id=recipient.id, balance=0.0, escrow_balance=0.0, currency="GHS")
    db_session.add_all([sender_wallet, recipient_wallet])
    db_session.commit()
    sender_id = sender.id
    recipient_id = recipient.id
    db_session.close()

    response = client.post(
        "/transactions/escrow/create",
        json=_build_escrow_payload(amount=30.0, recipient_wallet_id=recipient.momo_number or "", fee=0.0),
        headers=_auth_headers(sender_id),
    )

    assert response.status_code == 400
    assert "insufficient available balance" in response.json()["detail"].lower()


def test_escrow_create_rejects_amount_below_ghs20(client, db_session):
    sender = User(
        email="escrow_amount_sender@test.com",
        momo_number="0243000031",
        phone_number="0243000031",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    recipient = User(
        email="escrow_amount_recipient@test.com",
        momo_number="0243000032",
        phone_number="0243000032",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([sender, recipient])
    db_session.commit()
    db_session.refresh(sender)
    db_session.refresh(recipient)

    sender_wallet = Wallet(user_id=sender.id, balance=100.0, escrow_balance=0.0, currency="GHS")
    recipient_wallet = Wallet(user_id=recipient.id, balance=0.0, escrow_balance=0.0, currency="GHS")
    db_session.add_all([sender_wallet, recipient_wallet])
    db_session.commit()
    sender_id = sender.id
    recipient_number = recipient.momo_number or ""
    db_session.close()

    response = client.post(
        "/transactions/escrow/create",
        json=_build_escrow_payload(amount=19.99, recipient_wallet_id=recipient_number, fee=0.0),
        headers=_auth_headers(sender_id),
    )

    assert response.status_code == 400
    assert "minimum escrow deal amount is ghs 20.00" in response.json()["detail"].lower()


def test_escrow_create_rejects_unregistered_number(client, db_session):
    sender = User(
        email="escrow_bad_number_sender@test.com",
        momo_number="0243000041",
        phone_number="0243000041",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add(sender)
    db_session.commit()
    db_session.refresh(sender)

    sender_wallet = Wallet(user_id=sender.id, balance=200.0, escrow_balance=0.0, currency="GHS")
    db_session.add(sender_wallet)
    db_session.commit()
    sender_id = sender.id
    db_session.close()

    response = client.post(
        "/transactions/escrow/create",
        json=_build_escrow_payload(amount=20.0, recipient_wallet_id="0243999999", fee=0.0),
        headers=_auth_headers(sender_id),
    )

    assert response.status_code == 400
    assert "recipient not found" in response.json()["detail"].lower()


def test_escrow_release_deal_charges_receiver_fixed_ghs5_fee(client, db_session):
    sender = User(
        email="escrow_release_sender@test.com",
        momo_number="0243000051",
        phone_number="0243000051",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    recipient = User(
        email="escrow_release_recipient@test.com",
        momo_number="0243000052",
        phone_number="0243000052",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([sender, recipient])
    db_session.commit()
    db_session.refresh(sender)
    db_session.refresh(recipient)

    sender_wallet = Wallet(user_id=sender.id, balance=120.0, escrow_balance=0.0, currency="GHS")
    recipient_wallet = Wallet(user_id=recipient.id, balance=1.0, escrow_balance=0.0, currency="GHS")
    db_session.add_all([sender_wallet, recipient_wallet])
    db_session.commit()
    sender_id = sender.id
    recipient_id = recipient.id
    db_session.close()

    create_response = client.post(
        "/transactions/escrow/create",
        json=_build_escrow_payload(amount=20.0, recipient_wallet_id=recipient.momo_number or "", fee=0.0),
        headers=_auth_headers(sender_id),
    )
    assert create_response.status_code == 201
    deal_id = int(create_response.json()["id"])

    incoming_response = client.get(
        "/transactions/escrow/deals",
        headers=_auth_headers(recipient_id),
    )
    assert incoming_response.status_code == 200
    incoming = next(item for item in incoming_response.json() if item["deal_id"] == deal_id)
    assert incoming["role"] == "recipient"
    assert incoming["amount"] == 20.0
    assert incoming["create_fee"] == 5.0
    assert incoming["release_fee"] == 5.0
    assert incoming["receiver_net_amount"] == 15.0
    assert incoming["release_approvals"] == {"sender": False, "recipient": False}

    release_response = client.post(
        f"/transactions/escrow/{deal_id}/release",
        json={"pin": "1234"},
        headers=_auth_headers(sender_id),
    )
    assert release_response.status_code == 200
    assert release_response.json()["status"] == "release_pending"
    assert release_response.json()["release_approvals"] == {"sender": True, "recipient": False}

    pending_db = SessionLocal()
    try:
        assert pending_db.query(Wallet).filter(Wallet.user_id == sender_id).first().escrow_balance == 20.0
        assert pending_db.query(Wallet).filter(Wallet.user_id == recipient_id).first().balance == 1.0
    finally:
        pending_db.close()

    recipient_approval = client.post(
        f"/transactions/escrow/{deal_id}/approve-release",
        json={"pin": "1234"},
        headers=_auth_headers(recipient_id),
    )
    assert recipient_approval.status_code == 200
    assert recipient_approval.json()["status"] == "released"
    assert recipient_approval.json()["receiver_net_amount"] == 15.0

    verify_db = SessionLocal()
    try:
        updated_sender_wallet = verify_db.query(Wallet).filter(Wallet.user_id == sender_id).first()
        updated_recipient_wallet = verify_db.query(Wallet).filter(Wallet.user_id == recipient_id).first()
        assert updated_sender_wallet is not None
        assert updated_recipient_wallet is not None
        assert updated_sender_wallet.balance == 95.0
        assert updated_sender_wallet.escrow_balance == 0.0
        assert updated_recipient_wallet.balance == 16.0

        release_tx = (
            verify_db.query(Transaction)
            .filter(
                Transaction.user_id == sender_id,
                Transaction.type == TransactionType.ESCROW_RELEASE,
            )
            .order_by(Transaction.id.desc())
            .first()
        )
        assert release_tx is not None
        release_metadata = json.loads(release_tx.metadata_json or "{}")
        assert float(release_metadata.get("fee", 0.0)) == 5.0
        assert int(release_metadata.get("recipient_id")) == recipient_id
        assert int(release_metadata.get("escrow_deal_id")) == deal_id
        assert str(release_metadata.get("recipient_wallet_id")) == "0243000052"
    finally:
        verify_db.close()


def test_escrow_release_requires_deal_reference(client, db_session):
    sender = User(
        email="escrow_release_no_deal_sender@test.com",
        momo_number="0243000061",
        phone_number="0243000061",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    recipient = User(
        email="escrow_release_no_deal_recipient@test.com",
        momo_number="0243000062",
        phone_number="0243000062",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([sender, recipient])
    db_session.commit()
    db_session.refresh(sender)
    db_session.refresh(recipient)

    sender_wallet = Wallet(user_id=sender.id, balance=120.0, escrow_balance=20.0, currency="GHS")
    recipient_wallet = Wallet(user_id=recipient.id, balance=1.0, escrow_balance=0.0, currency="GHS")
    db_session.add_all([sender_wallet, recipient_wallet])
    db_session.commit()
    sender_id = sender.id
    recipient_id = recipient.id
    db_session.close()

    release_response = client.post(
        "/transactions/escrow/release",
        json=_build_release_payload(amount=20.0, fee=0.0),
        headers=_auth_headers(sender_id),
    )
    assert release_response.status_code == 400
    assert "deal id is required" in release_response.json()["detail"].lower()

    verify_db = SessionLocal()
    try:
        updated_sender_wallet = verify_db.query(Wallet).filter(Wallet.user_id == sender_id).first()
        updated_recipient_wallet = verify_db.query(Wallet).filter(Wallet.user_id == recipient_id).first()
        assert updated_sender_wallet is not None
        assert updated_recipient_wallet is not None
        assert updated_sender_wallet.escrow_balance == 20.0
        assert updated_recipient_wallet.balance == 1.0
    finally:
        verify_db.close()


def test_escrow_receiver_can_dispute_and_outsider_cannot_access(client, db_session):
    sender = User(
        email="escrow_dispute_sender@test.com",
        momo_number="0243000071",
        phone_number="0243000071",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    recipient = User(
        email="escrow_dispute_recipient@test.com",
        momo_number="0243000072",
        phone_number="0243000072",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    outsider = User(
        email="escrow_dispute_outsider@test.com",
        momo_number="0243000073",
        phone_number="0243000073",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([sender, recipient, outsider])
    db_session.commit()
    db_session.refresh(sender)
    db_session.refresh(recipient)
    db_session.refresh(outsider)
    db_session.add_all([
        Wallet(user_id=sender.id, balance=100.0, escrow_balance=0.0, currency="GHS"),
        Wallet(user_id=recipient.id, balance=0.0, escrow_balance=0.0, currency="GHS"),
    ])
    db_session.commit()
    sender_id, recipient_id, outsider_id = sender.id, recipient.id, outsider.id
    recipient_number = recipient.momo_number
    db_session.close()

    created = client.post(
        "/transactions/escrow/create",
        json=_build_escrow_payload(amount=25.0, recipient_wallet_id=recipient_number),
        headers=_auth_headers(sender_id),
    )
    assert created.status_code == 201
    deal_id = created.json()["id"]

    assert client.get("/transactions/escrow/deals", headers=_auth_headers(outsider_id)).json() == []
    outsider_approval = client.post(
        f"/transactions/escrow/{deal_id}/approve-release",
        json={"pin": "1234"},
        headers=_auth_headers(outsider_id),
    )
    assert outsider_approval.status_code == 404

    disputed = client.post(
        f"/transactions/escrow/{deal_id}/dispute",
        headers=_auth_headers(recipient_id),
    )
    assert disputed.status_code == 200
    assert disputed.json()["status"] == "disputed"

    blocked_approval = client.post(
        f"/transactions/escrow/{deal_id}/approve-release",
        json={"pin": "1234"},
        headers=_auth_headers(sender_id),
    )
    assert blocked_approval.status_code == 409

    verify_db = SessionLocal()
    try:
        assert verify_db.query(Wallet).filter(Wallet.user_id == sender_id).first().escrow_balance == 25.0
        assert verify_db.query(Wallet).filter(Wallet.user_id == recipient_id).first().balance == 0.0
    finally:
        verify_db.close()


def test_admin_can_load_disputed_escrow_queue(client, db_session):
    admin = User(
        email="escrow_admin@test.com",
        momo_number="0243000101",
        phone_number="0243000101",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        role="admin",
        is_admin=True,
        is_active=True,
        is_verified=True,
    )
    sender = User(
        email="escrow_queue_sender@test.com",
        momo_number="0243000102",
        phone_number="0243000102",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    recipient = User(
        email="escrow_queue_recipient@test.com",
        momo_number="0243000103",
        phone_number="0243000103",
        password_hash=hash_pin("1234"),
        pin_hash=hash_pin("1234"),
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([admin, sender, recipient])
    db_session.commit()
    for user in (admin, sender, recipient):
        db_session.refresh(user)
    wallet = Wallet(user_id=sender.id, balance=0.0, escrow_balance=25.0, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    db_session.refresh(wallet)
    deal = Transaction(
        user_id=sender.id,
        wallet_id=wallet.id,
        type=TransactionType.ESCROW_CREATE,
        entry_type="debit",
        amount=25.0,
        currency="GHS",
        status="completed",
        metadata_json=json.dumps({
            "deal_status": "disputed",
            "recipient_id": str(recipient.id),
            "dispute_reason": "Item not received",
        }),
    )
    db_session.add(deal)
    db_session.commit()
    admin_id = admin.id
    deal_id = deal.id
    sender_id = sender.id
    recipient_id = recipient.id
    db_session.close()

    response = client.get("/admin/escrow/disputes", headers=_auth_headers(admin_id))

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["disputes"][0]["deal_id"] == deal_id
    assert payload["disputes"][0]["sender"]["id"] == sender_id
    assert payload["disputes"][0]["recipient"]["id"] == recipient_id
    assert payload["disputes"][0]["reason"] == "Item not received"
