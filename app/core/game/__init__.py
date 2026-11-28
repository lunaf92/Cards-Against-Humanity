"""Framework core for turn-based card games.

A game implements ``GameRules`` and registers itself; ``GameRuntime`` does the
rest. See docs/framework.md.
"""
from app.core.game.registry import get_rules, register, registered_games, unregister
from app.core.game.rules import (
    Broadcast,
    CancelTimer,
    CardInfo,
    Effect,
    EndGame,
    GameRules,
    Outcome,
    PlayerInfo,
    Private,
    RuleError,
    SetupContext,
    StartTimer,
    State,
    TurnContext,
)
from app.core.game.runtime import GameRuntime, Sender, WebSocketSender, game_runtime
from app.core.game.timers import TimerScheduler

__all__ = [
    "Broadcast",
    "CancelTimer",
    "CardInfo",
    "Effect",
    "EndGame",
    "GameRules",
    "GameRuntime",
    "Outcome",
    "PlayerInfo",
    "Private",
    "RuleError",
    "Sender",
    "SetupContext",
    "StartTimer",
    "State",
    "TimerScheduler",
    "TurnContext",
    "WebSocketSender",
    "game_runtime",
    "get_rules",
    "register",
    "registered_games",
    "unregister",
]
