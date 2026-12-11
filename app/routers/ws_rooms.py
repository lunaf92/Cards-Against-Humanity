"""Room WebSocket router for real-time lobby and game events."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from uuid import UUID

import redis.asyncio as redis
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.config import settings
from app.core.security import decode_token
from app.models import Room, User
from app.schemas.ws import WSEvent
from app.services.auth import AuthService
from app.services.bots import add_bot, remove_bot
from app.services.decks import DeckService
from app.core.game import game_runtime
from app.services.room_games import game_state_for, player_removed, start_room_game
from app.services.rooms import RECONNECT_WINDOW_TTL, RoomGameError, RoomService
from app.services.ws_connection_manager import connection_manager

router = APIRouter(tags=["ws"])
logger = logging.getLogger(__name__)

# NOTE: this task registry is process-local, like game timers (app.core.game.timers):
# timers and reconnect windows only
# work while the app runs as a single process (see
# docs/known-risks-and-technical-debt.md §1).
_reconnect_timeout_tasks: dict[tuple[UUID, UUID], asyncio.Task] = {}


def _cancel_reconnect_timeout_task(room_id: UUID, player_id: UUID) -> None:
    """Cancel scheduled reconnect timeout task for a player if present."""
    task = _reconnect_timeout_tasks.pop((room_id, player_id), None)
    if task is not None and not task.done():
        task.cancel()


def _schedule_reconnect_timeout_task(room_id: UUID, player_id: UUID) -> None:
    """Schedule reconnect timeout handling for a disconnected player."""
    _cancel_reconnect_timeout_task(room_id, player_id)
    _reconnect_timeout_tasks[(room_id, player_id)] = asyncio.create_task(
        _run_reconnect_timeout(room_id, player_id)
    )


async def _run_reconnect_timeout(room_id: UUID, player_id: UUID) -> None:
    """Remove a player who is still disconnected when the reconnect window expires."""
    try:
        await asyncio.sleep(RECONNECT_WINDOW_TTL)
        redis_client = redis.from_url(settings.REDIS_URL)
        try:
            # A live socket always wins; the Redis marker covers the case where
            # the window was cleared by a reconnect this task did not observe.
            still_disconnected = not connection_manager.has_user_connections(
                room_id, player_id
            ) and await RoomService.is_player_in_reconnect_window(
                redis_client,
                room_id,
                player_id,
            )
            if not still_disconnected:
                return

            await RoomService.clear_reconnect_window(redis_client, room_id, player_id)

            async with database.async_session() as db:
                timeout_outcome = await RoomService.remove_player(db, room_id, player_id)
                await db.commit()

            await connection_manager.broadcast_event(
                room_id,
                WSEvent(
                    event="player.removed_timeout",
                    room_id=room_id,
                    payload={
                        "player_id": str(player_id),
                        "reason": "reconnect_timeout",
                    },
                ).model_dump(mode="json"),
            )

            host_changed = timeout_outcome.get("host_changed")
            if host_changed is not None:
                await connection_manager.broadcast_event(
                    room_id,
                    WSEvent(
                        event="room.host_changed",
                        room_id=room_id,
                        payload={
                            "previous_host_id": str(host_changed["previous_host_id"]),
                            "new_host_id": str(host_changed["new_host_id"]),
                        },
                    ).model_dump(mode="json"),
                )

            # The last person left, so their bots were taken out too.
            for bot_id in timeout_outcome.get("removed_bots") or []:
                await connection_manager.broadcast_event(
                    room_id,
                    WSEvent(
                        event="room.player_removed",
                        room_id=room_id,
                        payload={"player_id": str(bot_id), "reason": "no_people_left"},
                    ).model_dump(mode="json"),
                )

            if timeout_outcome.get("room_status") == "in_progress":
                # The game's rules decide what the departure means (skip a turn, end...).
                await player_removed(room_id, player_id)
                for bot_id in timeout_outcome.get("removed_bots") or []:
                    await player_removed(room_id, bot_id)
        finally:
            await redis_client.aclose()
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception("reconnect timeout failed for room %s player %s", room_id, player_id)
    finally:
        if _reconnect_timeout_tasks.get((room_id, player_id)) is asyncio.current_task():
            _reconnect_timeout_tasks.pop((room_id, player_id), None)


async def _send_error(websocket: WebSocket, room_id: UUID, code: str, message: str, details: dict | None = None):
    """Emit protocol error event prior to close when possible."""
    event = WSEvent(
        event="error",
        room_id=room_id,
        payload={
            "code": code,
            "message": message,
            "details": details or {},
        },
    )
    await websocket.accept()
    await websocket.send_json(event.model_dump(mode="json"))


def _safe_uuid(value: str | None) -> UUID | None:
    """Parse UUID values safely; anything that is not a UUID string yields None."""
    if not isinstance(value, str):
        return None

    try:
        return UUID(value)
    except ValueError:
        return None


async def _resolve_current_user(db: AsyncSession, token: str | None) -> User | None:
    """Resolve authenticated websocket user from JWT query token."""
    if not token:
        return None

    payload = decode_token(token)
    if not payload:
        return None

    if payload.get("type") != "access":
        return None

    user_id = payload.get("sub")
    if not user_id:
        return None

    try:
        user_uuid = UUID(user_id)
    except (TypeError, ValueError):
        return None

    is_revoked = await AuthService.is_token_revoked(db, token)
    if is_revoked:
        return None

    result = await db.execute(select(User).where(User.id == user_uuid))
    return result.scalar_one_or_none()


async def _build_room_state_payload(
    db: AsyncSession,
    room_id: UUID,
    redis_client,
    current_user_id: UUID,
) -> dict:
    """Build full room snapshot payload for initial sync and reconnect sync."""
    room_result = await db.execute(select(Room).where(Room.id == room_id))
    room_obj = room_result.scalar_one()

    players = await RoomService.list_room_players(db, room_id)
    # The player's own game.state payload (None before the first game starts).
    game = await game_state_for(room_id, current_user_id)
    return {
        "room": {
            "id": str(room_obj.id),
            "code": room_obj.code,
            "room_kind": room_obj.room_kind,
            "status": room_obj.status,
            "host_id": str(room_obj.host_id) if room_obj.host_id else None,
            "max_players": room_obj.max_players,
            "winning_score": room_obj.winning_score,
            "round_timer_seconds": room_obj.round_timer_seconds,
            "decks": [
                {**deck, "id": str(deck["id"]), "owner_id": str(deck["owner_id"]) if deck["owner_id"] else None}
                for deck in await DeckService.room_decks(db, room_id)
            ],
            "matchmaking_fill_expires_at": room_obj.matchmaking_fill_expires_at,
        },
        "players": players,
        "game": game,
    }


async def _send_protocol_error(
    websocket: WebSocket,
    room_id: UUID,
    code: str,
    message: str,
    correlation_id: UUID | None,
    details: dict | None = None,
) -> None:
    """Send protocol error event on an already-open websocket channel."""
    error_event = WSEvent(
        event="error",
        room_id=room_id,
        correlation_id=correlation_id,
        payload={
            "code": code,
            "message": message,
            "details": details or {},
        },
    )
    await websocket.send_json(error_event.model_dump(mode="json"))


async def _handle_start_game(
    websocket: WebSocket,
    room_id: UUID,
    current_user_id: UUID,
    correlation_id: UUID | None,
) -> None:
    """Host starts the room's game; the game itself then sends game.state to everyone."""
    try:
        outcome = await start_room_game(room_id, current_user_id)
    except RoomGameError as exc:
        await _send_protocol_error(
            websocket, room_id, exc.code, exc.message, correlation_id, exc.details
        )
        return

    if outcome["was_matchmaking"]:
        await connection_manager.broadcast_event(
            room_id,
            WSEvent(
                event="matchmaking.locked",
                room_id=room_id,
                payload={"reason": "host_started", "player_count": outcome["player_count"]},
            ).model_dump(mode="json"),
        )


