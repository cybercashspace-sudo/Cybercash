from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone

import httpx
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from sqlalchemy import event, or_, select, update

from backend.database import async_session
from backend.models import DevicePushToken, PushNotificationOutbox, UserNotification

logger = logging.getLogger(__name__)
_FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_FCM_ENDPOINT = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
_BATCH_SIZE = 25
_LOCK_SECONDS = 120
_MAX_AGE = timedelta(days=7)
_credentials = None
_project_id = None
_wake_event: asyncio.Event | None = None


def wake_push_notification_worker() -> None:
    """Wake an idle FCM worker after a time-sensitive in-app notification is queued."""
    if _wake_event is not None:
        _wake_event.set()


def _load_fcm_credentials():
    raw = str(os.getenv("FCM_SERVICE_ACCOUNT_JSON") or "").strip()
    if not raw:
        return None, None
    try:
        info = json.loads(raw)
        if not isinstance(info, dict) or info.get("type") != "service_account":
            return None, None
        project_id = str(info.get("project_id") or "").strip()
        if not project_id:
            return None, None
        credentials = service_account.Credentials.from_service_account_info(
            info, scopes=[_FCM_SCOPE]
        )
        return credentials, project_id
    except Exception as exc:
        logger.warning("Push notifications disabled: invalid FCM service configuration (%s)", type(exc).__name__)
        return None, None


def push_notifications_enabled() -> bool:
    global _credentials, _project_id
    if _credentials is None:
        _credentials, _project_id = _load_fcm_credentials()
    return _credentials is not None and bool(_project_id)


@event.listens_for(UserNotification, "after_insert")
def _queue_notification_push(mapper, connection, notification):
    # Runs in the same DB transaction as the in-app notification, so no alert is lost
    # if the provider is temporarily unavailable.
    connection.execute(
        PushNotificationOutbox.__table__.insert().values(notification_id=notification.id)
    )


async def _get_access_token() -> str:
    global _credentials
    if not push_notifications_enabled():
        return ""
    if not _credentials.valid or not _credentials.token:
        await asyncio.to_thread(_credentials.refresh, Request())
    return str(_credentials.token or "")


def _push_content(notification_type: str) -> tuple[str, str]:
    """Return a privacy-safe, branded subject for a notification type."""
    kind = str(notification_type or "").strip().lower()
    subjects = {
        "app_update": (
            "CYBER CASH - App update available",
            "A new version is ready. Open CYBER CASH to review and download the update.",
        ),
        "deposit": (
            "CYBER CASH - Deposit update",
            "Your deposit activity has an update. Open CYBER CASH to review it.",
        ),
        "withdrawal": (
            "CYBER CASH - Withdrawal update",
            "Your withdrawal activity has an update. Open CYBER CASH to review it.",
        ),
        "transfer_sent": (
            "CYBER CASH - Payment sent",
            "Your payment activity has an update. Open CYBER CASH to review it.",
        ),
        "transfer_received": (
            "CYBER CASH - Payment received",
            "Your incoming payment activity has an update. Open CYBER CASH to review it.",
        ),
        "airtime": (
            "CYBER CASH - Airtime update",
            "Your airtime order has an update. Open CYBER CASH to review it.",
        ),
        "data_bundle": (
            "CYBER CASH - Data bundle update",
            "Your data bundle order has an update. Open CYBER CASH to review it.",
        ),
        "afa": (
            "CYBER CASH - AFA registration update",
            "Your AFA registration has an update. Open CYBER CASH to review it.",
        ),
        "results_checker": (
            "CYBER CASH - Results checker update",
            "Your results checker order has an update. Open CYBER CASH to review it.",
        ),
        "commission": (
            "CYBER CASH - Agent commission update",
            "Your Agent commission activity has an update. Open CYBER CASH to review it.",
        ),
        "revenue": (
            "CYBER CASH - Admin wallet update",
            "Your Admin wallet activity has an update. Open CYBER CASH to review it.",
        ),
        "loan_funding_available": (
            "CYBER CASH - Loan update",
            "Loan funding is available for review. Open CYBER CASH to view the update.",
        ),
        "loan_funding_watch": (
            "CYBER CASH - Loan update",
            "Your loan funding status has an update. Open CYBER CASH to review it.",
        ),
        "loan_funding_watch_closed": (
            "CYBER CASH - Loan update",
            "Your loan funding reminder has ended. Open CYBER CASH to review your loan options.",
        ),
        "escrow_dispute": (
            "CYBER CASH - Escrow dispute update",
            "Your escrow dispute has an update. Open CYBER CASH to review it.",
        ),
        "transaction": (
            "CYBER CASH - Transaction update",
            "Your transaction activity has an update. Open CYBER CASH to review it.",
        ),
    }
    return subjects.get(
        kind,
        (
            "CYBER CASH - Account reminder",
            "You have a new account update. Open CYBER CASH to review it.",
        ),
    )


def _push_title(notification_type: str = "account") -> str:
    return _push_content(notification_type)[0]


