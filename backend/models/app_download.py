from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from backend.database import Base


class AppDownloadRelease(Base):
    __tablename__ = "app_download_releases"

    # This table intentionally stores one current public APK link.
    id = Column(Integer, primary_key=True, default=1)
    download_url = Column(String(2048), nullable=False)
    version = Column(String(40), nullable=False, default="")
    updated_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
