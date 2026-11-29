"""Room lifecycle: lobby presence, reconnect windows and joining.

Game rules are tested in tests/games; rooms running a game in tests/services/test_room_games.py.
"""

import asyncio
from uuid import uuid4

from fastapi import HTTPException

from app.models import Card, Room, RoomPlayer, User
from app.schemas.room import RoomCreateRequest, RoomJoinRequest
from app.services.rooms import RECONNECT_WINDOW_TTL, RoomService


async def _create_users(session, total: int, prefix: str) -> list[User]:
    """Create and flush test users for gameplay flows."""
    users = [
        User(
            username=f"{prefix}_user_{idx}",
            email=f"{prefix}_{idx}@example.com",
            password_hash="hash",
        )
        for idx in range(1, total + 1)
    ]
    session.add_all(users)
    await session.flush()
    return users


async def _create_room_with_players(session, users: list[User]) -> Room:
    """Create in-progress-capable room with ordered players."""
    room = Room(
        code="GAME01",
        host_id=users[0].id,
        room_kind="private",
        status="lobby",
        max_players=6,
        winning_score=2,
        round_timer_seconds=90,
        card_pool_mode="default_only",
    )
    session.add(room)
    await session.flush()

    for index, user in enumerate(users, start=1):
        session.add(
            RoomPlayer(
                room_id=room.id,
                player_id=user.id,
                join_order=index,
                score=0,
                is_connected=True,
            )
        )

    await session.flush()
    return room


async def _seed_cards(session, *, black_cards: list[tuple[str, int]], white_total: int) -> None:
    """Seed deterministic black and white cards for gameplay tests."""
    session.add_all(
        [Card(type="black", text=text, pick=pick, is_default=True) for text, pick in black_cards]
    )
    session.add_all(
        [Card(type="white", text=f"White {idx}", is_default=True) for idx in range(1, white_total + 1)]
    )
    await session.flush()


def test_lobby_disconnect_keeps_host_when_nobody_else_is_connected(test_db):
    """A lone host (e.g. refreshing the page) keeps the role instead of orphaning the room."""

    async def _run():
        async with test_db() as session:
            users = await _create_users(session, 2, "lone_host")
            room = await _create_room_with_players(session, users)
            await RoomService.mark_player_connection_state(
                session, room.id, users[1].id, is_connected=False
            )

            outcome = await RoomService.handle_lobby_disconnect(session, room.id, users[0].id)
            assert outcome["host_changed"] is None
            assert room.host_id == users[0].id

            # With a connected guest the role still moves, as before.
            await RoomService.mark_player_connection_state(
                session, room.id, users[1].id, is_connected=True
            )
            outcome = await RoomService.handle_lobby_disconnect(session, room.id, users[0].id)
            assert outcome["host_changed"]["new_host_id"] == users[1].id
            assert room.host_id == users[1].id

    asyncio.run(_run())


def test_reconnect_window_marker_outlives_the_window():
    """The Redis marker must still exist when the in-process timeout task wakes up."""

    class _TtlRecordingRedis:
        def __init__(self):
            self.ttl = None

        async def setex(self, key, seconds, value):
            self.ttl = seconds

    async def _run():
        redis = _TtlRecordingRedis()
        payload = await RoomService.start_reconnect_window(redis, uuid4(), uuid4())
        assert payload["seconds_remaining"] == RECONNECT_WINDOW_TTL
        assert redis.ttl > RECONNECT_WINDOW_TTL

    asyncio.run(_run())


def test_join_private_room_rejects_finished_game(test_db):
    """New players cannot join a room whose game is over; existing members still can."""

    async def _run():
        async with test_db() as session:
            users = await _create_users(session, 2, "join_finished")
            room = await RoomService.create_private_room(
                session, users[0], RoomCreateRequest(password="roompass")
            )
            room.status = "finished"
            await session.flush()
            join = RoomJoinRequest(code=room.code, password="roompass")

            try:
                await RoomService.join_private_room(session, users[1], join)
                assert False, "Expected 409 for finished room"
            except HTTPException as exc:
                assert exc.status_code == 409

            assert (await RoomService.join_private_room(session, users[0], join)).id == room.id

    asyncio.run(_run())
