"""The contract every game implements.

A game is a set of plain functions over a JSON-friendly ``state`` dict. The
framework owns everything else: rooms, storage, locking, timers, delivery and
reconnects. Rules never touch the database or sockets; they get the current
state and a move, and return the new state plus a list of effects.

Player ids inside a game's state are strings, so the state stays plain JSON.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Union


State = dict[str, Any]


@dataclass(frozen=True)
class PlayerInfo:
    """A seated player, in seat order."""

    id: str
    name: str
    seat: int
    # A seat the server plays itself through ``GameRules.bot_move``.
    is_bot: bool = False


@dataclass(frozen=True)
class CardInfo:
    """A card from the room's chosen decks, in a game-neutral shape.

    ``kind`` is a game-defined category (for CAH, "black" or "white"); ``data``
    holds any extra fields a game needs (for CAH, ``{"pick": 2}``).
    """

    id: str
    kind: str
    text: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SetupContext:
    """Everything a game needs to deal its first state."""

    players: list[PlayerInfo]
    config: dict[str, Any]
    cards: list[CardInfo]
    rng: random.Random
    now: datetime


@dataclass(frozen=True)
class TurnContext:
    """Passed with every move, timer and departure."""

    players: list[PlayerInfo]
    rng: random.Random
    now: datetime


# --- Effects: what a game asks the framework to do after a change. ---------


@dataclass(frozen=True)
class Broadcast:
    """Tell every player that something happened (for animations, sounds, logs).

    Players always get their fresh ``view`` after a change, so events are
    extras, never the only copy of the state.
    """

    event: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Private:
    """Tell one player something only they should hear."""

    player_id: str
    event: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StartTimer:
    """Start, or restart, a named timer. When it ends, ``on_timer`` runs."""

    name: str
    seconds: float


@dataclass(frozen=True)
class CancelTimer:
    name: str


@dataclass(frozen=True)
class EndGame:
    """Finish the game. ``winners`` may hold one player, a whole team, or nobody."""

    winners: list[str]
    summary: dict[str, Any] = field(default_factory=dict)


Effect = Union[Broadcast, Private, StartTimer, CancelTimer, EndGame]


@dataclass
class Outcome:
    state: State
    effects: list[Effect] = field(default_factory=list)


class RuleError(Exception):
    """A move the rules refuse. Sent back to the player who made it."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class GameRules:
    """Base class for a game. Override ``setup``, ``view`` and ``apply`` at least.

    Methods must not mutate the ``state`` they are given; the runtime passes a
    copy anyway, but returning a new dict keeps the rules easy to test.
    """

    game_id: ClassVar[str]
    name: ClassVar[str]
    min_players: ClassVar[int] = 2
    max_players: ClassVar[int] = 10

    def validate_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """Check and fill in the room's settings for this game. Raise RuleError if invalid."""
        return dict(config)

    def setup(self, ctx: SetupContext) -> Outcome:
        """Deal the opening state."""
        raise NotImplementedError

    def view(self, state: State, player_id: str | None) -> dict[str, Any]:
        """What one player is allowed to see. ``None`` means an outside observer.

        This is where hidden information is kept hidden: hands, secret roles,
        the answer only some players know.
        """
        raise NotImplementedError

    def apply(
        self, state: State, player_id: str, command: str, payload: dict[str, Any], ctx: TurnContext
    ) -> Outcome:
        """Handle one move. Raise RuleError to refuse it."""
        raise NotImplementedError

    def on_timer(self, state: State, name: str, ctx: TurnContext) -> Outcome:
        """A timer started with StartTimer has run out."""
        return Outcome(state)

    def on_player_left(self, state: State, player_id: str, ctx: TurnContext) -> Outcome:
        """A player left for good (their reconnect window closed)."""
        return Outcome(state)

    def bot_move(
        self, view: dict[str, Any], player_id: str, rng: random.Random
    ) -> tuple[str, dict[str, Any]] | None:
        """The move a bot seat makes now, as ``(command, payload)``, or None to wait.

        Bots decide from their own ``view``, so they never see hidden cards. The
        runtime asks after every change and plays the move after a short pause.
        A game without bots keeps this default and simply can't seat them.
        """
        return None
