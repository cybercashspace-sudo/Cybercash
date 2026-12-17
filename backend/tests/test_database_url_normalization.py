from backend.database import _normalize_database_url


def test_sync_database_url_uses_installed_psycopg2_driver():
    assert _normalize_database_url(
        "postgresql+psycopg://user:pass@db.example/cybercash", asynchronous=False
    ) == "postgresql+psycopg2://user:pass@db.example/cybercash"
    assert _normalize_database_url(
        "postgres://user:pass@db.example/cybercash", asynchronous=False
    ) == "postgresql+psycopg2://user:pass@db.example/cybercash"


def test_async_database_url_uses_asyncpg_driver():
    assert _normalize_database_url(
        "postgresql+psycopg://user:pass@db.example/cybercash", asynchronous=True
    ) == "postgresql+asyncpg://user:pass@db.example/cybercash"
