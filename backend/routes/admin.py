from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_
from sqlalchemy.orm import selectinload
from typing import List, Optional
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from urllib.parse import urlsplit
import uuid

from .. import schemas # Added import

from backend.database import get_db
from backend.models import (
    Account,
    Agent,
    AgentProfile,
    CryptoTransaction,
    CryptoWallet,
    LedgerEntry,
    LoanApplication,
    Payment,
    Transaction,
    User,
    Wallet,
    UserNotification,
)
from backend.models import BundleCatalog
from backend.models.app_download import AppDownloadRelease
from backend.schemas.agent import AgentResponse, AgentUpdate # Corrected import
from backend.schemas.account import AccountResponse # Corrected import
from backend.schemas.payment import PaymentResponse # Corrected import
from backend.schemas.cryptotransaction import CryptoTransactionResponse # Corrected import
from backend.schemas.transaction import TransactionResponse # New Import
from backend.schemas.user import UserResponse
from backend.schemas.admin import (
    WithdrawalApprovalRequest,
    BankWithdrawalInitiateRequest,
    MomoWithdrawalInitiateRequest,
    AdminCryptoWithdrawalInitiateRequest,
    AgentStatusUpdateRequest,
    WalletPayoutRequest,
)
from backend.schemas.wallet import WalletResponse # New Import
from backend.schemas.loan_admin import LoanOverviewResponse, AgentCreditProfileResponse, LoanPolicyUpdateRequest # New Import
from backend.schemas.loan_admin import LoanApplicationDecisionRequest
from backend.schemas.loan_application import LoanApplicationInDB
from backend.schemas.bundle import BundleCatalogCreate, BundleCatalogResponse, BundleCatalogUpdate
from backend.dependencies.auth import get_current_user
from backend.core.config import settings
from backend.services.ledger_service import LedgerService, get_ledger_service
from backend.services.momo import MomoService
from backend.services.crypto import CryptoService
from backend.services.bank import BankService, get_bank_service # New import
from backend.services.payout_service import PayoutService, get_payout_service
from backend.services.settings_service import get_or_create_platform_settings
from backend.services.idata_service import IDataApiError, IDataService
from backend.services.reconciliation_service import repair_wallet_balance
from backend.services import loan_service # New Import
from backend.services.agent_startup_loan import grant_startup_loan_credit
from backend.services.kyc_storage import decrypt_identity, decrypt_image, image_data_url
from backend.models import AgentKycEmailOutbox
from backend.services.agent_kyc_email_outbox import schedule_agent_kyc_email_delivery
from backend.services.paystack_fulfillment import AGENT_REGISTRATION_TX_TYPE

router = APIRouter(prefix="/admin", tags=["Admin"])

momo_service = MomoService()
crypto_service = CryptoService()
bank_service = BankService() # Initialize BankService
idata_service = IDataService()

def get_admin_user(current_user: User = Depends(get_current_user)):
    role = str(getattr(current_user, "role", "") or "").strip().lower()
    if not bool(getattr(current_user, "is_admin", False)) and role not in {"admin", "super_admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can perform this action"
        )
    return current_user


