from __future__ import annotations


class NotificationManager:
    def __init__(self):
        self.unread = 0
        self.items: list[dict] = []

    def update(self, notifications):
        items = []
        seen_ids = set()
        for item in notifications or []:
            if not isinstance(item, dict):
                continue
            normalized = dict(item)
            notification_id = str(normalized.get("id") or normalized.get("notification_id") or "").strip()
            if notification_id and notification_id in seen_ids:
                continue
            if notification_id:
                seen_ids.add(notification_id)
            normalized["is_read"] = bool(item.get("is_read", item.get("read", False)))
            items.append(normalized)
        self.items = items
        self.unread = sum(1 for item in items if not item["is_read"])

    def append(self, notification: dict):
        if not isinstance(notification, dict):
            return
        notification_id = str(notification.get("id") or notification.get("notification_id") or "").strip()
        if notification_id:
            self.items = [
                item for item in self.items
                if str(item.get("id") or item.get("notification_id") or "").strip() != notification_id
            ]
        self.items.insert(0, notification)
        self.unread = sum(1 for item in self.items if not bool(item.get("is_read", item.get("read", False))))

    def clear(self):
        self.unread = 0
        self.items = []


notification_manager = NotificationManager()
