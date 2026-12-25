from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from typing import Optional, Dict, Any, List, Union
from fastapi import Depends
import json
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from backend.database import get_db
from backend.models import Transaction, Wallet, User, Agent, Account, CryptoWallet, VirtualCard, Loan, RiskEvent, UserNotification, AirtimeOrderEmailOutbox, DataBundleEmailOutbox
from backend.core.transaction_types import TransactionType, normalize_transaction_type
from backend.services.ledger_service import LedgerService, get_ledger_service
from backend.services.commission_service import record_commission
from backend.services.agent_startup_loan import get_withdrawable_agent_float
from backend.core.config import settings
from utils.network import normalize_ghana_number
import logging

logger = logging.getLogger(__name__)
ESCROW_MIN_DEAL_AMOUNT_GHS = Decimal(str(getattr(settings, "ESCROW_MIN_DEAL_AMOUNT_GHS", "20.00")))
ESCROW_CREATE_FEE_GHS = Decimal(str(getattr(settings, "ESCROW_CREATE_FEE_GHS", "5.00")))
ESCROW_RELEASE_FEE_GHS = Decimal(str(getattr(settings, "ESCROW_RELEASE_FEE_GHS", "5.00")))
INVESTMENT_MIN_AMOUNT_GHS = Decimal(str(getattr(settings, "INVESTMENT_MIN_AMOUNT_GHS", "10.00")))
INVESTMENT_MIN_DAYS = int(getattr(settings, "INVESTMENT_MIN_DAYS", 7))
INVESTMENT_MAX_DAYS = int(getattr(settings, "INVESTMENT_MAX_DAYS", 365))
INVESTMENT_RISK_FREE_ANNUAL_RATE = Decimal(str(getattr(settings, "INVESTMENT_RISK_FREE_ANNUAL_RATE", "12.00")))
INVESTMENT_PROFIT_FEE_RATE = Decimal("0.10")
INVESTMENT_ALLOWED_DURATIONS_DAYS = (7, 14, 30, 60, 90, 180, 365)


def _parse_metadata_json(raw_metadata: Optional[str]) -> Dict[str, Any]:
    if not raw_metadata:
        return {}
    try:
        parsed = json.loads(raw_metadata)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}

def _money(value: Any) -> Decimal:
    if value is None:
        return Decimal("0.00")
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _resolve_entry_type(tx_type: str, metadata: Optional[Dict[str, Any]], user_id: int) -> str:
    metadata = metadata or {}
    if tx_type in {
        TransactionType.FUNDING,
        TransactionType.AGENT_DEPOSIT,
        TransactionType.LOAN_DISBURSE,
        TransactionType.INVESTMENT_PAYOUT,
        TransactionType.BTC_DEPOSIT,
        TransactionType.CARD_WITHDRAW,
    }:
        return "credit"

    if tx_type == TransactionType.TRANSFER:
        direction = str(metadata.get("direction", "") or "").strip().lower()
        if direction == "receive":
            return "credit"
        return "debit"

    if tx_type == TransactionType.ESCROW_RELEASE:
        recipient_id = metadata.get("recipient_id")
        try:
            if recipient_id is None or int(recipient_id) == int(user_id):
                return "credit"
        except (TypeError, ValueError):
            pass
        return "debit"

    return "debit"


def _add_success_notification(db: AsyncSession, transaction: Transaction) -> None:
    """Persist the in-app deposit notice atomically with its wallet credit."""
    if normalize_transaction_type(transaction.type) != TransactionType.FUNDING:
        return

    amount = _money(transaction.amount)
    currency = str(transaction.currency or "GHS").upper()
    reference = str(transaction.provider_reference or f"TRX-{transaction.id}").strip()
    db.add(
        UserNotification(
            user_id=transaction.user_id,
            transaction_id=transaction.id,
            notification_type="deposit",
            title="Deposit successful",
            message=f"Your deposit of {currency} {amount:.2f} was added to your wallet. Reference: {reference}.",
            dedupe_key=f"transaction:{transaction.id}:user:{transaction.user_id}:success",
        )
    )

