import os
import logging
import asyncio
import json
import secrets

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect, text

from backend.database import async_engine, async_session, Base
from backend.core.transaction_types import TransactionType, normalize_transaction_type
from backend.routes import (
    auth,
    wallet,
    virtualcards,
    admin,
    app_download,
    binance_admin,
    agents,
    agent_api,
    agent_transactions,
    payments,
    crypto,
    paystack,
    wallet_topup,
    ledger,
    ussd,
    loans,
    transactions,
    bundles,
    airtime,
    bills,
    sms,
    payouts,
    settings_routes,
    data_orders,
    otp,
    notifications,
)
from backend.services import transaction_email_outbox as _transaction_email_outbox
from backend.services import push_notifications as _push_notifications

# ==========================================
# FASTAPI INIT
# ==========================================

app = FastAPI(title="CyberCash ULTRA PRO Backend")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

_database_startup_ready = False
_database_startup_error = None
_database_startup_task = None


@app.get("/health")
async def healthcheck():
    database_status = "ready" if _database_startup_ready else "initializing"
    if _database_startup_error:
        database_status = "error"
    payload = {
        "status": "ok",
        "service": "cybercash-backend",
        "database_status": database_status,
    }
    if _database_startup_error:
        payload["database_error"] = _database_startup_error
    return payload

def _mask_secret(value: str, prefix: int = 3, suffix: int = 2) -> str:
    raw = str(value or "")
    if not raw:
        return "<missing>"
    if len(raw) <= (prefix + suffix):
        return "***"
    return f"{raw[:prefix]}***{raw[-suffix:]}"


def _legacy_transaction_entry_type(tx_type: str, user_id: int, metadata_json: str | None) -> str:
    """Match the transaction engine's credit/debit rule for legacy rows."""
    try:
        normalized_type = normalize_transaction_type(str(tx_type or ""))
    except (TypeError, ValueError):
        normalized_type = str(tx_type or "").strip().upper()

    try:
        metadata = json.loads(metadata_json) if metadata_json else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}

    if normalized_type in {
        TransactionType.FUNDING,
        TransactionType.AGENT_DEPOSIT,
        TransactionType.LOAN_DISBURSE,
        TransactionType.INVESTMENT_PAYOUT,
        TransactionType.BTC_DEPOSIT,
        TransactionType.CARD_WITHDRAW,
    }:
        return "credit"

    if normalized_type == TransactionType.TRANSFER:
        return "credit" if str(metadata.get("direction", "") or "").strip().lower() == "receive" else "debit"

    if normalized_type == TransactionType.ESCROW_RELEASE:
        recipient_id = metadata.get("recipient_id")
        try:
            if recipient_id is None or int(recipient_id) == int(user_id):
                return "credit"
        except (TypeError, ValueError):
            pass
    return "debit"


def _patch_datetime_type() -> str:
    dialect_name = ""
    try:
        dialect_name = str(getattr(getattr(async_engine, "dialect", None), "name", "") or "").strip().lower()
    except Exception:
        dialect_name = ""
    return "TIMESTAMP" if dialect_name == "postgresql" else "DATETIME"

# ==========================================
# DATABASE SCHEMA PATCH SYSTEM
# ==========================================

