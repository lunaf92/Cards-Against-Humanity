"""Tests for the card pack seeder and the official pack importer."""
import json

from sqlalchemy import func, select

from app.models import Card, Deck
from scripts.import_official_packs import build_fan_packs, build_packs, fan_category
from scripts.seed_cards import (
    available_packs,
    black_card,
    insert_cards,
    load_cards,
    load_fan_packs,
    pick_for,
    prune_decks,
    read_pack,
    resolve_packs,
)

CORE = {
    "base-game", "the-first-expansion", "the-second-expansion", "the-third-expansion",
    "the-fourth-expansion", "the-fifth-expansion", "the-sixth-expansion", "red-box-expansion",
    "blue-box-expansion", "green-box-expansion", "absurd-box-expansion", "box-expansion",
}


def test_pick_counts_blanks():
    assert pick_for("Why can't I sleep at night?") == 1
    assert pick_for("TSA guidelines now prohibit ___ on airplanes.") == 1
    assert pick_for("When I was tripping on acid, ___ turned into ___.") == 2
    assert pick_for("___ + ___ = ___.") == 3


def test_black_card_takes_explicit_pick():
    assert black_card("Make a haiku.") == ("Make a haiku.", 1)
    assert black_card({"text": "Make a haiku.", "pick": 3}) == ("Make a haiku.", 3)
    assert black_card({"text": "One ___ two ___", "pick": 9}) == ("One ___ two ___", 3)


def test_every_pack_is_seeded_base_set_first():
    slugs = resolve_packs(None)
    assert set(slugs) == set(available_packs()) and len(slugs) == 71
    assert slugs[0] == "base-game"
    assert resolve_packs("all") == slugs


def test_pack_categories():
    packs = available_packs()
    categories = {slug: read_pack(path)["category"] for slug, path in packs.items()}
    assert {slug for slug, c in categories.items() if c == "core"} == CORE
    assert categories["family-edition"] == "family"
    assert set(categories.values()) == {"core", "themed", "holiday", "politics", "promo", "regional", "family"}


def test_all_packs_have_no_duplicates_and_enough_cards():
    cards = load_cards(resolve_packs(None))
    black = [c for c in cards if c.type == "black"]
    white = [c for c in cards if c.type == "white"]
    assert len(black) >= 900 and len(white) >= 4000
    assert {c.pick for c in black} == {1, 2, 3}
    keys = [(c.type, c.text.lower()) for c in cards]
    assert len(keys) == len(set(keys))
    assert max(len(c.text) for c in cards) <= 500
    core = [c for c in cards if c.pack in CORE]
    assert len([c for c in core if c.type == "black"]) >= 600


async def test_seeding_twice_adds_nothing(test_db):
    cards = load_cards(["base-game"])
    data = read_pack(available_packs()["base-game"])
    async with test_db() as session:
        first = await insert_cards(session, cards)
    async with test_db() as session:
        second = await insert_cards(session, cards)
        total = (await session.execute(select(func.count()).select_from(Card))).scalar_one()
    assert first == (len(data["black_cards"]), len(data["white_cards"]), 0)
    assert second == (0, 0, 0)
    assert total == len(cards)


async def test_seeding_creates_one_public_deck_per_pack(test_db):
    cards = load_cards(["base-game", "2012-holiday-pack"])
    async with test_db() as session:
        await insert_cards(session, cards)
        decks = {d.slug: d for d in (await session.execute(select(Deck))).scalars()}
    assert set(decks) == {"base-game", "2012-holiday-pack"}
    assert decks["base-game"].name == "Base Set"
    assert decks["base-game"].category == "core" and decks["base-game"].sort_order == 0
    assert decks["2012-holiday-pack"].category == "holiday"
    assert all(d.is_public and d.owner_id is None for d in decks.values())


