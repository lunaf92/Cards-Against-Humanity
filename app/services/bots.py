"""Bot seats: the host adds or removes server-played bots in a private lobby.

A bot is an ordinary room member backed by a ``User`` with ``is_bot`` set. It
never logs in and never opens a socket; once the game starts, the game runtime
plays its seat through ``GameRules.bot_move`` (see app/core/game/runtime.py).

Bot accounts are shared between rooms, one per name, and created the first
time a name is needed.
"""
from __future__ import annotations

import re
import secrets
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models import Room, RoomPlayer, User
from app.schemas.user import BOT_USERNAME_PREFIX
from app.services.rooms import RoomGameError, RoomService

# Names Federico picked (2026-12). Each fits users.display_name (24 chars).
BOT_NAMES = (
    "Botbert",
    "Bot Dylan",
    "Botticelli",
    "Robottom",
    "Clanky McClankface",
    "Toaster Steve",
    "Byte Me",
    "Gary 9000",
    "Sir Beeps-a-Lot",
    "Rustin Bieber-bot",
    "Captain Glitch",
    "Unit 69",
    "Microwave Dave",
    "The Roomba Who Loved Me",
    "Beep Boop Betty",
)


def bot_username(name: str) -> str:
    """The reserved login for a bot name, e.g. ``__bot__sir_beeps_a_lot``."""
    return BOT_USERNAME_PREFIX + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


async def _bot_user(db: AsyncSession, name: str) -> User:
    """Find the shared account for a bot name, creating it the first time."""
    username = bot_username(name)
    user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
    if user is None:
        # A random password nobody knows; login refuses bots anyway.
        user = User(
            username=username,
            display_name=name,
            password_hash=hash_password(secrets.token_urlsafe(24)),
            is_bot=True,
        )
        db.add(user)
        await db.flush()
    return user


async def _locked_lobby(db: AsyncSession, room_id: UUID, host_id: UUID, event: str) -> Room:
    """The room, locked, if the caller is its host and it is a private room still in the lobby."""
    room = (
        await db.execute(select(Room).where(Room.id == room_id).with_for_update())
    ).scalar_one_or_none()
    if room is None:
        raise RoomGameError("ROOM_NOT_FOUND", "Room not found")
    if room.host_id != host_id:
        raise RoomGameError("NOT_HOST", "Only the host can add or remove bots", {"event": event})
    if room.room_kind != "private" or room.status != "lobby":
        raise RoomGameError(
            "STATE_CONFLICT", "Bots can only be changed in a private room's lobby",
            {"event": event, "room_status": room.status},
        )
    return room


async def add_bot(db: AsyncSession, room_id: UUID, host_id: UUID) -> dict:
    """Seat a new bot, with a name nobody in the room has. Returns its player snapshot."""
    room = await _locked_lobby(db, room_id, host_id, "lobby.add_bot")
    players = await RoomService.list_room_players(db, room_id)
    if len(players) >= room.max_players:
        raise RoomGameError("ROOM_FULL", "The room is full", {"event": "lobby.add_bot"})
    taken = {p["display_name"] for p in players}
    free = [name for name in BOT_NAMES if name not in taken]
    if not free:
        raise RoomGameError("NO_BOTS_LEFT", "Every bot is already in this room", {"event": "lobby.add_bot"})
    user = await _bot_user(db, secrets.choice(free))
    db.add(
        RoomPlayer(
            room_id=room_id,
            player_id=user.id,
            join_order=await RoomService._next_join_order(db, room_id),
            score=0,
            is_connected=True,  # Always "here": the server plays it.
        )
    )
    await db.flush()
    return await RoomService.get_room_player_snapshot(db, room_id, user.id)


async def remove_bot(db: AsyncSession, room_id: UUID, host_id: UUID, bot_id: UUID | None) -> UUID:
    """Take a bot out of the lobby. Only bots can be removed this way."""
    await _locked_lobby(db, room_id, host_id, "lobby.remove_bot")
    row = None
    if bot_id is not None:
        row = (
            await db.execute(
                select(RoomPlayer)
                .join(User, User.id == RoomPlayer.player_id)
                .where(RoomPlayer.room_id == room_id, RoomPlayer.player_id == bot_id, User.is_bot.is_(True))
            )
        ).scalar_one_or_none()
    if row is None:
        raise RoomGameError("NOT_A_BOT", "That player is not a bot in this room", {"event": "lobby.remove_bot"})
    await db.delete(row)
    await db.flush()
    return bot_id
