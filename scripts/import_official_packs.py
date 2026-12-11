"""Rebuild scripts/card_packs/en/ from json-against-humanity's compact file.

Source: https://github.com/crhallberg/json-against-humanity (cah-all-compact.json).
Only packs marked official are kept; the fan-made packs are skipped.

A card belongs to one deck in the database, so each card is written to the
first pack it appears in, in PACK_ORDER order (Base Set, the six expansions,
the boxes, then everything else in source order). The Red and Blue boxes
reprint the expansions, so they keep only the cards the expansions lack.
Two texts count as the same card when they match ignoring case, punctuation
and spacing.

    curl -sSLo /tmp/cah-all-compact.json \\
      https://raw.githubusercontent.com/crhallberg/json-against-humanity/latest/cah-all-compact.json
    python -m scripts.import_official_packs /tmp/cah-all-compact.json

Then reseed with `python -m scripts.seed_cards`.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path

PACKS_DIR = Path(__file__).parent / "card_packs" / "en"
MAX_PICK = 3
# cards.text is VARCHAR(500); one 910-character joke prompt doesn't fit (or fit on a card).
MAX_TEXT = 500

# Source pack name -> (slug, display name). Slugs of packs we shipped before are
# kept, so existing decks (and rooms that picked them) carry over on reseed.
RENAMES: dict[str, tuple[str, str]] = {
    "CAH Base Set": ("base-game", "Base Set"),
    "CAH: First Expansion": ("the-first-expansion", "First Expansion"),
    "CAH: Second Expansion": ("the-second-expansion", "Second Expansion"),
    "CAH: Third Expansion": ("the-third-expansion", "Third Expansion"),
    "CAH: Fourth Expansion": ("the-fourth-expansion", "Fourth Expansion"),
    "CAH: Fifth Expansion": ("the-fifth-expansion", "Fifth Expansion"),
    "CAH: Sixth Expansion": ("the-sixth-expansion", "Sixth Expansion"),
    "CAH: Red Box Expansion": ("red-box-expansion", "Red Box Expansion"),
    "CAH: Blue Box Expansion": ("blue-box-expansion", "Blue Box Expansion"),
    "CAH: Green Box Expansion": ("green-box-expansion", "Green Box Expansion"),
    "Absurd Box Expansion": ("absurd-box-expansion", "Absurd Box Expansion"),
    "CAH: Box Expansion": ("box-expansion", "Box Expansion"),
    "CAH: Canadian Conversion Kit": ("canadian-conversion-kit", "Canadian Conversion Kit"),
    "CAH: Family Edition (Free Print & Play Public Beta)": ("family-edition", "Family Edition"),
    "90s Nostalgia Pack": ("90s-nostalgia-pack", "90s Nostalgia Pack"),
    "CAH: Hidden Gems Bundle: A Few New Cards We Crammed Into This Bundle Pack (Amazon Exclusive)": (
        "hidden-gems-bundle",
        "Hidden Gems Bundle",
    ),
    "Nerd Bundle: A Few More Cards For You Nerds (Target Exclusive)": ("nerd-bundle", "Nerd Bundle"),
}

# Packs whose cards win ties, in this order; all others follow in source order.
PACK_ORDER = [
    "CAH Base Set",
    "CAH: First Expansion",
    "CAH: Second Expansion",
    "CAH: Third Expansion",
    "CAH: Fourth Expansion",
    "CAH: Fifth Expansion",
    "CAH: Sixth Expansion",
    "CAH: Red Box Expansion",
    "CAH: Blue Box Expansion",
    "CAH: Green Box Expansion",
    "Absurd Box Expansion",
    "CAH: Box Expansion",
]

# Deck picker groups, by slug. Unlisted packs are "promo" (promos and oddities).
CATEGORIES: dict[str, list[str]] = {
    "core": [
        "base-game", "the-first-expansion", "the-second-expansion", "the-third-expansion",
        "the-fourth-expansion", "the-fifth-expansion", "the-sixth-expansion", "red-box-expansion",
        "blue-box-expansion", "green-box-expansion", "absurd-box-expansion", "box-expansion",
    ],
    "themed": [
        "geek-pack", "science-pack", "food-pack", "fantasy-pack", "sci-fi-pack", "dad-pack", "period-pack",
        "pride-pack", "weed-pack", "college-pack", "human-pack", "ass-pack", "theatre-pack",
        "theatre-pack-cats-musical-pack", "house-of-cards-pack", "tabletop-pack", "mass-effect-pack",
        "world-wide-web-pack", "jew-pack-chosen-people-pack", "90s-nostalgia-pack", "2000s-nostalgia-pack",
        "a-i-pack", "procedurally-generated-cards",
    ],
    "holiday": ["2012-holiday-pack", "2013-holiday-pack", "2014-holiday-pack", "seasons-greetings-pack"],
    "politics": [
        "vote-for-trump-pack", "vote-for-hillary-pack", "cards-against-humanity-saves-america-pack",
        "trump-bug-out-bag-post-trump-pack", "fascism-pack", "gen-con-2018-midterm-election-pack",
    ],
    "regional": ["uk-conversion-kit", "canadian-conversion-kit"],
    "family": ["family-edition"],
}
# Unofficial packs: (category, name regex), first match wins; the rest are "fan-party".
FAN_RULES: list[tuple[str, str]] = [
    ("fan-military", r"Disgruntled Decks|Charlie Foxtrot"),
    (
        "fan-politics",
        r"Trump|Hillary|Election|Bad Campaign|Voter's Choice|Fake News|Worst Card Game: 2016",
    ),
    (
        "fan-family",
        r"Kids Against Maturity|Kids Create Absurdity|Not Parent Approved|Babies vs|KinderPerfect"
        r"|Cads About Maternity|Fun in the Oven",
    ),
    (
        "fan-regional",
        r"South Africa|Colorado|Kiwis|Toronto|Carps & Angsty Manatee|Kentucky",
    ),
    (
        "fan-niche",
        r"Knitters|Catholic|JadedAid|Matrimony|Holidays|Hanukkah",
    ),
    # Look-alike expansion series (mostly volumes of 30 black / 80 white).
    (
        "fan-series",
        r"Crabs Adjust|Cakes Athirst|Crows Adopt|Carbs of the Huge|Cats Abiding|Clams Attempt|Cows (Against|Grilling)"
        r"|Clones Attack|Cocks Abreast|Crazy & Horrible|Guards Against|Pigs Against|Words Against Morality"
        r"|Bards Dispense|Blurbs Against|Cads Against Adulting",
    ),
]
FAN_ORDER_START = 1000

CATEGORY_OF = {slug: category for category, slugs in CATEGORIES.items() for slug in slugs}


def slug_and_name(source_name: str) -> tuple[str, str]:
    """Deck slug and display name for a source pack (drops the "CAH: " prefix)."""
    if source_name in RENAMES:
        return RENAMES[source_name]
    name = re.sub(r"^CAH:\s*", "", source_name).strip()
    slug = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name).lower()).strip("-")
    return slug[:60].rstrip("-"), name


def clean(text: str) -> str:
    """One line of text, with every blank written as ___ like our own prompts."""
    return re.sub(r"_+", "___", " ".join(str(text).split()))


def same_card_key(kind: str, text: str) -> tuple[str, str]:
    """Key that treats case, punctuation and spacing differences as the same card."""
    folded = unicodedata.normalize("NFKD", text).lower()
    return kind, re.sub(r"[^a-z0-9_]", "", re.sub(r"_+", "_", folded))


def blank_count(text: str) -> int:
    return len(re.findall(r"_{2,}", text))


def _cards(data: dict, pack: dict, seen: set[tuple[str, str]]) -> tuple[list[object], list[str]]:
    """A pack's cleaned black and white cards, minus any already in `seen` (which it extends)."""
    black: list[object] = []
    white: list[str] = []
    for index in pack["black"]:
        card = data["black"][index]
        text, pick = clean(card["text"]), int(card.get("pick", 1))
        key = same_card_key("black", text)
        # Prompts asking for more than 3 answers don't fit the game.
        if not text or len(text) > MAX_TEXT or pick > MAX_PICK or key in seen:
            continue
        seen.add(key)
        # Store the pick only where counting blanks would get it wrong.
        black.append(text if pick == max(1, blank_count(text)) else {"text": text, "pick": pick})
    for index in pack["white"]:
        raw = data["white"][index]
        text = clean(raw["text"] if isinstance(raw, dict) else raw)
        key = same_card_key("white", text)
        if not text or len(text) > MAX_TEXT or key in seen:
            continue
        seen.add(key)
        white.append(text)
    return black, white


