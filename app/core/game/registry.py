"""Which games this server can host, by ``game_id``."""
from __future__ import annotations

from app.core.game.rules import GameRules

_games: dict[str, GameRules] = {}


def register(rules: GameRules) -> GameRules:
    """Make a game available. Registering the same id twice replaces it."""
    _games[rules.game_id] = rules
    return rules


def unregister(game_id: str) -> None:
    _games.pop(game_id, None)


def get_rules(game_id: str) -> GameRules:
    try:
        return _games[game_id]
    except KeyError:
        raise KeyError(f"no game registered as {game_id!r}") from None


def registered_games() -> list[GameRules]:
    return list(_games.values())
