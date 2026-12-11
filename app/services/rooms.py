"""Room service for private room and matchmaking operations."""
from __future__ import annotations

import random
import string
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import hash_password, verify_password
from app.models import Room, RoomPlayer, User
from app.schemas.room import RoomConfigUpdateRequest, RoomCreateRequest, RoomJoinRequest
from app.services.decks import DeckService

MATCHMAKING_QUEUE_KEY = "matchmaking:queue"
RECONNECT_WINDOW_KEY = "reconnect_window:{room_id}:{player_id}"
RECONNECT_WINDOW_TTL = settings.RECONNECT_WINDOW_SECONDS
# The Redis marker must outlive the in-process timeout task that reads it; with an
# equal TTL the key had always expired by the time the task woke up.
RECONNECT_WINDOW_KEY_GRACE_SECONDS = 30


class RoomGameError(Exception):
    """Domain error for room gameplay actions and websocket protocol guards."""

    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class RoomService:
    """Business logic for room lifecycle and matchmaking queue."""

    @staticmethod
    async def _generate_unique_room_code(db: AsyncSession) -> str:
        """Generate a unique 6-char room code."""
        charset = string.ascii_uppercase + string.digits
        for _ in range(20):
            code = "".join(random.choices(charset, k=6))
            exists = await db.execute(select(Room.id).where(Room.code == code).limit(1))
            if exists.scalar_one_or_none() is None:
                return code

        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to allocate room code",
        )

    @staticmethod
    async def _room_player_count(db: AsyncSession, room_id: UUID) -> int:
        """Return current number of players in a room."""
        result = await db.execute(
            select(func.count()).select_from(RoomPlayer).where(RoomPlayer.room_id == room_id)
        )
        return int(result.scalar_one())

    @staticmethod
    async def _next_join_order(db: AsyncSession, room_id: UUID) -> int:
        """Compute the next join order for room players."""
        result = await db.execute(
            select(func.max(RoomPlayer.join_order)).where(RoomPlayer.room_id == room_id)
        )
        current = result.scalar_one()
        return 1 if current is None else int(current) + 1

    @staticmethod
    async def _ordered_room_player_rows(db: AsyncSession, room_id: UUID) -> list[RoomPlayer]:
        """Return ordered RoomPlayer rows for rotation and scoreboard logic."""
        result = await db.execute(
            select(RoomPlayer).where(RoomPlayer.room_id == room_id).order_by(RoomPlayer.join_order.asc())
        )
        return result.scalars().all()

    @staticmethod
    async def create_private_room(
        db: AsyncSession,
        host_user: User,
        payload: RoomCreateRequest,
    ) -> Room:
        """Create private room and insert host as first RoomPlayer."""
        room = Room(
            code=await RoomService._generate_unique_room_code(db),
            password_hash=hash_password(payload.password),
            host_id=host_user.id,
            room_kind="private",
            status="lobby",
            max_players=payload.max_players,
            winning_score=payload.winning_score,
            round_timer_seconds=payload.round_timer_seconds,
        )
        db.add(room)
        await db.flush()
        if payload.deck_ids is not None:
            await DeckService.set_room_decks(db, room, payload.deck_ids, host_user.id)

        db.add(
            RoomPlayer(
                room_id=room.id,
                player_id=host_user.id,
                join_order=1,
                score=0,
                is_connected=True,
            )
        )
        await db.flush()
        return room

    @staticmethod
    async def join_private_room(
        db: AsyncSession,
        user: User,
        payload: RoomJoinRequest,
    ) -> Room:
        """Join private room by code and password with capacity checks."""
        room_code = payload.code.upper()
        result = await db.execute(select(Room).where(Room.code == room_code))
        room = result.scalar_one_or_none()
        if room is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")

        if room.room_kind != "private":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only private rooms can be joined by code",
            )

        if not room.password_hash or not verify_password(payload.password, room.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid room password",
            )

        existing = await db.execute(
            select(RoomPlayer).where(
                RoomPlayer.room_id == room.id,
                RoomPlayer.player_id == user.id,
            )
        )
        existing_member = existing.scalar_one_or_none()
        if existing_member is not None:
            if not existing_member.is_connected:
                existing_member.is_connected = True
                await db.flush()
            return room

        if room.status == "finished":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail="Game has already finished"
            )

        player_count = await RoomService._room_player_count(db, room.id)
        if player_count >= room.max_players:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Room is full")

        db.add(
            RoomPlayer(
                room_id=room.id,
                player_id=user.id,
                join_order=await RoomService._next_join_order(db, room.id),
                score=0,
                is_connected=True,
            )
        )
        await db.flush()
        return room

    @staticmethod
    async def get_active_room_for_user(db: AsyncSession, user_id: UUID) -> Room | None:
        """Return the newest unfinished room the user belongs to (resume after reload/matchmaking)."""
        result = await db.execute(
            select(Room)
            .join(RoomPlayer, RoomPlayer.room_id == Room.id)
            .where(RoomPlayer.player_id == user_id, Room.status != "finished")
            .order_by(Room.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_room_for_member(db: AsyncSession, room_id: UUID, user_id: UUID) -> Room:
        """Return room only if the requesting user is a member."""
        result = await db.execute(select(Room).where(Room.id == room_id))
        room = result.scalar_one_or_none()
        if room is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")

        membership = await db.execute(
            select(RoomPlayer.id).where(RoomPlayer.room_id == room.id, RoomPlayer.player_id == user_id)
        )
        if membership.scalar_one_or_none() is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a room member")

        return room

    @staticmethod
    async def list_room_players(db: AsyncSession, room_id: UUID) -> list[dict]:
        """Return room players with user profile fields required by API response."""
        result = await db.execute(
            select(RoomPlayer, User)
            .join(User, RoomPlayer.player_id == User.id)
            .where(RoomPlayer.room_id == room_id)
            .order_by(RoomPlayer.join_order.asc())
        )

        rows = result.all()
        return [
            {
                "player_id": user.id,
                "display_name": user.display_name,
                "join_order": room_player.join_order,
                "score": room_player.score,
                "is_connected": room_player.is_connected,
                "is_bot": bool(user.is_bot),
            }
            for room_player, user in rows
        ]

    @staticmethod
    async def get_room_player_snapshot(db: AsyncSession, room_id: UUID, user_id: UUID) -> dict | None:
        """Return one player snapshot for websocket presence events."""
        result = await db.execute(
            select(RoomPlayer, User)
            .join(User, RoomPlayer.player_id == User.id)
            .where(
                RoomPlayer.room_id == room_id,
                RoomPlayer.player_id == user_id,
            )
            .limit(1)
        )
        row = result.first()
        if row is None:
            return None

        room_player, user = row
        return {
            "player_id": user.id,
            "display_name": user.display_name,
            "join_order": room_player.join_order,
            "score": room_player.score,
            "is_connected": room_player.is_connected,
            "is_bot": bool(user.is_bot),
        }

    @staticmethod
    async def mark_player_connection_state(
        db: AsyncSession,
        room_id: UUID,
        user_id: UUID,
        *,
        is_connected: bool,
    ) -> dict | None:
        """Persist room member connection state and return player snapshot."""
        member_result = await db.execute(
            select(RoomPlayer).where(
                RoomPlayer.room_id == room_id,
                RoomPlayer.player_id == user_id,
            )
        )
        member = member_result.scalar_one_or_none()
        if member is None:
            return None

        member.is_connected = is_connected
        await db.flush()
        return await RoomService.get_room_player_snapshot(db, room_id, user_id)

    @staticmethod
    async def handle_lobby_disconnect(
        db: AsyncSession,
        room_id: UUID,
        user_id: UUID,
    ) -> dict:
        """Mark disconnect and transfer host in lobby-style rooms when needed."""
        player = await RoomService.mark_player_connection_state(
            db,
            room_id,
            user_id,
            is_connected=False,
        )

        result = {
            "player": player,
            "host_changed": None,
            "room_status": None,
        }

        room_result = await db.execute(select(Room).where(Room.id == room_id))
        room = room_result.scalar_one_or_none()
        if room is None:
            return result

        result["room_status"] = room.status
        if room.status not in ("lobby", "matchmaking_lobby"):
            return result

        if room.host_id != user_id:
            return result

        next_host_result = await db.execute(
            select(RoomPlayer.player_id)
            .join(User, User.id == RoomPlayer.player_id)
            .where(
                RoomPlayer.room_id == room_id,
                RoomPlayer.player_id != user_id,
                RoomPlayer.is_connected.is_(True),
                User.is_bot.is_(False),  # Bots are always "connected" but can't host.
            )
            .order_by(RoomPlayer.join_order.asc())
            .limit(1)
        )
        next_host_id = next_host_result.scalar_one_or_none()
        previous_host_id = room.host_id
        # Only hand the room to someone who is actually online. With nobody else
        # connected the host keeps the role, so a page refresh by a lone host no
        # longer leaves the room hostless (and therefore unstartable).
        if next_host_id is not None:
            room.host_id = next_host_id
            await db.flush()
            result["host_changed"] = {
                "previous_host_id": previous_host_id,
                "new_host_id": next_host_id,
            }

        return result

    @staticmethod
    async def remove_player(db: AsyncSession, room_id: UUID, player_id: UUID) -> dict:
        """Take a player out of the room for good (reconnect window ran out).

        Hands the host role on if needed. What the departure means for a running
        game is up to the game's rules (see app.services.room_games).
        """
        result = {
            "removed_player_id": player_id,
            "host_changed": None,
            "room_status": None,
            "removed_bots": [],
        }

        # Lock the room row so removal serializes with other room changes.
        room_result = await db.execute(select(Room).where(Room.id == room_id).with_for_update())
        room = room_result.scalar_one_or_none()
        if room is None:
            return result
        result["room_status"] = room.status

        # Keep the roster intact once the game is over, for the results screen.
        if room.status == "finished":
            return result

        await db.execute(
            RoomPlayer.__table__.delete().where(
                RoomPlayer.room_id == room_id,
                RoomPlayer.player_id == player_id,
            )
        )

        # Bots only play alongside people: once the last person is gone, they go too.
        remaining = (
            await db.execute(
                select(RoomPlayer.player_id, User.is_bot)
                .join(User, User.id == RoomPlayer.player_id)
                .where(RoomPlayer.room_id == room_id)
            )
        ).all()
        if remaining and not any(not is_bot for _, is_bot in remaining):
            bot_ids = [pid for pid, _ in remaining]
            await db.execute(
                RoomPlayer.__table__.delete().where(
                    RoomPlayer.room_id == room_id, RoomPlayer.player_id.in_(bot_ids)
                )
            )
            result["removed_bots"] = bot_ids

        if room.host_id == player_id:
            # Prefer a connected successor, fall back to the earliest joiner; never a bot.
            next_host_result = await db.execute(
                select(RoomPlayer.player_id)
                .join(User, User.id == RoomPlayer.player_id)
                .where(RoomPlayer.room_id == room_id, User.is_bot.is_(False))
                .order_by(RoomPlayer.is_connected.desc(), RoomPlayer.join_order.asc())
                .limit(1)
            )
            room.host_id = next_host_result.scalar_one_or_none()
            if room.host_id is not None:
                result["host_changed"] = {
                    "previous_host_id": player_id,
                    "new_host_id": room.host_id,
                }
        await db.flush()
        return result

    @staticmethod
    async def update_room_config(
        db: AsyncSession,
        room_id: UUID,
        host_user_id: UUID,
        payload: RoomConfigUpdateRequest,
    ) -> Room:
        """Apply host-only room config updates while room is still in lobby state."""
        result = await db.execute(select(Room).where(Room.id == room_id))
        room = result.scalar_one_or_none()
        if room is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found")

        if room.host_id != host_user_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only host can update room")

        if room.status != "lobby":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Room config can only be updated in lobby",
            )

        if payload.max_players is not None:
            current_players = await RoomService._room_player_count(db, room.id)
            if payload.max_players < current_players:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="max_players cannot be lower than current player count",
                )
            room.max_players = payload.max_players

        if payload.winning_score is not None:
            room.winning_score = payload.winning_score

        if payload.round_timer_seconds is not None:
            room.round_timer_seconds = payload.round_timer_seconds

        if payload.deck_ids is not None:
            await DeckService.set_room_decks(db, room, payload.deck_ids, host_user_id)

        await db.flush()
        return room

    @staticmethod
    async def enqueue_for_matchmaking(db: AsyncSession, redis_client, user: User) -> tuple[int, UUID | None, bool]:
        """Enqueue user and promote first 3 queued users into a random room when ready. Return (queue_size, room_id_or_none, is_new_room)."""
        # Intent: Keep queue ordering deterministic and server-authoritative.
        now = datetime.now(UTC).timestamp()
        await redis_client.zadd(MATCHMAKING_QUEUE_KEY, {str(user.id): now})

        existing_room = await RoomService._find_open_matchmaking_room(db)
        if existing_room is not None:
            await redis_client.zrem(MATCHMAKING_QUEUE_KEY, str(user.id))
            await RoomService._add_player_to_room(db, existing_room, user.id)
            existing_room.matchmaking_fill_expires_at = (
                datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)
            )
            await db.flush()
            return int(await redis_client.zcard(MATCHMAKING_QUEUE_KEY)), existing_room.id, False

        queue_size = int(await redis_client.zcard(MATCHMAKING_QUEUE_KEY))

        queued_users = await redis_client.zrange(MATCHMAKING_QUEUE_KEY, 0, 2)
        queued_user_ids = [UUID(value.decode() if isinstance(value, bytes) else value) for value in queued_users]
        if len(queued_user_ids) < 3:
            return queue_size, None, False

        for member in queued_user_ids:
            await redis_client.zrem(MATCHMAKING_QUEUE_KEY, str(member))

        room = Room(
            code=await RoomService._generate_unique_room_code(db),
            host_id=queued_user_ids[0],
            room_kind="random",
            status="matchmaking_lobby",
            max_players=10,
            winning_score=8,
            round_timer_seconds=90,
            card_pool_mode="default_only",
            matchmaking_fill_expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10),
        )
        db.add(room)
        await db.flush()

        for player_id in queued_user_ids:
            await RoomService._add_player_to_room(db, room, player_id)

        await db.flush()
        return int(await redis_client.zcard(MATCHMAKING_QUEUE_KEY)), room.id, True

    @staticmethod
    async def leave_matchmaking_queue(redis_client, user_id: UUID) -> bool:
        """Remove player from matchmaking queue."""
        removed = await redis_client.zrem(MATCHMAKING_QUEUE_KEY, str(user_id))
        return bool(removed)

    @staticmethod
    async def _find_open_matchmaking_room(db: AsyncSession) -> Room | None:
        """Find an existing matchmaking lobby that can accept more players."""
        now = datetime.now(UTC).replace(tzinfo=None)
        result = await db.execute(
            select(Room)
            .where(
                Room.room_kind == "random",
                Room.status == "matchmaking_lobby",
                Room.matchmaking_fill_expires_at.is_not(None),
                Room.matchmaking_fill_expires_at > now,
            )
            .order_by(Room.matchmaking_fill_expires_at.asc())
        )
        rooms = result.scalars().all()

        for room in rooms:
            players = await RoomService._room_player_count(db, room.id)
            if players < room.max_players:
                return room

        return None

    @staticmethod
    async def _add_player_to_room(db: AsyncSession, room: Room, user_id: UUID) -> None:
        """Insert player membership in room if not already present."""
        existing = await db.execute(
            select(RoomPlayer).where(
                RoomPlayer.room_id == room.id,
                RoomPlayer.player_id == user_id,
            )
        )
        existing_member = existing.scalar_one_or_none()
        if existing_member is not None:
            if not existing_member.is_connected:
                existing_member.is_connected = True
            await db.flush()
            return

        db.add(
            RoomPlayer(
                room_id=room.id,
                player_id=user_id,
                join_order=await RoomService._next_join_order(db, room.id),
                score=0,
                is_connected=True,
            )
        )
        await db.flush()

    @staticmethod
    async def get_matchmaking_state(db: AsyncSession, room_id: UUID) -> dict | None:
        """Return matchmaking state including expiry and player count for a random lobby."""
        room_result = await db.execute(select(Room).where(Room.id == room_id))
        room = room_result.scalar_one_or_none()
        if room is None or room.status not in ("matchmaking_lobby", "in_progress"):
            return None

        player_count = await RoomService._room_player_count(db, room.id)
        now = datetime.now(UTC).replace(tzinfo=None)

        return {
            "room_id": room.id,
            "status": room.status,
            "player_count": player_count,
            "max_players": room.max_players,
            "fill_expires_at": room.matchmaking_fill_expires_at,
            "seconds_remaining": (
                int((room.matchmaking_fill_expires_at - now).total_seconds())
                if room.matchmaking_fill_expires_at and room.matchmaking_fill_expires_at > now
                else None
            ),
            "is_locked": room.status == "in_progress",
        }

    @staticmethod
    async def process_matchmaking_tick(db: AsyncSession) -> list[dict]:
        """Update matchmaking countdown state and lock rooms when ready. Return state changes."""
        now = datetime.now(UTC).replace(tzinfo=None)
        changes = []

        result = await db.execute(
            select(Room).where(
                Room.room_kind == "random",
                Room.status == "matchmaking_lobby",
            )
        )
        rooms = result.scalars().all()

        for room in rooms:
            player_count = await RoomService._room_player_count(db, room.id)

            # Cancel countdown if lobby drops below matchmaking threshold.
            if player_count < 3 and room.matchmaking_fill_expires_at is not None:
                room.matchmaking_fill_expires_at = None
                changes.append(
                    {
                        "room_id": room.id,
                        "event": "matchmaking.countdown_canceled",
                        "reason": "player_count_below_minimum",
                        "player_count": player_count,
                    }
                )
                continue

            # Start countdown once lobby has enough players.
            if player_count >= 3 and room.matchmaking_fill_expires_at is None:
                room.matchmaking_fill_expires_at = now + timedelta(seconds=10)
                changes.append(
                    {
                        "room_id": room.id,
                        "event": "matchmaking.countdown_started",
                        "expires_at": room.matchmaking_fill_expires_at,
                        "seconds_remaining": 10,
                        "player_count": player_count,
                    }
                )
                continue

            # Check if room is full or countdown expired.
            if room.matchmaking_fill_expires_at is not None:
                # Room is full — lock immediately.
                if player_count >= room.max_players:
                    room.status = "in_progress"
                    room.matchmaking_fill_expires_at = None
                    changes.append(
                        {
                            "room_id": room.id,
                            "event": "matchmaking.locked",
                            "reason": "max_players_reached",
                            "player_count": player_count,
                        }
                    )
                    continue

                # Countdown expired — lock and start with 3-9 players.
                if room.matchmaking_fill_expires_at <= now:
                    room.status = "in_progress"
                    room.matchmaking_fill_expires_at = None
                    changes.append(
                        {
                            "room_id": room.id,
                            "event": "matchmaking.locked",
                            "reason": "timer_expired",
                            "player_count": player_count,
                        }
                    )
                    continue

                # Countdown still running — emit reset if a new player joined.
                # (Detected by checking if we're within 3 seconds of expiry and had room for another player.)
                # For now, just continue.

        if changes:
            await db.flush()

        return changes

    @staticmethod
    async def start_reconnect_window(redis_client, room_id: UUID, player_id: UUID) -> dict:
        """Start the reconnect window for a disconnected player. Return event payload."""
        key = RECONNECT_WINDOW_KEY.format(room_id=room_id, player_id=player_id)
        now = datetime.now(UTC).replace(tzinfo=None)
        expires_at = now + timedelta(seconds=RECONNECT_WINDOW_TTL)

        await redis_client.setex(
            key, RECONNECT_WINDOW_TTL + RECONNECT_WINDOW_KEY_GRACE_SECONDS, "1"
        )

        return {
            "player_id": str(player_id),
            "expires_at": expires_at,
            "seconds_remaining": RECONNECT_WINDOW_TTL,
        }

    @staticmethod
    async def is_player_in_reconnect_window(redis_client, room_id: UUID, player_id: UUID) -> bool:
        """Check if player is within reconnect window."""
        key = RECONNECT_WINDOW_KEY.format(room_id=room_id, player_id=player_id)
        exists = await redis_client.exists(key)
        return bool(exists)

    @staticmethod
    async def clear_reconnect_window(redis_client, room_id: UUID, player_id: UUID) -> None:
        """Clear reconnect window for a player."""
        key = RECONNECT_WINDOW_KEY.format(room_id=room_id, player_id=player_id)
        await redis_client.delete(key)
