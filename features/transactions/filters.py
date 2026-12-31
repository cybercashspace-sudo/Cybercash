from __future__ import annotations


def _matches_category(item: dict, category: str) -> bool:
    kind = str(item.get("type") or item.get("transaction_type") or "").strip().lower()
    normalized = kind.replace("-", "_").replace(" ", "_")
    title = str(item.get("title") or "").strip().lower()

    if category == "deposit":
        return normalized in {
            "funding", "deposit", "agent_deposit", "cash_deposit",
            "btc_deposit", "card_load", "virtual_card_load",
        } or "deposit" in title
    if category == "transfer":
        return "transfer" in normalized or "transfer" in title
    if category == "withdraw":
        return normalized in {
            "agent_withdrawal", "cash_withdrawal", "withdrawal",
            "btc_withdraw", "crypto_withdrawal", "card_withdraw",
            "virtual_card_withdrawal", "mobile_money",
        } or "withdraw" in normalized or "withdraw" in title
    return category in normalized or category in title


def filter_transactions(items, tx_type: str = "all", query: str = ""):
    tx_type = str(tx_type or "all").strip().lower()
    query = str(query or "").strip().lower()
    rows = [item for item in (items or []) if isinstance(item, dict)]

    if tx_type not in {"all", ""}:
        rows = [item for item in rows if _matches_category(item, tx_type)]

    if query:
        def matches(item: dict) -> bool:
            values = [
                str(item.get(key, "") or "").lower()
                for key in (
                    "title", "type", "description", "reference", "status",
                    "created_at", "date_text", "counterparty_name", "sender_name",
                    "receiver_name", "sender_number", "receiver_number", "momo_number",
                    "amount", "amount_text",
                )
            ]
            try:
                amount = abs(float(item.get("amount") or 0.0))
                values.extend((f"{amount:.2f}", f"{amount:,.2f}", f"{amount:g}"))
            except (TypeError, ValueError, OverflowError):
                pass
            haystack = " ".join(values)
            return query in haystack

        rows = [item for item in rows if matches(item)]

    return rows