async def _handle_game_command(
    websocket: WebSocket,
    room_id: UUID,
    current_user_id: UUID,
    correlation_id: UUID | None,
    payload: dict,
) -> None:
    """Pass a player's move to the room's game. Refusals go back to that player."""
    command = payload.get("command")
    if not isinstance(command, str) or not command:
        await _send_protocol_error(
            websocket, room_id, "INVALID_PAYLOAD", "command is required", correlation_id
        )
        return
    args = payload.get("payload") or {}
    if not isinstance(args, dict):
        await _send_protocol_error(
            websocket, room_id, "INVALID_PAYLOAD", "payload must be an object", correlation_id
        )
        return
    await game_runtime.command(room_id, str(current_user_id), command, args, correlation_id)


async def _handle_bot_change(
    event_name: str,
    websocket: WebSocket,
    room_id: UUID,
    current_user_id: UUID,
    correlation_id: UUID | None,
    payload: dict,
) -> None:
    """Host adds or removes a server-played bot in the lobby; everyone hears about it."""
    try:
        async with database.async_session() as db:
            if event_name == "lobby.add_bot":
                player = await add_bot(db, room_id, current_user_id)
            else:
                bot_id = await remove_bot(db, room_id, current_user_id, _safe_uuid(payload.get("player_id")))
            await db.commit()
    except RoomGameError as exc:
        await _send_protocol_error(websocket, room_id, exc.code, exc.message, correlation_id, exc.details)
        return

    if event_name == "lobby.add_bot":
        event = WSEvent(
            event="room.player_joined", room_id=room_id, correlation_id=correlation_id,
            payload={"player": player},
        )
    else:
        event = WSEvent(
            event="room.player_removed", room_id=room_id, correlation_id=correlation_id,
            payload={"player_id": str(bot_id), "reason": "bot_removed"},
        )
    await connection_manager.broadcast_event(room_id, event.model_dump(mode="json"))


