"""Framework core: the runtime drives any registered game through its rules."""
import asyncio
import random
import uuid

import pytest
from sqlalchemy import select

from app.core.game import (
    CardInfo,
    GameRuntime,
    PlayerInfo,
    RuleError,
    SetupContext,
    TimerScheduler,
    TurnContext,
    register,
    unregister,
)
from app.models import GameState
from tests.core.toy_game import HighCard


class RecordingSender:
    def __init__(self):
        self.messages = []  # (to, message); to is "all" or a player id

    async def broadcast(self, room_id, message):
        self.messages.append(("all", message))

    async def send(self, room_id, player_id, message):
        self.messages.append((player_id, message))

    def of(self, event, to=None):
        return [m for t, m in self.messages if m["event"] == event and (to is None or t == to)]

    def events(self, kind):
        return [m["payload"]["data"] for _, m in self.messages
                if m["event"] == "game.event" and m["payload"]["type"] == kind]

    def clear(self):
        self.messages.clear()


@pytest.fixture(autouse=True)
def high_card():
    rules = register(HighCard())
    yield rules
    unregister(HighCard.game_id)


def _players(n):
    return [PlayerInfo(id=str(uuid.uuid4()), name=f"P{i}", seat=i) for i in range(n)]


def _number_cards(values):
    return [CardInfo(id=str(uuid.uuid4()), kind="number", text=str(v), data={"value": v}) for v in values]


@pytest.fixture
def runtime(test_db):
    return GameRuntime(
        session_factory=test_db,
        sender=RecordingSender(),
        scheduler=TimerScheduler(),
        rng_factory=lambda: random.Random(7),
    )


async def _row(test_db, room_id):
    async with test_db() as db:
        return (await db.execute(select(GameState).where(GameState.room_id == room_id))).scalar_one()


async def _hands(test_db, room_id):
    return (await _row(test_db, room_id)).state["hands"]


# --- the rules on their own: plain functions, no server ---------------------


def test_rules_are_testable_without_a_server(high_card):
    players = _players(2)
    ctx = SetupContext(players=players, config=high_card.validate_config({}), cards=[],
                       rng=random.Random(1), now=None)
    outcome = high_card.setup(ctx)
    state = outcome.state
    a, b = players[0].id, players[1].id
    turn = TurnContext(players=players, rng=random.Random(1), now=None)
    state = high_card.apply(state, a, "play", {"value": state["hands"][a][0]}, turn).state
    with pytest.raises(RuleError) as err:
        high_card.apply(state, a, "play", {"value": state["hands"][a][0]}, turn)
    assert err.value.code == "ALREADY_PLAYED"
    assert high_card.view(state, b)["played"] == [a]


# --- the runtime ----------------------------------------------------------


async def test_start_saves_state_and_sends_each_player_only_their_own_hand(runtime, test_db):
    room_id = uuid.uuid4()
    players = _players(3)
    await runtime.start(room_id, "test_high_card", players, {"hand_size": 2}, _number_cards(range(1, 11)))

    row = await _row(test_db, room_id)
    assert row.status == "active" and row.version == 1 and set(row.timers) == {"turn"}
    for p in players:
        [msg] = runtime.sender.of("game.state", to=p.id)
        view = msg["payload"]["view"]
        assert view["my_hand"] == row.state["hands"][p.id]
        assert view["hand_counts"] == {q.id: 2 for q in players}
        assert "turn" in msg["payload"]["timers"]
        # Nobody else's cards leak into this player's message.
        others = [v for q in players if q.id != p.id for v in row.state["hands"][q.id]]
        assert not set(others) & set(view["my_hand"])
    assert runtime.scheduler.pending(room_id) == ["turn"]
    runtime.scheduler.cancel_room(room_id)


async def test_start_checks_player_count_config_and_running_game(runtime):
    room_id = uuid.uuid4()
    with pytest.raises(RuleError) as err:
        await runtime.start(room_id, "test_high_card", _players(1))
    assert err.value.code == "NOT_ENOUGH_PLAYERS"
    with pytest.raises(RuleError) as err:
        await runtime.start(room_id, "test_high_card", _players(7))
    assert err.value.code == "TOO_MANY_PLAYERS"
    with pytest.raises(RuleError) as err:
        await runtime.start(room_id, "test_high_card", _players(2), {"target": 0})
    assert err.value.code == "INVALID_CONFIG"

    await runtime.start(room_id, "test_high_card", _players(2))
    with pytest.raises(RuleError) as err:
        await runtime.start(room_id, "test_high_card", _players(2))
    assert err.value.code == "GAME_ALREADY_STARTED"
    runtime.scheduler.cancel_room(room_id)


