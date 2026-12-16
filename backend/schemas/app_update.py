from __future__ import annotations

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator


_VERSION_RE = re.compile(r"^\d{1,4}(?:\.\d{1,4}){1,3}$")


class AppReleasePublish(BaseModel):
    version: str = Field(min_length=3, max_length=32)
    build_number: int = Field(ge=1, le=2_147_483_647)
    apk_url: str = Field(min_length=12, max_length=2048)
    release_notes: str = Field(default="", max_length=1200)

    @field_validator("version")
    @classmethod
    def validate_version(cls, value: str) -> str:
        value = str(value or "").strip()
        if not _VERSION_RE.fullmatch(value):
            raise ValueError("Use a numeric version such as 1.2.3.")
        return value

    @field_validator("apk_url")
    @classmethod
    def validate_apk_url(cls, value: str) -> str:
        value = str(value or "").strip()
        try:
            parts = urlsplit(value)
            _ = parts.port  # Force validation of malformed ports.
        except ValueError as exc:
            raise ValueError("Enter a valid HTTPS APK download link.") from exc
        if parts.scheme.lower() != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("Enter a valid HTTPS APK download link.")
        return value

    @field_validator("release_notes")
    @classmethod
    def normalize_release_notes(cls, value: str) -> str:
        return str(value or "").strip()