_GAME_COMMAND_HANDLERS = ("lobby.start_game", "game.command", "lobby.add_bot", "lobby.remove_bot")

# Quick reactions: a fixed menu (no free text, so nothing to moderate), relayed and never stored.
REACTION_IDS = frozenset(
    {
        "laugh", "fire", "grimace", "sick", "clap", "facepalm",
        "nice_one", "oh_no", "hurry_up", "oh_come_on", "regret_nothing", "gg",
    }
)
REACTION_COOLDOWN_SECONDS = 2.0
# Last reaction time per (room, player); process-local like the rest of the socket state.
_last_reaction_at: dict[tuple[UUID, UUID], float] = {}


async def _handle_reaction(
    websocket: WebSocket,
    room_id: UUID,
    current_user_id: UUID,
    correlation_id: UUID | None,
    payload: dict,
) -> None:
    """Validate a quick reaction, apply the per-player cooldown, and broadcast it to the room."""
    reaction_id = payload.get("reaction_id")
    if not isinstance(reaction_id, str) or reaction_id not in REACTION_IDS:
        await _send_protocol_error(
            websocket, room_id, "INVALID_PAYLOAD", "Unknown reaction", correlation_id,
            {"event": "room.reaction"},
        )
        return
    now = asyncio.get_running_loop().time()
    key = (room_id, current_user_id)
    last = _last_reaction_at.get(key)
    if last is not None and now - last < REACTION_COOLDOWN_SECONDS:
        await _send_protocol_error(
            websocket, room_id, "RATE_LIMITED", "Too many reactions, slow down", correlation_id,
            {"event": "room.reaction", "retry_after": round(REACTION_COOLDOWN_SECONDS - (now - last), 2)},
        )
        return
    _last_reaction_at[key] = now
    await connection_manager.broadcast_event(
        room_id,
        WSEvent(
            event="room.reaction",
            room_id=room_id,
            correlation_id=correlation_id,
            payload={"player_id": str(current_user_id), "reaction_id": reaction_id},
        ).model_dump(mode="json"),
    )



async def _dispatch_game_command(
    event_name: str,
    websocket: WebSocket,
    room_id: UUID,
    current_user_id: UUID,
    correlation_id: UUID | None,
    payload: dict,
) -> None:
    """Route one state-changing client command to its handler."""
    if event_name == "lobby.start_game":
        await _handle_start_game(websocket, room_id, current_user_id, correlation_id)
    elif event_name == "game.command":
        await _handle_game_command(websocket, room_id, current_user_id, correlation_id, payload)
    elif event_name in ("lobby.add_bot", "lobby.remove_bot"):
        await _handle_bot_change(event_name, websocket, room_id, current_user_id, correlation_id, payload)


