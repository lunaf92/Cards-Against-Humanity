"""CAH rules on their own: plain functions, no database or sockets."""
import random
from datetime import UTC, datetime

import pytest

from app.core.game import (
    Broadcast,
    CancelTimer,
    CardInfo,
    EndGame,
    PlayerInfo,
    RuleError,
    SetupContext,
    StartTimer,
    TurnContext,
)
from app.games.cah.rules import CahRules

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
rules = CahRules()


def deck(white=60, black=5, pick=1):
    cards = [CardInfo(id=f"w{i}", kind="white", text=f"white {i}") for i in range(white)]
    cards += [CardInfo(id=f"b{i}", kind="black", text=f"black {i} ___", data={"pick": pick})
              for i in range(black)]
    return cards


def players(n=3):
    return [PlayerInfo(id=f"p{i}", name=f"P{i}", seat=i) for i in range(n)]


def start(n=3, config=None, **deck_kw):
    ps = players(n)
    ctx = SetupContext(players=ps, config=rules.validate_config(config or {}), cards=deck(**deck_kw),
                       rng=random.Random(1), now=NOW)
    return rules.setup(ctx), ps


def turn(ps):
    return TurnContext(players=ps, rng=random.Random(2), now=NOW)


def types(effects):
    return [e.event for e in effects if isinstance(e, Broadcast)]


def submit(state, pid, ps, count=1):
    rnd = state["round"]
    return rules.apply(state, pid, "submit_cards",
                       {"round_id": rnd["id"], "white_card_ids": state["hands"][pid][:count]}, turn(ps))


def play_round(state, ps):
    """Everyone but the czar plays; returns the outcome that moved to judging."""
    out = None
    for p in ps:
        if p.id != state["round"]["czar_id"] and p.id in state["seats"]:
            out = submit(state, p.id, ps)
            state = out.state
    return out


def test_setup_deals_ten_cards_and_starts_round_one_with_first_seat_as_czar():
    out, ps = start()
    state = out.state
    assert all(len(state["hands"][p.id]) == 10 for p in ps)
    dealt = [c for h in state["hands"].values() for c in h]
    assert len(set(dealt)) == 30 and len(state["white_deck"]) == 30
    assert state["round"]["czar_id"] == "p0" and state["round"]["number"] == 1
    assert types(out.effects) == ["game.started", "round.started"]
    assert StartTimer("submit", 90) in out.effects


def test_setup_refuses_when_decks_are_too_small():
    with pytest.raises(RuleError) as err:
        start(white=29)
    assert err.value.code == "STATE_CONFLICT"
    assert err.value.details["white_required"] == 30
    with pytest.raises(RuleError):
        start(black=0)


def test_view_shows_only_your_own_hand():
    out, ps = start()
    view = rules.view(out.state, "p1")
    assert view["hand"] == out.state["hands"]["p1"]
    assert [c["text"] for c in view["hand_cards"]] == [f"white {c[1:]}" for c in view["hand"]]
    assert "hand" not in rules.view(out.state, None)
    assert view["required_count"] == 2 and view["status"] == "waiting"


@pytest.mark.parametrize(
    "who, payload_change, code",
    [
        ("p0", {}, "NOT_CZAR"),
        ("p1", {"round_id": "nope"}, "ROUND_NOT_ACTIVE"),
        ("p1", {"white_card_ids": ["w999"]}, "INVALID_CARD_SELECTION"),
        ("p1", {"white_card_ids": []}, "INVALID_PAYLOAD"),
    ],
)
def test_submit_is_refused_when_invalid(who, payload_change, code):
    out, ps = start()
    state = out.state
    payload = {"round_id": state["round"]["id"], "white_card_ids": state["hands"][who][:1]}
    payload.update(payload_change)
    with pytest.raises(RuleError) as err:
        rules.apply(state, who, "submit_cards", payload, turn(ps))
    assert err.value.code == code


def test_pick_count_and_duplicates_are_checked():
    out, ps = start(pick=2)
    with pytest.raises(RuleError) as err:
        submit(out.state, "p1", ps, count=1)
    assert err.value.details == {"required": 2}
    state = submit(out.state, "p1", ps, count=2).state
    with pytest.raises(RuleError) as err:
        submit(state, "p1", ps, count=2)
    assert err.value.code == "DUPLICATE_SUBMISSION"


def test_last_answer_moves_to_anonymous_judging():
    out, ps = start()
    first = submit(out.state, "p1", ps)
    assert types(first.effects) == ["round.submission_accepted"]
    out = submit(first.state, "p2", ps)
    state = out.state
    assert state["round"]["phase"] == "judging"
    assert CancelTimer("submit") in out.effects and StartTimer("judge", 90) in out.effects
    view = rules.view(state, "p0")
    assert view["status"] == "judging" and len(view["submissions"]) == 2
    assert all(set(s) == {"submission_id", "white_card_texts"} for s in view["submissions"])


def test_czar_pick_scores_rotates_czar_and_refills_hands():
    out, ps = start()
    state = play_round(out.state, ps).state
    with pytest.raises(RuleError) as err:
        rules.apply(state, "p1", "pick_winner", {"round_id": state["round"]["id"],
                                                 "submission_id": "x"}, turn(ps))
    assert err.value.code == "NOT_CZAR"
    winning_sid = state["round"]["submission_ids"]["p2"]
    winning_text = state["cards"][state["round"]["submissions"]["p2"][0]]["text"]
    out = rules.apply(state, "p0", "pick_winner",
                      {"round_id": state["round"]["id"], "submission_id": winning_sid}, turn(ps))
    state = out.state
    assert state["scores"] == {"p0": 0, "p1": 0, "p2": 1}
    assert state["round"]["czar_id"] == "p1" and state["round"]["number"] == 2
    assert all(len(h) == 10 for h in state["hands"].values())
    assert state["last_result"]["winner_player_id"] == "p2"
    assert state["last_result"]["winning_texts"] == [winning_text]
    assert types(out.effects) == ["round.result", "round.started"]