async def test_refused_move_goes_back_to_that_player_only_and_changes_nothing(runtime, test_db):
    room_id = uuid.uuid4()
    a, b = _players(2)
    await runtime.start(room_id, "test_high_card", [a, b])
    runtime.sender.clear()
    corr = uuid.uuid4()

    ok = await runtime.command(room_id, a.id, "play", {"value": 999}, corr)

    assert ok is False
    [(to, msg)] = runtime.sender.messages
    assert to == a.id and msg["event"] == "error"
    assert msg["payload"]["code"] == "NOT_IN_HAND" and msg["correlation_id"] == str(corr)
    assert (await _row(test_db, room_id)).version == 1

    assert await runtime.command(room_id, str(uuid.uuid4()), "play", {"value": 1}) is False
    assert runtime.sender.messages[-1][1]["payload"]["code"] == "NOT_A_PLAYER"
    runtime.scheduler.cancel_room(room_id)


async def test_full_game_to_a_winner(runtime, test_db):
    room_id = uuid.uuid4()
    a, b = _players(2)
    await runtime.start(room_id, "test_high_card", [a, b], {"hand_size": 1, "target": 1},
                        _number_cards([3, 8, 5, 1]))
    hands = await _hands(test_db, room_id)
    winner = a if hands[a.id][0] > hands[b.id][0] else b

    await runtime.command(room_id, a.id, "play", {"value": hands[a.id][0]})
    assert runtime.sender.events("you_played") == [{"value": hands[a.id][0]}]
    await runtime.command(room_id, b.id, "play", {"value": hands[b.id][0]})

    row = await _row(test_db, room_id)
    assert row.status == "over" and row.timers == {}
    assert row.result["winners"] == [winner.id]
    [over] = runtime.sender.of("game.over")
    assert over["payload"]["winners"] == [winner.id]
    assert runtime.scheduler.pending(room_id) == []
    # Moves after the end are refused.
    assert await runtime.command(room_id, a.id, "play", {"value": 1}) is False
    assert runtime.sender.messages[-1][1]["payload"]["code"] == "GAME_NOT_ACTIVE"


async def test_timer_runs_out_and_rules_play_for_the_slow_player(test_db):
    runtime = GameRuntime(session_factory=test_db, sender=RecordingSender(),
                          rng_factory=lambda: random.Random(3))
    room_id = uuid.uuid4()
    a, b = _players(2)
    await runtime.start(room_id, "test_high_card", [a, b], {"turn_seconds": 0.05, "target": 5})
    hands = await _hands(test_db, room_id)
    await runtime.command(room_id, a.id, "play", {"value": hands[a.id][0]})

    for _ in range(100):
        if runtime.sender.events("time_up"):
            break
        await asyncio.sleep(0.01)

    [result] = runtime.sender.events("round_result")
    assert result["played"][b.id] == min(hands[b.id])
    row = await _row(test_db, room_id)
    assert row.state["round"] == 2 and set(row.timers) == {"turn"}
    runtime.scheduler.cancel_room(room_id)


async def test_stale_timer_is_ignored(runtime, test_db):
    room_id = uuid.uuid4()
    await runtime.start(room_id, "test_high_card", _players(2))
    version = (await _row(test_db, room_id)).version
    runtime.sender.clear()

    await runtime._fire(room_id, "turn", "not-the-current-token")

    assert runtime.sender.messages == []
    assert (await _row(test_db, room_id)).version == version
    runtime.scheduler.cancel_room(room_id)


async def test_restore_rearms_timers_with_time_left(runtime, test_db):
    room_id = uuid.uuid4()
    await runtime.start(room_id, "test_high_card", _players(2))
    runtime.scheduler.cancel_room(room_id)  # as if the process restarted

    fresh = GameRuntime(session_factory=test_db, sender=RecordingSender())
    assert await fresh.restore_timers() == 1
    assert fresh.scheduler.pending(room_id) == ["turn"]
    fresh.scheduler.cancel_room(room_id)


async def test_player_leaving_lets_rules_continue_or_ends_the_game(runtime, test_db):
    room_id = uuid.uuid4()
    a, b, c = _players(3)
    await runtime.start(room_id, "test_high_card", [a, b, c], {"target": 9})
    hands = await _hands(test_db, room_id)
    await runtime.command(room_id, a.id, "play", {"value": hands[a.id][0]})
    await runtime.command(room_id, b.id, "play", {"value": hands[b.id][0]})

    # c leaves while everyone else has played: the rules finish the round.
    await runtime.player_left(room_id, c.id)
    row = await _row(test_db, room_id)
    assert [p["id"] for p in row.players] == [a.id, b.id]
    assert row.state["round"] == 2 and row.status == "active"

    # Down to one player: below the minimum, the framework ends the game.
    await runtime.player_left(room_id, b.id)
    row = await _row(test_db, room_id)
    assert row.status == "over" and row.result["summary"] == {"reason": "not_enough_players"}


