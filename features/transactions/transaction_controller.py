from __future__ import annotations

import json

from features.transactions.filters import filter_transactions
from features.transactions.transaction_service import TransactionService


class TransactionController:
    def __init__(self, service: TransactionService | None = None):
        self.service = service or TransactionService()

    def load_transactions(
        self,
        *,
        before_id: int | None = None,
        limit: int = 100,
        is_agent: bool = False,
    ) -> list[dict]:
        if is_agent:
            rows = self.service.get_agent_transactions(before_id=before_id, limit=limit)
        else:
            rows = self.service.get_transactions(before_id=before_id, limit=limit)
        return [self.normalize(item) for item in rows]

    def load_cached_transactions(self) -> list[dict]:
        rows = self.service.load_cached_transactions()
        return [self.normalize(item) for item in rows]

    def apply_filters(self, rows, tx_type: str = "all", query: str = ""):
        return filter_transactions(rows, tx_type=tx_type, query=query)

    @staticmethod
    def normalize(item: dict) -> dict:
        payload = dict(item or {})
        metadata = payload.get("metadata_json")
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except (TypeError, ValueError):
                metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}

        try:
            amount_value = float(payload.get("amount", 0) or 0)
        except (TypeError, ValueError):
            amount_value = 0.0

        direction = str(payload.get("direction") or payload.get("entry_type") or "").strip().lower()
        if amount_value > 0 and direction in {"debit", "out", "outgoing", "sent", "withdrawal"}:
            amount_value = -abs(amount_value)

        timestamp = str(
            payload.get("timestamp") or payload.get("created_at") or payload.get("date") or ""
        ).strip()
        reference = str(
            payload.get("reference")
            or payload.get("provider_reference")
            or metadata.get("reference")
            or metadata.get("provider_reference")
            or metadata.get("payment_reference")
            or ""
        ).strip()
        transaction_type = str(payload.get("type") or payload.get("transaction_type") or "Transaction").strip()
        friendly_titles = {
            "FUNDING": "Deposit",
            "DEPOSIT": "Deposit",
            "AGENT_DEPOSIT": "Agent deposit",
            "AGENT_WITHDRAWAL": "Agent withdrawal",
            "AIRTIME": "Airtime purchase",
            "AIRTIME_PURCHASE": "Airtime purchase",
            "DATA": "Data bundle purchase",
            "DATA_PURCHASE": "Data bundle purchase",
            "TRANSFER": "Wallet transfer",
            "ESCROW_CREATE": "Escrow created",
            "ESCROW_RELEASE": "Escrow released",
            "ESCROW_FEE": "Escrow fee",
            "CARD_LOAD": "Card top up",
            "VIRTUAL_CARD_LOAD": "Card top up",
            "CARD_WITHDRAW": "Card withdrawal",
            "VIRTUAL_CARD_WITHDRAWAL": "Card withdrawal",
            "CARD_SPEND": "Card purchase",
            "VIRTUAL_CARD_ISSUANCE_FEE": "Card issuance fee",
            "BTC_DEPOSIT": "Bitcoin deposit",
            "BTC_WITHDRAW": "Bitcoin withdrawal",
            "LOAN_DISBURSE": "Loan disbursement",
            "LOAN_REPAY": "Loan repayment",
            "INVESTMENT_CREATE": "Investment deposit",
            "INVESTMENT_PAYOUT": "Investment payout",
            "MOBILE_MONEY": "Mobile money withdrawal",
        }
        normalized_type = transaction_type.upper().replace("-", "_").replace(" ", "_")
        title = friendly_titles.get(
            normalized_type,
            transaction_type.replace("_", " ").replace("-", " ").title(),
        )

        return {
            "transaction_id": str(payload.get("id") or payload.get("transaction_id") or "").strip(),
            "type": transaction_type,
            "title": title,
            "amount": amount_value,
            "amount_text": f"{'+' if amount_value >= 0 else '-'} GH\u20b5 {abs(amount_value):,.2f}",
            "currency": str(payload.get("currency") or "GHS").strip(),
            "direction": direction,
            "status": str(payload.get("status") or "Unknown").strip(),
            "status_text": str(payload.get("status") or "Unknown").strip(),
            "created_at": timestamp,
            "date_text": timestamp,
            "description": str(payload.get("description") or "").strip(),
            "reference": reference,
            "username": str(payload.get("username") or payload.get("full_name") or "").strip(),
            "momo_number": str(payload.get("momo_number") or payload.get("phone_number") or "").strip(),
            "sender_name": str(payload.get("sender_name") or "").strip(),
            "receiver_name": str(payload.get("receiver_name") or "").strip(),
            "sender_number": str(payload.get("sender_number") or "").strip(),
            "receiver_number": str(payload.get("receiver_number") or "").strip(),
            "counterparty_name": str(payload.get("counterparty_name") or "").strip(),
            "counterparty_role": str(payload.get("counterparty_role") or "").strip(),
            "fee": payload.get("fee"),
            "is_read": bool(payload.get("is_read", True)),
        }

    @staticmethod
    def merge_transactions(existing, incoming) -> list[dict]:
        """Merge newest-first pages by stable transaction ID without dropping history."""
        merged: list[dict] = []
        seen: set[str] = set()
        for item in list(incoming or []) + list(existing or []):
            if not isinstance(item, dict):
                continue
            transaction_id = str(item.get("transaction_id") or "").strip()
            if transaction_id and transaction_id in seen:
                continue
            if transaction_id:
                seen.add(transaction_id)
            merged.append(dict(item))
        return merged

