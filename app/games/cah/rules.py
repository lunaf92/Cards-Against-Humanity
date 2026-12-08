"""Cards Against Humanity as a game on the framework core.

One player per round is the czar. Everyone else plays as many white cards as
the black card asks for; once all have played (or the round timer runs out,
which plays the first cards of each missing hand), the czar sees the answers
anonymously and picks the funniest. The winner scores a point and the czar
moves to the next seat. First to ``winning_score`` wins.

The effects carry the same event names and payloads the room socket has always
used (``round.started``, ``round.judging``, ``round.result`` ...), now as
``game.event`` types. They drive sounds and notices; the screen itself draws
from each player's ``view``.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from app.core.game import (
    Broadcast,
    CancelTimer,
    EndGame,
    GameRules,
    Outcome,
    RuleError,
    SetupContext,
    StartTimer,
    State,
    TurnContext,
)

HAND_SIZE = 10
SUBMIT_TIMER = "submit"
JUDGE_TIMER = "judge"


def _new_id(rng) -> str:
    # Not drawn from rng: ids must stay unique even when tests reuse a seed.
    return str(uuid.uuid4())


class CahRules(GameRules):
    game_id = "cah"
    name = "Cards Against Humanity"
    min_players = 3
    max_players = 20

    # --- config and setup -----------------------------------------------

    def validate_config(self, config: dict[str, Any]) -> dict[str, Any]:
        out = {"winning_score": 8, "round_timer_seconds": 90, "hand_size": HAND_SIZE}
        out.update({k: v for k, v in config.items() if k in out})
        for key, value in out.items():
            if not isinstance(value, int) or value < 1:
                raise RuleError("INVALID_CONFIG", f"{key} must be a positive whole number")
        return out

    def setup(self, ctx: SetupContext) -> Outcome:
        hand_size = ctx.config["hand_size"]
        cards = {
            c.id: {"kind": c.kind, "text": c.text, "pick": int(c.data.get("pick", 1))}
            for c in ctx.cards
            if c.kind in ("black", "white")
        }
        whites = [cid for cid, c in cards.items() if c["kind"] == "white"]
        blacks = [cid for cid, c in cards.items() if c["kind"] == "black"]
        required_white = hand_size * len(ctx.players)
        if not blacks or len(whites) < required_white:
            raise RuleError(
                "STATE_CONFLICT",
                f"The chosen decks need at least 1 black and {required_white} white cards",
                {
                    "black_available": len(blacks),
                    "white_available": len(whites),
                    "white_required": required_white,
                },
            )
        ctx.rng.shuffle(whites)
        ctx.rng.shuffle(blacks)
        seats = [p.id for p in ctx.players]
        hands = {}
        for pid in seats:
            hands[pid], whites = whites[:hand_size], whites[hand_size:]
        state: State = {
            "config": ctx.config,
            "cards": cards,
            "white_deck": whites,
            "black_deck": blacks,
            "seats": seats,
            "hands": hands,
            "scores": {pid: 0 for pid in seats},
            "round": None,
            # The round the czar judged most recently, for the result screen.
            "last_result": None,
        }
        effects: list = [
            Broadcast(
                "game.started",
                {
                    "started_at": ctx.now.isoformat(),
                    "round_number": 1,
                    "players": [{"player_id": pid, "score": 0} for pid in seats],
                },
            )
        ]
        self._start_round(state, seats[0], 1, ctx, effects)
        return Outcome(state, effects)

    # --- what each player sees ------------------------------------------

    def view(self, state: State, player_id: str | None) -> dict[str, Any]:
        """The same ``game`` snapshot the room state sync has always carried."""
        rnd = state["round"]
        if rnd is None:
            return {"scores": state["scores"], "round_id": None, "last_result": state["last_result"]}
        cards = state["cards"]
        black = cards.get(rnd["black_card_id"])
        submitted = list(rnd["submissions"])
        view = {
            "round_id": rnd["id"],
            "round_number": rnd["number"],
            "status": {"submitting": "waiting"}.get(rnd["phase"], rnd["phase"]),
            "czar_id": rnd["czar_id"],
            "submitted_count": len(submitted),
            "required_count": len(state["seats"]) - 1,
            "submitted_player_ids": submitted,
            "has_submitted": player_id in rnd["submissions"],
            "black_card": (
                {"id": rnd["black_card_id"], "text": black["text"], "pick": black["pick"]}
                if black
                else None
            ),
            "phase_expires_at": rnd.get("expires_at"),
            "scores": state["scores"],
            "last_result": state["last_result"],
        }
        if rnd["phase"] == "judging":
            view["submissions"] = self._anonymous_submissions(state)
        if player_id is not None and player_id in state["hands"]:
            hand = state["hands"][player_id]
            view["hand"] = list(hand)
            view["hand_cards"] = [{"id": cid, "text": cards[cid]["text"]} for cid in hand]
        return view

    # --- moves ----------------------------------------------------------

    def apply(
        self, state: State, player_id: str, command: str, payload: dict[str, Any], ctx: TurnContext
    ) -> Outcome:
        if command == "submit_cards":
            return self._submit(state, player_id, payload, ctx)
        if command == "pick_winner":
            return self._pick(state, player_id, payload, ctx)
        raise RuleError("INVALID_EVENT", "Unsupported event", {"event": command})

    def _submit(self, state, player_id, payload, ctx) -> Outcome:
        rnd = state["round"]
        round_id = payload.get("round_id")
        card_ids = payload.get("white_card_ids")
        if not round_id or not isinstance(card_ids, list) or not card_ids:
            raise RuleError("INVALID_PAYLOAD", "round_id and white_card_ids are required")
        if rnd is None or rnd["id"] != str(round_id) or rnd["phase"] != "submitting":
            raise RuleError(
                "ROUND_NOT_ACTIVE", "Round is not accepting submissions", {"round_id": str(round_id)}
            )
        if rnd["czar_id"] == player_id:
            raise RuleError("NOT_CZAR", "Czar cannot submit cards")
        pick = state["cards"][rnd["black_card_id"]]["pick"]
        if len(card_ids) != pick:
            raise RuleError(
                "INVALID_CARD_SELECTION",
                "Submitted card count does not match black card pick",
                {"required": pick},
            )
        if player_id in rnd["submissions"]:
            raise RuleError("DUPLICATE_SUBMISSION", "Player already submitted for this round")
        card_ids = [str(c) for c in card_ids]
        remaining = list(state["hands"][player_id])
        for cid in card_ids:
            if cid not in remaining:
                raise RuleError(
                    "INVALID_CARD_SELECTION",
                    "One or more white cards are not in player's hand",
                    {"reason": "card_not_in_hand"},
                )
            remaining.remove(cid)

        effects: list = []
        self._record_submission(state, player_id, card_ids, ctx)
        if self._everyone_played(state):
            self._start_judging(state, ctx, effects)
        else:
            effects.append(
                Broadcast(
                    "round.submission_accepted",
                    {
                        "round_id": rnd["id"],
                        "player_id": player_id,
                        "submitted_count": len(rnd["submissions"]),
                        "required_count": len(state["seats"]) - 1,
                    },
                )
            )
        return Outcome(state, effects)

    def _pick(self, state, player_id, payload, ctx) -> Outcome:
        rnd = state["round"]
        round_id = payload.get("round_id")
        submission_id = payload.get("submission_id")
        if not round_id or not submission_id:
            raise RuleError("INVALID_PAYLOAD", "round_id and submission_id are required")
        if rnd is None or rnd["id"] != str(round_id) or rnd["phase"] != "judging":
            raise RuleError(
                "ROUND_NOT_ACTIVE", "Round is not in judging state", {"round_id": str(round_id)}
            )
        if rnd["czar_id"] != player_id:
            raise RuleError("NOT_CZAR", "Only czar can pick winner")
        if str(submission_id) not in rnd["submission_ids"].values():
            raise RuleError("INVALID_PAYLOAD", "submission_id does not belong to this round")
        effects: list = [CancelTimer(JUDGE_TIMER)]
        self._resolve(state, str(submission_id), ctx, effects)
        return Outcome(state, effects)

    # --- bot seats --------------------------------------------------------

    def bot_move(self, view: dict[str, Any], player_id: str, rng) -> tuple[str, dict] | None:
        """A bot plays random cards, and as judge picks a random winner. Uses only its own view."""
        round_id = view.get("round_id")
        if round_id is None:
            return None
        is_czar = view.get("czar_id") == player_id
        if view.get("status") == "waiting" and not is_czar and not view.get("has_submitted"):
            pick = (view.get("black_card") or {}).get("pick") or 1
            hand = list(view.get("hand") or [])
            if len(hand) < pick:
                return None
            return "submit_cards", {"round_id": round_id, "white_card_ids": rng.sample(hand, pick)}
        if view.get("status") == "judging" and is_czar and view.get("submissions"):
            choice = rng.choice(view["submissions"])
            return "pick_winner", {"round_id": round_id, "submission_id": choice["submission_id"]}
        return None

    # --- timers and departures ------------------------------------------

    def on_timer(self, state: State, name: str, ctx: TurnContext) -> Outcome:
        rnd = state["round"]
        effects: list = []
        if name == SUBMIT_TIMER and rnd and rnd["phase"] == "submitting":
            effects.append(Broadcast("round.timer_expired", {"round_id": rnd["id"]}))
            pick = state["cards"][rnd["black_card_id"]]["pick"]
            for pid in state["seats"]:
                hand = state["hands"][pid]
                if pid != rnd["czar_id"] and pid not in rnd["submissions"] and len(hand) >= pick:
                    self._record_submission(state, pid, hand[:pick], ctx)
            if rnd["submissions"]:
                self._start_judging(state, ctx, effects)
            else:
                self._next_round(state, ctx, effects)
        elif name == JUDGE_TIMER and rnd and rnd["phase"] == "judging":
            effects.append(
                Broadcast("round.judging_expired", {"round_id": rnd["id"], "reason": "czar_timeout"})
            )
            choice = ctx.rng.choice(sorted(rnd["submission_ids"].values()))
            self._resolve(state, choice, ctx, effects)
        return Outcome(state, effects)

    def on_player_left(self, state: State, player_id: str, ctx: TurnContext) -> Outcome:
        rnd = state["round"]
        was_czar = rnd is not None and rnd["czar_id"] == player_id
        seat_index = state["seats"].index(player_id) if player_id in state["seats"] else 0
        state["seats"] = [pid for pid in state["seats"] if pid != player_id]
        state["hands"].pop(player_id, None)
        state["scores"].pop(player_id, None)
        effects: list = []

        if len(state["seats"]) < self.min_players:
            effects.append(self._end(state, None, "not_enough_players"))
            return Outcome(state, effects)
        if rnd is None:
            return Outcome(state, effects)

        if was_czar:
            # Skip the round; whoever already played gets topped up next round.
            effects += [CancelTimer(SUBMIT_TIMER), CancelTimer(JUDGE_TIMER)]
            next_czar = state["seats"][seat_index % len(state["seats"])]
            self._refill_hands(state, ctx)
            self._start_round(state, next_czar, rnd["number"] + 1, ctx, effects)
            return Outcome(state, effects)

        if rnd["phase"] == "submitting":
            rnd["submissions"].pop(player_id, None)
            rnd["submission_ids"].pop(player_id, None)
            if self._everyone_played(state):
                self._start_judging(state, ctx, effects)
        # In judging, the leaver's answer stays in play; if it wins, nobody scores.
        return Outcome(state, effects)

    # --- helpers --------------------------------------------------------

    def _record_submission(self, state, player_id, card_ids, ctx) -> None:
        rnd = state["round"]
        hand = state["hands"][player_id]
        for cid in card_ids:
            hand.remove(cid)
        rnd["submissions"][player_id] = list(card_ids)
        rnd["submission_ids"][player_id] = _new_id(ctx.rng)

    def _everyone_played(self, state) -> bool:
        rnd = state["round"]
        required = len(state["seats"]) - 1
        return required > 0 and len(rnd["submissions"]) >= required

    def _anonymous_submissions(self, state) -> list[dict]:
        rnd = state["round"]
        cards = state["cards"]
        # Sorted by random id: hides who played what and in which order, stays stable.
        items = sorted(
            ((sid, rnd["submissions"][pid]) for pid, sid in rnd["submission_ids"].items()),
            key=lambda item: item[0],
        )
        return [
            {"submission_id": sid, "white_card_texts": [cards[c]["text"] for c in card_ids]}
            for sid, card_ids in items
        ]

    def _deadline(self, state, ctx) -> str:
        seconds = state["config"]["round_timer_seconds"]
        return (ctx.now + timedelta(seconds=seconds)).isoformat()

    def _draw_black(self, state, ctx) -> str:
        if not state["black_deck"]:
            in_play = {state["round"]["black_card_id"]} if state["round"] else set()
            deck = [
                cid for cid, c in state["cards"].items() if c["kind"] == "black" and cid not in in_play
            ] or list(in_play)
            ctx.rng.shuffle(deck)
            state["black_deck"] = deck
        return state["black_deck"].pop(0)

    def _refill_hands(self, state, ctx) -> None:
        hand_size = state["config"]["hand_size"]
        needed = sum(max(0, hand_size - len(h)) for h in state["hands"].values())
        if len(state["white_deck"]) < needed:
            # Reshuffle every white card that is not in a hand or still on the table.
            in_use = set(state["white_deck"])
            for hand in state["hands"].values():
                in_use.update(hand)
            if state["round"]:
                for played in state["round"]["submissions"].values():
                    in_use.update(played)
            discards = [
                cid for cid, c in state["cards"].items() if c["kind"] == "white" and cid not in in_use
            ]
            ctx.rng.shuffle(discards)
            state["white_deck"] = state["white_deck"] + discards
        for pid in state["seats"]:
            hand = state["hands"][pid]
            missing = hand_size - len(hand)
            if missing > 0 and state["white_deck"]:
                hand.extend(state["white_deck"][:missing])
                state["white_deck"] = state["white_deck"][missing:]

    def _start_round(self, state, czar_id, number, ctx, effects) -> None:
        black_id = self._draw_black(state, ctx)
        expires_at = self._deadline(state, ctx)
        state["round"] = {
            "id": _new_id(ctx.rng),
            "number": number,
            "czar_id": czar_id,
            "black_card_id": black_id,
            "phase": "submitting",
            "submissions": {},
            "submission_ids": {},
            "expires_at": expires_at,
        }
        black = state["cards"][black_id]
        effects.append(StartTimer(SUBMIT_TIMER, state["config"]["round_timer_seconds"]))
        effects.append(
            Broadcast(
                "round.started",
                {
                    "round_id": state["round"]["id"],
                    "round_number": number,
                    "czar_id": czar_id,
                    "black_card": {"id": black_id, "text": black["text"], "pick": black["pick"]},
                    "round_expires_at": expires_at,
                },
            )
        )

    def _start_judging(self, state, ctx, effects) -> None:
        rnd = state["round"]
        rnd["phase"] = "judging"
        rnd["expires_at"] = self._deadline(state, ctx)
        effects.append(CancelTimer(SUBMIT_TIMER))
        effects.append(StartTimer(JUDGE_TIMER, state["config"]["round_timer_seconds"]))
        effects.append(
            Broadcast(
                "round.judging",
                {
                    "round_id": rnd["id"],
                    "submissions": self._anonymous_submissions(state),
                    "judging_expires_at": rnd["expires_at"],
                },
            )
        )

    def _resolve(self, state, submission_id, ctx, effects) -> None:
        rnd = state["round"]
        winner = next(pid for pid, sid in rnd["submission_ids"].items() if sid == submission_id)
        # The author may have left after playing; the round still resolves, nobody scores.
        if winner in state["scores"]:
            state["scores"][winner] += 1
        state["last_result"] = {
            "round_id": rnd["id"],
            "winner_player_id": winner,
            "winning_submission_id": submission_id,
            "winning_texts": [state["cards"][c]["text"] for c in rnd["submissions"][winner]],
            "black_card_text": state["cards"][rnd["black_card_id"]]["text"],
        }
        effects.append(
            Broadcast(
                "round.result",
                {
                    "round_id": rnd["id"],
                    "winner_player_id": winner,
                    "winning_submission_id": submission_id,
                    "scores": self._scoreboard(state),
                },
            )
        )
        if state["scores"].get(winner, 0) >= state["config"]["winning_score"]:
            effects.append(self._end(state, winner, "winning_score_reached"))
            return
        self._next_round(state, ctx, effects)

    def _next_round(self, state, ctx, effects) -> None:
        rnd = state["round"]
        seats = state["seats"]
        index = seats.index(rnd["czar_id"]) if rnd["czar_id"] in seats else -1
        next_czar = seats[(index + 1) % len(seats)]
        state["round"]["submissions"] = {}
        self._refill_hands(state, ctx)
        self._start_round(state, next_czar, rnd["number"] + 1, ctx, effects)

    def _scoreboard(self, state) -> list[dict]:
        return [{"player_id": pid, "score": state["scores"][pid]} for pid in state["seats"]]

    def _end(self, state, winner, reason) -> EndGame:
        if state["round"]:
            state["round"]["phase"] = "complete"
        return EndGame(
            [winner] if winner else [],
            {
                "winner_player_id": winner,
                "reason": reason,
                "scoreboard": self._scoreboard(state),
            },
        )
