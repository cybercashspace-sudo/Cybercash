from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies.auth import get_current_user
from backend.models import DevicePushToken, User, UserNotification


router = APIRouter(prefix="/notifications", tags=["notifications"])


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


class DeviceTokenPayload(BaseModel):
    token: str
    platform: str = "android"


@router.post("/device-token")
async def register_device_token(
    payload: DeviceTokenPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Register this signed-in user's Firebase token without logging or returning it."""
    import hashlib
    from datetime import datetime, timezone

    token = str(payload.token or "").strip()
    if not token or len(token) > 4096:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid device registration.")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    platform = str(payload.platform or "android").strip().lower()
    if platform != "android":
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported device platform.")

    result = await db.execute(select(DevicePushToken).where(DevicePushToken.token_hash == token_hash))
    device = result.scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if device is None:
        device = DevicePushToken(
            token_hash=token_hash,
            token=token,
            user_id=current_user.id,
            platform=platform,
            is_active=True,
            last_seen_at=now,
        )
        db.add(device)
    else:
        # Token ownership follows the active authenticated session if an install changes accounts.
        device.token = token
        device.user_id = current_user.id
        device.platform = platform
        device.is_active = True
        device.last_seen_at = now
    await db.commit()
    return {"status": "ok", "registered": True}


@router.delete("/device-token")
async def unregister_device_token(
    payload: DeviceTokenPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    import hashlib

    token = str(payload.token or "").strip()
    if not token or len(token) > 4096:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid device registration.")
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    result = await db.execute(
        select(DevicePushToken).where(
            DevicePushToken.token_hash == token_hash,
            DevicePushToken.user_id == current_user.id,
        )
    )
    device = result.scalar_one_or_none()
    if device is not None:
        device.is_active = False
        await db.commit()
    return {"status": "ok", "registered": False}