@router.get("/bundles", response_model=List[BundleCatalogResponse])
async def list_bundle_catalog(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        result = await db.execute(select(BundleCatalog).order_by(BundleCatalog.network, BundleCatalog.bundle_code))
        return result.scalars().all()
    finally:
        await db.close()


@router.post("/bundles", response_model=BundleCatalogResponse, status_code=status.HTTP_201_CREATED)
async def create_bundle_catalog_item(
    request: BundleCatalogCreate,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        result = await db.execute(
            select(BundleCatalog).filter(
                BundleCatalog.network == request.network.upper(),
                BundleCatalog.bundle_code == request.bundle_code.upper(),
            )
        )
        existing = result.scalars().first()
        if existing:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Bundle code already exists for network.")

        bundle = BundleCatalog(
            network=request.network.upper(),
            bundle_code=request.bundle_code.upper(),
            amount=request.amount,
            currency=request.currency.upper(),
            provider=request.provider.lower(),
            is_active=request.is_active,
            metadata_json=request.metadata_json,
        )
        db.add(bundle)
        await db.commit()
        await db.refresh(bundle)
        return bundle
    finally:
        await db.close()


@router.put("/bundles/{bundle_id}", response_model=BundleCatalogResponse)
async def update_bundle_catalog_item(
    bundle_id: int,
    request: BundleCatalogUpdate,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        result = await db.execute(select(BundleCatalog).filter(BundleCatalog.id == bundle_id))
        bundle = result.scalars().first()
        if not bundle:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bundle not found.")

        updates = request.model_dump(exclude_unset=True)
        if "currency" in updates and updates["currency"] is not None:
            updates["currency"] = updates["currency"].upper()
        if "provider" in updates and updates["provider"] is not None:
            updates["provider"] = updates["provider"].lower()

        for key, value in updates.items():
            setattr(bundle, key, value)

        db.add(bundle)
        await db.commit()
        await db.refresh(bundle)
        return bundle
    finally:
        await db.close()

@router.get("/health")
def health(admin_user: User = Depends(get_admin_user)):
    return {"status": "ok"}


@router.get("/idata/wallet-balance")
async def get_idata_wallet_balance(admin_user: User = Depends(get_admin_user)):
    if not idata_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="iData provider is not configured. Set IDATA_API_KEY and IDATA_BASE_URL.",
        )
    try:
        return await idata_service.wallet_balance()
    except IDataApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get("/idata/order-status/{order_id}")
async def get_idata_order_status(order_id: int, admin_user: User = Depends(get_admin_user)):
    if not idata_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="iData provider is not configured. Set IDATA_API_KEY and IDATA_BASE_URL.",
        )
    try:
        return await idata_service.order_status(order_id=order_id)
    except IDataApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get("/dashboard")
async def get_admin_dashboard(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    """
    Summary metrics for the Admin Dashboard (admin only).
    """
    from backend.core.transaction_types import TransactionType

    deposit_types = {
        TransactionType.FUNDING,
        TransactionType.AGENT_DEPOSIT,
        TransactionType.CARD_LOAD,
        TransactionType.BTC_DEPOSIT,
        TransactionType.INVESTMENT_CREATE,
    }
    withdrawal_types = {
        TransactionType.AGENT_WITHDRAWAL,
        TransactionType.MOBILE_MONEY,
        TransactionType.CARD_WITHDRAW,
        TransactionType.BTC_WITHDRAW,
        TransactionType.INVESTMENT_PAYOUT,
    }

    def _activity_label(tx_type: str) -> str:
        key = str(tx_type or "").strip().upper()
        mapping = {
            TransactionType.AGENT_DEPOSIT: "Cash Deposit (Agent)",
            TransactionType.AGENT_WITHDRAWAL: "User Withdrawal",
            TransactionType.BTC_DEPOSIT: "BTC Deposit",
            TransactionType.BTC_WITHDRAW: "BTC Withdrawal",
            TransactionType.AIRTIME: "Airtime Conversion",
            TransactionType.DATA: "Data Bundle Purchase",
            TransactionType.FUNDING: "Wallet Funding",
            TransactionType.TRANSFER: "P2P Transfer",
            TransactionType.MOBILE_MONEY: "Mobile Money Payout",
            TransactionType.ESCROW_CREATE: "Escrow Created",
            TransactionType.ESCROW_RELEASE: "Escrow Released",
            TransactionType.CARD_SPEND: "Card Spend",
            TransactionType.CARD_LOAD: "Card Load",
            TransactionType.CARD_WITHDRAW: "Card Withdrawal",
            TransactionType.INVESTMENT_CREATE: "Investment Deposit",
            TransactionType.INVESTMENT_PAYOUT: "Investment Payout",
            TransactionType.LOAN_DISBURSE: "Loan Disbursed",
            TransactionType.LOAN_REPAY: "Loan Repayment",
        }
        return mapping.get(key, key.replace("_", " ").title() if key else "Activity")

    try:
        users = (
            await db.execute(select(func.count(User.id)))
        ).scalar_one()
        agents = (
            await db.execute(select(func.count(Agent.id)))
        ).scalar_one()
        active_agents = (
            await db.execute(select(func.count(Agent.id)).where(Agent.status == "active"))
        ).scalar_one()

        platform_balance = (
            await db.execute(
                select(
                    func.coalesce(
                        func.sum(Wallet.balance + Wallet.escrow_balance + Wallet.investment_balance),
                        0.0,
                    )
                ).where(Wallet.currency == "GHS")
            )
        ).scalar_one()

        total_deposits = (
            await db.execute(
                select(func.coalesce(func.sum(func.abs(Transaction.amount)), 0.0)).where(
                    Transaction.status == "completed",
                    Transaction.currency == "GHS",
                    Transaction.type.in_(deposit_types),
                )
            )
        ).scalar_one()

        total_withdrawals = (
            await db.execute(
                select(func.coalesce(func.sum(func.abs(Transaction.amount)), 0.0)).where(
                    Transaction.status == "completed",
                    Transaction.currency == "GHS",
                    Transaction.type.in_(withdrawal_types),
                )
            )
        ).scalar_one()

        revenue_credits = (
            await db.execute(
                select(func.coalesce(func.sum(LedgerEntry.credit), 0.0))
                .select_from(LedgerEntry)
                .join(Account, LedgerEntry.account_id == Account.id)
                .where(Account.type == "Revenue")
            )
        ).scalar_one()
        revenue_debits = (
            await db.execute(
                select(func.coalesce(func.sum(LedgerEntry.debit), 0.0))
                .select_from(LedgerEntry)
                .join(Account, LedgerEntry.account_id == Account.id)
                .where(Account.type == "Revenue")
            )
        ).scalar_one()
        revenue = max(0.0, float(revenue_credits or 0.0) - float(revenue_debits or 0.0))

        btc_volume = (
            await db.execute(
                select(func.coalesce(func.sum(CryptoTransaction.amount), 0.0)).where(
                    CryptoTransaction.coin_type == "BTC",
                    CryptoTransaction.status != "failed",
                )
            )
        ).scalar_one()

        activity_rows = (
            await db.execute(
                select(Transaction.type, Transaction.amount, Transaction.timestamp)
                .where(Transaction.status == "completed")
                .order_by(Transaction.timestamp.desc())
                .limit(12)
            )
        ).all()

        activity = []
        seen_labels = set()
        for row in activity_rows:
            label = _activity_label(row.type)
            if label in seen_labels:
                continue
            seen_labels.add(label)
            activity.append(
                {
                    "label": label,
                    "amount": float(row.amount or 0.0),
                    "timestamp": row.timestamp.isoformat() if row.timestamp else "",
                }
            )
            if len(activity) >= 6:
                break

        return {
            "platform_balance": float(platform_balance or 0.0),
            "users": int(users or 0),
            "agents": int(agents or 0),
            "active_agents": int(active_agents or 0),
            "total_deposits": float(total_deposits or 0.0),
            "withdrawals": float(total_withdrawals or 0.0),
            "revenue": float(revenue or 0.0),
            "btc_volume": float(btc_volume or 0.0),
            "activity": activity,
        }
    finally:
        await db.close()


@router.get("/users")
async def list_users_admin(
    status: Optional[str] = None,
    role: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    """
    List users (admin only). Supports basic status/role filtering and free-text search.
    """
    try:
        capped_limit = max(1, min(int(limit or 50), 200))
        capped_offset = max(0, int(offset or 0))

        query = (
            select(User)
            .options(selectinload(User.wallet))
            .distinct()
            .order_by(User.created_at.desc())
            .limit(capped_limit)
            .offset(capped_offset)
        )

        if status:
            query = query.where(User.status == status)
        if role:
            query = query.where(User.role == role)
        if q:
            needle = f"%{str(q).strip()}%"
            query = query.where(
                or_(
                    User.full_name.ilike(needle),
                    User.phone_number.ilike(needle),
                    User.momo_number.ilike(needle),
                    User.email.ilike(needle),
                )
            )

        result = await db.execute(query)
        users = result.scalars().all()
        
        output = []
        for u in users:
            wallet = u.wallet if u.wallet and not bool(u.wallet.is_deleted) else None
            u_dict = {
                "id": u.id,
                "full_name": u.full_name,
                "momo_number": u.momo_number,
                "phone_number": u.phone_number,
                "email": u.email,
                "role": u.role,
                "status": u.status,
                "is_active": u.is_active,
                "is_admin": u.is_admin,
                "is_agent": u.is_agent,
                "is_verified": u.is_verified,
                "wallet_balance": float(wallet.balance or 0.0) if wallet else None,
                "wallet_sync_date": wallet.last_synced_with_ledger.isoformat() if wallet and wallet.last_synced_with_ledger else "Never"
            }
            output.append(u_dict)
        return output
    finally:
        await db.close()

@router.post("/users/{user_id}/reconcile", response_model=dict)
async def reconcile_user_balance_admin(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    """
    Triggers a manual balance reconciliation and repair for a specific user.
    """
    try:
        success, details = await repair_wallet_balance(
            db,
            user_id,
            admin_id=admin_user.id,
        )
        if not success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=details.get("error") or details.get("reason") or "Reconciliation failed",
            )
        return details
    finally:
        await db.close()

@router.put("/users/{user_id}/status", response_model=UserResponse)
async def update_user_status_admin(
    user_id: int,
    request: schemas.admin.UserStatusUpdateRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    """
    Suspend or reactivate a user account (admin only).
    """
    try:
        result = await db.execute(select(User).filter(User.id == user_id))
        user = result.scalars().first()
        if not user:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")

        new_status = str(getattr(request, "status", "") or "").strip().lower()
        target_role = str(getattr(user, "role", "") or "").strip().lower()
        target_is_admin = bool(getattr(user, "is_admin", False)) or target_role in {"admin", "super_admin"}
        if target_is_admin and new_status != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Admin accounts cannot be suspended.",
            )
        user.status = new_status
        user.is_active = new_status == "active"

        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user
    finally:
        await db.close()


@router.get("/loans/overview", response_model=LoanOverviewResponse)
async def get_loan_overview_admin(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Retrieve an overview of all active loans, total exposure, and repayment metrics (admin only).
    """
    try:
        return await loan_service.get_loan_overview(db=db)
    finally:
        await db.close()


@router.get("/loans/applications/pending", response_model=List[LoanApplicationInDB])
async def get_pending_loan_applications_admin(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    try:
        result = await db.execute(
            select(LoanApplication).filter(LoanApplication.status == "pending_admin_approval")
        )
        return result.scalars().all()
    finally:
        await db.close()


@router.post("/loans/applications/{application_id}/decision", response_model=LoanApplicationInDB)
async def decide_loan_application_admin(
    application_id: int,
    request: LoanApplicationDecisionRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    try:
        if request.decision == "rejected":
            application = await loan_service.reject_loan_application(
                db=db,
                application_id=application_id,
                admin_user_id=admin_user.id,
                review_note=request.review_note,
            )
        else:
            application = await loan_service.approve_loan_application(
                db=db,
                application_id=application_id,
                admin_user_id=admin_user.id,
                approved_amount=request.approved_amount,
                fee_percentage=request.fee_percentage,
                offered_repayment_duration=request.offered_repayment_duration,
                review_note=request.review_note,
            )

        if not application:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Loan application not found.")
        return application
    finally:
        await db.close()

@router.get("/loans/agent/{agent_id}/profile", response_model=AgentCreditProfileResponse)
async def get_agent_credit_profile_admin(
    agent_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Retrieve the credit profile for a specific agent (admin only).
    """
    try:
        profile = await loan_service.get_agent_credit_profile(db=db, agent_id=agent_id)
        if not profile:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent credit profile not found.")
        return profile
    finally:
        await db.close()

@router.put("/loans/policy", response_model=dict)
def update_loan_policy_admin(
    request: LoanPolicyUpdateRequest,
    admin_user: User = Depends(get_admin_user)
):
    """
    Update global loan policy settings (admin only).
    Note: In a production system, these settings might be stored in the DB
    and loaded dynamically, rather than directly updating os.environ.
    For this example, we'll directly update the settings object.
    """
    if request.max_loan_amount_per_agent is not None:
        settings.MAX_LOAN_AMOUNT_PER_AGENT = request.max_loan_amount_per_agent
    if request.default_penalty_fee_percentage is not None:
        settings.DEFAULT_PENALTY_FEE_PERCENTAGE = request.default_penalty_fee_percentage
    if request.risk_score_approval_threshold is not None:
        settings.RISK_SCORE_APPROVAL_THRESHOLD = request.risk_score_approval_threshold
    
    return {"message": "Loan policy settings updated successfully."}

@router.get("/transactions", response_model=List[TransactionResponse])
async def get_all_transactions_admin(
    user_id: Optional[int] = None,
    type: Optional[str] = None,
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Retrieve all transactions in the system with optional filters (admin only).
    """
    try:
        query = select(Transaction)
        if user_id:
            query = query.filter(Transaction.user_id == user_id)
        if type:
            query = query.filter(Transaction.type == type)
        if status:
            query = query.filter(Transaction.status == status)
        result = await db.execute(query)
        return result.scalars().all()
    finally:
        await db.close()

@router.get("/users/{user_id}/wallet", response_model=WalletResponse)
async def get_user_wallet_admin(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Retrieve a specific user's wallet details (admin only).
    """
    try:
        result = await db.execute(select(Wallet).filter(Wallet.user_id == user_id))
        user_wallet = result.scalars().first()
        if not user_wallet:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User wallet not found.")
        return user_wallet
    finally:
        await db.close()

@router.get("/wallets", response_model=List[WalletResponse])
async def get_all_wallets_admin(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Retrieve all wallets in the system (admin only).
    """
    try:
        result = await db.execute(select(Wallet))
        wallets = result.scalars().all()
        return wallets
    finally:
        await db.close()

@router.get("/agents", response_model=List[AgentResponse])
async def get_all_agents_admin(
    status: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    try:
        query = select(Agent).options(selectinload(Agent.user)).order_by(Agent.id.desc())
        if status:
            query = query.filter(Agent.status == status)
        result = await db.execute(query)
        return result.scalars().all()
    finally:
        await db.close()


@router.put("/agents/{agent_id}/status", response_model=AgentResponse)
async def update_agent_status_admin(
    agent_id: int,
    request: AgentStatusUpdateRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    """Suspend an active agent or reactivate one whose KYC is approved."""
    try:
        result = await db.execute(
            select(Agent)
            .options(selectinload(Agent.user))
            .where(Agent.id == agent_id)
            .with_for_update()
        )
        agent = result.scalars().first()
        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found.")

        if request.status == "suspended":
            if agent.status != "active":
                raise HTTPException(
                    status_code=409,
                    detail="Only active agents can be suspended. Review pending identity submissions from Agent approvals.",
                )
            agent.status = "suspended"
        else:
            if agent.status != "suspended":
                raise HTTPException(status_code=409, detail="Only suspended agents can be reactivated.")
            profile_result = await db.execute(
                select(AgentProfile).where(AgentProfile.user_id == agent.user_id)
            )
            profile = profile_result.scalars().first()
            if profile is None or profile.kyc_status != "approved":
                raise HTTPException(
                    status_code=409,
                    detail="This agent cannot be reactivated until identity verification is approved.",
                )
            agent.status = "active"

        await db.commit()
        await db.refresh(agent)
        return agent
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()


@router.get("/kyc/pending")
async def list_pending_kyc(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    """List user identity reviews and separately paid Agent activations."""
    try:
        result = await db.execute(
            select(AgentProfile, Agent)
            .outerjoin(Agent, Agent.user_id == AgentProfile.user_id)
            .where(
                or_(
                    AgentProfile.kyc_status == "pending_admin_review",
                    (AgentProfile.kyc_status == "approved") & Agent.status.in_(("pending", "pending_kyc")),
                )
            )
            .order_by(AgentProfile.created_at.asc())
            .limit(100)
        )
        return [
            {
                "user_id": profile.user_id,
                "agent_id": agent.id if agent else None,
                "has_agent": agent is not None,
                "agent_status": agent.status if agent else None,
                "kyc_status": profile.kyc_status,
                "submitted_at": profile.created_at.isoformat() if profile.created_at else None,
            }
            for profile, agent in result.all()
        ]
    finally:
        await db.close()


@router.get("/kyc/{user_id}/review")
async def get_user_kyc_review(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        profile_result = await db.execute(select(AgentProfile).where(AgentProfile.user_id == user_id))
        profile = profile_result.scalars().first()
        if not profile or profile.kyc_status not in {"pending_admin_review", "approved"}:
            raise HTTPException(status_code=404, detail="Identity review was not found.")
        agent_result = await db.execute(select(Agent).where(Agent.user_id == user_id))
        agent = agent_result.scalars().first()
        try:
            identity = decrypt_identity(profile.identity_data_encrypted or "")
            front = decrypt_image(profile.ghana_card_front_encrypted or "")
            back = decrypt_image(profile.ghana_card_back_encrypted or "")
            selfie = decrypt_image(profile.selfie_encrypted or "")
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Secure identity records are temporarily unavailable.") from exc
        return {
            "user_id": user_id,
            "agent_id": agent.id if agent else None,
            "has_agent": agent is not None,
            "agent_status": agent.status if agent else None,
            "kyc_status": profile.kyc_status,
            "submitted_at": profile.created_at.isoformat() if profile.created_at else None,
            **identity,
            "ghana_card_front": image_data_url(front),
            "ghana_card_back": image_data_url(back),
            "selfie_with_id": image_data_url(selfie),
        }
    finally:
        await db.close()


@router.put("/kyc/{user_id}/approve")
async def approve_user_kyc(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        profile = (await db.execute(
            select(AgentProfile).where(AgentProfile.user_id == user_id).with_for_update()
        )).scalars().first()
        if not profile or profile.kyc_status not in {"pending_admin_review", "approved"}:
            raise HTTPException(status_code=409, detail="This identity submission is not awaiting review.")
        if not all((profile.identity_data_encrypted, profile.ghana_card_front_encrypted,
                    profile.ghana_card_back_encrypted, profile.selfie_encrypted)):
            raise HTTPException(status_code=400, detail="Complete identity records are required before approval.")
        try:
            decrypt_identity(profile.identity_data_encrypted)
            decrypt_image(profile.ghana_card_front_encrypted)
            decrypt_image(profile.ghana_card_back_encrypted)
            decrypt_image(profile.selfie_encrypted)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Secure identity records are temporarily unavailable.") from exc

        agent = (await db.execute(
            select(Agent).where(Agent.user_id == user_id).with_for_update()
        )).scalars().first()
        linked_user = (await db.execute(select(User).where(User.id == user_id))).scalars().first()
        activated = False
        if agent and agent.status != "active":
            payment = (await db.execute(
                select(Transaction.id).where(
                    Transaction.user_id == user_id,
                    Transaction.type == AGENT_REGISTRATION_TX_TYPE,
                    Transaction.status == "completed",
                ).order_by(Transaction.id.desc()).limit(1)
            )).scalar_one_or_none()
            if payment:
                wallet = (await db.execute(
                    select(Wallet).where(Wallet.user_id == user_id).with_for_update()
                )).scalars().first()
                if not wallet:
                    raise HTTPException(status_code=409, detail="Agent wallet is unavailable. Contact support.")
                agent.status = "active"
                if linked_user:
                    linked_user.is_agent = True
                    linked_user.role = "agent"
                    linked_user.status = "active"
                    linked_user.kyc_tier = 3
                    linked_user.daily_limit = max(float(linked_user.daily_limit or 0.0), 50000.0)
                    db.add(linked_user)
                await grant_startup_loan_credit(
                    db, user_id=user_id, wallet_id=wallet.id, agent=agent,
                    amount=settings.AGENT_STARTUP_LOAN_AMOUNT,
                    currency=str(wallet.currency or "GHS"),
                )
                activated = True

        profile.kyc_status = "approved"
        profile.reviewed_by_admin_id = admin_user.id
        profile.reviewed_at = datetime.now(timezone.utc)
        db.add(profile)
        if agent:
            db.add(agent)

        existing_email = (await db.execute(
            select(AgentKycEmailOutbox.id).where(
                AgentKycEmailOutbox.profile_id == profile.id,
                AgentKycEmailOutbox.event_kind == "approved",
            ).limit(1)
        )).scalar_one_or_none()
        email_row = None
        if existing_email is None:
            email_row = AgentKycEmailOutbox(
                agent_id=agent.id if agent else None,
                user_id=user_id,
                profile_id=profile.id,
                event_kind="approved",
                idempotency_key=f"user-kyc-approved-{profile.id}",
            )
            db.add(email_row)
        await db.commit()
        if email_row is not None:
            await db.refresh(email_row)
            schedule_agent_kyc_email_delivery(email_row.id)
        return {
            "user_id": user_id,
            "kyc_status": "approved",
            "agent_activated": activated,
            "notification_status": "queued" if email_row else "already_queued",
        }
    finally:
        await db.close()


@router.put("/kyc/{user_id}/reject")
async def reject_user_kyc(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        profile = (await db.execute(
            select(AgentProfile).where(AgentProfile.user_id == user_id).with_for_update()
        )).scalars().first()
        if not profile or profile.kyc_status != "pending_admin_review":
            raise HTTPException(status_code=409, detail="This identity submission is not awaiting review.")
        profile.kyc_status = "rejected"
        profile.reviewed_by_admin_id = admin_user.id
        profile.reviewed_at = datetime.now(timezone.utc)
        agent = (await db.execute(select(Agent).where(Agent.user_id == user_id))).scalars().first()
        if agent and agent.status == "pending_kyc_review":
            agent.status = "pending_kyc"
            db.add(agent)
        outbox = AgentKycEmailOutbox(
            agent_id=agent.id if agent else None,
            user_id=user_id,
            profile_id=profile.id,
            event_kind="rejected",
            idempotency_key=f"user-kyc-rejected-{profile.id}-{uuid.uuid4().hex}",
        )
        db.add(profile)
        db.add(outbox)
        await db.commit()
        await db.refresh(outbox)
        schedule_agent_kyc_email_delivery(outbox.id)
        return {"user_id": user_id, "kyc_status": "rejected", "notification_status": "queued"}
    finally:
        await db.close()


@router.get("/agents/kyc-pending")
async def list_pending_agent_kyc(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        result = await db.execute(
            select(AgentProfile, Agent)
            .join(Agent, Agent.user_id == AgentProfile.user_id)
            .filter(AgentProfile.kyc_status == "pending_admin_review", Agent.status == "pending_kyc_review")
            .order_by(AgentProfile.created_at.asc())
        )
        return [
            {
                "agent_id": agent.id,
                "user_id": agent.user_id,
                "kyc_status": profile.kyc_status,
                "submitted_at": profile.created_at.isoformat() if profile.created_at else None,
            }
            for profile, agent in result.all()
        ]
    finally:
        await db.close()


@router.get("/agents/{agent_id}/kyc-review")
async def get_agent_kyc_review(
    agent_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        agent_result = await db.execute(select(Agent).filter(Agent.id == agent_id))
        agent = agent_result.scalars().first()
        if not agent:
            raise HTTPException(status_code=404, detail="Agent onboarding request not found.")
        profile_result = await db.execute(select(AgentProfile).filter(AgentProfile.user_id == agent.user_id))
        profile = profile_result.scalars().first()
        if not profile or profile.kyc_status != "pending_admin_review":
            raise HTTPException(status_code=404, detail="Pending identity documents were not found.")
        try:
            identity = decrypt_identity(profile.identity_data_encrypted or "")
            front = decrypt_image(profile.ghana_card_front_encrypted or "")
            back = decrypt_image(profile.ghana_card_back_encrypted or "")
            selfie = decrypt_image(profile.selfie_encrypted or "")
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Secure identity records are temporarily unavailable.") from exc
        return {
            "agent_id": agent.id,
            "user_id": agent.user_id,
            "status": agent.status,
            "submitted_at": profile.created_at.isoformat() if profile.created_at else None,
            **identity,
            "ghana_card_front": image_data_url(front),
            "ghana_card_back": image_data_url(back),
            "selfie_with_id": image_data_url(selfie),
        }
    finally:
        await db.close()

@router.put("/agents/{agent_id}/approve", response_model=AgentResponse)
async def approve_agent(
    agent_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    try:
        result = await db.execute(select(Agent).options(selectinload(Agent.user)).filter(Agent.id == agent_id))
        db_agent = result.scalars().first()
        if db_agent is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
        
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Agent activation requires completed identity review. Use the KYC approval action.",
        )
    finally:
        await db.close()


@router.put("/agents/{agent_id}/kyc-approve", response_model=AgentResponse)
async def approve_agent_kyc_and_activate(
    agent_id: int,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        result = await db.execute(select(Agent).options(selectinload(Agent.user)).filter(Agent.id == agent_id))
        db_agent = result.scalars().first()
        if not db_agent:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

        result = await db.execute(select(AgentProfile).filter(AgentProfile.user_id == db_agent.user_id))
        profile = result.scalars().first()
        if not profile:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Agent KYC profile missing.")
        if profile.kyc_status != "pending_admin_review" or not all((
            profile.identity_data_encrypted,
            profile.ghana_card_front_encrypted,
            profile.ghana_card_back_encrypted,
            profile.selfie_encrypted,
        )):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Complete identity records are required before approval.")
        if db_agent.status == "active":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent is already active.")
        if db_agent.status != "pending_kyc_review":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent is not waiting for identity approval.")

        try:
            decrypt_identity(profile.identity_data_encrypted)
            decrypt_image(profile.ghana_card_front_encrypted)
            decrypt_image(profile.ghana_card_back_encrypted)
            decrypt_image(profile.selfie_encrypted)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Secure identity records are temporarily unavailable.") from exc

        profile.kyc_status = "approved"
        profile.reviewed_by_admin_id = admin_user.id
        profile.reviewed_at = datetime.now(timezone.utc)
        db.add(profile)

        db_agent.status = "active"
        db.add(db_agent)

        result = await db.execute(select(User).filter(User.id == db_agent.user_id))
        linked_user = result.scalars().first()
        if linked_user:
            linked_user.is_agent = True
            linked_user.role = "agent"
            linked_user.status = "active"
            linked_user.kyc_tier = 3
            linked_user.daily_limit = max(float(linked_user.daily_limit or 0.0), 50000.0)
            db.add(linked_user)

        payment_result = await db.execute(
            select(Transaction).filter(
                Transaction.user_id == db_agent.user_id,
                Transaction.type == AGENT_REGISTRATION_TX_TYPE,
                Transaction.status == "completed",
            ).order_by(Transaction.id.desc())
        )
        registration_payment = payment_result.scalars().first()
        if not registration_payment:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Confirmed agent registration payment is required.")
        wallet_result = await db.execute(select(Wallet).filter(Wallet.user_id == db_agent.user_id).with_for_update())
        linked_wallet = wallet_result.scalars().first()
        if not linked_wallet:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent wallet is unavailable. Contact support.")
        await grant_startup_loan_credit(
            db,
            user_id=db_agent.user_id,
            wallet_id=linked_wallet.id,
            agent=db_agent,
            amount=settings.AGENT_STARTUP_LOAN_AMOUNT,
            currency=str(linked_wallet.currency or "GHS"),
        )

        await db.flush()
        approval_email = None
        if linked_user and str(linked_user.email or "").strip():
            approval_email = AgentKycEmailOutbox(
                agent_id=db_agent.id,
                user_id=linked_user.id,
                profile_id=profile.id,
                event_kind="approved",
                idempotency_key=f"agent-kyc-approved-{profile.id}",
            )
            db.add(approval_email)
        await db.commit()
        await db.refresh(db_agent)
        if approval_email is not None:
            await db.refresh(approval_email)
            schedule_agent_kyc_email_delivery(approval_email.id)
        return db_agent
    finally:
        await db.close()

@router.put("/agents/{agent_id}/commission", response_model=AgentResponse)
async def update_agent_commission(
    agent_id: int,
    commission_rate: float,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    try:
        if not (0 <= commission_rate <= 1):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Commission rate must be between 0 and 1")

        result = await db.execute(select(Agent).filter(Agent.id == agent_id))
        db_agent = result.scalars().first()
        if db_agent is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
        
        db_agent.commission_rate = commission_rate
        await db.commit()
        await db.refresh(db_agent)
        return db_agent
    finally:
        await db.close()

@router.put("/agents/{agent_id}/freeze-borrowing", response_model=AgentResponse)
async def freeze_agent_borrowing(
    agent_id: int,
    request: schemas.admin.AgentBorrowingFreezeRequest, # Use the new schema
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    try:
        result = await db.execute(select(Agent).filter(Agent.id == agent_id))
        db_agent = result.scalars().first()
        if db_agent is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
        
        db_agent.is_borrowing_frozen = request.is_borrowing_frozen
        await db.commit()
        await db.refresh(db_agent)
        return db_agent
    finally:
        await db.close()

@router.put("/users/{user_id}/wallets/{wallet_id}/freeze", response_model=WalletResponse)
async def freeze_user_wallet(
    user_id: int,
    wallet_id: int,
    request: schemas.admin.WalletFreezeRequest, # Use the new schema
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    try:
        result = await db.execute(select(Wallet).filter(
            Wallet.id == wallet_id,
            Wallet.user_id == user_id
        ))
        db_wallet = result.scalars().first()
        if db_wallet is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Wallet not found for this user.")
        
        db_wallet.is_frozen = request.is_frozen
        await db.commit()
        await db.refresh(db_wallet)
        return db_wallet
    finally:
        await db.close()

@router.get("/app-download")
async def get_app_download_settings(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    try:
        result = await db.execute(select(AppDownloadRelease).filter(AppDownloadRelease.id == 1))
        release = result.scalars().first()
        return {
            "download_url": release.download_url if release else "",
            "version": release.version if release else "",
            "updated_at": release.updated_at.isoformat() if release and release.updated_at else None,
            "customer_page": "https://www.cybercash.space",
        }
    finally:
        await db.close()


@router.put("/app-download")
async def update_app_download_settings(
    payload: dict = Body(...),
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    download_url = str(payload.get("download_url") or "").strip()
    version = str(payload.get("version") or "").strip()

    try:
        parsed_url = urlsplit(download_url)
        valid_url = (
            parsed_url.scheme.lower() == "https"
            and bool(parsed_url.hostname)
            and not parsed_url.username
            and not parsed_url.password
            and len(download_url) <= 2048
            and not any(character.isspace() for character in download_url)
        )
    except ValueError:
        valid_url = False

    if not valid_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a valid public HTTPS APK download link.",
        )
    if len(version) > 40 or any(character in version for character in "\r\n"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a version label up to 40 characters.",
        )

    try:
        result = await db.execute(
            select(AppDownloadRelease).filter(AppDownloadRelease.id == 1).with_for_update()
        )
        release = result.scalars().first()
        if release is None:
            release = AppDownloadRelease(id=1)
            db.add(release)

        release.download_url = download_url
        release.version = version
        release.updated_by_user_id = admin_user.id
        await db.commit()
        await db.refresh(release)
        return {
            "download_url": release.download_url,
            "version": release.version,
            "updated_at": release.updated_at.isoformat() if release.updated_at else None,
            "customer_page": "https://www.cybercash.space",
        }
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The app download link could not be saved. Please try again.",
        )
    finally:
        await db.close()


@router.get("/settings/agent-registration-fee", response_model=float)
async def get_agent_registration_fee(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    platform_settings = await get_or_create_platform_settings(db)
    return float(platform_settings.agent_registration_fee or settings.AGENT_REGISTRATION_FEE)

@router.get("/accounts", response_model=List[AccountResponse])
async def get_all_ledger_accounts(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Retrieves all ledger accounts with their current balances.
    """
    try:
        result = await db.execute(select(Account))
        return result.scalars().all()
    finally:
        await db.close()

@router.get("/withdrawals/fiat", response_model=List[PaymentResponse])
async def get_pending_fiat_withdrawals(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Lists all fiat (Momo) withdrawals that are pending admin approval.
    """
    try:
        result = await db.execute(select(Payment).filter(
            Payment.type == "withdrawal",
            Payment.processor == "momo",
            Payment.status == "pending_admin_approval"
        ))
        return result.scalars().all()
    finally:
        await db.close()

@router.put("/withdrawals/fiat/{payment_id}/approve-reject", response_model=PaymentResponse)
async def approve_reject_fiat_withdrawal(
    payment_id: int,
    request: WithdrawalApprovalRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
    ledger_service: LedgerService = Depends(get_ledger_service)
):
    try:
        result = await db.execute(select(Payment).filter(Payment.id == payment_id))
        db_payment = result.scalars().first()
        if not db_payment:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment record not found.")

        if db_payment.status != "pending_admin_approval":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Withdrawal is not pending admin approval.")

        result = await db.execute(select(Wallet).filter(Wallet.user_id == db_payment.user_id))
        user_wallet = result.scalars().first()
        if not user_wallet:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User wallet not found for payment.")
        
        # Find the associated internal transaction
        result = await db.execute(select(Transaction).filter(
            Transaction.user_id == db_payment.user_id,
            Transaction.wallet_id == user_wallet.id,
            Transaction.type == "momo_withdrawal_initiate",
            Transaction.amount == db_payment.amount,
            Transaction.status == "pending_admin_approval"
        ))
        db_transaction = result.scalars().first()
        if not db_transaction:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Associated internal transaction not found.")


        if request.status == "approved":
            # Initiate actual Momo withdrawal
            momo_response = await momo_service.initiate_withdrawal(
                phone_number=json.loads(db_payment.metadata_json).get("phone_number"),
                amount=db_payment.amount,
                currency=db_payment.currency,
                user_id=db_payment.user_id,
                callback_url=f"http://localhost:8000/payments/momo/callback/{db_payment.id}" # Example callback
            )

            if momo_response["status"] == "failed":
                # Revert wallet balance (already deducted optimistically)
                user_wallet.balance += db_payment.amount
                db_payment.status = "failed"
                db_transaction.status = "failed"
                db_payment.processor_transaction_id = momo_response.get("processor_transaction_id")
                
                # Create reversal ledger entry
                await ledger_service.create_journal_entry(
                    description=f"Admin Reject Momo Withdrawal for user {db_payment.user_id} (Momo initiation failed)",
                    ledger_entries_data=[
                        {"account_name": "Customer Wallets (Liability)", "debit": 0.0, "credit": db_payment.amount}, # Revert liability decrease
                        {"account_name": "Cash (External Bank)", "debit": db_payment.amount, "credit": 0.0} # Revert external cash decrease
                    ],
                    payment=db_payment,
                    transaction=db_transaction
                )
                await db.commit()
                raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=momo_response["message"])
            
            db_payment.status = "awaiting_confirmation"
            db_transaction.status = "awaiting_confirmation"
            db_payment.processor_transaction_id = momo_response.get("processor_transaction_id")
            await db.commit()
            await db.refresh(db_payment)
            await db.refresh(db_transaction)
        
        elif request.status == "rejected":
            # Revert wallet balance (already deducted optimistically)
            user_wallet.balance += db_payment.amount
            db_payment.status = "rejected"
            db_transaction.status = "rejected"
            db_payment.metadata_json = json.dumps({**json.loads(db_payment.metadata_json), "admin_rejection_reason": request.reason})

            # Create reversal ledger entry
            await ledger_service.create_journal_entry(
                description=f"Admin Reject Momo Withdrawal for user {db_payment.user_id}",
                ledger_entries_data=[
                    {"account_name": "Customer Wallets (Liability)", "debit": 0.0, "credit": db_payment.amount}, # Revert liability decrease
                    {"account_name": "Cash (External Bank)", "debit": db_payment.amount, "credit": 0.0} # Revert external cash decrease
                ],
                payment=db_payment,
                transaction=db_transaction
            )
            await db.commit()
            await db.refresh(db_payment)
            await db.refresh(db_transaction)
        
        return db_payment
    finally:
        await db.close()

@router.get("/withdrawals/crypto", response_model=List[CryptoTransactionResponse])
async def get_pending_crypto_withdrawals(
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user)
):
    """
    Lists all crypto withdrawals that are pending admin approval.
    """
    try:
        result = await db.execute(select(CryptoTransaction).filter(
            CryptoTransaction.type == "withdrawal",
            CryptoTransaction.status == "pending_admin_approval"
        ))
        return result.scalars().all()
    finally:
        await db.close()

@router.put("/withdrawals/crypto/{crypto_transaction_id}/approve-reject", response_model=CryptoTransactionResponse)
async def approve_reject_crypto_withdrawal(
    crypto_transaction_id: int,
    request: WithdrawalApprovalRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
    ledger_service: LedgerService = Depends(get_ledger_service)
):
    try:
        result = await db.execute(select(CryptoTransaction).filter(CryptoTransaction.id == crypto_transaction_id))
        db_crypto_transaction = result.scalars().first()
        if not db_crypto_transaction:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Crypto transaction not found.")

        if db_crypto_transaction.status != "pending_admin_approval":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Crypto withdrawal is not pending admin approval.")

        result = await db.execute(select(CryptoWallet).filter(
            CryptoWallet.id == db_crypto_transaction.crypto_wallet_id
        ))
        user_crypto_wallet = result.scalars().first()
        if not user_crypto_wallet:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User crypto wallet not found for transaction.")

        # Calculate total amount to revert/deduct (amount + fee)
        total_amount = db_crypto_transaction.amount + db_crypto_transaction.fee


        if request.status == "approved":
            # Initiate actual crypto withdrawal
            crypto_response = await crypto_service.initiate_withdrawal(
                from_address="OUR_HOT_WALLET_ADDRESS", # Placeholder
                to_address=db_crypto_transaction.to_address,
                coin_type=db_crypto_transaction.coin_type,
                amount=db_crypto_transaction.amount
            )

            if crypto_response["status"] == "failed":
                # Revert balance (already deducted optimistically)
                user_crypto_wallet.balance += total_amount
                db_crypto_transaction.status = "failed"

                # Create reversal ledger entry
                await ledger_service.create_journal_entry(
                    description=f"Admin Reject Crypto Withdrawal for user {db_crypto_transaction.user_id} (Crypto initiation failed)",
                    ledger_entries_data=[
                        {"account_name": "Customer Crypto Balances (Liability)", "debit": 0.0, "credit": total_amount}, # Revert liability decrease
                        {"account_name": "Crypto Hot Wallet (Asset)", "debit": total_amount, "credit": 0.0} # Revert crypto asset decrease
                    ],
                    crypto_transaction=db_crypto_transaction
                )
                await db.commit()
                raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=crypto_response["message"])
            
            db_crypto_transaction.status = "awaiting_confirmation"
            db_crypto_transaction.transaction_hash = crypto_response.get("transaction_hash")
            await db.commit()
            await db.refresh(db_crypto_transaction)

        elif request.status == "rejected":
            # Revert balance (already deducted optimistically)
            user_crypto_wallet.balance += total_amount
            db_crypto_transaction.status = "rejected"
            # Optionally add rejection reason to metadata_json for CryptoTransaction if it has one

            # Create reversal ledger entry
            await ledger_service.create_journal_entry(
                description=f"Admin Reject Crypto Withdrawal for user {db_crypto_transaction.user_id}",
                ledger_entries_data=[
                    {"account_name": "Customer Crypto Balances (Liability)", "debit": 0.0, "credit": total_amount}, # Revert liability decrease
                    {"account_name": "Crypto Hot Wallet (Asset)", "debit": total_amount, "credit": 0.0} # Revert crypto asset decrease
                ],
                crypto_transaction=db_crypto_transaction
            )
            await db.commit()
            await db.refresh(db_crypto_transaction)
        
        return db_crypto_transaction
    finally:
        await db.close()


@router.post("/revenue/withdraw-to-wallet")
async def transfer_admin_revenue_to_wallet(
    request: WalletPayoutRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
):
    """Credit an administrator's GHS wallet from currently available ledger revenue."""
    amount = Decimal(str(request.amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Enter an amount greater than GHS 0.00.")

    try:
        existing_result = await db.execute(
            select(Transaction).where(Transaction.idempotency_key == request.idempotency_key)
        )
        existing = existing_result.scalars().first()
        if existing:
            if existing.user_id != admin_user.id or existing.type != "ADMIN_REVENUE_TO_WALLET":
                raise HTTPException(status_code=409, detail="This request reference was already used.")
            if Decimal(str(existing.amount or 0)).quantize(Decimal("0.01")) != amount:
                raise HTTPException(status_code=409, detail="This request reference belongs to a different amount.")
            wallet_result = await db.execute(select(Wallet).where(Wallet.id == existing.wallet_id))
            wallet = wallet_result.scalars().first()
            return {
                "status": "completed", "amount": float(existing.amount),
                "wallet_balance": float(wallet.balance if wallet else 0),
                "reference": f"TRX-{existing.id}", "duplicate": True,
            }

        wallet_result = await db.execute(
            select(Wallet).where(
                Wallet.user_id == admin_user.id,
                Wallet.currency == "GHS",
                or_(Wallet.is_deleted.is_(False), Wallet.is_deleted.is_(None)),
            ).with_for_update()
        )
        wallet = wallet_result.scalars().first()
        if not wallet:
            raise HTTPException(status_code=404, detail="Your GHS wallet is not available. Contact support.")
        if wallet.is_frozen:
            raise HTTPException(status_code=403, detail="Your wallet is temporarily restricted.")

        revenue_result = await db.execute(
            select(Account).where(Account.type == "Revenue").order_by(Account.id).with_for_update()
        )
        revenue_accounts = revenue_result.scalars().all()
        remaining = amount
        journal_lines = []
        for account in revenue_accounts:
            totals = await db.execute(
                select(
                    func.coalesce(func.sum(LedgerEntry.credit), 0),
                    func.coalesce(func.sum(LedgerEntry.debit), 0),
                ).where(LedgerEntry.account_id == account.id)
            )
            credits, debits = totals.one()
            available = max(Decimal("0.00"), Decimal(str(credits or 0)) - Decimal(str(debits or 0)))
            debit = min(remaining, available).quantize(Decimal("0.01"))
            if debit:
                journal_lines.append({"account_name": account.name, "debit": debit})
                remaining -= debit
            if remaining <= 0:
                break

        if remaining > 0:
            total_available = amount - remaining
            raise HTTPException(
                status_code=400,
                detail=f"Available revenue is GHS {total_available:,.2f}; enter a lower amount.",
            )

        transaction = Transaction(
            user_id=admin_user.id, wallet_id=wallet.id,
            type="ADMIN_REVENUE_TO_WALLET", entry_type="credit", amount=amount,
            currency="GHS", status="completed", provider="internal_ledger",
            idempotency_key=request.idempotency_key,
            metadata_json=json.dumps({"source": "platform_revenue", "destination": "admin_wallet"}),
        )
        db.add(transaction)
        await db.flush()
        wallet.balance = Decimal(str(wallet.balance or 0)) + amount
        db.add(wallet)
        journal_lines.append({"account_name": "Customer Wallets (Liability)", "credit": amount})
        await LedgerService(db).create_journal_entry(
            description=f"Platform revenue transferred to admin wallet (user {admin_user.id})",
            ledger_entries_data=journal_lines,
            transaction=transaction,
            auto_commit=False,
        )
        db.add(UserNotification(
            user_id=admin_user.id, transaction_id=transaction.id,
            notification_type="revenue", title="Revenue transferred",
            message=f"GHS {amount:,.2f} in platform revenue was added to your wallet. Reference: TRX-{transaction.id}.",
            dedupe_key=f"transaction:{transaction.id}:admin-revenue-wallet:{admin_user.id}",
        ))
        await db.commit()
        return {
            "status": "completed", "amount": float(amount),
            "wallet_balance": float(wallet.balance),
            "available_revenue": float(amount - remaining),
            "reference": f"TRX-{transaction.id}", "duplicate": False,
        }
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=503, detail="Could not transfer revenue right now. Your balances were not changed; please try again.")


@router.post("/withdrawals/bank/initiate", response_model=PaymentResponse)
async def initiate_bank_withdrawal_admin(
    request: BankWithdrawalInitiateRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
    ledger_service: LedgerService = Depends(get_ledger_service),
    bank_service: BankService = Depends(get_bank_service)
):
    """
    Admin initiates a bank withdrawal for revenue payout.
    """
    try:
        result = await db.execute(select(Wallet).filter(Wallet.user_id == admin_user.id))
        admin_wallet = result.scalars().one_or_none()
        if not admin_wallet:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Admin wallet missing. Manual investigation required.",
            )

        # Simulate bank withdrawal
        bank_response = await bank_service.initiate_withdrawal(
            amount=request.amount,
            currency=request.currency,
            bank_name=request.bank_name,
            account_name=request.account_name,
            account_number=request.account_number,
            swift_code=request.swift_code,
            user_id=admin_user.id # Admin is initiating, so linking to admin user
        )

        if bank_response["status"] == "failed":
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=bank_response["message"])

        # Create Payment record
        new_payment = Payment(
            user_id=admin_user.id, # Initiated by admin
            amount=request.amount,
            currency=request.currency,
            type="withdrawal",
            processor="bank",
            status="pending", # Awaiting bank confirmation
            processor_transaction_id=bank_response.get("processor_transaction_id"),
            metadata_json=json.dumps({
                "bank_name": request.bank_name,
                "account_name": request.account_name,
                "account_number": request.account_number,
                "swift_code": request.swift_code,
                "notes": request.notes,
                "initiated_by_admin_id": admin_user.id
            })
        )
        db.add(new_payment)
        await db.commit()
        await db.refresh(new_payment)

        # Create internal Transaction record for ledger tracking
        new_transaction = Transaction(
            user_id=admin_user.id,
            wallet_id=admin_wallet.id,
            amount=request.amount,
            entry_type="debit",
            currency=request.currency,
            type="admin_bank_withdrawal_initiate",
            status="pending",
            metadata_json=json.dumps({"payment_id": new_payment.id, "notes": request.notes})
        )
        db.add(new_transaction)
        await db.commit()
        await db.refresh(new_transaction)

        # Create ledger entries
        await ledger_service.create_journal_entry(
            description=f"Admin initiated bank withdrawal to {request.account_name} ({request.account_number})",
            ledger_entries_data=[
                {"account_name": "Revenue Payout (Expense)", "debit": request.amount, "credit": 0.0}, # Debit revenue/expense account
                {"account_name": "Cash (External Bank)", "debit": 0.0, "credit": request.amount} # Credit external bank cash
            ],
            payment=new_payment,
            transaction=new_transaction
        )
        
        return new_payment
    finally:
        await db.close()


@router.post("/withdrawals/momo/initiate", response_model=PaymentResponse)
async def initiate_momo_withdrawal_admin(
    request: MomoWithdrawalInitiateRequest,
    admin_user: User = Depends(get_admin_user),
    payout_service: PayoutService = Depends(get_payout_service),
):
    """
    Admin initiates a Mobile Money withdrawal for revenue payout.
    """
    return await payout_service.initiate_momo_payout(
        current_user=admin_user,
        amount=request.amount,
        account_number=request.phone_number,
        currency=request.currency,
        network=request.network,
        notes=request.notes,
        requested_user_id=admin_user.id,
    )


@router.post("/withdrawals/crypto/initiate", response_model=CryptoTransactionResponse)
async def initiate_crypto_withdrawal_admin(
    request: AdminCryptoWithdrawalInitiateRequest,
    db: AsyncSession = Depends(get_db),
    admin_user: User = Depends(get_admin_user),
    ledger_service: LedgerService = Depends(get_ledger_service)
):
    """
    Admin initiates a cryptocurrency withdrawal for revenue payout.
    """
    try:
        # Simulate crypto withdrawal
        crypto_response = await crypto_service.initiate_withdrawal(
            from_address="OUR_HOT_WALLET_ADDRESS", # Funds come from our hot wallet
            to_address=request.to_address,
            coin_type=request.coin_type,
            amount=request.amount
        )

        if crypto_response["status"] == "failed":
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=crypto_response["message"])

        # Create CryptoTransaction record
        new_crypto_transaction = CryptoTransaction(
            user_id=admin_user.id, # Initiated by admin
            crypto_wallet_id=None, # Not from a user's specific crypto wallet, but from exchange/hot wallet
            amount=request.amount,
            fee=request.fee,
            coin_type=request.coin_type,
            to_address=request.to_address,
            transaction_hash=crypto_response.get("transaction_hash"),
            type="withdrawal",
            status="awaiting_confirmation", # Awaiting blockchain confirmation
            metadata_json=json.dumps({
                "notes": request.notes,
                "currency_equivalent": request.currency, # For tracking equivalent fiat value
                "initiated_by_admin_id": admin_user.id
            })
        )
        db.add(new_crypto_transaction)
        await db.commit()
        await db.refresh(new_crypto_transaction)

        # Create ledger entries
        await ledger_service.create_journal_entry(
            description=f"Admin initiated crypto withdrawal ({request.coin_type}) to {request.to_address}",
            ledger_entries_data=[
                {"account_name": "Revenue Payout (Expense)", "debit": request.amount + request.fee, "credit": 0.0}, # Debit revenue/expense
                {"account_name": "Crypto Hot Wallet (Asset)", "debit": 0.0, "credit": request.amount + request.fee} # Credit crypto hot wallet
            ],
            crypto_transaction=new_crypto_transaction
        )

        return new_crypto_transaction
    finally:
        await db.close()