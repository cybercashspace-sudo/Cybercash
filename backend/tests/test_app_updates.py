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
