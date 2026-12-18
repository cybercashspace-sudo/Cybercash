from __future__ import annotations

from threading import Thread

from kivy.clock import Clock
from kivymd.app import MDApp

from components.app_snackbar import show_app_snackbar
from core.popup_manager import show_dashboard_bell_dialog
from features.notifications.notification_controller import NotificationController
from features.notifications.notification_manager import notification_manager


_TRANSACTION_TYPES = (
    "transaction", "deposit", "withdraw", "transfer", "payment", "airtime",
    "data", "loan", "card", "invest", "escrow",
)


def _is_read(item: dict) -> bool:
    return bool(item.get("is_read", item.get("read", False)))


def unread_notification_count(items) -> int:
    return sum(1 for item in (items or []) if isinstance(item, dict) and not _is_read(item))


def _compact(value, fallback: str, limit: int = 48) -> str:
    value = " ".join(str(value or "").split())
    return value[:limit] if value else fallback


def _transaction_key(item: dict) -> str:
    raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
    value = (
        item.get("transaction_id") or item.get("id") or item.get("reference") or item.get("ref")
        or raw.get("transaction_id") or raw.get("id") or raw.get("reference") or raw.get("ref")
    )
    return str(value or "").strip()


def _is_transaction_notification(item: dict) -> bool:
    if item.get("transaction_id"):
        return True
    kind = str(item.get("type") or item.get("notification_type") or "").lower()
    return any(token in kind for token in _TRANSACTION_TYPES)


def _make_activity_row(notification: dict, transaction: dict | None) -> dict:
    item = transaction if isinstance(transaction, dict) else {}
    title = (
        item.get("title") or item.get("type") or item.get("transaction_type")
        or notification.get("title") or notification.get("type") or "Transaction"
    )
    amount = item.get("amount_text") or item.get("amount_display") or item.get("amount")
    if amount is None:
        amount = notification.get("amount")
    if amount is None:
        amount = "Amount unavailable"
    elif isinstance(amount, (int, float)):
        currency = str(item.get("currency") or notification.get("currency") or "GHS")[:8]
        amount = f"{currency} {abs(float(amount)):,.2f}"
    else:
        amount = _compact(amount, "Amount unavailable", 38)

    counterparty = (
        item.get("receiver_name") or item.get("sender_name")
        or item.get("counterparty_name") or item.get("beneficiary")
    )
    phone = item.get("receiver_number") or item.get("sender_number") or item.get("phone_number")
    party = _compact(counterparty, "", 24) if counterparty else ""
    if phone:
        party = f"{party} ({_compact(phone, '', 16)})" if party else _compact(phone, "", 22)
    description = item.get("description") or notification.get("message") or notification.get("description")
    extra = party or _compact(description, "", 38)
    detail = f"{amount} | {extra}" if extra else str(amount)

    raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
    date = (
        item.get("created_at") or item.get("timestamp") or item.get("date_text") or item.get("date")
        or raw.get("created_at") or raw.get("timestamp") or raw.get("date")
        or notification.get("created_at") or notification.get("date")
    )
    reference = (
        item.get("reference") or item.get("ref") or raw.get("reference") or raw.get("provider_reference")
        or notification.get("reference")
    )
    status = item.get("status") or item.get("status_text") or notification.get("status")
    date_ref = _compact(date, "Date unavailable", 28)
    if reference:
        date_ref += f" | Ref {_compact(reference, '', 18)}"
    if status:
        date_ref += f" | {_compact(status, '', 16)}"
    return {
        "title": _compact(title, "Transaction", 54),
        "detail": _compact(detail, "Transaction details unavailable", 94),
        "date_ref": _compact(date_ref, "Date unavailable", 76),
    }


def _notifications_for(owner) -> list[dict]:
    app = MDApp.get_running_app()
    state = getattr(app, "app_state", None) if app else None
    state_items = getattr(state, "notifications", None)
    items = state_items if isinstance(state_items, list) and state_items else notification_manager.items
    if not items:
        try:
            items = NotificationController().load_cached_notifications()
        except Exception:
            items = []
    return [dict(item) for item in items if isinstance(item, dict)]


