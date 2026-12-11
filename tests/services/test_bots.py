"""Host-added bots in private lobbies, and bot seats playing a CAH game."""
import asyncio

import pytest
from sqlalchemy import select

from app.core.game import TimerScheduler, game_runtime
from app.models import GameState, Room, RoomPlayer, User
from app.services.auth import AuthService
from app.services.bots import BOT_NAMES, add_bot, bot_username, remove_bot
from app.services.room_games import start_room_game
from app.services.rooms import RoomGameError, RoomService
from tests.core.test_game_runtime import RecordingSender
from tests.services.test_room_games import _room


@pytest.fixture
def sender(monkeypatch):
    recorder = RecordingSender()
    monkeypatch.setattr(game_runtime, "sender", recorder)
    monkeypatch.setattr(game_runtime, "scheduler", TimerScheduler())
    monkeypatch.setattr(game_runtime, "bot_delay", (0.0, 0.0))
    return recorder


async def _add(test_db, room_id, host_id):
    async with test_db() as db:
        player = await add_bot(db, room_id, host_id)
        await db.commit()
        return player


async def _roster(test_db, room_id):
    async with test_db() as db:
        return await RoomService.list_room_players(db, room_id)


def test_host_adds_bots_with_different_funny_names(test_db):
    async def _run():
        room_id, users = await _room(test_db, players=1)
        first = await _add(test_db, room_id, users[0])
        second = await _add(test_db, room_id, users[0])
        assert first["is_bot"] and second["is_bot"] and first["is_connected"]
        assert {first["display_name"], second["display_name"]} <= set(BOT_NAMES)
        assert first["display_name"] != second["display_name"]
        roster = await _roster(test_db, room_id)
        assert [p["is_bot"] for p in roster] == [False, True, True]
        assert [p["join_order"] for p in roster] == [1, 2, 3]

    asyncio.run(_run())


def test_bot_accounts_are_shared_between_rooms_and_cannot_log_in(test_db):
    async def _run():
        rooms = [await _room(test_db, players=1) for _ in range(2)]
        async with test_db() as db:
            (await db.get(Room, rooms[0][0])).max_players = 50
            await db.commit()
        for _ in range(len(BOT_NAMES)):
            await _add(test_db, rooms[0][0], rooms[0][1][0])
        await _add(test_db, rooms[1][0], rooms[1][1][0])
        async with test_db() as db:
            bots = (await db.execute(select(User).where(User.is_bot.is_(True)))).scalars().all()
            assert len(bots) == len(BOT_NAMES)  # The second room reused an existing account.
            assert await AuthService.verify_user_password(db, bot_username(BOT_NAMES[0]), "anything") is None

    asyncio.run(_run())


def test_only_the_host_in_a_private_lobby_with_room_can_add(test_db):
    async def _run():
        room_id, users = await _room(test_db, players=2)
        with pytest.raises(RoomGameError) as err:
            await _add(test_db, room_id, users[1])
        assert err.value.code == "NOT_HOST"

        async with test_db() as db:
            room = await db.get(Room, room_id)
            room.max_players = 3
            await db.commit()
        await _add(test_db, room_id, users[0])
        with pytest.raises(RoomGameError) as err:
            await _add(test_db, room_id, users[0])
        assert err.value.code == "ROOM_FULL"

        random_room, random_users = await _room(test_db, players=1, kind="random",
                                                status="matchmaking_lobby")
        with pytest.raises(RoomGameError) as err:
            await _add(test_db, random_room, random_users[0])
        assert err.value.code == "STATE_CONFLICT"

    asyncio.run(_run())


def test_every_name_used_means_no_more_bots(test_db):
    async def _run():
        room_id, users = await _room(test_db, players=1)
        async with test_db() as db:
            (await db.get(Room, room_id)).max_players = 50
            await db.commit()
        for _ in BOT_NAMES:
            await _add(test_db, room_id, users[0])
        with pytest.raises(RoomGameError) as err:
            await _add(test_db, room_id, users[0])
        assert err.value.code == "NO_BOTS_LEFT"

    asyncio.run(_run())


def test_host_removes_a_bot_but_never_a_person(test_db):
    async def _run():
        room_id, users = await _room(test_db, players=2)
        bot = await _add(test_db, room_id, users[0])
        async with test_db() as db:
            with pytest.raises(RoomGameError) as err:
                await remove_bot(db, room_id, users[0], users[1])
            assert err.value.code == "NOT_A_BOT"
            with pytest.raises(RoomGameError) as err:
                await remove_bot(db, room_id, users[1], bot["player_id"])
            assert err.value.code == "NOT_HOST"
            assert await remove_bot(db, room_id, users[0], bot["player_id"]) == bot["player_id"]
            await db.commit()
        assert [p["player_id"] for p in await _roster(test_db, room_id)] == users

    asyncio.run(_run())


def test_host_role_never_passes_to_a_bot(test_db):
    async def _run():
        room_id, users = await _room(test_db, players=2)
        await _add(test_db, room_id, users[0])
        async with test_db() as db:
            # Move the bot ahead of the second person in join order.
            bot_row = (await db.execute(select(RoomPlayer).where(
                RoomPlayer.room_id == room_id, RoomPlayer.join_order == 3))).scalar_one()
            bot_row.join_order = 0
            (await db.execute(select(RoomPlayer).where(
                RoomPlayer.room_id == room_id, RoomPlayer.player_id == users[1]))).scalar_one().is_connected = False
            await db.commit()
            outcome = await RoomService.handle_lobby_disconnect(db, room_id, users[0])
            await db.commit()
        assert outcome["host_changed"] is None  # Only a bot was online; the host keeps it.

        async with test_db() as db:
            outcome = await RoomService.remove_player(db, room_id, users[0])
            await db.commit()
        assert outcome["host_changed"]["new_host_id"] == users[1]

    asyncio.run(_run())


def test_bots_go_when_the_last_person_is_removed(test_db):
    async def _run():
        room_id, users = await _room(test_db, players=1)
        bot = await _add(test_db, room_id, users[0])
        async with test_db() as db:
            outcome = await RoomService.remove_player(db, room_id, users[0])
            await db.commit()
        assert outcome["removed_bots"] == [bot["player_id"]]
        assert await _roster(test_db, room_id) == []

    asyncio.run(_run())


def test_bots_fill_a_game_and_play_their_turns(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db, players=1)
        bots = [await _add(test_db, room_id, users[0]) for _ in range(2)]
        await start_room_game(room_id, users[0])  # One person plus two bots is enough.
        for _ in range(50):
            async with test_db() as db:
                row = await db.get(GameState, room_id)
            if row.state["round"]["phase"] == "judging":
                break
            await asyncio.sleep(0.02)
        # The person is the first judge; both bots played without anyone asking.
        assert row.state["round"]["czar_id"] == str(users[0])
        assert set(row.state["round"]["submissions"]) == {str(b["player_id"]) for b in bots}
        assert [p["is_bot"] for p in row.players] == [False, True, True]
        assert {to for to, m in sender.messages if m["event"] == "game.state"} == {str(users[0])}
        game_runtime.scheduler.cancel_room(room_id)

    asyncio.run(_run())
