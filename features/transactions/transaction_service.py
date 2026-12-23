from __future__ import annotations

from features.agent.agent_service import AgentService
from services.transaction_service import TransactionService as AppTransactionService


class TransactionService:
    def __init__(self):
        self._service = AppTransactionService()
        self._agent_service = AgentService()

    def get_transactions(self, *, before_id: int | None = None, limit: int = 100) -> list[dict]:
        return self._service.list_transactions(before_id=before_id, limit=limit)

    def get_agent_transactions(self, *, before_id: int | None = None, limit: int = 100) -> list[dict]:
        payload = self._agent_service.transaction_history_page(before_id=before_id, limit=limit)
        return self._service.extract_items(payload)

    def load_cached_transactions(self) -> list[dict]:
        return self._service.load_cached_transactions()


