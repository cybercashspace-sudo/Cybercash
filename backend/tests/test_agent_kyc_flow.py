import io
import struct
import zlib
from unittest.mock import AsyncMock

from PIL import Image

from backend.core.security import create_access_token
from backend.models import Agent, AgentProfile, Transaction, User, Wallet
from backend.services.kyc_storage import decrypt_identity, normalize_image


def _jpeg_bytes(color):
    stream = io.BytesIO()
    Image.new("RGB", (48, 48), color).save(stream, format="JPEG")
    return stream.getvalue()


def _headers(email):
    return {"Authorization": f"Bearer {create_access_token(data={'sub': email})}"}


def _create_paid_agent(db_session, *, user_id=8821, email="kyc-owner@example.com"):
    user = User(
        id=user_id,
        email=email,
        full_name="KYC Applicant",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        is_admin=False,
        is_agent=False,
        role="user",
    )
    db_session.add(user)
    db_session.flush()
    wallet = Wallet(user_id=user.id, currency="GHS", balance=0.0)
    db_session.add(wallet)
    db_session.flush()
    agent = Agent(user_id=user.id, status="pending_kyc", float_balance=0.0)
    db_session.add(agent)
    db_session.flush()
    db_session.add(
        Transaction(
            user_id=user.id,
            wallet_id=wallet.id,
            agent_id=agent.id,
            type="agent_registration_fee",
            entry_type="credit",
            amount=100.0,
            currency="GHS",
            status="completed",
            provider="paystack",
            provider_reference=f"kyc-test-{user_id}",
        )
    )
    db_session.commit()
    return user, agent


def test_agent_kyc_upload_is_encrypted_and_admin_only(client, db_session, monkeypatch):
    from backend.routes import agents as agent_routes

    user, agent = _create_paid_agent(db_session)
    mail = AsyncMock(return_value={"status": "queued", "provider": "email"})
    monkeypatch.setattr(agent_routes, "send_email", mail)
    files = {
        "ghana_card_front": ("front.jpg", _jpeg_bytes((20, 60, 110)), "image/jpeg"),
        "ghana_card_back": ("back.jpg", _jpeg_bytes((30, 70, 120)), "image/jpeg"),
        "selfie_with_id": ("selfie.jpg", _jpeg_bytes((40, 80, 130)), "image/jpeg"),
    }
    response = client.post(
        "/agents/me/kyc/submit",
        headers=_headers(user.email),
        data={
            "full_name": "KYC Applicant",
            "date_of_birth": "1990-01-02",
            "ghana_card_number": "GHA-123456789-0",
            "consent": "true",
        },
        files=files,
    )

    assert response.status_code == 200, response.text
    assert response.json()["kyc_status"] == "pending_admin_review"
    assert response.json()["notification_sent"] is True
    mail.assert_awaited_once()
    assert "123456789" not in mail.await_args.args[2]
    assert "data:image" not in mail.await_args.args[2]

    db_session.expire_all()
    profile = db_session.query(AgentProfile).filter_by(user_id=user.id).one()
    assert profile.ghana_card_number is None
    assert profile.identity_data_encrypted != "GHA-123456789-0"
    assert decrypt_identity(profile.identity_data_encrypted)["ghana_card_number"] == "GHA-123456789-0"
    assert profile.ghana_card_front_ref is None
    assert profile.ghana_card_front_encrypted
    updated_agent = db_session.query(Agent).filter_by(id=agent.id).one()
    assert updated_agent.status == "pending_kyc_review"

    assert client.get("/admin/agents/kyc-pending", headers=_headers(user.email)).status_code == 403


def test_agent_kyc_status_translates_legacy_pending_profile(client, db_session):
    user, _agent = _create_paid_agent(db_session, user_id=8825, email="kyc-status@example.com")
    profile = AgentProfile(user_id=user.id, kyc_status="pending")
    db_session.add(profile)
    db_session.commit()

    response = client.get("/agents/me/kyc", headers=_headers(user.email))

    assert response.status_code == 200, response.text
    assert response.json()["kyc_status"] == "not_submitted"


def test_agent_kyc_status_preserves_legacy_pending_review(client, db_session):
    user, agent = _create_paid_agent(db_session, user_id=8826, email="kyc-review-status@example.com")
    profile = AgentProfile(user_id=user.id, kyc_status="pending")
    agent.status = "pending_kyc_review"
    db_session.add_all([profile, agent])
    db_session.commit()

    response = client.get("/agents/me/kyc", headers=_headers(user.email))

    assert response.status_code == 200, response.text
    assert response.json()["kyc_status"] == "pending_admin_review"


def test_agent_kyc_status_reports_approved_for_legacy_active_agent(client, db_session):
    user, agent = _create_paid_agent(db_session, user_id=8827, email="kyc-approved-status@example.com")
    profile = AgentProfile(user_id=user.id, kyc_status="pending")
    agent.status = "active"
    db_session.add_all([profile, agent])
    db_session.commit()

    response = client.get("/agents/me/kyc", headers=_headers(user.email))

    assert response.status_code == 200, response.text
    assert response.json()["kyc_status"] == "approved"


def test_agent_role_cannot_access_admin_kyc_review_queue(client, db_session):
    user, agent = _create_paid_agent(db_session, user_id=8824, email="kyc-agent@example.com")
    user.is_agent = True
    user.role = "agent"
    agent.status = "active"
    db_session.commit()

    response = client.get("/admin/agents/kyc-pending", headers=_headers(user.email))

    assert response.status_code == 403


