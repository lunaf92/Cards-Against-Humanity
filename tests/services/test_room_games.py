"""Rooms running a game through the framework runtime (CAH, today)."""
import asyncio
from uuid import uuid4

import pytest

from app.core.game import TimerScheduler, game_runtime
from app.models import Card, Deck, GameState, Room, RoomPlayer
from app.routers import ws_rooms as ws_rooms_router
from app.services.decks import DeckService
from app.services.room_games import start_room_game
from app.services.rooms import RoomGameError, RoomService
from tests.core.test_game_runtime import RecordingSender
from tests.endpoints.test_ws_rooms import _FakeRedisClient
from tests.services.test_rooms_gameplay import _create_users


@pytest.fixture
def sender(monkeypatch):
    recorder = RecordingSender()
    monkeypatch.setattr(game_runtime, "sender", recorder)
    monkeypatch.setattr(game_runtime, "scheduler", TimerScheduler())
    return recorder


async def _room(test_db, *, players=3, pick=1, white=60, status="lobby", kind="private",
                winning_score=3):
    async with test_db() as session:
        users = await _create_users(session, players, uuid4().hex[:6])
        room = Room(code=uuid4().hex[:6].upper(), host_id=users[0].id, room_kind=kind, status=status,
                    max_players=8, winning_score=winning_score, round_timer_seconds=90,
                    card_pool_mode="default_only")
        session.add(room)
        await session.flush()
        for index, user in enumerate(users, start=1):
            session.add(RoomPlayer(room_id=room.id, player_id=user.id, join_order=index, score=0))
        session.add_all(Card(type="black", text=f"Prompt {i} _", pick=pick, is_default=True)
                        for i in range(3))
        session.add_all(Card(type="white", text=f"White {i}", is_default=True) for i in range(white))
        await session.commit()
        return room.id, [u.id for u in users]


async def _row(test_db, room_id) -> GameState:
    async with test_db() as session:
        return await session.get(GameState, room_id)


async def _room_status(test_db, room_id) -> str:
    async with test_db() as session:
        return (await session.get(Room, room_id)).status


def test_start_seats_players_in_join_order_and_sends_each_their_view(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db)
        outcome = await start_room_game(room_id, users[0])
        row = await _row(test_db, room_id)
        assert outcome == {"player_count": 3, "was_matchmaking": False}
        assert await _room_status(test_db, room_id) == "in_progress"
        assert [p["id"] for p in row.players] == [str(u) for u in users]
        assert row.state["round"]["czar_id"] == str(users[0])
        assert {to for to, m in sender.messages if m["event"] == "game.state"} == {str(u) for u in users}

    asyncio.run(_run())


def test_start_checks_host_status_and_player_count(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db)
        with pytest.raises(RoomGameError) as err:
            await start_room_game(room_id, users[1])
        assert err.value.code == "NOT_HOST"

        small_room, small_users = await _room(test_db, players=2)
        with pytest.raises(RoomGameError) as err:
            await start_room_game(small_room, small_users[0])
        assert err.value.details == {"player_count": 2}

        await start_room_game(room_id, users[0])
        with pytest.raises(RoomGameError) as err:
            await start_room_game(room_id, users[0])
        assert err.value.code == "STATE_CONFLICT"

    asyncio.run(_run())


def test_worker_locked_matchmaking_room_can_still_start(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db, status="in_progress", kind="random")
        await start_room_game(room_id, users[0])
        assert (await _row(test_db, room_id)).status == "active"

    asyncio.run(_run())


def test_start_refused_by_the_rules_puts_the_room_back(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db, white=12)
        with pytest.raises(RoomGameError) as err:
            await start_room_game(room_id, users[0])
        assert err.value.details["white_required"] == 30
        assert await _room_status(test_db, room_id) == "lobby"
        assert await _row(test_db, room_id) is None

    asyncio.run(_run())


def test_room_deals_only_from_chosen_decks(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db, white=0)
        async with test_db() as session:
            mine = Deck(name="Mine", owner_id=users[0])
            session.add(mine)
            await session.flush()
            session.add(Card(type="black", text="Mine prompt _", pick=1, deck_id=mine.id))
            session.add_all(Card(type="white", text=f"Mine {i}", deck_id=mine.id) for i in range(30))
            room = await session.get(Room, room_id)
            await DeckService.set_room_decks(session, room, [mine.id], users[0])
            await session.commit()
        await start_room_game(room_id, users[0])
        row = await _row(test_db, room_id)
        assert {c["text"] for c in row.state["cards"].values()} >= {"Mine prompt _"}
        assert all(c["text"].startswith("Mine") for c in row.state["cards"].values())

    asyncio.run(_run())


