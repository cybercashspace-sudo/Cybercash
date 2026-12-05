import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from dotenv import load_dotenv

# Load .env variables from the project root explicitly.
dotenv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
load_dotenv(dotenv_path)

# ==========================================
# DATABASE URLS
# ==========================================
# Render and Prisma may provide different PostgreSQL driver schemes.
# Use asyncpg for async sessions and psycopg2 for sync tools.
def _normalize_database_url(url: str, *, asynchronous: bool) -> str:
    value = str(url or "").strip()
    scheme, separator, remainder = value.partition("://")
    if not separator:
        return value

    scheme = scheme.lower()
    postgres_schemes = {
        "postgres",
        "postgresql",
        "postgresql+asyncpg",
        "postgresql+psycopg",
        "postgresql+psycopg2",
    }
    if scheme not in postgres_schemes:
        return value

    driver = "postgresql+asyncpg" if asynchronous else "postgresql+psycopg2"
    value = f"{driver}://{remainder}"

    if not asynchronous:
        return value

    # asyncpg accepts ssl, while libpq clients commonly use sslmode.
    # Parse the query to preserve encoded values and unrelated parameters.
    parts = urlsplit(value)
    query = parse_qsl(parts.query, keep_blank_values=True)
    ssl_value = None
    normalized_query = []
    for key, item in query:
        if key.lower() in {"sslmode", "ssl"}:
            if ssl_value is None:
                ssl_value = item
            continue
        normalized_query.append((key, item))
    if ssl_value is not None:
        normalized_query.append(("ssl", ssl_value))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(normalized_query), parts.fragment)
    )


SYNC_DATABASE_URL = _normalize_database_url(
    os.getenv("SYNC_DATABASE_URL", "postgresql://cyber_app@127.0.0.1:5433/cybercash"),
    asynchronous=False,
)
ASYNC_DATABASE_URL = _normalize_database_url(
    os.getenv("DATABASE_URL", "postgresql+asyncpg://cyber_app@127.0.0.1:5433/cybercash"),
    asynchronous=True,
)
# ==========================================
# SYNC ENGINE & SESSION (for tests / admin scripts)
# ==========================================
engine = create_engine(
    SYNC_DATABASE_URL,
    connect_args={"check_same_thread": False} if SYNC_DATABASE_URL.startswith("sqlite") else {},
    future=True,
)

SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
)

# ==========================================
# ASYNC ENGINE & SESSION (for FastAPI / async routes)
# ==========================================
async_engine = create_async_engine(
    ASYNC_DATABASE_URL,
    echo=False,  # set True for SQL logging
    future=True,
)

async_session = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

# Backward-compatible alias expected by some route modules.
AsyncSessionLocal = async_session

# ==========================================
# BASE MODEL
# ==========================================
class Base(DeclarativeBase):
    pass

# ==========================================
# ASYNC SESSION DEPENDENCY (for FastAPI)
# ==========================================
async def get_db() -> AsyncSession:
    async with async_session() as session:
        yield session

# ==========================================
# INIT DATABASE FUNCTION
# ==========================================
async def init_db():
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