async def test_reseed_moves_cards_and_drops_ones_the_pack_lost(test_db):
    async with test_db() as session:
        old_base = Deck(slug="base-game", name="Base Game", owner_id=None, is_public=True)
        old_pack = Deck(slug="the-old-pack", name="Old Pack", owner_id=None, is_public=True)
        german = Deck(slug="grundspiel", name="Grundspiel", language="de", owner_id=None, is_public=True)
        mine = Deck(slug=None, name="Mine", owner_id=None, is_public=False)
        session.add_all([old_base, old_pack, german, mine])
        await session.flush()
        session.add_all(
            [
                # Seeded before decks existed: gets its deck.
                Card(type="white", text="A windmill full of corpses.", pick=1, language="en", is_default=True),
                # In another built-in deck: moves to base-game.
                Card(type="white", text="Being on fire.", language="en", is_default=True, deck_id=old_pack.id),
                # Old wording the new base set doesn't list: deleted.
                Card(type="white", text="An old wording nobody has.", language="en", is_default=True, deck_id=old_base.id),
                # Untagged and in no pack: left alone.
                Card(type="white", text="Something no pack has.", language="en", is_default=True),
            ]
        )
        await session.commit()
    async with test_db() as session:
        black, white, moved = await insert_cards(session, load_cards(["base-game"]))
        removed = await prune_decks(session)
        deck = (await session.execute(select(Deck).where(Deck.slug == "base-game"))).scalar_one()
        texts = dict((await session.execute(select(Card.text, Card.deck_id))).all())
        slugs = set((await session.execute(select(Deck.slug))).scalars())
    assert moved == 2
    assert texts["A windmill full of corpses."] == deck.id
    assert texts["Being on fire."] == deck.id
    assert "An old wording nobody has." not in texts
    assert texts["Something no pack has."] is None
    assert sorted(removed) == ["Grundspiel", "Old Pack"]
    assert slugs == {"base-game", None}


def _source(packs, black, white):
    return {"packs": packs, "black": black, "white": white}


def test_importer_dedupes_in_pack_order_and_skips_fan_packs():
    data = _source(
        packs=[
            {"name": "Fan Pack", "official": False, "black": [], "white": [3]},
            {"name": "CAH: Red Box Expansion", "official": True, "black": [1], "white": [1, 2]},
            {"name": "CAH Base Set", "official": True, "black": [0, 2], "white": [0]},
        ],
        black=[
            {"text": "Why _?", "pick": 1},
            {"text": "One _, two _, three _, four _.", "pick": 4},
            {"text": "Make a haiku.", "pick": 3},
        ],
        white=["Being on fire.", "being  on fire", "A new card.\nTwo lines.", "Fan card."],
    )
    packs = dict(build_packs(data))
    assert list(packs) == ["base-game", "red-box-expansion"]
    base, red = packs["base-game"], packs["red-box-expansion"]
    assert base["name"] == "Base Set" and base["category"] == "core" and base["order"] == 0
    assert base["black_cards"] == ["Why ___?", {"text": "Make a haiku.", "pick": 3}]
    assert base["white_cards"] == ["Being on fire."]
    # The pick-4 prompt is dropped; the reworded duplicate stays in Base Set.
    assert red["black_cards"] == [] and red["white_cards"] == ["A new card. Two lines."]
    json.dumps(packs)


def _fan_source():
    return _source(
        packs=[
            {"name": "CAH Base Set", "official": True, "black": [0], "white": [0]},
            {"name": "Evil Party Game", "official": False, "black": [0, 1], "white": [0, 1]},
            {"name": "Disgruntled Decks: Navy Edition", "official": False, "black": [], "white": [2]},
        ],
        black=[{"text": "Why _?", "pick": 1}, {"text": "Fan prompt _.", "pick": 1}],
        white=["Being on fire.", "A fan answer.", "Swabbing the deck."],
    )


def test_fan_packs_skip_official_cards_and_get_fan_categories():
    packs = dict(build_fan_packs(_fan_source()))
    assert set(packs) == {"fan-evil-party-game", "fan-disgruntled-decks-navy-edition"}
    party = packs["fan-evil-party-game"]
    assert party["black_cards"] == ["Fan prompt ___."] and party["white_cards"] == ["A fan answer."]
    assert party["category"] == "fan-party" and party["order"] >= 1000
    assert packs["fan-disgruntled-decks-navy-edition"]["category"] == "fan-military"
    assert fan_category("Humanity Hates Trump: Base Set") == "fan-politics"
    assert fan_category("Crabs Adjust Humidity: Volume 1") == "fan-series"


async def test_fan_decks_survive_plain_reseeds(test_db, tmp_path):
    source = tmp_path / "all.json"
    source.write_text(json.dumps(_fan_source()), encoding="utf-8")
    fan = load_fan_packs(str(source))
    async with test_db() as session:
        session.add(Deck(slug="fan-gone-game", name="Gone Game", owner_id=None, is_public=True))
        await session.flush()
        await insert_cards(session, load_cards(list(fan), extra=fan), fan)
        assert await prune_decks(session) == []
        assert await prune_decks(session, set(fan)) == ["Gone Game"]
        decks = {d.slug: d for d in (await session.execute(select(Deck))).scalars()}
    assert set(decks) == set(fan)
    assert decks["fan-evil-party-game"].category == "fan-party"