async def _send_to_device(
    client: httpx.AsyncClient,
    token: str,
    notification_id: int,
    *,
    title: str = "CYBER CASH",
    body: str = "You have a new account update. Open Cyber Cash to view it.",
) -> str:
    access_token = await _get_access_token()
    if not access_token:
        return "configuration"
    payload = {
        "message": {
            "token": token,
            "notification": {
                "title": title,
                "body": body,
            },
            "android": {
                "priority": "high",
                "notification": {
                    "channel_id": "cyber_cash_account_updates",
                    "tag": f"cyber-cash-{notification_id}",
                    "sound": "default",
                },
            },
        }
    }
    try:
        response = await client.post(
            _FCM_ENDPOINT.format(project_id=_project_id),
            headers={"Authorization": f"Bearer {access_token}"},
            json=payload,
        )
    except httpx.TimeoutException:
        return "timeout"
    except httpx.HTTPError:
        return "network"
    if response.status_code in (200, 201):
        return "sent"
    try:
        error = response.json().get("error", {})
        details = json.dumps(error.get("details", []))
        code = str(error.get("status") or "")
    except Exception:
        details, code = "", ""
    if code == "NOT_FOUND" or "UNREGISTERED" in details:
        return "unregistered"
    if response.status_code in (401, 403):
        return "credentials"
    return "provider"


async def _deliver(outbox_id: int, client: httpx.AsyncClient) -> None:
    now = datetime.now(timezone.utc)
    async with async_session() as db:
        row = await db.get(PushNotificationOutbox, outbox_id)
        if row is None or row.sent_at is not None:
            return
        notification = await db.get(UserNotification, row.notification_id)
        if notification is None:
            row.sent_at = now
            row.locked_until = None
            await db.commit()
            return
        created_at = notification.created_at
        if created_at and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        if created_at and created_at < now - _MAX_AGE:
            row.sent_at = now
            row.locked_until = None
            row.last_error_code = "expired"
            await db.commit()
            return
        user_id = int(notification.user_id)
        notification_id = int(notification.id)
        push_title, push_body = _push_content(str(notification.notification_type or "account"))
        notification_type = str(notification.notification_type or "")
        if notification_type == "app_update":
            push_body = str(notification.message or push_body)
        elif notification_type == "new_year_2027":
            push_title = str(notification.title or push_title)
            push_body = str(notification.message or push_body)
        result = await db.execute(
            select(DevicePushToken.id, DevicePushToken.token_hash, DevicePushToken.token).where(
                DevicePushToken.user_id == user_id,
                DevicePushToken.is_active.is_(True),
            )
        )
        devices = result.all()
        if not devices:
            row.next_attempt_at = now + timedelta(hours=1)
            row.locked_until = None
            row.last_error_code = "no_device"
            await db.commit()
            return

    # Do not hold a database connection while calling Firebase.
    outcomes = []
    invalid_hashes = []
    for device_id, token_hash, token in devices:
        outcome = await _send_to_device(
            client,
            str(token),
            notification_id,
            title=push_title,
            body=push_body,
        )
        outcomes.append(outcome)
        if outcome == "unregistered":
            invalid_hashes.append(str(token_hash))

    async with async_session() as db:
        row = await db.get(PushNotificationOutbox, outbox_id)
        if row is None or row.sent_at is not None:
            return
        if invalid_hashes:
            invalid = await db.execute(
                select(DevicePushToken).where(DevicePushToken.token_hash.in_(invalid_hashes))
            )
            for device in invalid.scalars().all():
                device.is_active = False
        if "sent" in outcomes:
            row.sent_at = now
            row.last_error_code = None
        else:
            delay = min(6 * 60 * 60, 30 * (2 ** min(int(row.attempts), 10)))
            row.next_attempt_at = now + timedelta(seconds=delay)
            row.last_error_code = next((x for x in outcomes if x != "unregistered"), "provider")
        row.locked_until = None
        await db.commit()


async def run_push_notification_worker() -> None:
    global _wake_event
    if not push_notifications_enabled():
        return
    _wake_event = asyncio.Event()
    logger.info("FCM notification worker started")
    timeout = httpx.Timeout(12.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        while True:
            try:
                now = datetime.now(timezone.utc)
                async with async_session() as db:
                    query = (
                        select(PushNotificationOutbox.id)
                        .join(UserNotification, UserNotification.id == PushNotificationOutbox.notification_id)
                        .where(
                            PushNotificationOutbox.sent_at.is_(None),
                            PushNotificationOutbox.next_attempt_at <= now,
                            or_(PushNotificationOutbox.locked_until.is_(None), PushNotificationOutbox.locked_until < now),
                            UserNotification.created_at >= now - _MAX_AGE,
                        )
                        .order_by(PushNotificationOutbox.created_at.asc())
                        .limit(_BATCH_SIZE)
                        .with_for_update(skip_locked=True)
                    )
                    rows = (await db.execute(query)).all()
                    ids = [int(row[0]) for row in rows]
                    if ids:
                        await db.execute(
                            update(PushNotificationOutbox)
                            .where(PushNotificationOutbox.id.in_(ids))
                            .values(locked_until=now + timedelta(seconds=_LOCK_SECONDS), attempts=PushNotificationOutbox.attempts + 1)
                        )
                        await db.commit()
                for outbox_id in ids:
                    await _deliver(outbox_id, client)
                if ids:
                    await asyncio.sleep(2)
                else:
                    try:
                        await asyncio.wait_for(_wake_event.wait(), timeout=15)
                    except asyncio.TimeoutError:
                        pass
                    _wake_event.clear()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Push delivery cycle failed (%s)", type(exc).__name__)
                await asyncio.sleep(20)
