import hashlib
import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError

from backend.database import get_db
from backend.dependencies.auth import get_current_user
from backend.models import DevicePushToken, User, UserNotification


router = APIRouter(prefix="/notifications", tags=["notifications"])


class DeviceTokenRequest(BaseModel):
    token: str = Field(min_length=20, max_length=4096)
    platform: Literal["android"] = "android"


@router.post("/device-token")
async def register_device_token(
    payload: DeviceTokenRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Register or refresh this signed-in user's FCM installation token."""
    token = payload.token.strip()
    if not token or re.search(r"[\s\x00-\x1f\x7f]", token):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid device token.")

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    result = await db.execute(
        select(DevicePushToken).where(DevicePushToken.token_hash == token_hash).with_for_update()
    )
    record = result.scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if record is None:
        record = DevicePushToken(
            user_id=current_user.id,
            token_hash=token_hash,
            token=token,
            platform=payload.platform,
            is_active=True,
            last_seen_at=now,
        )
        db.add(record)
    else:
        # FCM tokens identify an app installation. Reassigning the token on
        # authenticated registration prevents alerts reaching a prior account.
        record.user_id = current_user.id
        record.token = token
        record.platform = payload.platform
        record.is_active = True
        record.last_seen_at = now

    try:
        await db.commit()
    except IntegrityError:
        # A simultaneous first registration may win the unique token_hash
        # insert. Reload that row and update it instead of creating duplicates.
        await db.rollback()
        result = await db.execute(
            select(DevicePushToken).where(DevicePushToken.token_hash == token_hash).with_for_update()
        )
        record = result.scalar_one_or_none()
        if record is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Unable to register this device right now.")
        record.user_id = current_user.id
        record.token = token
        record.platform = payload.platform
        record.is_active = True
        record.last_seen_at = now
        await db.commit()

    return {"registered": True, "platform": payload.platform}


@router.get("")
async def list_notifications(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(UserNotification)
        .where(UserNotification.user_id == current_user.id)
        .order_by(UserNotification.created_at.desc(), UserNotification.id.desc())
        .limit(100)
    )
    items = result.scalars().all()
    return {
        "notifications": [
            {
                "id": str(item.id),
                "type": item.notification_type,
                "title": item.title,
                "message": item.message,
                "transaction_id": item.transaction_id,
                "is_read": bool(item.is_read),
                "created_at": item.created_at.isoformat() if item.created_at else None,
            }
            for item in items
        ]
    }


@router.post("/{notification_id}/read")
async def mark_notification_read(
    notification_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(UserNotification).where(
            UserNotification.id == notification_id,
            UserNotification.user_id == current_user.id,
        )
    )
    notification = result.scalar_one_or_none()
    if notification is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found.")
    notification.is_read = True
    await db.commit()
    return {"id": str(notification.id), "is_read": True, "status": "ok"}
