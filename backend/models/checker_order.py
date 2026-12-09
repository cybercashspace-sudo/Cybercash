from sqlalchemy import Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.sql import func

from backend.database import Base


class AgentCheckerOrder(Base):
    """Ownership index for provider checker retrieval; never stores PIN or serial."""

    __tablename__ = "agent_checker_orders"
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    agent_id = Column(Integer, ForeignKey("agents.id"), nullable=False, index=True)
    client_reference = Column(String(100), nullable=False, unique=True)
    provider_order_id = Column(String(80), nullable=True, unique=True)
    exam = Column(String(8), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