def _apply_schema_patches(sync_conn) -> None:
    inspector = inspect(sync_conn)
    datetime_type = _patch_datetime_type()

    # -------- TRANSACTIONS PATCH --------
    if "transactions" in inspector.get_table_names():
        tx_column_info = {c["name"]: c for c in inspector.get_columns("transactions")}
        tx_cols = set(tx_column_info)
        if "metadata_json" not in tx_cols:
            sync_conn.execute(
                text("ALTER TABLE transactions ADD COLUMN metadata_json VARCHAR")
            )

        entry_type_column = tx_column_info.get("entry_type")
        if entry_type_column is None:
            sync_conn.execute(text("ALTER TABLE transactions ADD COLUMN entry_type VARCHAR"))

        # Reconcile pre-entry_type rows with the same rules used by the ledger.
        # Never assume all legacy rows are debits: deposits, payouts and received
        # transfers are credits, and escrow release direction depends on metadata.
        legacy_rows = sync_conn.execute(
            text(
                "SELECT id, type, user_id, metadata_json FROM transactions "
                "WHERE entry_type IS NULL ORDER BY id"
            )
        ).fetchall()
        if legacy_rows:
            sync_conn.execute(
                text("UPDATE transactions SET entry_type = :entry_type WHERE id = :id"),
                [
                    {
                        "id": row[0],
                        "entry_type": _legacy_transaction_entry_type(row[1], row[2], row[3]),
                    }
                    for row in legacy_rows
                ],
            )

        if getattr(getattr(sync_conn, "dialect", None), "name", "") == "postgresql":
            sync_conn.execute(
                text("ALTER TABLE transactions ALTER COLUMN entry_type SET NOT NULL")
            )

    # -------- AGENT API KEYS PATCH --------
    if "agent_api_keys" in inspector.get_table_names():
        api_key_cols = {c["name"] for c in inspector.get_columns("agent_api_keys")}
        if "mode" not in api_key_cols:
            sync_conn.execute(text("ALTER TABLE agent_api_keys ADD COLUMN mode VARCHAR(8) NOT NULL DEFAULT 'live'"))
        if "public_key" not in api_key_cols:
            sync_conn.execute(text("ALTER TABLE agent_api_keys ADD COLUMN public_key VARCHAR(40)"))
            rows = sync_conn.execute(text("SELECT id FROM agent_api_keys WHERE public_key IS NULL")).fetchall()
            for row in rows:
                sync_conn.execute(
                    text("UPDATE agent_api_keys SET public_key = :public_key WHERE id = :id"),
                    {"public_key": "cc_pub_" + secrets.token_urlsafe(18), "id": row[0]},
                )
            sync_conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_agent_api_keys_public_key ON agent_api_keys (public_key)"))

    # -------- USERS PATCH --------
    if "users" in inspector.get_table_names():
        user_cols = {c["name"] for c in inspector.get_columns("users")}

        patches = {
            "momo_number": "VARCHAR(15)",
            "provider": "VARCHAR",
            "pin_hash": "VARCHAR",
            "role": "VARCHAR DEFAULT 'user'",
            "status": "VARCHAR DEFAULT 'active'",
            "otp_expires_at": datetime_type,
            "otp_attempt_count": "INTEGER DEFAULT 0",
            "bound_device_id": "VARCHAR",
            "first_login_fingerprint": "VARCHAR",
            "last_login_device_id": "VARCHAR",
            "last_login_ip": "VARCHAR",
            "failed_pin_attempts": "INTEGER DEFAULT 0",
            "pin_locked_until": datetime_type,
            "kyc_tier": "INTEGER DEFAULT 1",
            "daily_limit": "FLOAT DEFAULT 2000.0",
            "daily_spent": "FLOAT DEFAULT 0.0",
            "daily_spent_reset_at": datetime_type,
            "token_version": "INTEGER DEFAULT 0",
            "is_deleted": "BOOLEAN DEFAULT FALSE",
            "deleted_at": datetime_type,
        }

        for column, definition in patches.items():
            if column not in user_cols:
                sync_conn.execute(
                    text(f"ALTER TABLE users ADD COLUMN {column} {definition}")
                )

        # Ensure Unique Constraints on Identity Columns
        existing_indexes = {idx["name"] for idx in inspector.get_indexes("users")}
        unique_constraints = {
            "uq_user_momo": "momo_number",
            "uq_user_phone": "phone_number",
            "uq_user_email": "email"
        }
        for name, col in unique_constraints.items():
            if name not in existing_indexes:
                try:
                    sync_conn.execute(text(f"CREATE UNIQUE INDEX {name} ON users ({col})"))
                except Exception:
                    pass

    # -------- AUDIT LOGS PATCH --------
    if "audit_logs" in inspector.get_table_names():
        audit_cols = {c["name"] for c in inspector.get_columns("audit_logs")}
        if "sync_status" not in audit_cols:
            sync_conn.execute(
                text("ALTER TABLE audit_logs ADD COLUMN sync_status VARCHAR")
            )

    # -------- WALLETS PATCH --------
    if "wallets" in inspector.get_table_names():
        wallet_cols = {c["name"] for c in inspector.get_columns("wallets")}
        wallet_patches = {
            "version": "INTEGER DEFAULT 1",
            "last_verified_at": datetime_type,
            "is_deleted": "BOOLEAN DEFAULT FALSE",
            "deleted_at": datetime_type,
            "last_synced_with_ledger": datetime_type,
            "created_at": datetime_type,
            "updated_at": datetime_type,
            "is_frozen": "BOOLEAN DEFAULT FALSE",
            "metadata_json": "VARCHAR",
        }
        for column, definition in wallet_patches.items():
            if column not in wallet_cols:
                sync_conn.execute(
                    text(f"ALTER TABLE wallets ADD COLUMN {column} {definition}")
                )

    # -------- TRANSACTIONS PATCH (idempotency) --------
    if "transactions" in inspector.get_table_names():
        tx_cols = {c["name"] for c in inspector.get_columns("transactions")}
        if "idempotency_key" not in tx_cols:
            sync_conn.execute(
                text("ALTER TABLE transactions ADD COLUMN idempotency_key VARCHAR")
            )
        tx_indexes = {idx["name"] for idx in inspector.get_indexes("transactions")}
        if "uq_transactions_idempotency_key" not in tx_indexes:
            sync_conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS "
                    "uq_transactions_idempotency_key "
                    "ON transactions (idempotency_key)"
                )
            )

    # -------- LOAN APPLICATIONS PATCH --------
    if "loan_applications" in inspector.get_table_names():
        application_cols = {c["name"] for c in inspector.get_columns("loan_applications")}
        application_patches = {
            "user_id": "INTEGER",
        }
        for column, definition in application_patches.items():
            if column not in application_cols:
                sync_conn.execute(
                    text(f"ALTER TABLE loan_applications ADD COLUMN {column} {definition}")
                )

    # -------- ENCRYPTED AGENT KYC MATERIAL PATCH --------
    if "agent_profiles" in inspector.get_table_names():
        profile_cols = {c["name"] for c in inspector.get_columns("agent_profiles")}
        for column in (
            "identity_data_encrypted",
            "ghana_card_front_encrypted",
            "ghana_card_back_encrypted",
            "selfie_encrypted",
        ):
            if column not in profile_cols:
                sync_conn.execute(text(f"ALTER TABLE agent_profiles ADD COLUMN {column} TEXT"))

    # Existing agent KYC outbox rows are retained; allow identity-only users
    # to use the same durable email queue without creating a fake Agent record.
    if "agent_kyc_email_outbox" in inspector.get_table_names():
        outbox_columns = {c["name"]: c for c in inspector.get_columns("agent_kyc_email_outbox")}
        agent_column = outbox_columns.get("agent_id")
        if agent_column and not agent_column.get("nullable", True):
            dialect = getattr(getattr(sync_conn, "dialect", None), "name", "")
            if dialect == "postgresql":
                sync_conn.execute(
                    text("ALTER TABLE agent_kyc_email_outbox ALTER COLUMN agent_id DROP NOT NULL")
                )

    # -------- LOANS PATCH --------
    if "loans" in inspector.get_table_names():
        loan_cols = {c["name"] for c in inspector.get_columns("loans")}
        loan_patches = {
            "user_id": "INTEGER",
            "repayment_duration": "INTEGER",
            "base_fee_percentage": "FLOAT DEFAULT 0.0",
            "base_fee_amount": "FLOAT DEFAULT 0.0",
            "late_fee_percentage": "FLOAT DEFAULT 0.0",
            "late_fee_amount": "FLOAT DEFAULT 0.0",
            "late_fee_applied_at": datetime_type,
        }
        for column, definition in loan_patches.items():
            if column not in loan_cols:
                sync_conn.execute(
                    text(f"ALTER TABLE loans ADD COLUMN {column} {definition}")
                )


