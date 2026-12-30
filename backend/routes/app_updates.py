from __future__ import annotations

import hashlib
import json
import re

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies.auth import require_admin
from backend.models import AppRelease, User, UserNotification
from backend.services.push_notifications import wake_push_notification_worker
from backend.schemas.app_update import AppReleasePublish


router = APIRouter(prefix="/app-updates", tags=["App updates"])
_VERSION_PARTS = re.compile(r"\d+")


def _version_key(value: str) -> tuple[int, ...]:
    parts = tuple(int(part) for part in _VERSION_PARTS.findall(str(value or "")))
    return (parts + (0, 0, 0, 0))[:4]


def _release_payload(release: AppRelease) -> dict:
    return {
        "version": release.version,
        "build_number": int(release.build_number or 1),
        "apk_url": release.apk_url,
        "release_notes": release.release_notes or "",
        "updated_at": release.updated_at.isoformat() if release.updated_at else None,
    }


@router.get("/latest")
async def latest_release(
    response: Response,
    version: str = Query(default="0.0.0", max_length=32),
    build_number: int = Query(default=0, ge=0, le=2_147_483_647),
    db: AsyncSession = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    result = await db.execute(
        select(AppRelease).where(AppRelease.id == 1, AppRelease.is_active.is_(True))
    )
    release = result.scalar_one_or_none()
    if release is None:
        return {"available": False}

    current_version = str(version or "0.0.0").strip()
    available = _version_key(release.version) > _version_key(current_version)
    if _version_key(release.version) == _version_key(current_version):
        available = int(release.build_number or 1) > int(build_number or 0)
    return {"available": available, **_release_payload(release)}


@router.get("/admin/current")
async def current_release(
    db: AsyncSession = Depends(get_db),
    _admin: User = Depends(require_admin),
):
    result = await db.execute(select(AppRelease).where(AppRelease.id == 1))
    release = result.scalar_one_or_none()
    return {"release": _release_payload(release) if release else None}


@router.put("/admin/publish")
async def publish_release(
    payload: AppReleasePublish,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    result = await db.execute(
        select(AppRelease).where(AppRelease.id == 1).with_for_update()
    )
    release = result.scalar_one_or_none()
    should_notify_users = release is None
    if release is None:
        release = AppRelease(id=1)
        db.add(release)
    else:
        existing_version = _version_key(release.version)
        requested_version = _version_key(payload.version)
        existing_build = int(release.build_number or 1)
        if requested_version < existing_version:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Publish a version that is not older than the current release.",
            )
        if requested_version == existing_version and payload.build_number < existing_build:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Publish a build number that is not older than the current build.",
            )
        should_notify_users = (
            requested_version > existing_version
            or payload.build_number > existing_build
            or payload.apk_url != release.apk_url
            or payload.release_notes != (release.release_notes or "")
            or not bool(release.is_active)
        )
        if not should_notify_users:
            return {
                "message": "This app update is already published.",
                "release": _release_payload(release),
                "notifications_queued": 0,
            }

    release.version = payload.version
    release.build_number = payload.build_number
    release.apk_url = payload.apk_url
    release.release_notes = payload.release_notes
    release.is_active = True
    release.updated_by_user_id = admin.id

    notifications_queued = 0
    if should_notify_users:
        # New links or release notes get a fresh reminder; the identical
        # release snapshot remains idempotent across repeated publish calls.
        release_fingerprint = hashlib.sha256(
            json.dumps(
                [payload.version, payload.build_number, payload.apk_url, payload.release_notes],
                ensure_ascii=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()[:24]
        release_key = f"app-update:{release_fingerprint}"
        existing_result = await db.execute(
            select(UserNotification.user_id).where(
                UserNotification.dedupe_key.like(f"{release_key}:%")
            )
        )
        notified_user_ids = {int(row[0]) for row in existing_result.all()}
        users_result = await db.execute(
            select(User.id).where(
                User.is_active.is_(True),
                User.is_deleted.is_(False),
            )
        )
        for row in users_result.all():
            user_id = int(row[0])
            if user_id in notified_user_ids:
                continue
            db.add(
                UserNotification(
                    user_id=user_id,
                    notification_type="app_update",
                    title="CYBER CASH update available",
                    message=(
                        f"Version {payload.version} is ready. Open CYBER CASH "
                        "to review and download the update."
                    ),
                    dedupe_key=f"{release_key}:{user_id}",
                )
            )
            notifications_queued += 1

    await db.commit()
    await db.refresh(release)
    if notifications_queued:
        wake_push_notification_worker()
    return {
        "message": "App update published.",
        "release": _release_payload(release),
        "notifications_queued": notifications_queued,
    }