def test_reaching_winning_score_ends_the_game():
    out, ps = start(config={"winning_score": 1})
    state = play_round(out.state, ps).state
    sid = state["round"]["submission_ids"]["p1"]
    out = rules.apply(state, "p0", "pick_winner", {"round_id": state["round"]["id"],
                                                  "submission_id": sid}, turn(ps))
    [end] = [e for e in out.effects if isinstance(e, EndGame)]
    assert end.winners == ["p1"]
    assert end.summary["reason"] == "winning_score_reached"
    assert end.summary["scoreboard"] == [{"player_id": "p0", "score": 0},
                                         {"player_id": "p1", "score": 1},
                                         {"player_id": "p2", "score": 0}]


def test_submit_timer_plays_for_slow_players():
    out, ps = start()
    state = submit(out.state, "p1", ps).state
    expected = state["hands"]["p2"][0]
    out = rules.on_timer(state, "submit", turn(ps))
    assert out.state["round"]["phase"] == "judging"
    assert out.state["round"]["submissions"]["p2"] == [expected]
    assert types(out.effects)[0] == "round.timer_expired"


def test_submit_timer_with_no_answers_skips_the_round():
    out, ps = start()
    out = rules.on_timer(out.state, "submit", turn(ps))
    # Everyone holds cards, so the timer plays for them; empty hands are the skip case.
    assert out.state["round"]["phase"] == "judging"
    state = start()[0].state
    for pid in ("p1", "p2"):
        state["hands"][pid] = []
    out = rules.on_timer(state, "submit", turn(ps))
    assert out.state["round"]["number"] == 2 and out.state["round"]["czar_id"] == "p1"


def test_judge_timer_picks_a_random_winner():
    out, ps = start()
    state = play_round(out.state, ps).state
    out = rules.on_timer(state, "judge", turn(ps))
    assert sum(out.state["scores"].values()) == 1
    assert types(out.effects)[:2] == ["round.judging_expired", "round.result"]


def test_stale_timer_names_do_nothing():
    out, ps = start()
    again = rules.on_timer(out.state, "judge", turn(ps))
    assert again.effects == [] and again.state["round"]["phase"] == "submitting"


def test_czar_leaving_skips_to_the_next_round():
    out, ps = start(n=4)
    state = submit(out.state, "p1", ps).state
    out = rules.on_player_left(state, "p0", turn(ps[1:]))
    state = out.state
    assert state["seats"] == ["p1", "p2", "p3"]
    assert state["round"]["number"] == 2 and state["round"]["czar_id"] == "p1"
    assert all(len(h) == 10 for h in state["hands"].values())


def test_last_missing_player_leaving_moves_to_judging():
    out, ps = start(n=4)
    state = submit(submit(out.state, "p1", ps).state, "p2", ps).state
    out = rules.on_player_left(state, "p3", turn(ps[:3]))
    assert out.state["round"]["phase"] == "judging"


def test_dropping_below_three_players_ends_the_game():
    out, ps = start()
    out = rules.on_player_left(out.state, "p2", turn(ps[:2]))
    [end] = [e for e in out.effects if isinstance(e, EndGame)]
    assert end.winners == [] and end.summary["reason"] == "not_enough_players"


def test_white_deck_reshuffles_discards_when_it_runs_out():
    out, ps = start(white=31)
    state = out.state
    for _ in range(3):
        state = play_round(state, ps).state
        czar = state["round"]["czar_id"]
        sid = next(iter(state["round"]["submission_ids"].values()))
        state = rules.apply(state, czar, "pick_winner",
                            {"round_id": state["round"]["id"], "submission_id": sid}, turn(ps)).state
        assert all(len(h) == 10 for h in state["hands"].values())
        in_hands = [c for h in state["hands"].values() for c in h]
        assert len(in_hands) == len(set(in_hands))


def test_bot_plays_cards_from_its_own_hand_and_only_once():
    out, ps = start(pick=1)
    state = out.state
    bot = "p1"  # p0 is the first czar.
    command, payload = rules.bot_move(rules.view(state, bot), bot, random.Random(3))
    assert command == "submit_cards" and payload["round_id"] == state["round"]["id"]
    assert len(payload["white_card_ids"]) == 1 and payload["white_card_ids"][0] in state["hands"][bot]
    state = rules.apply(state, bot, command, payload, turn(ps)).state
    assert rules.bot_move(rules.view(state, bot), bot, random.Random(3)) is None
    # The judge has nothing to do while answers come in.
    assert rules.bot_move(rules.view(state, "p0"), "p0", random.Random(3)) is None


def test_bot_plays_as_many_cards_as_the_black_card_asks():
    out, _ = start(pick=2)
    _, payload = rules.bot_move(rules.view(out.state, "p2"), "p2", random.Random(3))
    assert len(set(payload["white_card_ids"])) == 2


def test_bot_judge_picks_one_of_the_answers():
    out, ps = start()
    state = play_round(out.state, ps).state
    command, payload = rules.bot_move(rules.view(state, "p0"), "p0", random.Random(3))
    assert command == "pick_winner"
    assert payload["submission_id"] in state["round"]["submission_ids"].values()
    assert rules.bot_move(rules.view(state, "p1"), "p1", random.Random(3)) is None
    rules.apply(state, "p0", command, payload, turn(ps))  # The rules accept it.