# ==========================================
# STARTUP EVENT
# ==========================================

async def _run_database_startup() -> None:
    global _database_startup_ready, _database_startup_error
    if os.environ.get("RUNNING_TESTS") != "true":
        async with async_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(_apply_schema_patches)


    from backend.services.ledger_service import LedgerService

    async with async_session() as seed_db:
        ledger_service = LedgerService(seed_db)
        await ledger_service._initialize_standard_accounts()
        await seed_db.commit()

    from backend.services.reconciliation_service import find_wallet_integrity_issues

    async with async_session() as integrity_db:
        wallet_issues = await find_wallet_integrity_issues(integrity_db)
        if wallet_issues:
            logger.critical("Wallet integrity audit found missing or duplicate wallets: %s", wallet_issues)

    _database_startup_ready = True
    _database_startup_error = None
    logger.info("Database initialized successfully")


def _log_database_startup_result(task: asyncio.Task) -> None:
    global _database_startup_error
    try:
        task.result()
    except asyncio.CancelledError:
        _database_startup_error = "database initialization was cancelled"
        logger.warning("Database initialization task was cancelled")
    except Exception as exc:
        _database_startup_error = f"{type(exc).__name__}: {exc}"
        logger.exception("Database initialization failed")


@app.on_event("startup")
async def startup_db_events():
    global _database_startup_task, _database_startup_error

    from backend.services.otp_service import get_otp_service
    otp_provider = get_otp_service().provider
    logger.info(
        "Account security codes and notifications use email delivery (provider=%s)",
        otp_provider,
    )

    startup_timeout_seconds = float(os.getenv("STARTUP_DB_INIT_TIMEOUT_SECONDS", "25"))
    _database_startup_task = asyncio.create_task(_run_database_startup())
    _database_startup_task.add_done_callback(_log_database_startup_result)

    if startup_timeout_seconds <= 0:
        logger.info("Database initialization is running in the background")
        return

    try:
        await asyncio.wait_for(asyncio.shield(_database_startup_task), timeout=startup_timeout_seconds)
    except asyncio.TimeoutError:
        _database_startup_error = "database initialization still running"
        logger.warning(
            "Database initialization exceeded %.1f seconds; continuing startup and serving health checks",
            startup_timeout_seconds,
        )
    except Exception as exc:
        _database_startup_error = f"{type(exc).__name__}: {exc}"
        logger.exception("Database initialization failed during startup; continuing so health checks can respond")


