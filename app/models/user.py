"""User model."""
from sqlalchemy import Boolean, Column, String, DateTime, false
from sqlalchemy.orm import relationship
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from datetime import datetime, UTC
import uuid

from app.models.base import Base

DISPLAY_NAME_MAX_LENGTH = 24


def default_display_name(login: str) -> str:
    """A starting display name: the login, or the part before the @ of an email."""
    name = login.split("@", 1)[0].strip() if "@" in login else login.strip()
    return (name or login.strip() or "Player")[:DISPLAY_NAME_MAX_LENGTH]


def _display_name_default(context) -> str:
    return default_display_name(context.get_current_parameters()["username"])


class User(Base):
    """User model matching FR-AUTH requirements."""
    __tablename__ = "users"

    id = Column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Length must match migration 001 (users.username is String(50) in the DB).
    username = Column(String(50), unique=True, nullable=False, index=True)
    # What other players see. Not unique; the login (username or email) never shows.
    display_name = Column(String(DISPLAY_NAME_MAX_LENGTH), nullable=False, default=_display_name_default)
    email = Column(String(255), unique=True, nullable=True, index=True)
    password_hash = Column(String(255), nullable=False)
    auth_provider = Column(String(50), nullable=True)
    # A seat the server plays itself (see app/services/bots.py). Bots can't log in.
    is_bot = Column(Boolean, nullable=False, default=False, server_default=false())
    created_at = Column(
        DateTime,
        default=lambda: datetime.now(UTC).replace(tzinfo=None),
        nullable=False,
    )

    # Relationships
    cards = relationship("Card", back_populates="owner")
    rooms = relationship("Room", back_populates="host")