def _transactions_for(owner) -> list[dict]:
    rows = getattr(owner, "_bell_transactions", None)
    if not isinstance(rows, list):
        app = MDApp.get_running_app()
        rows = getattr(getattr(app, "app_state", None), "transactions", []) if app else []
    transactions = []
    if isinstance(rows, list):
        for item in rows:
            if not isinstance(item, dict):
                continue
            raw = item.get("raw")
            transactions.append({**raw, **item} if isinstance(raw, dict) else dict(item))
    return transactions


def _dialog_rows(owner, notifications: list[dict]) -> list[dict]:
    transactions = _transactions_for(owner)
    tx_by_id = {_transaction_key(tx): tx for tx in transactions if _transaction_key(tx)}
    rows = []
    used_ids = set()
    for notification in [item for item in notifications if _is_transaction_notification(item)][:3]:
        transaction_id = str(notification.get("transaction_id") or "").strip()
        transaction = tx_by_id.get(transaction_id)
        key = _transaction_key(transaction or {}) or transaction_id
        if key and key in used_ids:
            continue
        rows.append(_make_activity_row(notification, transaction))
        if key:
            used_ids.add(key)

    for tx in transactions:
        if len(rows) >= 3:
            break
        key = _transaction_key(tx)
        if key and key in used_ids:
            continue
        rows.append(_make_activity_row(tx, tx))
        if key:
            used_ids.add(key)
    return rows[:3]


def update_bell_badge(owner) -> None:
    notifications = _notifications_for(owner)
    count = unread_notification_count(notifications)
    if hasattr(owner, "notification_count_text"):
        owner.notification_count_text = str(min(count, 99)) if count > 0 else "0"
    if hasattr(owner, "notification_badge_visible"):
        owner.notification_badge_visible = count > 0
    if hasattr(owner, "unread_count_text"):
        owner.unread_count_text = str(count)


def open_dashboard_bell(owner) -> None:
    notifications = _notifications_for(owner)
    notification_manager.update(notifications)
    transaction_notifications = [item for item in notifications if _is_transaction_notification(item)]
    unread = [item for item in transaction_notifications if not _is_read(item)]
    visible_notifications = unread[:3] if unread else transaction_notifications[:3]
    unread_ids = [
        str(item.get("id") or item.get("notification_id") or "").strip()
        for item in visible_notifications
        if not _is_read(item)
        and str(item.get("id") or item.get("notification_id") or "").strip().isdigit()
    ][:3]
    update_bell_badge(owner)

    def mark_as_read() -> None:
        if getattr(owner, "_bell_mark_in_progress", False) or not unread_ids:
            return
        owner._bell_mark_in_progress = True

        def worker() -> None:
            controller = NotificationController()
            successful_ids = set()
            for notification_id in unread_ids:
                try:
                    controller.service.mark_read(notification_id)
                    successful_ids.add(notification_id)
                except Exception:
                    pass
            try:
                fresh = controller.load_notifications()
            except Exception:
                fresh = [
                    {
                        **item,
                        "is_read": True if str(item.get("id") or item.get("notification_id") or "").strip() in successful_ids else _is_read(item),
                    }
                    for item in notifications
                ]
            failed = len(successful_ids) != len(unread_ids)
            Clock.schedule_once(lambda _dt, rows=fresh, has_errors=failed: finish_mark(rows, has_errors), 0)

        def finish_mark(rows, has_errors: bool) -> None:
            owner._bell_mark_in_progress = False
            normalized = [dict(item) for item in (rows or []) if isinstance(item, dict)]
            notification_manager.update(normalized)
            app = MDApp.get_running_app()
            if app is not None and hasattr(app, "app_state"):
                try:
                    app.app_state.set_notifications(normalized)
                except Exception:
                    pass
            event_bus = getattr(app, "event_bus", None) if app else None
            publish = getattr(event_bus, "publish", None)
            if callable(publish):
                try:
                    publish("NotificationsUpdated", normalized)
                except Exception:
                    pass
            update_bell_badge(owner)
            show_app_snackbar(
                "Some alerts could not be marked as read. Try again."
                if has_errors else "Activity marked as read."
            )

        try:
            Thread(target=worker, name="cybercash-mark-alerts-read", daemon=True).start()
        except Exception:
            owner._bell_mark_in_progress = False
            show_app_snackbar("Unable to update alerts. Please try again.")

    show_dashboard_bell_dialog(
        owner,
        _dialog_rows(owner, visible_notifications),
        unread_count=len(unread_ids),
        on_mark_read=mark_as_read,
    )
