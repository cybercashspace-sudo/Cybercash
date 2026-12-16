from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.sql import func

from backend.database import Base


class AppRelease(Base):
    """The one currently published Android release."""

    __tablename__ = "app_releases"

    id = Column(Integer, primary_key=True, default=1)
    version = Column(String(32), nullable=False)
    build_number = Column(Integer, nullable=False, default=1)
    apk_url = Column(String(2048), nullable=False)
    release_notes = Column(Text, nullable=False, default="")
    is_active = Column(Boolean, nullable=False, default=True)
    updated_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
