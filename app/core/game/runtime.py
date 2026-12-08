"""Runs any registered game in a room: loads and locks its state, calls the
rules, saves the result, arms timers and delivers messages.

Every change follows the same path:

1. lock the room's ``game_states`` row,
2. call the rules on a copy of the state,
3. save the new state and timers and commit,
4. only then arm timers and send messages, so players never see a change
   that was rolled back.

Messages sent to players (all wrapped in the usual WSEvent envelope):

- ``game.state``: each player's own view, after every change.
- ``game.event``: a Broadcast or Private effect, as {"type", "data"}.
- ``game.over``: the result, once the game ends.
- ``error``: a refused move, only to the player who made it.

Bot seats (``PlayerInfo.is_bot``) have no socket. After every change the
runtime asks the rules for each bot's move (``GameRules.bot_move``) and plays
it after a short, human-looking pause, through the same locked path as a
player's move.
"""
from __future__ import annotations

import copy
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.core.database as database
from app.core.game.registry import get_rules
from app.core.game.rules import (
    Broadcast,
    CancelTimer,
    CardInfo,
    EndGame,
    GameRules,
    Outcome,
    PlayerInfo,
    Private,
    RuleError,
    SetupContext,
    StartTimer,
    TurnContext,
)
from app.core.game.timers import TimerScheduler
from app.models.game_state import GameState
from app.schemas.ws import WSEvent

logger = logging.getLogger(__name__)


class Sender(Protocol):
    """Where the runtime's messages go. The default sends over room websockets."""

    async def broadcast(self, room_id: UUID, message: dict) -> None: ...

    async def send(self, room_id: UUID, player_id: str, message: dict) -> None: ...


class WebSocketSender:
    """Deliver through the shared room connection manager."""

    async def broadcast(self, room_id: UUID, message: dict) -> None:
        from app.services.ws_connection_manager import connection_manager

        await connection_manager.broadcast_event(room_id, message)

    async def send(self, room_id: UUID, player_id: str, message: dict) -> None:
        from app.services.ws_connection_manager import connection_manager

        await connection_manager.send_personal_event(room_id, UUID(player_id), message)


@dataclass
class _Pending:
    """What to do once the transaction has committed."""

    effects: list[Any] = field(default_factory=list)
    arm: list[tuple[str, str, float]] = field(default_factory=list)
    disarm: list[str] = field(default_factory=list)
    disarm_all: bool = False
    changed: bool = False


def _utcnow() -> datetime:
    return datetime.now(UTC)


BOT_TASK_PREFIX = "bot:"
# Seconds a bot "thinks" before it moves: long enough to feel human, short enough not to drag.
DEFAULT_BOT_DELAY = (2.0, 4.0)


def _players(row: GameState) -> list[PlayerInfo]:
    return [
        PlayerInfo(id=p["id"], name=p["name"], seat=p["seat"], is_bot=bool(p.get("is_bot")))
        for p in row.players
    ]


