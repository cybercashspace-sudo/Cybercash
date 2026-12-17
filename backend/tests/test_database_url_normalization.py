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


def test_async_database_url_converts_libpq_sslmode_to_asyncpg_ssl():
    assert _normalize_database_url(
        "postgres://user:p%40ss@db.example/cybercash?sslmode=require&application_name=cybercash",
        asynchronous=True,
    ) == (
        "postgresql+asyncpg://user:p%40ss@db.example/cybercash"
        "?application_name=cybercash&ssl=require"
    )


def test_explicit_asyncpg_ssl_setting_takes_precedence_over_sslmode():
    assert _normalize_database_url(
        "postgresql+asyncpg://user:pass@db.example/cybercash?ssl=verify-full&sslmode=require",
        asynchronous=True,
    ) == "postgresql+asyncpg://user:pass@db.example/cybercash?ssl=verify-full"
