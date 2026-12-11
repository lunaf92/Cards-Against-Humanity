"""A tiny game used only to test the framework core: "High card".

Everyone holds a few number cards and plays one at the same time, face down.
When all have played (or the turn timer runs out, which plays your lowest
card for you), the highest card scores a point; a tie scores nothing. First
to ``target`` points wins.
"""
from __future__ import annotations

from app.core.game import (
    Broadcast,
    EndGame,
    GameRules,
    Outcome,
    Private,
    RuleError,
    SetupContext,
    StartTimer,
    TurnContext,
)


class HighCard(GameRules):
    game_id = "test_high_card"
    name = "High card"
    min_players = 2
    max_players = 6

    def validate_config(self, config):
        out = {"hand_size": 3, "target": 2, "turn_seconds": 30}
        out.update(config)
        if out["hand_size"] < 1 or out["target"] < 1:
            raise RuleError("INVALID_CONFIG", "hand_size and target must be positive")
        return out

    def setup(self, ctx: SetupContext) -> Outcome:
        if ctx.cards:
            deck = [int(c.data["value"]) for c in ctx.cards if c.kind == "number"]
        else:
            deck = list(range(1, 41))
        ctx.rng.shuffle(deck)
        size = ctx.config["hand_size"]
        if len(deck) < size * len(ctx.players):
            raise RuleError("NOT_ENOUGH_CARDS", "Not enough cards to deal")
        hands = {p.id: [deck.pop() for _ in range(size)] for p in ctx.players}
        state = {
            "config": ctx.config,
            "deck": deck,
            "hands": hands,
            "played": {},
            "scores": {p.id: 0 for p in ctx.players},
            "round": 1,
        }
        return Outcome(state, [StartTimer("turn", ctx.config["turn_seconds"])])

    def view(self, state, player_id):
        return {
            "round": state["round"],
            "scores": state["scores"],
            "my_hand": state["hands"].get(player_id, []) if player_id else [],
            "hand_counts": {pid: len(h) for pid, h in state["hands"].items()},
            "played": sorted(state["played"]),  # who has played, never what
        }

    def apply(self, state, player_id, command, payload, ctx: TurnContext) -> Outcome:
        if command != "play":
            raise RuleError("UNKNOWN_COMMAND", f"Unknown command {command!r}")
        if player_id in state["played"]:
            raise RuleError("ALREADY_PLAYED", "You already played this round")
        value = payload.get("value")
        if value not in state["hands"][player_id]:
            raise RuleError("NOT_IN_HAND", "That card is not in your hand")
        state["hands"][player_id].remove(value)
        state["played"][player_id] = value
        effects = [Private(player_id, "you_played", {"value": value})]
        if len(state["played"]) == len(state["hands"]):
            return self._resolve(state, effects)
        return Outcome(state, effects)

    def on_timer(self, state, name, ctx):
        for pid, hand in state["hands"].items():
            if pid not in state["played"] and hand:
                low = min(hand)
                hand.remove(low)
                state["played"][pid] = low
        return self._resolve(state, [Broadcast("time_up")])

    def on_player_left(self, state, player_id, ctx):
        state["hands"].pop(player_id, None)
        state["played"].pop(player_id, None)
        state["scores"].pop(player_id, None)
        if state["hands"] and len(state["played"]) == len(state["hands"]):
            return self._resolve(state, [])
        return Outcome(state)

    def bot_move(self, view, player_id, rng):
        # A bot plays its highest card once per round.
        if player_id in view["played"] or not view["my_hand"]:
            return None
        return "play", {"value": max(view["my_hand"])}

    def _resolve(self, state, effects):
        played = state["played"]
        top = max(played.values()) if played else None
        leaders = [pid for pid, v in played.items() if v == top]
        winner = leaders[0] if len(leaders) == 1 else None
        if winner:
            state["scores"][winner] += 1
        effects.append(Broadcast("round_result", {"played": dict(played), "winner": winner}))
        state["played"] = {}
        state["round"] += 1
        if winner and state["scores"][winner] >= state["config"]["target"]:
            effects.append(EndGame([winner], {"scores": dict(state["scores"])}))
            return Outcome(state, effects)
        for hand in state["hands"].values():
            while len(hand) < state["config"]["hand_size"] and state["deck"]:
                hand.append(state["deck"].pop())
        if not any(state["hands"].values()):
            best = max(state["scores"].values())
            effects.append(EndGame([p for p, s in state["scores"].items() if s == best]))
            return Outcome(state, effects)
        effects.append(StartTimer("turn", state["config"]["turn_seconds"]))
        return Outcome(state, effects)
