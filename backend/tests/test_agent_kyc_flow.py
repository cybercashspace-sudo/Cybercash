import asyncio
import io
import struct
from datetime import datetime, timedelta, timezone
import zlib
from unittest.mock import AsyncMock

from PIL import Image

from backend.core.security import create_access_token
from backend.models import Agent, AgentKycEmailOutbox, AgentProfile, Transaction, User, Wallet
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
    scheduled = []
    monkeypatch.setattr(agent_routes, "schedule_agent_kyc_email_delivery", scheduled.append)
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
    assert response.json()["notification_status"] == "queued"
    refreshed_status = client.get("/agents/me/kyc", headers=_headers(user.email))
    assert refreshed_status.status_code == 200
    assert refreshed_status.json()["notification_status"] == "pending"
    assert response.json()["notification_queued"] is True
    assert response.json()["notification_sent"] is False
    assert len(scheduled) == 1

    db_session.expire_all()
    profile = db_session.query(AgentProfile).filter_by(user_id=user.id).one()
    assert profile.ghana_card_number is None
    assert profile.identity_data_encrypted != "GHA-123456789-0"
    assert decrypt_identity(profile.identity_data_encrypted)["ghana_card_number"] == "GHA-123456789-0"
    assert profile.ghana_card_front_ref is None
    assert profile.ghana_card_front_encrypted
    updated_agent = db_session.query(Agent).filter_by(id=agent.id).one()
    assert updated_agent.status == "pending_kyc_review"
    outbox = db_session.query(AgentKycEmailOutbox).filter_by(agent_id=agent.id, event_kind="review_requested").one()
    assert outbox.status == "pending"
    assert outbox.id in scheduled

    assert client.get("/admin/agents/kyc-pending", headers=_headers(user.email)).status_code == 403



def test_rejected_agent_kyc_can_be_resubmitted_without_duplicate_key_conflict(client, db_session, monkeypatch):
    from backend.routes import agents as agent_routes

    user, agent = _create_paid_agent(db_session, user_id=8831, email="kyc-resubmit@example.com")
    monkeypatch.setattr(agent_routes, "schedule_agent_kyc_email_delivery", lambda _outbox_id: None)
    files = {
        "ghana_card_front": ("front.jpg", _jpeg_bytes((20, 60, 110)), "image/jpeg"),
        "ghana_card_back": ("back.jpg", _jpeg_bytes((30, 70, 120)), "image/jpeg"),
        "selfie_with_id": ("selfie.jpg", _jpeg_bytes((40, 80, 130)), "image/jpeg"),
    }
    form = {
        "full_name": "KYC Applicant",
        "date_of_birth": "1990-01-02",
        "ghana_card_number": "GHA-123456789-0",
        "consent": "true",
    }
    first = client.post("/agents/me/kyc/submit", headers=_headers(user.email), data=form, files=files)
    assert first.status_code == 200, first.text

    db_session.expire_all()
    profile = db_session.query(AgentProfile).filter_by(user_id=user.id).one()
    agent = db_session.query(Agent).filter_by(id=agent.id).one()
    profile.kyc_status = "rejected"
    agent.status = "pending_kyc"
    db_session.commit()

    second = client.post("/agents/me/kyc/submit", headers=_headers(user.email), data=form, files=files)
    assert second.status_code == 200, second.text
    assert second.json()["notification_status"] == "queued"

    outboxes = db_session.query(AgentKycEmailOutbox).filter_by(
        agent_id=agent.id, event_kind="review_requested"
    ).order_by(AgentKycEmailOutbox.id).all()
    assert len(outboxes) == 2
    assert outboxes[0].idempotency_key != outboxes[1].idempotency_key
    refreshed_status = client.get("/agents/me/kyc", headers=_headers(user.email))
    assert refreshed_status.status_code == 200
    assert refreshed_status.json()["kyc_status"] == "pending_admin_review"
    assert refreshed_status.json()["notification_status"] == "pending"


def test_agent_kyc_review_email_retries_provider_failure(client, db_session, monkeypatch):
    from backend.services import agent_kyc_email_outbox as outbox_service

    user, agent = _create_paid_agent(db_session, user_id=8830, email="kyc-retry@example.com")
    profile = AgentProfile(
        user_id=user.id,
        kyc_status="pending_admin_review",
        created_at=datetime.now(timezone.utc),
    )
    db_session.add(profile)
    db_session.flush()
    outbox = AgentKycEmailOutbox(
        agent_id=agent.id,
        user_id=user.id,
        profile_id=profile.id,
        event_kind="review_requested",
        idempotency_key=f"agent-kyc-review-{profile.id}",
    )
    db_session.add(outbox)
    db_session.commit()
    outbox_id = outbox.id
    mail = AsyncMock(side_effect=[
        {"status": "error", "detail": "Email temporarily unavailable."},
        {"status": "queued", "provider": "email"},
    ])
    monkeypatch.setattr(outbox_service, "send_email", mail)

    assert asyncio.run(outbox_service.process_agent_kyc_email_outbox(outbox_ids=[outbox_id])) == 1
    db_session.expire_all()
    queued = db_session.query(AgentKycEmailOutbox).filter_by(id=outbox_id).one()
    assert queued.status == "pending"
    assert queued.attempts == 1
    assert queued.last_error == "email_provider_unavailable"

    queued.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    assert asyncio.run(outbox_service.process_agent_kyc_email_outbox(outbox_ids=[outbox_id])) == 1
    db_session.expire_all()
    sent = db_session.query(AgentKycEmailOutbox).filter_by(id=outbox_id).one()
    assert sent.status == "sent"
    assert sent.sent_at is not None
    assert mail.await_count == 2
    assert "Cybercashspace360@gmail.com" in mail.await_args_list[0].args[1][0]
    assert "data:image" not in mail.await_args_list[0].args[2]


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
    approval_email = db_session.query(AgentKycEmailOutbox).filter_by(agent_id=agent.id, event_kind="approved").one()
    assert approval_email.user_id == user.id
    assert approval_email.idempotency_key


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




