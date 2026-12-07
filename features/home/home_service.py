from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from core.dashboard_cache import load_dashboard_cache, save_dashboard_cache
from services.base_service import BaseApiService
from services.transaction_service import TransactionService as AppTransactionService
from services.wallet_service import WalletService


class HomeService(BaseApiService):
    def __init__(self):
        self.wallet_service = WalletService()
        self.transaction_service = AppTransactionService()

    def get_wallet(self) -> dict:
        try:
            payload = self.wallet_service.get_wallet()
            return payload if isinstance(payload, dict) else {}
        except Exception:
            return {}

    def get_transactions(self, limit: int = 10) -> list[dict]:
        try:
            return self.transaction_service.list_transactions(limit=limit)
        except Exception:
            return []

    def get_notifications(self, limit: int = 10) -> list[dict]:
        for path, params in (
            ("/notifications", {"limit": limit}),
            ("/notifications/recent", {"limit": limit}),
        ):
            try:
                payload = self.get_json(path, params=params)
                rows = self.extract_items(payload)
                if rows:
                    return rows
            except Exception:
                continue
        return []

    def get_profile(self) -> dict:
        for path in ("/users/me", "/auth/me"):
            try:
                payload = self.get_json(path)
                if isinstance(payload, dict):
                    return payload
            except Exception:
                continue
        return {}

    def get_dashboard(self) -> dict:
        # These independent reads run concurrently. HomeController calls this from
        # its background worker, so the UI stays responsive while the slowest
        # endpoint determines refresh time instead of summing every endpoint delay.
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="dashboard-read") as executor:
            profile_future = executor.submit(self.get_profile)
            wallet_future = executor.submit(self.get_wallet)
            transactions_future = executor.submit(self.get_transactions)
            notifications_future = executor.submit(self.get_notifications)

            def result_or(future, fallback):
                try:
                    return future.result()
                except Exception:
                    return fallback

            profile = result_or(profile_future, {})
            wallet = result_or(wallet_future, {})
            transactions = result_or(transactions_future, [])
            notifications = result_or(notifications_future, [])

        payload = {
            "profile": profile,
            "wallet": wallet,
            "transactions": transactions,
            "notifications": notifications,
            "source": "network",
        }
        save_dashboard_cache(
            profile=profile,
            wallet=wallet,
            transactions=transactions,
            notifications=notifications,
        )
        return payload

    def load_cached_dashboard(self) -> dict:
        data = load_dashboard_cache()
        if not isinstance(data, dict):
            return {}
        return data