@router.websocket("/ws/rooms/{room_id}")
async def ws_room_channel(websocket: WebSocket, room_id: UUID):
    """Handle authenticated room channel session and baseline protocol commands.

    Database sessions are opened per operation instead of per connection so idle
    sockets do not pin connection-pool slots or hold transactions open.
    """
    connected_user_id: UUID | None = None
    redis_client = redis.from_url(settings.REDIS_URL)

    try:
        token = websocket.query_params.get("token")
        async with database.async_session() as db:
            user = await _resolve_current_user(db, token)
            if user is None:
                await _send_error(websocket, room_id, "UNAUTHORIZED", "Invalid or expired token")
                await websocket.close(code=4401)
                return
            authenticated_user_id = user.id

            try:
                room = await RoomService.get_room_for_member(db, room_id, authenticated_user_id)
            except HTTPException as exc:
                if exc.status_code == 404:
                    await _send_error(websocket, room_id, "ROOM_NOT_FOUND", "Room not found")
                    await websocket.close(code=4404)
                    return

                await _send_error(websocket, room_id, "FORBIDDEN", "Not a room member")
                await websocket.close(code=4403)
                return

            room_kind = room.room_kind
            room_status = room.status

        had_existing_socket = connection_manager.has_user_connections(room_id, authenticated_user_id)
        await connection_manager.connect(room_id, authenticated_user_id, websocket)
        connected_user_id = authenticated_user_id

        player_joined_payload: dict | None = None
        if not had_existing_socket:
            async with database.async_session() as db:
                player_joined_payload = await RoomService.mark_player_connection_state(
                    db,
                    room_id,
                    authenticated_user_id,
                    is_connected=True,
                )
                await db.commit()

            was_in_reconnect_window = await RoomService.is_player_in_reconnect_window(
                redis_client,
                room_id,
                authenticated_user_id,
            )
            # Always cancel: the removal task must never fire for a connected player.
            _cancel_reconnect_timeout_task(room_id, authenticated_user_id)
            if was_in_reconnect_window:
                await RoomService.clear_reconnect_window(redis_client, room_id, authenticated_user_id)
                await connection_manager.broadcast_event(
                    room_id,
                    WSEvent(
                        event="player.reconnected",
                        room_id=room_id,
                        payload={"player_id": str(authenticated_user_id)},
                    ).model_dump(mode="json"),
                )

        connected_event = WSEvent(
            event="room.connected",
            room_id=room_id,
            payload={
                "user_id": str(authenticated_user_id),
                "room_status": room_status,
            },
        )
        await websocket.send_json(connected_event.model_dump(mode="json"))

        async with database.async_session() as db:
            sync_payload = await _build_room_state_payload(
                db,
                room_id,
                redis_client,
                authenticated_user_id,
            )
        sync_event = WSEvent(event="room.state_sync", room_id=room_id, payload=sync_payload)
        await websocket.send_json(sync_event.model_dump(mode="json"))

        if player_joined_payload is not None and connection_manager.has_other_connected_users(room_id, authenticated_user_id):
            await connection_manager.broadcast_event(
                room_id,
                WSEvent(
                    event="room.player_joined",
                    room_id=room_id,
                    payload={"player": player_joined_payload},
                ).model_dump(mode="json"),
            )

        if room_kind == "random" and room_status == "matchmaking_lobby":
            async with database.async_session() as db:
                player_count = await RoomService._room_player_count(db, room_id)
                countdown_state = await RoomService.get_matchmaking_state(db, room_id)

            await connection_manager.broadcast_event(
                room_id,
                WSEvent(
                    event="matchmaking.match_found",
                    room_id=room_id,
                    payload={
                        "room_id": str(room_id),
                        "player_count": player_count,
                    },
                ).model_dump(mode="json"),
            )

            if countdown_state and countdown_state["fill_expires_at"] is not None:
                await connection_manager.broadcast_event(
                    room_id,
                    WSEvent(
                        event="matchmaking.countdown_started",
                        room_id=room_id,
                        payload={
                            "expires_at": countdown_state["fill_expires_at"],
                            "seconds_remaining": max(0, countdown_state["seconds_remaining"] or 0),
                            "player_count": countdown_state["player_count"],
                        },
                    ).model_dump(mode="json"),
                )

        while True:
            try:
                incoming = await websocket.receive_json()
            except (ValueError, KeyError):
                # Non-JSON or binary frame: report it instead of dropping the socket.
                await _send_protocol_error(
                    websocket, room_id, "INVALID_PAYLOAD", "Message must be a JSON object", None
                )
                continue

            if not isinstance(incoming, dict) or not isinstance(incoming.get("payload", {}), dict):
                await _send_protocol_error(
                    websocket,
                    room_id,
                    "INVALID_PAYLOAD",
                    "Message must be a JSON object with an object payload",
                    None,
                )
                continue

            event_name = incoming.get("event")
            correlation_id = _safe_uuid(incoming.get("correlation_id"))

            if event_name in _GAME_COMMAND_HANDLERS:
                # A failing command must not tear down the player's connection.
                try:
                    await _dispatch_game_command(
                        event_name,
                        websocket,
                        room_id,
                        authenticated_user_id,
                        correlation_id,
                        incoming.get("payload", {}),
                    )
                except (WebSocketDisconnect, asyncio.CancelledError):
                    raise
                except Exception:
                    logger.exception("command %s failed in room %s", event_name, room_id)
                    await _send_protocol_error(
                        websocket,
                        room_id,
                        "INTERNAL_ERROR",
                        "Command failed, request room.state_sync to resynchronize",
                        correlation_id,
                        {"event": event_name},
                    )
                continue

            if event_name == "room.reaction":
                await _handle_reaction(
                    websocket, room_id, authenticated_user_id, correlation_id,
                    incoming.get("payload", {}),
                )
                continue

            if event_name == "client.ping":
                pong_event = WSEvent(
                    event="server.pong",
                    room_id=room_id,
                    correlation_id=correlation_id,
                    payload={
                        "sent_at": incoming.get("payload", {}).get("sent_at"),
                        "received_at": datetime.now(UTC),
                    },
                )
                await websocket.send_json(pong_event.model_dump(mode="json"))
                continue

            if event_name == "room.state_sync.request":
                async with database.async_session() as db:
                    sync_payload = await _build_room_state_payload(
                        db,
                        room_id,
                        redis_client,
                        authenticated_user_id,
                    )
                sync_event = WSEvent(
                    event="room.state_sync",
                    room_id=room_id,
                    correlation_id=correlation_id,
                    payload=sync_payload,
                )
                await websocket.send_json(sync_event.model_dump(mode="json"))
                continue

            error_event = WSEvent(
                event="error",
                room_id=room_id,
                correlation_id=correlation_id,
                payload={
                    "code": "INVALID_EVENT",
                    "message": "Unsupported event",
                    "details": {"event": event_name},
                },
            )
            await websocket.send_json(error_event.model_dump(mode="json"))

    except WebSocketDisconnect:
        pass
    except RuntimeError as exc:
        # Starlette raises RuntimeError when sending on a socket that already closed.
        logger.warning("websocket for room %s closed mid-send: %s", room_id, exc)
    finally:
        if connected_user_id is not None:
            disconnected_user = connection_manager.disconnect(room_id, connected_user_id, websocket)
            if disconnected_user:
                async with database.async_session() as db:
                    disconnect_outcome = await RoomService.handle_lobby_disconnect(
                        db,
                        room_id,
                        connected_user_id,
                    )
                    await db.commit()

                room_status = disconnect_outcome.get("room_status")

                # No reconnect window once a game is over (or the room is gone).
                if room_status in ("lobby", "matchmaking_lobby", "in_progress"):
                    reconnect_payload = await RoomService.start_reconnect_window(
                        redis_client, room_id, connected_user_id
                    )
                    _schedule_reconnect_timeout_task(room_id, connected_user_id)
                    await connection_manager.broadcast_event(
                        room_id,
                        WSEvent(
                            event="player.reconnect_window_started",
                            room_id=room_id,
                            payload=reconnect_payload,
                        ).model_dump(mode="json"),
                    )

                if room_status in ("lobby", "matchmaking_lobby"):
                    await connection_manager.broadcast_event(
                        room_id,
                        WSEvent(
                            event="room.player_left",
                            room_id=room_id,
                            payload={
                                "player_id": str(connected_user_id),
                                "reason": "disconnect",
                            },
                        ).model_dump(mode="json"),
                    )

                    host_changed = disconnect_outcome.get("host_changed")
                    if host_changed is not None:
                        await connection_manager.broadcast_event(
                            room_id,
                            WSEvent(
                                event="room.host_changed",
                                room_id=room_id,
                                payload={
                                    "previous_host_id": str(host_changed["previous_host_id"]),
                                    "new_host_id": str(host_changed["new_host_id"]),
                                },
                            ).model_dump(mode="json"),
                        )

        await redis_client.aclose()