async def test_view_for_and_rematch(runtime, test_db):
    room_id = uuid.uuid4()
    a, b = _players(2)
    assert await runtime.view_for(room_id, a.id) is None
    await runtime.start(room_id, "test_high_card", [a, b], {"hand_size": 1, "target": 1},
                        _number_cards([2, 9]))
    view = await runtime.view_for(room_id, a.id)
    assert view["game_id"] == "test_high_card" and len(view["view"]["my_hand"]) == 1
    hands = await _hands(test_db, room_id)
    await runtime.command(room_id, a.id, "play", {"value": hands[a.id][0]})
    await runtime.command(room_id, b.id, "play", {"value": hands[b.id][0]})
    assert (await runtime.view_for(room_id, None))["status"] == "over"

    # A finished game is replaced by a new one.
    await runtime.start(room_id, "test_high_card", [a, b])
    row = await _row(test_db, room_id)
    assert row.status == "active" and row.version == 1 and row.result is None
    runtime.scheduler.cancel_room(room_id)


# --- bot seats ----------------------------------------------------------------


def _bot_runtime(test_db):
    return GameRuntime(
        session_factory=test_db,
        sender=RecordingSender(),
        scheduler=TimerScheduler(),
        rng_factory=lambda: random.Random(7),
        bot_delay=(0.0, 0.0),
    )


async def _settle(runtime, room_id, rounds=20):
    """Let pending bot turns run (they are zero-delay tasks)."""
    for _ in range(rounds):
        if not [n for n in runtime.scheduler.pending(room_id) if n.startswith("bot:")]:
            return
        await asyncio.sleep(0.01)


async def test_bot_seat_moves_by_itself_and_gets_no_messages(test_db):
    runtime = _bot_runtime(test_db)
    room_id = uuid.uuid4()
    human = PlayerInfo(id=str(uuid.uuid4()), name="Ann", seat=0)
    bot = PlayerInfo(id=str(uuid.uuid4()), name="Botbert", seat=1, is_bot=True)
    await runtime.start(room_id, "test_high_card", [human, bot], {"target": 5},
                        _number_cards(range(1, 11)))
    await _settle(runtime, room_id)

    row = await _row(test_db, room_id)
    assert row.players[1]["is_bot"] is True
    assert list(row.state["played"]) == [bot.id]  # The bot played without being asked.
    assert not [m for to, m in runtime.sender.messages if to == bot.id]

    # Once the person plays, the round resolves and the bot plays the next one too.
    await runtime.command(room_id, human.id, "play", {"value": row.state["hands"][human.id][0]})
    await _settle(runtime, room_id)
    row = await _row(test_db, room_id)
    assert row.state["round"] == 2 and list(row.state["played"]) == [bot.id]
    runtime.scheduler.cancel_room(room_id)


async def test_game_without_bot_move_leaves_bot_seats_waiting(test_db):
    runtime = _bot_runtime(test_db)
    room_id = uuid.uuid4()

    class NoBots(HighCard):
        game_id = "test_no_bots"

        def bot_move(self, view, player_id, rng):
            return None

    register(NoBots())
    try:
        players = [PlayerInfo(id=str(uuid.uuid4()), name="Ann", seat=0),
                   PlayerInfo(id=str(uuid.uuid4()), name="Bot", seat=1, is_bot=True)]
        await runtime.start(room_id, "test_no_bots", players)
        assert runtime.scheduler.pending(room_id) == ["turn"]
    finally:
        runtime.scheduler.cancel_room(room_id)
        unregister("test_no_bots")


async def test_restore_wakes_bots_of_running_games(test_db):
    runtime = _bot_runtime(test_db)
    room_id = uuid.uuid4()
    players = [PlayerInfo(id=str(uuid.uuid4()), name="Ann", seat=0),
               PlayerInfo(id=str(uuid.uuid4()), name="Bot", seat=1, is_bot=True)]
    runtime.bot_delay = (60.0, 60.0)
    await runtime.start(room_id, "test_high_card", players)
    runtime.scheduler.cancel_room(room_id)  # As if the server restarted.

    fresh = _bot_runtime(test_db)
    await fresh.restore_timers()
    assert fresh.scheduler.pending(room_id) == [f"bot:{players[1].id}", "turn"]
    await _settle(fresh, room_id)
    assert list((await _row(test_db, room_id)).state["played"]) == [players[1].id]
    fresh.scheduler.cancel_room(room_id)
