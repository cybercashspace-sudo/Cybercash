from backend.core.security import create_access_token
from backend.models import DevicePushToken, User, UserNotification
from backend.services.push_notifications import _push_content, _push_title


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.email})}"}


def test_notification_list_is_private_and_mark_read_is_scoped(client, db_session):
    sender = User(email="notice-sender@example.com", password_hash="hashed", is_active=True)
    recipient = User(email="notice-recipient@example.com", password_hash="hashed", is_active=True)
    db_session.add_all([sender, recipient])
    db_session.commit()
    db_session.refresh(sender)
    db_session.refresh(recipient)

    sender_notice = UserNotification(
        user_id=sender.id,
        notification_type="transfer_sent",
        title="Transfer sent",
        message="Your transfer was sent.",
        dedupe_key="test-transfer-sender",
    )
    recipient_notice = UserNotification(
        user_id=recipient.id,
        notification_type="transfer_received",
        title="Transfer received",
        message="You received a transfer.",
        dedupe_key="test-transfer-recipient",
    )
    db_session.add_all([sender_notice, recipient_notice])
    db_session.commit()
    db_session.refresh(sender_notice)
    db_session.refresh(recipient_notice)

    response = client.get("/notifications", headers=_headers(sender))

    assert response.status_code == 200
    assert [item["title"] for item in response.json()["notifications"]] == ["Transfer sent"]
    own_read = client.post(f"/notifications/{sender_notice.id}/read", headers=_headers(sender))
    other_read = client.post(f"/notifications/{recipient_notice.id}/read", headers=_headers(sender))

    assert own_read.status_code == 200
    assert own_read.json()["is_read"] is True
    assert other_read.status_code == 404


def test_device_push_token_registration_is_authenticated_and_idempotent(client, db_session):
    first_user = User(email="push-first@example.com", password_hash="hashed", is_active=True)
    next_user = User(email="push-next@example.com", password_hash="hashed", is_active=True)
    db_session.add_all([first_user, next_user])
    db_session.commit()
    db_session.refresh(first_user)
    db_session.refresh(next_user)
    token = "fcm-installation-token-for-tests-1234567890"

    assert client.post(
        "/notifications/device-token",
        json={"token": token, "platform": "android"},
    ).status_code == 401

    registered = client.post(
        "/notifications/device-token",
        json={"token": token, "platform": "android"},
        headers=_headers(first_user),
    )
    repeated = client.post(
        "/notifications/device-token",
        json={"token": token, "platform": "android"},
        headers=_headers(next_user),
    )

    assert registered.status_code == 200
    assert registered.json() == {"registered": True, "platform": "android"}
    assert repeated.status_code == 200
    rows = db_session.query(DevicePushToken).all()
    assert len(rows) == 1
    assert rows[0].user_id == next_user.id
    assert rows[0].is_active is True


def test_device_push_token_rejects_whitespace(client, admin_auth_headers):
    response = client.post(
        "/notifications/device-token",
        json={"token": "this token has spaces and is invalid", "platform": "android"},
        headers=admin_auth_headers,
    )

    assert response.status_code == 422


def test_background_notification_titles_are_branded_and_subject_specific():
    assert _push_title() == "CYBER CASH - Account reminder"
    title, body = _push_content("app_update")
    assert title == "CYBER CASH - App update available"
    assert "download" in body.lower()
    supported_types = (
        "deposit", "withdrawal", "transfer_sent", "transfer_received", "airtime",
        "data_bundle", "afa", "results_checker", "commission", "revenue",
        "loan_funding_available", "loan_funding_watch", "loan_funding_watch_closed",
        "escrow_dispute", "transaction",
    )
    for notification_type in supported_types:
        title, body = _push_content(notification_type)
        assert title.startswith("CYBER CASH - ")
        assert body.startswith("Your ") or body.startswith("Loan funding is ")
        assert "open cyber cash" in body.lower()
