from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, Index, Text, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models.base import APP_SCHEMA, Base


class GuestSignup(Base):
    """Guest session creation event, keyed by a salted IP hash (no user data, no RLS)."""

    __tablename__ = "guest_signups"
    __table_args__ = (
        CheckConstraint("length(ip_hash) > 0", name="ck_guest_signups_ip_hash"),
        Index("ix_guest_signups_ip_hash_created_at", "ip_hash", "created_at"),
        Index("ix_guest_signups_created_at", "created_at"),
        {"schema": APP_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    ip_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