class GameRuntime:
    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncSession] | None = None,
        sender: Sender | None = None,
        scheduler: TimerScheduler | None = None,
        rng_factory: Callable[[], random.Random] = random.Random,
        clock: Callable[[], datetime] = _utcnow,
        bot_delay: tuple[float, float] = DEFAULT_BOT_DELAY,
    ) -> None:
        self._session_factory = session_factory
        self.sender: Sender = sender or WebSocketSender()
        self.scheduler = scheduler or TimerScheduler()
        self._rng_factory = rng_factory
        self._clock = clock
        self.bot_delay = bot_delay
        # Called after commit when a game ends: async fn(room_id, result).
        self.on_game_over: list[Callable[[UUID, dict], Awaitable[None]]] = []

    def _session(self) -> AsyncSession:
        # Resolved per call so tests (and the app) can swap the module-level factory.
        factory = self._session_factory or database.async_session
        return factory()

    # --- public API -------------------------------------------------------

    async def start(
        self,
        room_id: UUID,
        game_id: str,
        players: list[PlayerInfo],
        config: dict[str, Any] | None = None,
        cards: list[CardInfo] | None = None,
    ) -> None:
        """Start ``game_id`` in a room. Raises RuleError if it can't start.

        A finished game in the same room is replaced, so rematches just call
        start again.
        """
        rules = get_rules(game_id)
        if len(players) < rules.min_players:
            raise RuleError(
                "NOT_ENOUGH_PLAYERS",
                f"{rules.name} needs at least {rules.min_players} players",
                {"min_players": rules.min_players},
            )
        if len(players) > rules.max_players:
            raise RuleError(
                "TOO_MANY_PLAYERS",
                f"{rules.name} allows at most {rules.max_players} players",
                {"max_players": rules.max_players},
            )
        valid_config = rules.validate_config(dict(config or {}))
        now = self._clock()
        ctx = SetupContext(
            players=list(players),
            config=valid_config,
            cards=list(cards or []),
            rng=self._rng_factory(),
            now=now,
        )

        async with self._session() as db:
            row = await self._lock(db, room_id)
            if row is not None and row.status == "active":
                raise RuleError("GAME_ALREADY_STARTED", "A game is already running in this room")
            outcome = rules.setup(ctx)
            if row is None:
                row = GameState(room_id=room_id)
                db.add(row)
            row.game_id = game_id
            row.status = "active"
            row.version = 0
            row.players = [
                {"id": p.id, "name": p.name, "seat": p.seat, "is_bot": p.is_bot} for p in players
            ]
            row.timers = {}
            row.result = None
            row.state = {}
            pending = _Pending(disarm_all=True)
            self._record(row, outcome, now, pending)
            await db.commit()
            snapshot = self._snapshot(row)

        await self._after_commit(room_id, rules, snapshot, pending, correlation_id=None)

    async def command(
        self,
        room_id: UUID,
        player_id: str,
        command: str,
        payload: dict[str, Any] | None = None,
        correlation_id: UUID | None = None,
    ) -> bool:
        """Apply a player's move. A refused move is reported to that player; returns False."""

        def step(rules: GameRules, row: GameState, ctx: TurnContext) -> Outcome:
            if player_id not in {p["id"] for p in row.players}:
                raise RuleError("NOT_A_PLAYER", "You are not playing in this game")
            return rules.apply(copy.deepcopy(row.state), player_id, command, dict(payload or {}), ctx)

        try:
            await self._run(room_id, step, correlation_id)
        except RuleError as exc:
            await self.sender.send(
                room_id,
                player_id,
                self._envelope(
                    room_id,
                    "error",
                    {"code": exc.code, "message": exc.message, "details": exc.details},
                    correlation_id,
                ),
            )
            return False
        return True

    async def player_left(self, room_id: UUID, player_id: str) -> None:
        """Take a player out for good. Ends the game if too few remain."""

        def step(rules: GameRules, row: GameState, ctx: TurnContext) -> Outcome | None:
            if player_id not in {p["id"] for p in row.players}:
                return None
            row.players = [p for p in row.players if p["id"] != player_id]
            remaining = _players(row)
            ctx = TurnContext(players=remaining, rng=ctx.rng, now=ctx.now)
            outcome = rules.on_player_left(copy.deepcopy(row.state), player_id, ctx)
            ends = any(isinstance(e, EndGame) for e in outcome.effects)
            if not ends and len(remaining) < rules.min_players:
                outcome.effects.append(EndGame(winners=[], summary={"reason": "not_enough_players"}))
            return outcome

        try:
            await self._run(room_id, step, None)
        except RuleError:
            pass  # No active game: nothing to do.

    async def view_for(self, room_id: UUID, player_id: str | None) -> dict | None:
        """The ``game.state`` payload for one player, or None if the room has no game."""
        async with self._session() as db:
            row = await db.get(GameState, room_id)
            if row is None:
                return None
            snapshot = self._snapshot(row)
        return self._state_payload(get_rules(snapshot["game_id"]), snapshot, player_id)

    async def restore_timers(self) -> int:
        """Re-arm timers of active games with the time they had left, and wake their bots.

        Call on startup. Bot moves are not saved, so they are simply asked for again.
        """
        now = self._clock()
        restored = 0
        snapshots = []
        async with self._session() as db:
            rows = (await db.execute(select(GameState).where(GameState.status == "active"))).scalars()
            for row in rows:
                for name, timer in (row.timers or {}).items():
                    deadline = datetime.fromisoformat(timer["deadline"])
                    delay = (deadline - now).total_seconds()
                    self.scheduler.schedule(row.room_id, name, timer["token"], delay, self._fire)
                    restored += 1
                snapshots.append(self._snapshot(row))
        for snapshot in snapshots:
            self._wake_bots(get_rules(snapshot["game_id"]), snapshot)
        return restored

    # --- internals --------------------------------------------------------

    async def _fire(self, room_id: UUID, name: str, token: str) -> None:
        def step(rules: GameRules, row: GameState, ctx: TurnContext) -> Outcome | None:
            timer = (row.timers or {}).get(name)
            if timer is None or timer.get("token") != token:
                return None  # Replaced or cancelled since it was armed.
            row.timers = {k: v for k, v in row.timers.items() if k != name}
            return rules.on_timer(copy.deepcopy(row.state), name, ctx)

        try:
            await self._run(room_id, step, None)
        except RuleError:
            pass

    def _wake_bots(self, rules: GameRules, snapshot: dict) -> None:
        """Schedule a turn for every bot seat that has a move to make right now."""
        if snapshot["status"] != "active":
            return
        room_id = snapshot["room_id"]
        rng = self._rng_factory()
        for player in snapshot["players"]:
            if not player.get("is_bot"):
                continue
            name = BOT_TASK_PREFIX + player["id"]
            if name in self.scheduler.pending(room_id):
                continue  # Already thinking; the move is worked out again when it fires.
            view = rules.view(copy.deepcopy(snapshot["state"]), player["id"])
            if rules.bot_move(view, player["id"], rng) is None:
                continue
            delay = rng.uniform(*self.bot_delay)
            self.scheduler.schedule(room_id, name, "", delay, self._bot_turn)

    async def _bot_turn(self, room_id: UUID, name: str, _token: str) -> None:
        """A bot's pause is over: pick its move from the current state and play it."""
        player_id = name[len(BOT_TASK_PREFIX):]

        def step(rules: GameRules, row: GameState, ctx: TurnContext) -> Outcome | None:
            if player_id not in {p["id"] for p in row.players if p.get("is_bot")}:
                return None
            view = rules.view(copy.deepcopy(row.state), player_id)
            move = rules.bot_move(view, player_id, ctx.rng)
            if move is None:
                return None  # Nothing to do any more (the round moved on while it waited).
            command, payload = move
            return rules.apply(copy.deepcopy(row.state), player_id, command, dict(payload), ctx)

        try:
            await self._run(room_id, step, None)
        except RuleError as exc:
            logger.warning("bot %s move refused in room %s: %s", player_id, room_id, exc.code)

    @staticmethod
    async def _lock(db: AsyncSession, room_id: UUID) -> GameState | None:
        result = await db.execute(
            select(GameState).where(GameState.room_id == room_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def _run(
        self,
        room_id: UUID,
        step: Callable[[GameRules, GameState, TurnContext], Outcome | None],
        correlation_id: UUID | None,
    ) -> None:
        now = self._clock()
        async with self._session() as db:
            row = await self._lock(db, room_id)
            if row is None or row.status != "active":
                raise RuleError("GAME_NOT_ACTIVE", "No game is running in this room")
            rules = get_rules(row.game_id)
            ctx = TurnContext(players=_players(row), rng=self._rng_factory(), now=now)
            outcome = step(rules, row, ctx)
            if outcome is None:
                await db.commit()
                return
            pending = _Pending()
            self._record(row, outcome, now, pending)
            await db.commit()
            snapshot = self._snapshot(row)

        await self._after_commit(room_id, rules, snapshot, pending, correlation_id)

    @staticmethod
    def _record(row: GameState, outcome: Outcome, now: datetime, pending: _Pending) -> None:
        """Write an outcome onto the row and note what to do after commit."""
        if not isinstance(outcome, Outcome) or not isinstance(outcome.state, dict):
            raise TypeError("game rules must return an Outcome with a dict state")
        timers = dict(row.timers or {})
        for effect in outcome.effects:
            if isinstance(effect, StartTimer):
                if row.status == "over":
                    continue  # No timers once the game has ended.
                token = uuid4().hex
                deadline = now + timedelta(seconds=effect.seconds)
                timers[effect.name] = {"deadline": deadline.isoformat(), "token": token}
                pending.arm = [a for a in pending.arm if a[0] != effect.name]
                pending.arm.append((effect.name, token, effect.seconds))
            elif isinstance(effect, CancelTimer):
                timers.pop(effect.name, None)
                pending.arm = [a for a in pending.arm if a[0] != effect.name]
                pending.disarm.append(effect.name)
            elif isinstance(effect, EndGame):
                row.status = "over"
                row.result = {"winners": list(effect.winners), "summary": dict(effect.summary)}
                timers = {}
                pending.arm = []
                pending.disarm_all = True
            elif isinstance(effect, (Broadcast, Private)):
                pending.effects.append(effect)
            else:
                raise TypeError(f"unknown game effect: {effect!r}")
        # JSON columns only notice reassignment, never in-place edits.
        row.state = copy.deepcopy(outcome.state)
        row.timers = timers
        row.version = (row.version or 0) + 1
        pending.changed = True

    @staticmethod
    def _snapshot(row: GameState) -> dict:
        return {
            "room_id": row.room_id,
            "game_id": row.game_id,
            "status": row.status,
            "version": row.version,
            "players": copy.deepcopy(row.players),
            "state": copy.deepcopy(row.state),
            "timers": copy.deepcopy(row.timers or {}),
            "result": copy.deepcopy(row.result),
        }

    @staticmethod
    def _state_payload(rules: GameRules, snapshot: dict, player_id: str | None) -> dict:
        return {
            "game_id": snapshot["game_id"],
            "status": snapshot["status"],
            "version": snapshot["version"],
            "players": snapshot["players"],
            "timers": {name: t["deadline"] for name, t in snapshot["timers"].items()},
            "result": snapshot["result"],
            "view": rules.view(copy.deepcopy(snapshot["state"]), player_id),
        }

    @staticmethod
    def _envelope(room_id: UUID, event: str, payload: dict, correlation_id: UUID | None) -> dict:
        return WSEvent(
            event=event, room_id=room_id, correlation_id=correlation_id, payload=payload
        ).model_dump(mode="json")

    async def _after_commit(
        self,
        room_id: UUID,
        rules: GameRules,
        snapshot: dict,
        pending: _Pending,
        correlation_id: UUID | None,
    ) -> None:
        if pending.disarm_all:
            self.scheduler.cancel_room(room_id)
        for name in pending.disarm:
            self.scheduler.cancel(room_id, name)
        for name, token, seconds in pending.arm:
            self.scheduler.schedule(room_id, name, token, seconds, self._fire)

        if not pending.changed:
            return
        self._wake_bots(rules, snapshot)
        bots = {p["id"] for p in snapshot["players"] if p.get("is_bot")}
        for player in snapshot["players"]:
            if player["id"] in bots:
                continue  # No socket to send to.
            payload = self._state_payload(rules, snapshot, player["id"])
            await self.sender.send(
                room_id, player["id"], self._envelope(room_id, "game.state", payload, correlation_id)
            )
        for effect in pending.effects:
            message = self._envelope(
                room_id, "game.event", {"type": effect.event, "data": effect.payload}, correlation_id
            )
            if isinstance(effect, Private):
                if effect.player_id in bots:
                    continue
                await self.sender.send(room_id, effect.player_id, message)
            else:
                await self.sender.broadcast(room_id, message)
        if snapshot["status"] == "over":
            for hook in self.on_game_over:
                try:
                    await hook(room_id, snapshot["result"] or {})
                except Exception:
                    logger.exception("game over hook failed for room %s", room_id)
            await self.sender.broadcast(
                room_id, self._envelope(room_id, "game.over", snapshot["result"] or {}, correlation_id)
            )


game_runtime = GameRuntime()