def test_regular_user_can_submit_and_refresh_identity_kyc_without_agent_payment(client, db_session, monkeypatch):
    from backend.routes import agents as agent_routes

    user = User(
        id=8899,
        email="identity-only@example.com",
        full_name="Identity Only",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        is_admin=False,
        is_agent=False,
        role="user",
    )
    db_session.add(user)
    db_session.commit()
    scheduled = []
    monkeypatch.setattr(agent_routes, "schedule_agent_kyc_email_delivery", scheduled.append)
    files = {
        "ghana_card_front": ("front.jpg", _jpeg_bytes((20, 60, 110)), "image/jpeg"),
        "ghana_card_back": ("back.jpg", _jpeg_bytes((30, 70, 120)), "image/jpeg"),
        "selfie_with_id": ("selfie.jpg", _jpeg_bytes((40, 80, 130)), "image/jpeg"),
    }
    response = client.post(
        "/agents/me/kyc/submit",
        headers=_headers(user.email),
        data={
            "full_name": "Identity Only",
            "date_of_birth": "1990-01-02",
            "ghana_card_number": "GHA-123456789-0",
            "consent": "true",
        },
        files=files,
    )

    assert response.status_code == 200, response.text
    assert response.json()["kyc_status"] == "pending_admin_review"
    assert response.json()["reference"].startswith("KYC-")
    assert len(scheduled) == 1
    assert db_session.query(Agent).filter_by(user_id=user.id).first() is None
    outbox = db_session.query(AgentKycEmailOutbox).filter_by(user_id=user.id).one()
    assert outbox.agent_id is None

    refreshed = client.get("/agents/me/kyc", headers=_headers(user.email))
    assert refreshed.status_code == 200
    assert refreshed.json()["kyc_status"] == "pending_admin_review"
    assert refreshed.json()["notification_status"] == "pending"
    assert refreshed.json()["agent_id"] is None


def test_admin_can_approve_user_identity_without_granting_agent_access(client, db_session, monkeypatch):
    from backend.routes import admin as admin_routes
    from backend.services.kyc_storage import encrypt_identity, encrypt_image

    applicant = User(
        id=8901,
        email="identity-approved@example.com",
        full_name="Identity Applicant",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        is_admin=False,
        is_agent=False,
        role="user",
    )
    administrator = User(
        id=8902,
        email="identity-admin@example.com",
        full_name="Admin",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        is_admin=True,
        is_agent=False,
        role="admin",
    )
    db_session.add_all([applicant, administrator])
    db_session.flush()
    profile = AgentProfile(
        user_id=applicant.id,
        kyc_status="pending_admin_review",
        identity_data_encrypted=encrypt_identity(
            "Identity Applicant", "1990-01-02", "GHA-123456789-0"
        ),
        ghana_card_front_encrypted=encrypt_image(_jpeg_bytes((20, 60, 110))),
        ghana_card_back_encrypted=encrypt_image(_jpeg_bytes((30, 70, 120))),
        selfie_encrypted=encrypt_image(_jpeg_bytes((40, 80, 130))),
    )
    db_session.add(profile)
    db_session.commit()
    scheduled = []
    monkeypatch.setattr(admin_routes, "schedule_agent_kyc_email_delivery", scheduled.append)

    response = client.put(
        f"/admin/kyc/{applicant.id}/approve",
        headers=_headers(administrator.email),
    )

    assert response.status_code == 200, response.text
    assert response.json()["kyc_status"] == "approved"
    assert response.json()["agent_activated"] is False
    db_session.expire_all()
    saved_user = db_session.query(User).filter_by(id=applicant.id).one()
    saved_profile = db_session.query(AgentProfile).filter_by(user_id=applicant.id).one()
    assert saved_profile.kyc_status == "approved"
    assert saved_user.role == "user"
    assert saved_user.is_agent is False
    assert db_session.query(Agent).filter_by(user_id=applicant.id).first() is None
    assert len(scheduled) == 1


def test_kyc_screen_and_admin_review_use_generic_identity_paths_and_copy():
    from pathlib import Path

    screen = Path("features/agent/agent_kyc.py").read_text(encoding="utf-8")
    layout = Path("features/agent/agent_kyc.kv").read_text(encoding="utf-8")
    admin_screen = Path("screens/admin_agent_approvals.py").read_text(encoding="utf-8")
    assert '"/agents/me/kyc"' in screen
    assert '"/agents/me/kyc/submit"' in screen
    assert "Agent enrollment is optional" in screen
    assert "registration payment before" not in screen.lower()
    assert 'nav_variant: "user"' in layout
    assert '"/admin/kyc/pending"' in admin_screen
    assert '"/admin/kyc/{user_id}/review"' not in admin_screen
    assert 'f"/admin/kyc/{user_id}/review"' in admin_screen
    assert 'f"/admin/kyc/{user_id}/approve"' in admin_screen