async def _fire(test_db, room_id, name):
    row = await _row(test_db, room_id)
    await game_runtime._fire(room_id, name, row.timers[name]["token"])


def test_submit_timer_plays_the_full_pick_count_for_idle_players(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db, pick=2)
        await start_room_game(room_id, users[0])
        sender.clear()
        await _fire(test_db, room_id, "submit")
        row = await _row(test_db, room_id)
        assert row.state["round"]["phase"] == "judging"
        assert all(len(cards) == 2 for cards in row.state["round"]["submissions"].values())
        assert set(row.timers) == {"judge"}
        assert [m["payload"]["type"] for _, m in sender.messages if m["event"] == "game.event"] == [
            "round.timer_expired", "round.judging"]

    asyncio.run(_run())


def test_judge_timer_picks_a_winner_and_the_game_goes_on(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db)
        await start_room_game(room_id, users[0])
        await _fire(test_db, room_id, "submit")
        await _fire(test_db, room_id, "judge")
        row = await _row(test_db, room_id)
        assert row.state["round"]["number"] == 2
        assert row.state["round"]["czar_id"] == str(users[1])
        assert sum(row.state["scores"].values()) == 1

    asyncio.run(_run())


def test_reconnect_timeout_below_three_players_ends_game_and_finishes_room(test_db, sender, monkeypatch):
    captured = []

    async def _capture(_room_id, payload):
        captured.append(payload)

    redis = _FakeRedisClient()
    monkeypatch.setattr(ws_rooms_router.redis, "from_url", lambda *_a, **_k: redis)
    monkeypatch.setattr(ws_rooms_router.connection_manager, "broadcast_event", _capture)
    # Not asyncio.sleep: patching it globally also stalls the database driver's commits.
    monkeypatch.setattr(ws_rooms_router, "RECONNECT_WINDOW_TTL", 0)

    async def _run():
        room_id, users = await _room(test_db)
        await start_room_game(room_id, users[0])
        await RoomService.start_reconnect_window(redis, room_id, users[2])
        await ws_rooms_router._run_reconnect_timeout(room_id, users[2])
        return room_id, users

    room_id, users = asyncio.run(_run())
    assert [e["event"] for e in captured] == ["player.removed_timeout"]
    [over] = [m for _, m in sender.messages if m["event"] == "game.over"]
    assert over["payload"]["winners"] == []
    assert over["payload"]["summary"]["reason"] == "not_enough_players"
    assert {r["player_id"] for r in over["payload"]["summary"]["scoreboard"]} == {str(users[0]), str(users[1])}
    assert asyncio.run(_room_status(test_db, room_id)) == "finished"


def test_reconnect_timeout_never_removes_a_connected_player(monkeypatch):
    redis = _FakeRedisClient()
    captured = []

    async def _capture(_room_id, payload):
        captured.append(payload)

    async def _immediate_sleep(_seconds):
        return

    monkeypatch.setattr(ws_rooms_router.redis, "from_url", lambda *_a, **_k: redis)
    monkeypatch.setattr(ws_rooms_router.connection_manager, "broadcast_event", _capture)
    monkeypatch.setattr(ws_rooms_router.asyncio, "sleep", _immediate_sleep)
    monkeypatch.setattr(ws_rooms_router.connection_manager, "has_user_connections", lambda *_a: True)
    room_id, player_id = uuid4(), uuid4()

    async def _run():
        await RoomService.start_reconnect_window(redis, room_id, player_id)
        await ws_rooms_router._run_reconnect_timeout(room_id, player_id)

    asyncio.run(_run())
    assert captured == []


def test_restore_rearms_running_game_timers(test_db, sender):
    async def _run():
        room_id, users = await _room(test_db)
        await start_room_game(room_id, users[0])
        game_runtime.scheduler.cancel_room(room_id)
        assert await game_runtime.restore_timers() == 1
        assert game_runtime.scheduler.pending(room_id) == ["submit"]

    asyncio.run(_run())


def test_removing_the_host_hands_the_room_on(test_db):
    async def _run():
        room_id, users = await _room(test_db)
        async with test_db() as session:
            outcome = await RoomService.remove_player(session, room_id, users[0])
            await session.commit()
        assert outcome["host_changed"] == {"previous_host_id": users[0], "new_host_id": users[1]}
        assert outcome["room_status"] == "lobby"
        async with test_db() as session:
            assert (await session.get(Room, room_id)).host_id == users[1]

    asyncio.run(_run())

