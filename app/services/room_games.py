"""Glue between rooms and the game framework: start a room's game, and keep the
room in step when a game ends or a player is removed.

Rooms do not choose a game yet, so every room plays ``ROOM_GAME_ID``.
"""
from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

import app.core.database as database
import app.games  # noqa: F401  (registers the games)
from app.core.game import CardInfo, PlayerInfo, RuleError, game_runtime, get_rules
from app.models import Card, GameState, Room, RoomPlayer
from app.services.decks import DeckService
from app.services.rooms import RoomGameError, RoomService

logger = logging.getLogger(__name__)

ROOM_GAME_ID = "cah"


async def _room_has_active_game(db, room_id: UUID) -> bool:
    row = await db.get(GameState, room_id)
    return row is not None and row.status == "active"


async def start_room_game(room_id: UUID, user_id: UUID) -> dict:
    """Host starts the room's game. Raises RoomGameError when it can't start."""
    rules = get_rules(ROOM_GAME_ID)
    async with database.async_session() as db:
        room = (await db.execute(select(Room).where(Room.id == room_id).with_for_update())).scalar_one_or_none()
        if room is None:
            raise RoomGameError("ROOM_NOT_FOUND", "Room not found")
        if room.host_id != user_id:
            raise RoomGameError("NOT_HOST", "Only host can start the game", {"event": "lobby.start_game"})

        # The matchmaking worker locks a random lobby by flipping it to in_progress
        # without dealing; such a room must still be startable.
        locked_matchmaking = (
            room.room_kind == "random"
            and room.status == "in_progress"
            and not await _room_has_active_game(db, room_id)
        )
        if room.status not in ("lobby", "matchmaking_lobby") and not locked_matchmaking:
            raise RoomGameError(
                "STATE_CONFLICT", "Room is not in a startable state", {"room_status": room.status}
            )

        roster = await RoomService.list_room_players(db, room_id)
        if len(roster) < rules.min_players:
            raise RoomGameError(
                "STATE_CONFLICT",
                f"Need at least {rules.min_players} players to start game",
                {"player_count": len(roster)},
            )
        pool = await DeckService.card_filter(db, room_id)
        cards = [
            CardInfo(id=str(card.id), kind=card.type, text=card.text, data={"pick": card.pick})
            for card in (await db.execute(select(Card).where(pool))).scalars()
        ]
        players = [
            PlayerInfo(id=str(p["player_id"]), name=p["display_name"], seat=i, is_bot=p["is_bot"])
            for i, p in enumerate(roster)
        ]
        config = {"winning_score": room.winning_score, "round_timer_seconds": room.round_timer_seconds}
        previous_status = room.status
        was_matchmaking = room.room_kind == "random" and previous_status == "matchmaking_lobby"

        # Claim the room before dealing so a second start is refused.
        room.status = "in_progress"
        await db.execute(update(RoomPlayer).where(RoomPlayer.room_id == room_id).values(score=0))
        await db.commit()

    try:
        await game_runtime.start(room_id, ROOM_GAME_ID, players, config, cards)
    except (RuleError, IntegrityError) as exc:
        async with database.async_session() as db:
            room = await db.get(Room, room_id)
            if room is not None and not await _room_has_active_game(db, room_id):
                room.status = previous_status
                await db.commit()
        if isinstance(exc, RuleError):
            raise RoomGameError(exc.code, exc.message, exc.details) from exc
        raise RoomGameError("STATE_CONFLICT", "The game has already started") from exc

    return {"player_count": len(players), "was_matchmaking": was_matchmaking}


async def on_game_over(room_id: UUID, result: dict) -> None:
    """Finish the room and keep the final scores on the roster."""
    async with database.async_session() as db:
        room = await db.get(Room, room_id)
        if room is None:
            return
        room.status = "finished"
        for item in (result.get("summary") or {}).get("scoreboard") or []:
            await db.execute(
                update(RoomPlayer)
                .where(RoomPlayer.room_id == room_id, RoomPlayer.player_id == UUID(item["player_id"]))
                .values(score=item["score"])
            )
        await db.commit()


async def player_removed(room_id: UUID, player_id: UUID) -> None:
    """A player was removed from the room; let the game react."""
    await game_runtime.player_left(room_id, str(player_id))


async def game_state_for(room_id: UUID, player_id: UUID) -> dict | None:
    """The ``game`` part of a room state sync: the player's own ``game.state`` payload."""
    return await game_runtime.view_for(room_id, str(player_id))


game_runtime.on_game_over.append(on_game_over)