def _official(data: dict, seen: set[tuple[str, str]]) -> list[tuple[str, dict]]:
    """Official packs in PACK_ORDER, deduplicated into `seen`."""
    official = [pack for pack in data["packs"] if pack.get("official")]
    rank = {name: i for i, name in enumerate(PACK_ORDER)}
    ordered = sorted(official, key=lambda p: (rank.get(p["name"], len(rank)), official.index(p)))
    packs: list[tuple[str, dict]] = []
    slugs: set[str] = set()
    for pack in ordered:
        slug, name = slug_and_name(pack["name"])
        if slug in slugs:
            raise SystemExit(f"Two packs map to slug {slug!r}")
        slugs.add(slug)
        black, white = _cards(data, pack, seen)
        if not black and not white:
            continue
        packs.append(
            (
                slug,
                {
                    "name": name,
                    "source_name": pack["name"],
                    "category": CATEGORY_OF.get(slug, "promo"),
                    "order": 0,
                    "language": "en",
                    "black_cards": black,
                    "white_cards": white,
                },
            )
        )
    # Display order: core packs in PACK_ORDER, then every other pack by name.
    core = [p for p in packs if p[1]["category"] == "core"]
    rest = sorted((p for p in packs if p[1]["category"] != "core"), key=lambda p: p[1]["name"].lower())
    for order, (_, content) in enumerate(core + rest):
        content["order"] = order
    return packs


