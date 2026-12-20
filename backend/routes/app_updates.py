from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies.auth import require_admin
from backend.models import AppRelease, User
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
    if release is None:
        release = AppRelease(id=1)
        db.add(release)
    else:
        existing_version = _version_key(release.version)
        requested_version = _version_key(payload.version)
        existing_build = int(release.build_number or 1)
        if requested_version < existing_version or payload.build_number < existing_build:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Publish a version and build number newer than the current release.",
            )
        if payload.build_number == existing_build:
            same_release = (
                payload.version == release.version
                and payload.apk_url == release.apk_url
                and payload.release_notes == (release.release_notes or "")
            )
            if same_release:
                return {"message": "This app update is already published.", "release": _release_payload(release)}
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Use a higher Android build number for a different APK or release.",
            )

    release.version = payload.version
    release.build_number = payload.build_number
    release.apk_url = payload.apk_url
    release.release_notes = payload.release_notes
    release.is_active = True
    release.updated_by_user_id = admin.id
    await db.commit()
    await db.refresh(release)
    return {"message": "App update published.", "release": _release_payload(release)}