async def _run_daily_reconciliation() -> None:
    """
    Runs daily at 2 AM UTC to reconcile all wallet balances against their transaction ledgers.
    Logs mismatches for admin review without rewriting realtime wallet balances.
    """
    from backend.services.reconciliation_service import reconcile_all_wallets
    import asyncio
    from datetime import datetime, timedelta

    logger.info("Daily wallet reconciliation background task started")

    while True:
        try:
            # Calculate time until next 2 AM UTC
            now = datetime.utcnow()
            next_run = now.replace(hour=2, minute=0, second=0, microsecond=0)
            if next_run <= now:
                next_run += timedelta(days=1)
            sleep_seconds = (next_run - now).total_seconds()

            logger.info(f"Next reconciliation scheduled in {sleep_seconds:.0f} seconds at {next_run} UTC")
            await asyncio.sleep(max(sleep_seconds, 60))

            # Run reconciliation
            async with async_session() as db:
                report = await reconcile_all_wallets(db)
                logger.info(f"Daily reconciliation report: {report}")

        except Exception as e:
            logger.error(f"Reconciliation task error: {str(e)}", exc_info=True)
            await asyncio.sleep(3600)  # Retry after 1 hour on error


@app.on_event("startup")
async def startup_background_tasks():
    """Start background tasks like daily reconciliation"""
    if os.environ.get("RUNNING_TESTS") != "true":
        asyncio.create_task(_run_daily_reconciliation())
        from backend.services.transfer_email_outbox import run_transfer_email_outbox_worker

        asyncio.create_task(run_transfer_email_outbox_worker())
        from backend.services.airtime_order_email_outbox import run_airtime_order_email_outbox_worker

        asyncio.create_task(run_airtime_order_email_outbox_worker())
        from backend.services.data_bundle_email_outbox import run_data_bundle_email_outbox_worker

        asyncio.create_task(run_data_bundle_email_outbox_worker())
        from backend.services.bill_order_email_outbox import run_bill_order_email_outbox_worker

        asyncio.create_task(run_bill_order_email_outbox_worker())
        from backend.services.transaction_email_outbox import run_transaction_email_outbox_worker

        asyncio.create_task(run_transaction_email_outbox_worker())
        from backend.services.airtime_cash_review_outbox import run_airtime_cash_review_email_worker

        asyncio.create_task(run_airtime_cash_review_email_worker())
        from backend.services.agent_kyc_email_outbox import run_agent_kyc_email_outbox_worker

        asyncio.create_task(run_agent_kyc_email_outbox_worker())
        from backend.services.airtime_status_worker import run_airtime_status_worker

        asyncio.create_task(run_airtime_status_worker())
        if _push_notifications.push_notifications_enabled():
            asyncio.create_task(_push_notifications.run_push_notification_worker())

# ==========================================
# CORS CONFIG
# ==========================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # restrict in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ==========================================
# ROUTERS
# ==========================================

app.include_router(auth.router)
app.include_router(wallet.router)
app.include_router(virtualcards.router)
app.include_router(admin.router)
app.include_router(app_download.router)
app.include_router(binance_admin.router)
app.include_router(agents.router)
app.include_router(agent_api.router)
app.include_router(agent_transactions.router)
app.include_router(payments.router)
app.include_router(crypto.router)
app.include_router(paystack.router)
app.include_router(wallet_topup.router)
app.include_router(wallet_topup.alias_router)
app.include_router(ledger.router)
app.include_router(ussd.router)
app.include_router(loans.router)
app.include_router(transactions.router)
app.include_router(bundles.router)
app.include_router(airtime.router)
app.include_router(bills.router)
app.include_router(data_orders.router)
app.include_router(sms.router)
app.include_router(payouts.router)
app.include_router(settings_routes.router)
app.include_router(otp.router)
app.include_router(notifications.router)

# ==========================================
# ADMIN DASHBOARD ENDPOINT
# ==========================================

@app.get("/transactions")
async def admin_get_transactions():
    """
    Lightweight endpoint for Kivy Admin Dashboard.
    Returns minimal transaction data to avoid ORM complexity.
    """
    from backend.models import Transaction

    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="This legacy endpoint has been removed. Use /admin/transactions instead.",
    )

    return [
        {
            "id": row.id,
            "user_id": row.user_id,
            "amount": float(row.amount),
            "status": row.status,
        }
        for row in rows
    ]

# ==========================================
# ROOT
# ==========================================

@app.get("/")
async def root():
    return await app_download.app_download_page()
