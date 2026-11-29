"""Saved state of a game running in a room, for any game built on app.core.game."""
from datetime import UTC, datetime

from sqlalchemy import JSON, Column, DateTime, Enum, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID

from app.models.base import Base


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class GameState(Base):
    """One row per room with a game. The game's rules decide what ``state`` holds.

    ``timers`` maps a timer name to {"deadline": ISO time, "token": str}, so a
    restart can re-arm timers with the time they had left.
    """

    __tablename__ = "game_states"

    room_id = Column(PG_UUID(as_uuid=True), ForeignKey("rooms.id", ondelete="CASCADE"), primary_key=True)
    game_id = Column(String(64), nullable=False)
    status = Column(Enum("active", "over", name="game_state_status"), nullable=False, default="active")
    version = Column(Integer, nullable=False, default=0)
    # Seated players in seat order: [{"id": str, "name": str, "seat": int}].
    players = Column(JSON, nullable=False, default=list)
    state = Column(JSON, nullable=False, default=dict)
    timers = Column(JSON, nullable=False, default=dict)
    result = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)