def test_admin_reviews_and_approves_only_a_complete_paid_kyc(client, db_session, admin_auth_headers):
    user, agent = _create_paid_agent(db_session, user_id=8822, email="kyc-approval@example.com")
    from backend.services.kyc_storage import encrypt_identity, encrypt_image, normalize_image

    photo, _mime = normalize_image(_jpeg_bytes((50, 90, 140)))
    profile = AgentProfile(
        user_id=user.id,
        kyc_status="pending_admin_review",
        identity_data_encrypted=encrypt_identity("KYC Applicant", "1990-01-02", "GHA-987654321-0"),
        ghana_card_front_encrypted=encrypt_image(photo),
        ghana_card_back_encrypted=encrypt_image(photo),
        selfie_encrypted=encrypt_image(photo),
    )
    db_session.add(profile)
    agent.status = "pending_kyc_review"
    db_session.commit()

    pending = client.get("/admin/agents/kyc-pending", headers=admin_auth_headers)
    assert pending.status_code == 200
    assert any(item["agent_id"] == agent.id for item in pending.json())

    details = client.get(f"/admin/agents/{agent.id}/kyc-review", headers=admin_auth_headers)
    assert details.status_code == 200
    assert details.json()["ghana_card_number"] == "GHA-987654321-0"
    assert details.json()["ghana_card_front"].startswith("data:image/jpeg;base64,")

    approved = client.put(f"/admin/agents/{agent.id}/kyc-approve", headers=admin_auth_headers)
    assert approved.status_code == 200, approved.text
    db_session.expire_all()
    updated_user = db_session.query(User).filter_by(id=user.id).one()
    updated_agent = db_session.query(Agent).filter_by(id=agent.id).one()
    updated_profile = db_session.query(AgentProfile).filter_by(user_id=user.id).one()
    assert updated_user.is_agent is True
    assert updated_agent.status == "active"
    assert updated_profile.kyc_status == "approved"
    assert updated_agent.float_balance > 0


def test_legacy_agent_approve_endpoint_cannot_bypass_kyc(client, db_session, admin_auth_headers):
    _user, agent = _create_paid_agent(db_session, user_id=8823, email="kyc-bypass@example.com")
    response = client.put(f"/admin/agents/{agent.id}/approve", headers=admin_auth_headers)
    assert response.status_code == 409
    db_session.expire_all()
    assert db_session.query(Agent).filter_by(id=agent.id).one().status == "pending_kyc"


def test_kyc_rejects_huge_image_dimensions_before_decoding():
    def _chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 12000, 7000, 8, 2, 0, 0, 0)
    oversized_png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", b"")

    try:
        normalize_image(oversized_png)
    except ValueError as exc:
        assert "dimensions are too large" in str(exc)
    else:
        raise AssertionError("Oversized image dimensions should be rejected before decoding")




def test_regular_user_can_submit_kyc_without_agent_or_registration_payment(client, db_session, monkeypatch):
    from backend.routes import agents as agent_routes

    user = User(
        id=8891,
        email="regular-kyc@example.com",
        full_name="Regular KYC User",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        is_admin=False,
        is_agent=False,
        role="user",
    )
    admin = User(
        id=8892,
        email="kyc-admin@example.com",
        full_name="KYC Admin",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        is_admin=True,
        is_agent=False,
        role="admin",
    )
    db_session.add_all([user, admin])
    db_session.commit()
    mail = AsyncMock(return_value={"status": "queued", "provider": "email"})
    monkeypatch.setattr(agent_routes, "send_email", mail)

    status = client.get("/agents/me/kyc", headers=_headers(user.email))
    assert status.status_code == 200
    assert status.json()["kyc_status"] == "not_submitted"
    assert status.json()["agent_id"] is None

    response = client.post(
        "/agents/me/kyc/submit",
        headers=_headers(user.email),
        data={
            "full_name": "Regular KYC User",
            "date_of_birth": "1990-01-02",
            "ghana_card_number": "GHA-123456789-0",
            "consent": "true",
        },
        files={
            "ghana_card_front": ("front.jpg", _jpeg_bytes((20, 60, 110)), "image/jpeg"),
            "ghana_card_back": ("back.jpg", _jpeg_bytes((30, 70, 120)), "image/jpeg"),
            "selfie_with_id": ("selfie.jpg", _jpeg_bytes((40, 80, 130)), "image/jpeg"),
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["agent_id"] is None
    assert response.json()["kyc_status"] == "pending_admin_review"
    assert db_session.query(Agent).filter_by(user_id=user.id).count() == 0

    queue = client.get("/admin/agents/kyc-pending", headers=_headers(admin.email))
    assert queue.status_code == 200
    assert any(row["user_id"] == user.id and row["agent_id"] is None for row in queue.json())

    review = client.get(f"/admin/users/{user.id}/kyc-review", headers=_headers(admin.email))
    assert review.status_code == 200, review.text
    approved = client.put(f"/admin/users/{user.id}/kyc-approve", headers=_headers(admin.email))
    assert approved.status_code == 200, approved.text
    assert approved.json()["kyc_status"] == "approved"
    assert db_session.query(Agent).filter_by(user_id=user.id).count() == 0
    mail.assert_awaited_once()
