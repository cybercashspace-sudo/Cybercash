from backend.models import AppRelease


def test_latest_release_only_prompts_for_newer_version_or_build(client, db_session):
    db_session.add(
        AppRelease(
            id=1,
            version="1.2.0",
            build_number=12,
            apk_url="https://www.cybercash.space/download/app.apk",
            release_notes="Wallet improvements",
            is_active=True,
        )
    )
    db_session.commit()

    older = client.get("/app-updates/latest", params={"version": "1.1.9", "build_number": 99})
    same = client.get("/app-updates/latest", params={"version": "1.2.0", "build_number": 12})
    older_build = client.get("/app-updates/latest", params={"version": "1.2.0", "build_number": 11})

    assert older.status_code == same.status_code == older_build.status_code == 200
    assert older.json()["available"] is True
    assert same.json()["available"] is False
    assert older_build.json()["available"] is True
    assert older.json()["apk_url"].endswith("app.apk")


def test_latest_release_is_empty_when_admin_has_not_published(client):
    response = client.get("/app-updates/latest", params={"version": "1.0.0", "build_number": 1})
    assert response.status_code == 200
    assert response.json() == {"available": False}


def test_publishing_new_release_queues_one_branded_reminder_per_active_user(client, db_session):
    from backend.core.security import create_access_token
    from backend.models import PushNotificationOutbox, User, UserNotification

    admin = User(email="update-admin@example.com", password_hash="hashed", is_active=True, is_admin=True)
    user = User(email="update-user@example.com", password_hash="hashed", is_active=True)
    inactive = User(email="update-inactive@example.com", password_hash="hashed", is_active=False)
    deleted = User(email="update-deleted@example.com", password_hash="hashed", is_active=True, is_deleted=True)
    db_session.add_all([admin, user, inactive, deleted])
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': admin.email})}"}
    payload = {
        "version": "1.3.0",
        "build_number": 13,
        "apk_url": "https://www.cybercash.space/download/app.apk",
        "release_notes": "Wallet improvements",
    }

    published = client.put("/app-updates/admin/publish", json=payload, headers=headers)
    repeated = client.put("/app-updates/admin/publish", json=payload, headers=headers)

    assert published.status_code == 200
    assert published.json()["notifications_queued"] == 2
    assert repeated.status_code == 200
    notices = db_session.query(UserNotification).filter_by(notification_type="app_update").all()
    assert {notice.user_id for notice in notices} == {admin.id, user.id}
    assert all(notice.title == "CYBER CASH update available" for notice in notices)
    assert all("Version 1.3.0" in notice.message for notice in notices)
    assert db_session.query(PushNotificationOutbox).count() == 2


def test_republishing_changed_download_link_queues_one_new_reminder(client, db_session):
    from backend.core.security import create_access_token
    from backend.models import PushNotificationOutbox, User, UserNotification

    admin = User(email="update-link-admin@example.com", password_hash="hashed", is_active=True, is_admin=True)
    user = User(email="update-link-user@example.com", password_hash="hashed", is_active=True)
    db_session.add_all([admin, user])
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': admin.email})}"}
    payload = {
        "version": "1.4.0",
        "build_number": 14,
        "apk_url": "https://www.cybercash.space/download/first.apk",
        "release_notes": "Security and reliability updates",
    }

    first = client.put("/app-updates/admin/publish", json=payload, headers=headers)
    updated_payload = {**payload, "apk_url": "https://www.cybercash.space/download/latest.apk"}
    changed_link = client.put("/app-updates/admin/publish", json=updated_payload, headers=headers)
    duplicate = client.put("/app-updates/admin/publish", json=updated_payload, headers=headers)

    assert first.status_code == changed_link.status_code == duplicate.status_code == 200
    assert first.json()["notifications_queued"] == 2
    assert changed_link.json()["notifications_queued"] == 2
    assert duplicate.json()["notifications_queued"] == 0
    assert db_session.query(UserNotification).filter_by(notification_type="app_update").count() == 4
    assert db_session.query(PushNotificationOutbox).count() == 4
