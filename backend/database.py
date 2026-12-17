import os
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
# Render supplies postgres:// URLs; SQLAlchemy needs explicit sync/async drivers.
def _normalize_database_url(url: str, *, asynchronous: bool) -> str:
    value = str(url or "").strip()
    if value.startswith("postgres://"):
        value = "postgresql://" + value[len("postgres://"):]

    if asynchronous:
        if value.startswith(("postgresql://", "postgresql+psycopg://", "postgresql+psycopg2://")):
            return "postgresql+asyncpg://" + value.split("://", 1)[1]
        return value

    # Render may provide SQLAlchemy URLs pinned to psycopg 3. The API image
    # installs psycopg2-binary, so normalize every PostgreSQL sync URL to that
    # installed driver instead of failing during app startup with ImportError.
    if value.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg2://" + value[len("postgresql+asyncpg://"):]
    if value.startswith("postgresql+psycopg://"):
        return "postgresql+psycopg2://" + value[len("postgresql+psycopg://"):]
    if value.startswith("postgresql://"):
        return "postgresql+psycopg2://" + value[len("postgresql://"):]
    return value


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
        # Creates all tables if not exist
        await conn.run_sync(Base.metadata.create_all)