class TransactionEngine:
    def __init__(self, db: AsyncSession, ledger_service: LedgerService):
        self.db = db
        self.ledger_service = ledger_service

    async def _get_wallet(self, user_id: int) -> Wallet:
        result = await self.db.execute(select(Wallet).filter(Wallet.user_id == user_id).with_for_update())
        wallet = result.scalars().first()
        if not wallet:
            # Wallet must exist for a user to perform transactions.
            raise ValueError(f"Wallet not found for user {user_id}. Data integrity issue.")
        return wallet

    async def _get_agent(self, agent_id: int) -> Agent:
        result = await self.db.execute(select(Agent).filter(Agent.id == agent_id))
        agent = result.scalars().first()
        if not agent:
            raise ValueError(f"Agent {agent_id} not found")
        return agent

    async def _get_crypto_wallet(self, user_id: int, coin_type: str) -> CryptoWallet:
        result = await self.db.execute(select(CryptoWallet).filter(
            CryptoWallet.user_id == user_id, 
            CryptoWallet.coin_type == coin_type
        ))
        wallet = result.scalars().first()
        if not wallet:
             raise ValueError(f"Crypto Wallet ({coin_type}) not found for user {user_id}")
        return wallet

    async def _get_virtual_card(self, user_id: int, card_id: Optional[str] = None) -> VirtualCard:
        # If card_id is provided (provider_card_id or internal id), use it. 
        # For simplicity, if not provided, find the first active card.
        query = select(VirtualCard).filter(VirtualCard.user_id == user_id)
        if card_id:
            query = query.filter(VirtualCard.id == card_id) # Assuming internal ID for now
        query = query.with_for_update()
        result = await self.db.execute(query)
        card = result.scalars().first()
        if not card:
            raise ValueError("Virtual Card not found.")
        return card

    async def process_transaction(
        self,
        user_id: int,
        transaction_type: str,
        amount: Union[float, Decimal],
        agent_id: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
        *,
        defer_commit: bool = False,
    ) -> Transaction:
        """
        The core engine that processes ALL transactions.
        Unified Flow: Request -> Validation -> Lock -> Ledger -> Balance Update -> Notification
        """
        metadata = dict(metadata or {})
        amount = _money(amount)
        
        # 1. Validation (Balance, Limits)
        normalized_type = normalize_transaction_type(transaction_type)
        escrow_release_key = None
        if normalized_type == TransactionType.ESCROW_RELEASE:
            escrow_deal_id = metadata.get("escrow_deal_id")
            try:
                escrow_release_prefix = f"escrow-release:{int(escrow_deal_id)}:attempt-"
            except (TypeError, ValueError):
                raise ValueError("Escrow deal reference is invalid.")
            existing_result = await self.db.execute(
                select(Transaction).filter(
                    Transaction.idempotency_key.like(f"{escrow_release_prefix}%")
                ).with_for_update()
            )
            release_attempts = existing_result.scalars().all()
            completed_release = next(
                (item for item in release_attempts if str(item.status or "").lower() == "completed"),
                None,
            )
            if completed_release:
                return completed_release
            if any(str(item.status or "").lower() == "pending" for item in release_attempts):
                raise ValueError("Escrow release is already being processed. Refresh the deal status.")
            last_attempt = 0
            for item in release_attempts:
                try:
                    last_attempt = max(last_attempt, int(str(item.idempotency_key).rsplit("-", 1)[1]))
                except (IndexError, TypeError, ValueError):
                    continue
            escrow_release_key = f"{escrow_release_prefix}{last_attempt + 1}"

        wallet = await self._get_wallet(user_id)
        if wallet.is_frozen:
            raise ValueError("Wallet is frozen.")

        # Specific validations based on transaction type
        await self._run_pre_validation_checks(
            user_id=user_id,
            tx_type=normalized_type,
            amount=amount,
            metadata=metadata or {},
            agent_id=agent_id,
        )
        await self._validate_transaction(normalized_type, amount, wallet, agent_id, metadata)
        entry_type = _resolve_entry_type(normalized_type, metadata, user_id)

        # 2. Transaction Lock (Handled by DB transaction block implicitly via async session)
        
        # 3. Create Transaction record (Initial Status: Pending)
        transaction = Transaction(
            user_id=user_id,
            wallet_id=wallet.id,
            agent_id=agent_id,
            type=normalized_type,
            entry_type=entry_type,
            amount=amount,
            status="pending",
            metadata_json=json.dumps(metadata or {}),
            idempotency_key=escrow_release_key or metadata.get("idempotency_key") or None,
        )
        provider = str((metadata or {}).get("provider", "") or "").strip()
        if normalized_type == TransactionType.DATA:
            provider = "manual"
            (metadata or {}).update({"fulfillment": "manual", "provider": "manual"})
        provider_reference = str((metadata or {}).get("provider_reference", "") or "").strip()
        if provider:
            transaction.provider = provider
        if provider_reference:
            transaction.provider_reference = provider_reference
        self.db.add(transaction)
        await self.db.flush()

        try:
            # 4. Ledger Entries (Double Entry Accounting)
            ledger_entries = await self._generate_ledger_entries(transaction, wallet, agent_id, metadata)
            
            await self.ledger_service.create_journal_entry(
                description=f"{normalized_type} for user {user_id}",
                ledger_entries_data=ledger_entries,
                transaction=transaction,
                auto_commit=False,
            )

            # 5. Update Denormalized Wallet Balances (The "State Change")
            await self._update_wallet_balances(transaction, wallet, agent_id, metadata)

            if normalized_type == TransactionType.ESCROW_RELEASE:
                escrow_deal_id = int(metadata["escrow_deal_id"])
                deal_result = await self.db.execute(
                    select(Transaction).filter(
                        Transaction.id == escrow_deal_id,
                        Transaction.user_id == user_id,
                        Transaction.type == TransactionType.ESCROW_CREATE,
                    ).with_for_update()
                )
                deal_tx = deal_result.scalars().first()
                if not deal_tx:
                    raise ValueError("Escrow deal not found for release.")
                deal_metadata = _parse_metadata_json(deal_tx.metadata_json)
                approvals = deal_metadata.get("release_approvals")
                if metadata.get("admin_override"):
                    if str(deal_metadata.get("deal_status", "")).lower() != "disputed":
                        raise ValueError("Only a disputed escrow deal can be resolved by an administrator.")
                    sender_id = int(deal_tx.user_id)
                    winner_id = int(metadata.get("recipient_id"))
                    participant_recipient_id = int(deal_metadata.get("recipient_id"))
                    if winner_id not in {sender_id, participant_recipient_id}:
                        raise ValueError("Escrow resolution recipient is not a deal participant.")
                    winner_role = "sender" if winner_id == sender_id else "recipient"
                    deal_metadata["deal_status"] = f"resolved_to_{winner_role}"
                    deal_metadata["resolved_at"] = datetime.utcnow().isoformat()
                    deal_metadata["resolved_by_admin_id"] = int(metadata["resolved_by_admin_id"])
                    deal_metadata["resolution_reason"] = str(metadata.get("resolution_reason") or "").strip()[:240]
                    deal_metadata["resolution_winner"] = winner_role
                else:
                    if (
                        str(deal_metadata.get("deal_status", "")).lower() != "release_pending"
                        or not isinstance(approvals, dict)
                        or not bool(approvals.get("sender"))
                        or not bool(approvals.get("recipient"))
                    ):
                        raise ValueError("Both escrow participants must approve before funds can be released.")
                    deal_metadata["deal_status"] = "released"
                    deal_metadata["released_at"] = datetime.utcnow().isoformat()
                deal_metadata["release_transaction_id"] = int(transaction.id)
                deal_metadata["release_fee"] = float(_money(metadata.get("fee", ESCROW_RELEASE_FEE_GHS)))
                deal_metadata["recipient_wallet_id"] = metadata.get("recipient_wallet_id")
                deal_metadata["receiver_net_amount"] = float(
                    _money(amount - _money(metadata.get("fee", ESCROW_RELEASE_FEE_GHS)))
                )
                deal_tx.metadata_json = json.dumps(deal_metadata)
                self.db.add(deal_tx)

            commission_amount = _money((metadata or {}).get("commission", 0.0))
            if agent_id and commission_amount and normalized_type not in {TransactionType.AIRTIME, TransactionType.DATA}:
                await record_commission(
                    self.db,
                    agent_id=agent_id,
                    user_id=user_id,
                    amount=commission_amount,
                    currency=wallet.currency or "GHS",
                    commission_type=f"{normalized_type}_COMMISSION",
                    status="accrued",
                    transaction=transaction,
                    metadata={"source": "transaction_engine"},
                )

            # Manual airtime and data orders remain pending until operations
            # completes them. Queue the email in the same transaction as the debit.
            manual_airtime = normalized_type == TransactionType.AIRTIME
            manual_data = normalized_type == TransactionType.DATA
            transaction.status = "pending" if (manual_airtime or manual_data) else "completed"
            airtime_outbox_id = None
            data_outbox_id = None
            if manual_airtime:
                outbox = AirtimeOrderEmailOutbox(
                    transaction_id=transaction.id,
                    idempotency_key=f"airtime-order:{transaction.id}:operations",
                )
                self.db.add(outbox)
                await self.db.flush()
                airtime_outbox_id = int(outbox.id)
                self.db.add(UserNotification(
                    user_id=user_id,
                    transaction_id=transaction.id,
                    notification_type="airtime",
                    title="Airtime order submitted",
                    message=f"Your airtime order is pending manual completion. Reference: AIR-{transaction.id}.",
                    dedupe_key=f"transaction:{transaction.id}:airtime:submitted",
                ))
            elif manual_data:
                metadata = _parse_metadata_json(transaction.metadata_json)
                reference = f"DATA-{transaction.id}"
                metadata["reference"] = reference
                metadata["fulfillment"] = "manual"
                transaction.provider_reference = reference
                transaction.metadata_json = json.dumps(metadata)
                outbox = DataBundleEmailOutbox(
                    transaction_id=transaction.id,
                    idempotency_key=f"data-bundle:{transaction.id}:operations",
                )
                self.db.add(outbox)
                await self.db.flush()
                data_outbox_id = int(outbox.id)
                self.db.add(UserNotification(
                    user_id=user_id,
                    transaction_id=transaction.id,
                    notification_type="data_bundle",
                    title="Data bundle order submitted",
                    message=f"Your data bundle order is pending manual completion. Reference: {reference}.",
                    dedupe_key=f"transaction:{transaction.id}:data-bundle:submitted",
                ))
            else:
                _add_success_notification(self.db, transaction)
            await self.db.commit()
            await self.db.refresh(transaction)
            if airtime_outbox_id:
                from backend.services.manual_airtime import schedule_manual_airtime_email

                schedule_manual_airtime_email(airtime_outbox_id)
            if data_outbox_id:
                from backend.services.data_bundle_email_outbox import schedule_data_bundle_email

                schedule_data_bundle_email(data_outbox_id)
            try:
                await self._run_post_commit_hooks(transaction, metadata)
            except Exception as hook_error:
                logger.warning(
                    "Post-commit transaction hook failed for transaction_id=%s (error_type=%s)",
                    transaction.id,
                    type(hook_error).__name__,
                )

            return transaction

        except Exception as e:
            await self.db.rollback()
            # Persist a failed transaction record for operational recovery tooling.
            try:
                failure_metadata = dict(metadata or {})
                failure_metadata["failed_reason"] = str(e)
                failure_metadata["failed_at"] = datetime.utcnow().isoformat()
                failed_tx = Transaction(
                    user_id=user_id,
                    wallet_id=wallet.id,
                    agent_id=agent_id,
                    type=normalized_type,
                    entry_type=entry_type,
                    amount=amount,
                    currency=wallet.currency or "GHS",
                    status="failed",
                    metadata_json=json.dumps(failure_metadata),
                    idempotency_key=escrow_release_key or metadata.get("idempotency_key") or None,
                )
                self.db.add(failed_tx)
                await self.db.commit()
            except Exception as persist_exc:
                await self.db.rollback()
                logger.error(f"Failed to persist failed transaction record: {persist_exc}")

            logger.error(f"Transaction failed: {str(e)}")
            raise e

    async def confirm_transaction(self, transaction_id: int) -> Transaction:
        """
        Finalizes a pending transaction (e.g., from external webhook callback).
        Executes Ledger and Wallet updates.
        """
        result = await self.db.execute(
            select(Transaction).filter(Transaction.id == transaction_id).with_for_update()
        )
        transaction = result.scalars().first()
        
        if not transaction:
            raise ValueError("Transaction not found.")
        if transaction.status == "completed":
            return transaction
        if transaction.status != "pending":
            raise ValueError(f"Transaction cannot be confirmed. Current status: {transaction.status}")

        wallet = None
        try:
            wallet_result = await self.db.execute(
                select(Wallet).filter(Wallet.id == transaction.wallet_id).with_for_update()
            )
            wallet = wallet_result.scalars().first()
        except Exception:
            wallet = None

        if not wallet:
            wallet = await self._get_wallet(transaction.user_id)
            if transaction.wallet_id != wallet.id:
                transaction.wallet_id = wallet.id
                await self.db.flush()
        agent_id = transaction.agent_id
        
        # Re-construct metadata if possible, or assume minimal needs for confirmation
        # Note: In a real system, metadata should be stored in the Transaction model JSON field.
        # Since we don't have it explicitly stored/retrieved here, we proceed with caution.
        # Most "confirmable" transactions (deposits) don't need complex metadata for ledgering 
        # other than amount and type, unless commissions are involved.
        metadata = json.loads(transaction.metadata_json) if transaction.metadata_json else {}

        try:
            # 4. Ledger Entries
            ledger_entries = await self._generate_ledger_entries(transaction, wallet, agent_id, metadata)
            
            await self.ledger_service.create_journal_entry(
                description=f"{transaction.type} Confirmed for user {transaction.user_id}",
                ledger_entries_data=ledger_entries,
                transaction=transaction,
                auto_commit=False,
            )

            # 5. Update Balances
            await self._update_wallet_balances(transaction, wallet, agent_id, metadata)

            # 6. Status Update
            transaction.status = "completed"
            _add_success_notification(self.db, transaction)
            await self.db.commit()
            await self.db.refresh(transaction)
            try:
                await self._run_post_commit_hooks(transaction, metadata)
            except Exception as hook_error:
                logger.warning(
                    "Post-commit transaction hook failed for transaction_id=%s (error_type=%s)",
                    transaction.id,
                    type(hook_error).__name__,
                )

            return transaction
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Transaction confirmation failed: {str(e)}")
            raise e

    async def _run_post_commit_hooks(self, transaction: Transaction, metadata: Optional[Dict[str, Any]] = None) -> None:
        metadata = metadata or {}
        tx_type = normalize_transaction_type(transaction.type)
        target_user_ids: set[int] = set()

        if tx_type in {
            TransactionType.FUNDING,
            TransactionType.AGENT_DEPOSIT,
            TransactionType.CARD_WITHDRAW,
            TransactionType.INVESTMENT_PAYOUT,
        }:
            target_user_ids.add(int(transaction.user_id))
        elif tx_type == TransactionType.ESCROW_RELEASE:
            recipient_id = metadata.get("recipient_id")
            try:
                if recipient_id is not None:
                    target_user_ids.add(int(recipient_id))
                else:
                    target_user_ids.add(int(transaction.user_id))
            except (TypeError, ValueError):
                target_user_ids.add(int(transaction.user_id))

        if not target_user_ids:
            return

        from backend.services import loan_service

        for target_user_id in target_user_ids:
            await loan_service.run_loan_maintenance_for_user(
                self.db,
                target_user_id,
                allow_auto_deduction=True,
            )

    async def _validate_transaction(
        self, 
        tx_type: str, 
        amount: Decimal, 
        wallet: Wallet, 
        agent_id: Optional[int],
        metadata: Optional[Dict[str, Any]] = None
    ):
        metadata = metadata or {}
        if amount <= 0:
            raise ValueError("Amount must be positive.")

        fee = _money(metadata.get("fee", 0.0))
        total_deduction = amount + fee

        # Fiat Withdrawals / Transfers
        if tx_type in [
            TransactionType.AGENT_WITHDRAWAL,
            TransactionType.TRANSFER,
            TransactionType.AIRTIME,
            TransactionType.DATA,
            TransactionType.CARD_LOAD,
            TransactionType.CARD_SPEND,
            TransactionType.INVESTMENT_CREATE,
            TransactionType.ESCROW_CREATE,
        ]:
            if Decimal(str(wallet.balance)) < total_deduction:
                raise ValueError(f"Insufficient available balance. Required: {total_deduction}, Available: {wallet.balance}")
        
        # Agent Cash Deposit (Agent needs float)
        if tx_type == TransactionType.AGENT_DEPOSIT and agent_id:
            agent = await self._get_agent(agent_id)
            withdrawable_float = await get_withdrawable_agent_float(self.db, agent)
            if Decimal(str(withdrawable_float)) < amount:
                raise ValueError(
                    "Insufficient withdrawable float. Startup loan funds are locked for airtime/data resale only."
                )

        # Crypto Withdrawal
        if tx_type == TransactionType.BTC_WITHDRAW:
            coin_type = metadata.get("coin_type")
            if not coin_type:
                raise ValueError("coin_type required for crypto withdrawal")
            crypto_wallet = await self._get_crypto_wallet(wallet.user_id, coin_type)
            if Decimal(str(crypto_wallet.balance)) < total_deduction:
                raise ValueError(f"Insufficient crypto balance. Required: {total_deduction} {coin_type}")

        if tx_type == TransactionType.INVESTMENT_PAYOUT and Decimal(str(wallet.investment_balance)) < amount:
            raise ValueError("Insufficient investment balance.")

        if tx_type == TransactionType.INVESTMENT_CREATE:
            if amount < INVESTMENT_MIN_AMOUNT_GHS:
                raise ValueError(f"Minimum investment amount is GHS {INVESTMENT_MIN_AMOUNT_GHS:.2f}.")
            duration_days = int(metadata.get("duration_days") or 0)
            if duration_days < INVESTMENT_MIN_DAYS or duration_days > INVESTMENT_MAX_DAYS:
                raise ValueError(
                    f"Investment duration must be between {INVESTMENT_MIN_DAYS} and {INVESTMENT_MAX_DAYS} days."
                )
            if duration_days not in INVESTMENT_ALLOWED_DURATIONS_DAYS:
                allowed = ", ".join(str(item) for item in INVESTMENT_ALLOWED_DURATIONS_DAYS)
                raise ValueError(f"Unsupported investment period. Choose one of: {allowed} days.")
            expected_rate = _money(metadata.get("expected_rate", INVESTMENT_RISK_FREE_ANNUAL_RATE) or INVESTMENT_RISK_FREE_ANNUAL_RATE)
            if expected_rate != INVESTMENT_RISK_FREE_ANNUAL_RATE:
                raise ValueError(
                    f"Risk-free investment annual rate is fixed at {INVESTMENT_RISK_FREE_ANNUAL_RATE:.2f}%."
                )

        if tx_type == TransactionType.INVESTMENT_PAYOUT:
            investment_id = metadata.get("investment_id")
            if investment_id is None:
                raise ValueError("Investment ID is required for payout.")
            try:
                int(investment_id)
            except (TypeError, ValueError):
                raise ValueError("Investment ID is invalid.")

            net_profit = _money(metadata.get("gain", 0.0))
            gross_profit = _money(metadata.get("gross_profit", net_profit))
            profit_fee = _money(metadata.get("fee", 0.0))
            fee_rate = _money(metadata.get("profit_fee_rate", INVESTMENT_PROFIT_FEE_RATE) or INVESTMENT_PROFIT_FEE_RATE)

            if net_profit < 0 or gross_profit < 0 or profit_fee < 0:
                raise ValueError("Investment payout profit values cannot be negative.")
            if (gross_profit - profit_fee) != net_profit:
                raise ValueError("Investment payout profit breakdown is inconsistent.")
            if fee_rate != INVESTMENT_PROFIT_FEE_RATE:
                raise ValueError(f"Investment profit fee rate is fixed at {INVESTMENT_PROFIT_FEE_RATE * 100:.0f}%.")
            expected_profit_fee = _money(gross_profit * INVESTMENT_PROFIT_FEE_RATE)
            if expected_profit_fee != profit_fee:
                raise ValueError(
                    f"Investment payout fee must be {INVESTMENT_PROFIT_FEE_RATE * 100:.0f}% of gross profit."
                )

        if tx_type == TransactionType.CARD_SPEND and metadata.get("card_id"):
            card_result = await self.db.execute(
                select(VirtualCard).where(
                    VirtualCard.id == int(metadata["card_id"]),
                    VirtualCard.user_id == wallet.user_id,
                ).with_for_update()
            )
            card = card_result.scalars().first()
            if not card:
                raise ValueError("Virtual card not found for this account.")
            if str(card.status or "").strip().lower() not in {"active", "live"}:
                raise ValueError("This card is frozen. Unfreeze it before making card purchases.")

        if tx_type == TransactionType.ESCROW_CREATE:
            recipient_id = metadata.get("recipient_id") if metadata else None
            if not recipient_id:
                raise ValueError("Recipient user ID is required for escrow deal creation.")
            try:
                recipient_id_int = int(recipient_id)
            except (TypeError, ValueError):
                raise ValueError("Recipient user ID is invalid.")
            if recipient_id_int == wallet.user_id:
                raise ValueError("Recipient must be a different user.")

            recipient_wallet_id = normalize_ghana_number(str(metadata.get("recipient_wallet_id", "")).strip())
            if not recipient_wallet_id:
                raise ValueError("Recipient registered number is required for escrow deal creation.")
            if len(recipient_wallet_id) != 10 or not recipient_wallet_id.isdigit():
                raise ValueError("Recipient registered number must be a valid 10-digit number.")

            escrow_fee = _money(fee)
            if escrow_fee != ESCROW_CREATE_FEE_GHS:
                raise ValueError(f"Escrow creation fee is fixed at GHS {ESCROW_CREATE_FEE_GHS:.2f}.")
            if amount < ESCROW_MIN_DEAL_AMOUNT_GHS:
                raise ValueError(f"Minimum escrow deal amount is GHS {ESCROW_MIN_DEAL_AMOUNT_GHS:.2f}.")
            if amount <= ESCROW_RELEASE_FEE_GHS:
                raise ValueError(
                    f"Escrow deal amount must exceed GHS {ESCROW_RELEASE_FEE_GHS:.2f} to keep receiver net payout positive."
                )

            recipient_result = await self.db.execute(select(User).filter(User.id == recipient_id_int))
            recipient = recipient_result.scalars().first()
            if not recipient or not recipient.is_active or not recipient.is_verified:
                raise ValueError("Recipient user not found, inactive, or unverified.")
            recipient_numbers = {
                normalize_ghana_number(str(recipient.momo_number or "").strip()),
                normalize_ghana_number(str(recipient.phone_number or "").strip()),
            }
            recipient_numbers = {number for number in recipient_numbers if number}
            if recipient_numbers and recipient_wallet_id not in recipient_numbers:
                raise ValueError("Recipient registered number does not match recipient account.")

        if tx_type == TransactionType.ESCROW_RELEASE:
            if wallet.escrow_balance < amount:
                raise ValueError("Insufficient escrow balance.")

            admin_override = bool(metadata.get("admin_override"))
            release_fee = _money(fee or 0.0)
            if admin_override and release_fee != Decimal("0.00"):
                raise ValueError("Admin escrow resolution cannot charge a release fee.")
            if not admin_override and release_fee != ESCROW_RELEASE_FEE_GHS:
                raise ValueError(f"Escrow release fee is fixed at GHS {ESCROW_RELEASE_FEE_GHS:.2f}.")
            if not admin_override and amount <= release_fee:
                raise ValueError(
                    f"Escrow release amount must exceed the fixed GHS {ESCROW_RELEASE_FEE_GHS:.2f} receiver fee."
                )

            recipient_id = metadata.get("recipient_id")
            if recipient_id is None:
                raise ValueError("Recipient user ID is required for escrow release.")
            try:
                recipient_id_int = int(recipient_id)
            except (TypeError, ValueError):
                raise ValueError("Recipient user ID is invalid.")
            if recipient_id_int == wallet.user_id and not admin_override:
                raise ValueError("Escrow recipient must be a different user.")

            recipient_result = await self.db.execute(select(User).filter(User.id == recipient_id_int))
            recipient = recipient_result.scalars().first()
            if not recipient or not recipient.is_active or not recipient.is_verified:
                raise ValueError("Recipient user not found, inactive, or unverified.")

            recipient_wallet_id = normalize_ghana_number(str(metadata.get("recipient_wallet_id", "")).strip())
            if not recipient_wallet_id:
                raise ValueError("Recipient registered number is required for escrow release.")
            if len(recipient_wallet_id) != 10 or not recipient_wallet_id.isdigit():
                raise ValueError("Recipient registered number must be a valid 10-digit number.")
            recipient_numbers = {
                normalize_ghana_number(str(recipient.momo_number or "").strip()),
                normalize_ghana_number(str(recipient.phone_number or "").strip()),
            }
            recipient_numbers = {number for number in recipient_numbers if number}
            if recipient_numbers and recipient_wallet_id not in recipient_numbers:
                raise ValueError("Recipient registered number does not match recipient account.")

            escrow_deal_id = metadata.get("escrow_deal_id")
            if escrow_deal_id is None:
                raise ValueError("Escrow deal reference is required for release.")
            try:
                escrow_deal_id_int = int(escrow_deal_id)
            except (TypeError, ValueError):
                raise ValueError("Escrow deal reference is invalid.")

            deal_result = await self.db.execute(
                select(Transaction).filter(
                    Transaction.id == escrow_deal_id_int,
                    Transaction.user_id == wallet.user_id,
                    Transaction.type == TransactionType.ESCROW_CREATE,
                ).with_for_update()
            )
            deal_tx = deal_result.scalars().first()
            if not deal_tx:
                raise ValueError("Escrow deal not found for release.")

            deal_metadata = _parse_metadata_json(deal_tx.metadata_json)
            deal_status = str(deal_metadata.get("deal_status", "active")).strip().lower()
            approvals = deal_metadata.get("release_approvals")
            if admin_override:
                if deal_status != "disputed":
                    raise ValueError("Only a disputed escrow deal can be resolved by an administrator.")
                if recipient_id_int not in {int(deal_tx.user_id), int(deal_metadata.get("recipient_id"))}:
                    raise ValueError("Escrow resolution recipient is not a deal participant.")
            elif (
                deal_status != "release_pending"
                or not isinstance(approvals, dict)
                or not bool(approvals.get("sender"))
                or not bool(approvals.get("recipient"))
            ):
                raise ValueError(f"Escrow deal is not releasable. Current status: {deal_status}.")

            expected_recipient = deal_metadata.get("recipient_id")
            try:
                expected_recipient_int = int(expected_recipient)
            except (TypeError, ValueError):
                raise ValueError("Escrow deal recipient is invalid.")
            if not admin_override and expected_recipient_int != recipient_id_int:
                raise ValueError("Escrow release recipient does not match the original deal recipient.")

            if _money(deal_tx.amount) != amount:
                raise ValueError("Escrow release amount must match the original deal amount.")

    async def _run_pre_validation_checks(
        self,
        user_id: int,
        tx_type: str,
        amount: Decimal,
        metadata: Dict[str, Any],
        agent_id: Optional[int],
    ):
        sensitive_types = {
            TransactionType.TRANSFER,
            TransactionType.AGENT_WITHDRAWAL,
            TransactionType.BTC_WITHDRAW,
            TransactionType.CARD_SPEND,
            TransactionType.ESCROW_CREATE,
            TransactionType.ESCROW_RELEASE,
            TransactionType.INVESTMENT_CREATE,
            TransactionType.INVESTMENT_PAYOUT,
        }

        if tx_type in sensitive_types and not metadata.get("pin_verified", False):
            raise ValueError("Transaction PIN verification required.")

        if tx_type == TransactionType.ESCROW_CREATE:
            recipient_id = metadata.get("recipient_id")
            try:
                recipient_id_int = int(recipient_id)
            except (TypeError, ValueError):
                raise ValueError("Recipient user ID is invalid.")
            recipient_wallet_id = normalize_ghana_number(str(metadata.get("recipient_wallet_id", "")).strip())
            if not recipient_wallet_id:
                raise ValueError("Recipient registered number is required for escrow deal creation.")
            if len(recipient_wallet_id) != 10 or not recipient_wallet_id.isdigit():
                raise ValueError("Recipient registered number must be a valid 10-digit number.")
            recipient_result = await self.db.execute(select(User).filter(User.id == recipient_id_int))
            recipient = recipient_result.scalars().first()
            if not recipient or not recipient.is_active or not recipient.is_verified:
                raise ValueError("Recipient user not found, inactive, or unverified.")
            recipient_numbers = {
                normalize_ghana_number(str(recipient.momo_number or "").strip()),
                normalize_ghana_number(str(recipient.phone_number or "").strip()),
            }
            recipient_numbers = {number for number in recipient_numbers if number}
            if recipient_numbers and recipient_wallet_id not in recipient_numbers:
                raise ValueError("Recipient registered number does not match recipient account.")

        biometric_threshold = _money(metadata.get("biometric_threshold", 2500.0))
        # Investment endpoints verify the transaction PIN against the user record
        # before entering the engine. That server-side PIN check is the supported
        # high-value confirmation for the app, which does not use biometrics.
        investment_pin_verified = (
            tx_type in {TransactionType.INVESTMENT_CREATE, TransactionType.INVESTMENT_PAYOUT}
            and bool(metadata.get("pin_verified", False))
        )
        if (
            amount >= biometric_threshold
            and not metadata.get("biometric_verified", False)
            and not investment_pin_verified
        ):
            raise ValueError("Additional verification is required for this high-value transaction.")

        start_of_day = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        total_today_query = await self.db.execute(
            select(func.coalesce(func.sum(func.abs(Transaction.amount)), Decimal("0.00"))).filter(
                Transaction.user_id == user_id,
                Transaction.status.in_(["pending", "completed"]),
                Transaction.timestamp >= start_of_day,
            )
        )
        total_today = _money(total_today_query.scalar_one())
        daily_limit = _money(metadata.get("daily_limit", 10000.0))
        if tx_type in {TransactionType.INVESTMENT_CREATE, TransactionType.INVESTMENT_PAYOUT}:
            # Investments are intentionally uncapped by the generic daily limit so users/agents
            # can move any available wallet principal into investment plans.
            daily_limit = max(daily_limit, total_today + abs(amount))
        if total_today + abs(amount) > daily_limit:
            raise ValueError(f"Daily transaction limit exceeded. Limit: {daily_limit}")

        risk_score = 0
        if not metadata.get("device_fingerprint"):
            risk_score += 20
        if not metadata.get("ip_address"):
            risk_score += 10
        if amount > 2000:
            risk_score += 20
        if tx_type in {TransactionType.BTC_WITHDRAW, TransactionType.CARD_SPEND, TransactionType.AGENT_WITHDRAWAL}:
            risk_score += 15
        # Metadata may be populated by clients that explicitly send null.
        # Normalize it before string operations so a valid investment does not
        # fail after OTP/PIN verification with an AttributeError.
        channel = str(metadata.get("channel") or "").strip().upper()
        if channel == "USSD" and amount > 1000:
            risk_score += 15

        if agent_id and risk_score >= 60:
            self.db.add(
                RiskEvent(
                    agent_id=agent_id,
                    event_type="high_risk_transaction",
                    severity="high" if risk_score < 80 else "critical",
                    description=f"Risk score {risk_score} for {tx_type} amount {amount}",
                )
            )
            await self.db.flush()

        if risk_score >= 80 and not metadata.get("risk_override", False):
            raise ValueError("Transaction blocked by AML/risk controls.")

    async def _generate_ledger_entries(
        self, 
        transaction: Transaction, 
        wallet: Wallet, 
        agent_id: Optional[int],
        metadata: Optional[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        metadata = metadata or {}
        entries = []
        tx_type = transaction.type
        amount = _money(transaction.amount)
        fee = _money(metadata.get("fee", 0.0))
        net_amount = amount - fee # For receiver logic if applicable

        # --- AGENT TRANSACTIONS ---
        if tx_type == TransactionType.AGENT_DEPOSIT:
            # Agent Float (Liability) DECREASES -> Debit
            # Customer Wallet (Liability) INCREASES -> Credit
            entries.append({"account_name": "Agent Float (Liability)", "debit": amount})
            entries.append({"account_name": "Customer Wallets (Liability)", "credit": amount})
            
            # Commission
            commission = _money(metadata.get("commission", 0.0))
            if commission > 0:
                entries.append({"account_name": "Commissions Expense", "debit": commission})
                entries.append({"account_name": "Commissions Payable (Liability)", "credit": commission})

        elif tx_type == TransactionType.AGENT_WITHDRAWAL:
            # Customer Wallet (Liability) DECREASES -> Debit
            # Agent Float (Liability) INCREASES -> Credit
            # Revenue (Fee) -> Credit
            total_deduction = amount + fee
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": total_deduction})
            entries.append({"account_name": "Agent Float (Liability)", "credit": amount})
            
            if fee > 0:
                entries.append({"account_name": "Revenue - Transaction Fees", "credit": fee})
            
            commission = metadata.get("commission", 0.0)
            if commission > 0:
                 entries.append({"account_name": "Commissions Expense", "debit": commission})
                 entries.append({"account_name": "Commissions Payable (Liability)", "credit": commission})

        # --- WALLET TRANSACTIONS ---
        elif tx_type == TransactionType.TRANSFER:
            receiver_user_id = metadata.get("receiver_id")
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount, "description": f"P2P Send to {receiver_user_id}"})
            entries.append({"account_name": "Customer Wallets (Liability)", "credit": amount, "description": f"P2P Receive from {transaction.user_id}"})
            # Note: Fee logic for P2P is usually sender pays fee on top, or fee is deducted. 
            # If fee exists:
            if fee > 0:
                 # Adjust sender debit if fee is ON TOP of amount
                 # Or if amount includes fee. Assuming amount is transfer amount, fee is extra.
                 entries[0]["debit"] += fee
                 entries.append({"account_name": "Revenue - Transaction Fees", "credit": fee})

        elif tx_type == TransactionType.FUNDING:
            entries.append({"account_name": "Cash (External Bank)", "debit": amount})
            entries.append({"account_name": "Customer Wallets (Liability)", "credit": amount})

        elif tx_type == TransactionType.AIRTIME and str(metadata.get("fulfillment") or "").lower() == "manual":
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount})
            entries.append({"account_name": "Airtime Orders Payable (Liability)", "credit": amount})

        elif tx_type == TransactionType.DATA and str(metadata.get("fulfillment") or "").lower() == "manual":
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount})
            entries.append({"account_name": "Data Bundle Orders Payable (Liability)", "credit": amount})

        elif tx_type in [TransactionType.AIRTIME, TransactionType.DATA]:
            cost = _money(metadata.get("cost_price", amount * Decimal("0.95"))) # Assume 5% margin if not specified
            margin = amount - cost
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount})
            entries.append({"account_name": "Cash (External Bank)", "credit": cost}) # We pay provider
            if margin > 0:
                entries.append({"account_name": "Revenue - Airtime Margins", "credit": margin})

        # --- LOANS ---
        elif tx_type == TransactionType.LOAN_DISBURSE:
            entries.append({"account_name": "Loan Principal (Asset)", "debit": amount})
            entries.append({"account_name": "Customer Wallets (Liability)", "credit": amount})

            funding_required = bool(metadata.get("loan_funding_required"))
            reserve_amount = _money(metadata.get("loan_funding_reserve_amount", 0.0))
            allocations = metadata.get("loan_funding_revenue_allocations")
            allocated = Decimal("0.00")
            if funding_required:
                if reserve_amount != amount or not isinstance(allocations, list):
                    raise ValueError("Loan funding reserve does not match the approved principal.")
                for allocation in allocations:
                    if not isinstance(allocation, dict):
                        raise ValueError("Loan revenue allocation is invalid.")
                    account_name = str(allocation.get("account_name") or "").strip()
                    part = _money(allocation.get("amount", 0.0))
                    if not account_name.startswith("Revenue - ") or part <= 0:
                        raise ValueError("Loan revenue allocation is invalid.")
                    entries.append({
                        "account_name": account_name,
                        "debit": part,
                        "description": f"Platform revenue reserved for loan {metadata.get('loan_id')}",
                    })
                    allocated += part
                if allocated != reserve_amount:
                    raise ValueError("Loan funding reserve does not match its revenue allocations.")
                entries.append({
                    "account_name": "Loan Funding Reserve (Liability)",
                    "credit": reserve_amount,
                })
            elif reserve_amount != Decimal("0.00") or allocations:
                raise ValueError("Loan funding reserve metadata is invalid.")

        elif tx_type == TransactionType.LOAN_REPAY:
            interest = _money(metadata.get("interest_amount", 0.0))
            if interest < 0 or interest > amount:
                raise ValueError("Loan repayment fee allocation is invalid.")
            principal_repayment = _money(amount - interest)
            reserve_release = _money(metadata.get("loan_funding_revenue_release_amount", 0.0))
            if reserve_release < 0 or reserve_release > principal_repayment:
                raise ValueError("Loan funding reserve release is invalid.")
            release_allocations = metadata.get("loan_funding_revenue_release_allocations")
            allocated_release = Decimal("0.00")
            if reserve_release > 0 and not isinstance(release_allocations, list):
                raise ValueError("Loan funding reserve release allocations are missing.")
            if isinstance(release_allocations, list):
                for allocation in release_allocations:
                    if not isinstance(allocation, dict):
                        raise ValueError("Loan funding reserve release allocation is invalid.")
                    account_name = str(allocation.get("account_name") or "").strip()
                    part = _money(allocation.get("amount", 0.0))
                    if not account_name.startswith("Revenue - ") or part <= 0:
                        raise ValueError("Loan funding reserve release allocation is invalid.")
                    allocated_release += part
            if allocated_release != reserve_release:
                raise ValueError("Loan funding reserve release does not match its revenue allocations.")

            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount})
            entries.append({"account_name": "Loan Principal (Asset)", "credit": principal_repayment})
            if interest > 0:
                entries.append({"account_name": "Revenue - Loan Interest", "credit": interest})
            if reserve_release > 0:
                entries.append({
                    "account_name": "Loan Funding Reserve (Liability)",
                    "debit": reserve_release,
                })
                for allocation in release_allocations:
                    entries.append({
                        "account_name": str(allocation["account_name"]),
                        "credit": _money(allocation["amount"]),
                        "description": "Returned loan principal to its original revenue account.",
                    })

        # --- ESCROW ---
        elif tx_type == TransactionType.ESCROW_CREATE:
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount + fee})
            entries.append({"account_name": "Customer Escrow (Liability)", "credit": amount})
            if fee > 0:
                entries.append({"account_name": "Revenue - Transaction Fees", "credit": fee})

        elif tx_type == TransactionType.ESCROW_RELEASE:
            recipient_id = metadata.get("recipient_id", transaction.user_id)
            receiver_net_amount = amount - fee
            if receiver_net_amount < 0:
                raise ValueError("Escrow release fee cannot exceed release amount.")
            escrow_account = (
                "Escrow Dispute Review (Liability)"
                if metadata.get("admin_override") and metadata.get("escrow_hold_account") == "dispute_review"
                else "Customer Escrow (Liability)"
            )
            entries.append({"account_name": escrow_account, "debit": amount})
            entries.append(
                {
                    "account_name": "Customer Wallets (Liability)",
                    "credit": receiver_net_amount,
                    "description": f"Escrow Release to {recipient_id} (net of receiver fee)",
                }
            )
            if fee > 0:
                entries.append({"account_name": "Revenue - Transaction Fees", "credit": fee})

        # --- INVESTMENTS ---
        elif tx_type == TransactionType.INVESTMENT_CREATE:
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount})
            entries.append({"account_name": "Customer Investments (Liability)", "credit": amount})
            reserve_amount = _money(metadata.get("profit_reserve_amount", 0.0))
            allocations = metadata.get("profit_reserve_allocations")
            allocated = Decimal("0.00")
            if isinstance(allocations, list):
                for allocation in allocations:
                    if not isinstance(allocation, dict):
                        continue
                    part = _money(allocation.get("amount", 0.0))
                    if part <= 0 or not str(allocation.get("account_name") or "").startswith("Revenue"):
                        raise ValueError("Investment profit reserve allocation is invalid.")
                    entries.append({
                        "account_name": allocation["account_name"],
                        "debit": part,
                        "description": f"Investment profit reserved from platform revenue for transaction {transaction.id}",
                    })
                    allocated += part
            if allocated != reserve_amount:
                raise ValueError("Investment profit reserve does not match its revenue allocation.")
            if reserve_amount > 0:
                entries.append({
                    "account_name": "Investment Profit Reserve (Liability)",
                    "credit": reserve_amount,
                })

        elif tx_type == TransactionType.INVESTMENT_PAYOUT:
            net_profit = _money(metadata.get("gain", 0.0))
            total_payout = amount + net_profit
            entries.append({"account_name": "Customer Investments (Liability)", "debit": amount})
            reserve_amount = _money(metadata.get("profit_reserve_amount", 0.0))
            reserve_allocations = metadata.get("profit_reserve_allocations")
            direct_allocations = metadata.get("profit_direct_revenue_allocations")
            reserve_allocated = Decimal("0.00")
            if isinstance(reserve_allocations, list):
                for allocation in reserve_allocations:
                    if not isinstance(allocation, dict):
                        continue
                    part = _money(allocation.get("amount", 0.0))
                    if part <= 0 or not str(allocation.get("account_name") or "").startswith("Revenue"):
                        raise ValueError("Investment profit reserve allocation is invalid.")
                    reserve_allocated += part
            if reserve_allocated != reserve_amount or reserve_amount < 0 or reserve_amount > net_profit:
                raise ValueError("Reserved investment profit does not match its revenue allocation.")
            if reserve_amount > 0:
                entries.append({
                    "account_name": "Investment Profit Reserve (Liability)",
                    "debit": reserve_amount,
                })

            direct_allocated = Decimal("0.00")
            if isinstance(direct_allocations, list):
                for allocation in direct_allocations:
                    if not isinstance(allocation, dict):
                        continue
                    part = _money(allocation.get("amount", 0.0))
                    if part <= 0 or not str(allocation.get("account_name") or "").startswith("Revenue"):
                        raise ValueError("Investment payout revenue allocation is invalid.")
                    entries.append({"account_name": allocation["account_name"], "debit": part})
                    direct_allocated += part
            if reserve_amount + direct_allocated != net_profit:
                raise ValueError("Investment payout does not have sufficient revenue backing.")
            entries.append({"account_name": "Customer Wallets (Liability)", "credit": total_payout})

        # --- VIRTUAL CARDS ---
        elif tx_type == TransactionType.CARD_LOAD:
            # Move from Wallet to Card (which is just another liability bucket usually, or prepaid expense)
            # We'll treat Virtual Card Balance as a separate Liability sub-account type conceptually,
            # or just map it to "Customer Wallets (Liability)" but track it in `VirtualCard` model.
            # To be precise, let's assume we have a "Customer Virtual Cards (Liability)" account or similar.
            # For now, we'll map it to "Customer Wallets (Liability)" debit and "Cash (External Bank)" credit? 
            # NO, Virtual Card is usually pre-funded at a provider.
            # When user loads card -> We move funds from User Wallet to Provider.
            # So: Debit Customer Wallet, Credit Cash (External Bank) [sent to provider].
            # AND we update the Virtual Card Balance in our DB to reflect this.
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": amount})
            entries.append({"account_name": "Cash (External Bank)", "credit": amount}) 
            if fee > 0:
                entries.append({"account_name": "Customer Wallets (Liability)", "debit": fee})
                entries.append({"account_name": "Revenue - Transaction Fees", "credit": fee})

        elif tx_type == TransactionType.CARD_WITHDRAW:
             # Unload card back to wallet
             entries.append({"account_name": "Cash (External Bank)", "debit": amount}) # Receive refund from provider
             entries.append({"account_name": "Customer Wallets (Liability)", "credit": amount})

        elif tx_type == TransactionType.CARD_SPEND:
            fx_margin = _money(metadata.get("fx_margin", 0.0))
            total_spend = amount + fee + fx_margin
            entries.append({"account_name": "Customer Wallets (Liability)", "debit": total_spend})
            entries.append({"account_name": "Cash (External Bank)", "credit": amount})
            if fee > 0:
                entries.append({"account_name": "Revenue - Transaction Fees", "credit": fee})
            if fx_margin > 0:
                entries.append({"account_name": "Revenue - FX Margins", "credit": fx_margin})

        # --- CRYPTO ---
        elif tx_type == TransactionType.BTC_DEPOSIT:
            # Asset: Crypto Hot Wallet INCREASES -> Debit
            # Liability: Customer Crypto Balances INCREASES -> Credit
            entries.append({"account_name": "Crypto Hot Wallet (Asset)", "debit": amount})
            entries.append({"account_name": "Customer Crypto Balances (Liability)", "credit": amount})

        elif tx_type == TransactionType.BTC_WITHDRAW:
            # Liability: Customer Crypto Balances DECREASES -> Debit
            # Asset: Crypto Hot Wallet DECREASES -> Credit
            # Fee logic
            entries.append({"account_name": "Customer Crypto Balances (Liability)", "debit": amount + fee})
            entries.append({"account_name": "Crypto Hot Wallet (Asset)", "credit": amount})
            if fee > 0:
                entries.append({"account_name": "Revenue - Transaction Fees", "credit": fee})

        return entries

    async def _update_wallet_balances(self, transaction: Transaction, wallet: Wallet, agent_id: Optional[int], metadata: Optional[Dict[str, Any]] = None):
        metadata = metadata or {}
        tx_type = transaction.type
        amount = _money(transaction.amount)
        fee = _money(metadata.get("fee", 0.0))
        
        # --- AGENT ---
        if tx_type == TransactionType.AGENT_DEPOSIT:
            wallet.balance = _money(Decimal(str(wallet.balance)) + amount)
            if agent_id:
                agent = await self._get_agent(agent_id)
                agent.float_balance = _money(Decimal(str(agent.float_balance)) - amount)
                commission = _money(metadata.get("commission", 0.0))
                if commission > 0:
                    agent.commission_balance = _money(Decimal(str(agent.commission_balance)) + commission)
        
        elif tx_type == TransactionType.AGENT_WITHDRAWAL:
            wallet.balance = _money(Decimal(str(wallet.balance)) - (amount + fee))
            if agent_id:
                agent = await self._get_agent(agent_id)
                agent.float_balance = _money(Decimal(str(agent.float_balance)) + amount)
                commission = _money(metadata.get("commission", 0.0))
                if commission > 0:
                    agent.commission_balance = _money(Decimal(str(agent.commission_balance)) + commission)

        # --- WALLET ---
        elif tx_type == TransactionType.TRANSFER:
            wallet.balance = _money(Decimal(str(wallet.balance)) - (amount + fee))
            receiver_id = metadata.get("receiver_id")
            result = await self.db.execute(select(Wallet).filter(Wallet.user_id == receiver_id).with_for_update())
            receiver_wallet = result.scalars().first()
            if receiver_wallet:
                receiver_wallet.balance = _money(Decimal(str(receiver_wallet.balance)) + amount)
                receiver_wallet.version += 1

        elif tx_type == TransactionType.FUNDING:
            wallet.balance = _money(Decimal(str(wallet.balance)) + amount)

        elif tx_type in [TransactionType.AIRTIME, TransactionType.DATA]:
            wallet.balance = _money(Decimal(str(wallet.balance)) - amount)

        elif tx_type == TransactionType.LOAN_DISBURSE:
            loan_balance_increase = _money(metadata.get("wallet_loan_balance_increase", amount) or amount)
            wallet.balance = _money(Decimal(str(wallet.balance)) + amount)
            wallet.loan_balance = _money(Decimal(str(wallet.loan_balance)) + loan_balance_increase)

        elif tx_type == TransactionType.LOAN_REPAY:
            wallet.balance = _money(Decimal(str(wallet.balance)) - amount)
            wallet.loan_balance = _money(max(Decimal("0.00"), Decimal(str(wallet.loan_balance)) - amount))

        elif tx_type == TransactionType.ESCROW_CREATE:
            wallet.balance = _money(Decimal(str(wallet.balance)) - (amount + fee))
            wallet.escrow_balance = _money(Decimal(str(wallet.escrow_balance)) + amount)

        elif tx_type == TransactionType.ESCROW_RELEASE:
            receiver_net_amount = amount - fee
            if receiver_net_amount < 0:
                raise ValueError("Escrow release fee cannot exceed release amount.")
            wallet.escrow_balance = _money(Decimal(str(wallet.escrow_balance)) - amount)
            recipient_id = metadata.get("recipient_id")
            if recipient_id and recipient_id != wallet.user_id:
                recipient_wallet = await self._get_wallet(int(recipient_id))
                recipient_wallet.balance = _money(Decimal(str(recipient_wallet.balance)) + receiver_net_amount)
                recipient_wallet.version += 1
            else:
                 wallet.balance = _money(Decimal(str(wallet.balance)) + receiver_net_amount) # Release back to self (net of receiver fee)

        elif tx_type == TransactionType.INVESTMENT_CREATE:
            wallet.balance = _money(Decimal(str(wallet.balance)) - amount)
            wallet.investment_balance = _money(Decimal(str(wallet.investment_balance)) + amount)

        elif tx_type == TransactionType.INVESTMENT_PAYOUT:
            wallet.investment_balance = _money(Decimal(str(wallet.investment_balance)) - amount)
            gain = _money(metadata.get("gain", 0.0))
            wallet.balance = _money(Decimal(str(wallet.balance)) + (amount + gain))

        # --- VIRTUAL CARD ---
        elif tx_type == TransactionType.CARD_LOAD:
            wallet.balance = _money(Decimal(str(wallet.balance)) - (amount + fee))
            card_id = metadata.get("card_id") # Optional specific card
            card = await self._get_virtual_card(wallet.user_id, card_id)
            card.balance = _money(Decimal(str(card.balance)) + amount)
            self.db.add(card)

        elif tx_type == TransactionType.CARD_WITHDRAW:
            card_id = metadata.get("card_id")
            card = await self._get_virtual_card(wallet.user_id, card_id)
            if Decimal(str(card.balance)) < amount:
                 raise ValueError("Insufficient Virtual Card balance")
            card.balance = _money(Decimal(str(card.balance)) - amount)
            wallet.balance = _money(Decimal(str(wallet.balance)) + amount)
            self.db.add(card)

        elif tx_type == TransactionType.CARD_SPEND:
            fx_margin = _money(metadata.get("fx_margin", 0.0))
            wallet.balance = _money(Decimal(str(wallet.balance)) - (amount + fee + fx_margin))
            card_id = metadata.get("card_id")
            if card_id and metadata.get("use_card_balance", False):
                card = await self._get_virtual_card(wallet.user_id, card_id)
                if Decimal(str(card.balance)) < amount:
                    raise ValueError("Insufficient Virtual Card balance")
                card.balance = _money(Decimal(str(card.balance)) - amount)
                self.db.add(card)

        # --- CRYPTO ---
        elif tx_type == TransactionType.BTC_DEPOSIT:
            coin_type = metadata.get("coin_type")
            crypto_wallet = await self._get_crypto_wallet(wallet.user_id, coin_type)
            crypto_wallet.balance = _money(Decimal(str(crypto_wallet.balance)) + amount)
            self.db.add(crypto_wallet)

        elif tx_type == TransactionType.BTC_WITHDRAW:
            coin_type = metadata.get("coin_type")
            crypto_wallet = await self._get_crypto_wallet(wallet.user_id, coin_type)
            crypto_wallet.balance = _money(Decimal(str(crypto_wallet.balance)) - (amount + fee)) # Fee is usually taken from crypto balance in this model
            self.db.add(crypto_wallet)

        wallet.version += 1
        self.db.add(wallet)

    async def _notify_transaction_recipient(
        self,
        transaction_type: str,
        metadata: Dict[str, Any],
        amount: Decimal | float | int | str,
        *,
        currency: str,
        sender_user_id: int,
        transaction_id: int,
    ) -> None:
        """Notify the other account when a completed flow credits or involves it."""
        recipient_id = metadata.get("receiver_id") or metadata.get("recipient_id")
        try:
            recipient_id = int(recipient_id) if recipient_id is not None else None
        except (TypeError, ValueError):
            recipient_id = None
        if recipient_id is None or recipient_id == int(sender_user_id):
            return

        if transaction_type == TransactionType.TRANSFER:
            await self._send_notification(
                recipient_id,
                "CyberCash: You received a transfer successfully.",
                transaction_type="transfer",
                amount=amount,
                currency=currency,
                direction="receive",
                fee=metadata.get("transfer_fee", metadata.get("fee", metadata.get("transaction_fee"))),
                reference=str(metadata.get("reference") or metadata.get("provider_reference") or f"TRX-{transaction_id}"),
                sender_name=metadata.get("sender_name"),
                sender_number=metadata.get("sender_number") or metadata.get("sender_wallet_id"),
                receiver_name=metadata.get("receiver_name") or metadata.get("recipient_name"),
                receiver_number=metadata.get("receiver_number") or metadata.get("recipient_number") or metadata.get("recipient_wallet_id"),
                notification_key=f"transaction:{transaction_id}:user:{recipient_id}:success",
            )
        elif transaction_type == TransactionType.ESCROW_RELEASE:
            release_amount = Decimal(str(amount or 0)) - _money(metadata.get("fee", 0))
            await self._send_notification(
                recipient_id,
                "CyberCash: An escrow payment was released to your wallet successfully.",
                transaction_type="escrow release",
                amount=max(release_amount, Decimal("0.00")),
                currency=currency,
                direction="receive",
                notification_key=f"transaction:{transaction_id}:user:{recipient_id}:success",
            )
        elif transaction_type == TransactionType.ESCROW_CREATE:
            gross_amount = _money(amount)
            release_fee = _money(metadata.get("release_fee", ESCROW_RELEASE_FEE_GHS))
            receiver_net = max(gross_amount - release_fee, Decimal("0.00"))
            await self._send_notification(
                recipient_id,
                (
                    "Cyber Cash: An incoming escrow deal is waiting for your review. "
                    f"Amount protected: GHS {gross_amount:,.2f}. "
                    f"Release fee: GHS {release_fee:,.2f}. "
                    f"Expected receiver payout: GHS {receiver_net:,.2f}. "
                    "Review the terms in Escrow before approving completion."
                ),
                subject="New escrow deal",
                notification_key=f"transaction:{transaction_id}:user:{recipient_id}:success",
            )

    async def _send_notification(
        self,
        user_id: int,
        message: str,
        *,
        transaction_type: str | None = None,
        amount: Decimal | float | int | str | None = None,
        currency: str = "GHS",
        direction: str | None = None,
        fee: Decimal | float | int | str | None = None,
        reference: str | None = None,
        sender_name: str | None = None,
        sender_number: str | None = None,
        receiver_name: str | None = None,
        receiver_number: str | None = None,
        subject: str = "Transaction update",
        notification_key: str | None = None,
    ):
        from backend.services.notification import NotificationService

        try:
            user_result = await self.db.execute(select(User).filter(User.id == user_id))
            user = user_result.scalars().one_or_none()
            if user is None:
                logger.warning("Transaction email notification skipped for missing user_id=%s", user_id)
                return

            if transaction_type is not None and amount is not None:
                result = await NotificationService().send_transaction_notification(
                    user,
                    transaction_type,
                    amount,
                    currency=currency,
                    subject=subject,
                    direction=direction,
                    fee=fee,
                    reference=reference,
                    sender_name=sender_name,
                    sender_number=sender_number,
                    receiver_name=receiver_name,
                    receiver_number=receiver_number,
                    idempotency_key=notification_key,
                )
            else:
                result = await NotificationService().send_to_user(
                    user,
                    message,
                    subject=subject,
                    idempotency_key=notification_key,
                )

            if result.get("status") != "queued":
                logger.warning("Transaction email notification failed for user_id=%s: %s", user_id, result.get("detail"))
        except Exception as notification_error:
            logger.warning(
                "Transaction email notification failed for user_id=%s (error_type=%s)",
                user_id,
                type(notification_error).__name__,
            )

# Dependency Injection Helper
async def get_transaction_engine(
    db: AsyncSession = Depends(get_db),
    ledger_service: LedgerService = Depends(get_ledger_service)
) -> TransactionEngine:
    return TransactionEngine(db, ledger_service)