def build_packs(data: dict) -> list[tuple[str, dict]]:
    """(slug, pack file content) for every official pack, cards deduplicated across packs."""
    return _official(data, set())


def fan_category(name: str) -> str:
    """Picker group of an unofficial pack, from its name (first matching rule wins)."""
    for category, pattern in FAN_RULES:
        if re.search(pattern, name, re.IGNORECASE):
            return category
    return "fan-party"


def build_fan_packs(data: dict) -> list[tuple[str, dict]]:
    """(slug, pack content) for the unofficial packs, minus cards any official pack has.

    These are other publishers' games with no open license, so they are never
    written to the repository: the seeder builds them in memory (--fan-packs).
    Slugs start with "fan-" so the seeder can tell them apart.
    """
    seen: set[tuple[str, str]] = set()
    _official(data, seen)
    packs: list[tuple[str, dict]] = []
    slugs: set[str] = set()
    for pack in (p for p in data["packs"] if not p.get("official")):
        base, name = slug_and_name(pack["name"])
        slug = f"fan-{base}"[:60].rstrip("-")
        while slug in slugs:
            slug = f"{slug}-2"
        slugs.add(slug)
        black, white = _cards(data, pack, seen)
        if not black and not white:
            continue
        packs.append(
            (
                slug,
                {
                    "name": name,
                    "source_name": pack["name"],
                    "category": fan_category(pack["name"]),
                    "order": 0,
                    "language": "en",
                    "black_cards": black,
                    "white_cards": white,
                },
            )
        )
    # After every official pack, by name.
    for order, content in enumerate(sorted((c for _, c in packs), key=lambda c: c["name"].lower())):
        content["order"] = FAN_ORDER_START + order
    return packs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="path to cah-all-compact.json")
    args = parser.parse_args()
    packs = build_packs(json.loads(args.source.read_text(encoding="utf-8")))
    for old in PACKS_DIR.glob("*.json"):
        old.unlink()
    for slug, content in packs:
        (PACKS_DIR / f"{slug}.json").write_text(
            json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    black = sum(len(c["black_cards"]) for _, c in packs)
    white = sum(len(c["white_cards"]) for _, c in packs)
    print(f"Wrote {len(packs)} packs, {black} black and {white} white cards, to {PACKS_DIR}", file=sys.stderr)


if __name__ == "__main__":
    main()
