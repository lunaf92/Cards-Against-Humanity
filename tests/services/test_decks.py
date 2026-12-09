"""Which decks a room may use. Dealing from them: tests/services/test_room_games.py."""
import asyncio

import pytest
from fastapi import HTTPException

from app.models import Card, Deck, DeckMember
from app.services.decks import DeckService
from tests.services.test_rooms_gameplay import _create_room_with_players, _create_users


async def _deck(session, name, *, black=1, white=30, owner=None, slug=None, public=False, category=None) -> Deck:
    deck = Deck(name=name, slug=slug, owner_id=owner, is_public=public or owner is None, category=category)
    session.add(deck)
    await session.flush()
    session.add_all(Card(type="black", text=f"{name} prompt {i} _", pick=1, is_default=owner is None, deck_id=deck.id) for i in range(black))
    session.add_all(Card(type="white", text=f"{name} answer {i}", is_default=owner is None, deck_id=deck.id) for i in range(white))
    await session.flush()
    return deck


def test_default_selection_is_builtin_without_family_edition(test_db):
    async def _run():
        async with test_db() as session:
            users = await _create_users(session, 3, "dflt")
            room = await _create_room_with_players(session, users)
            base = await _deck(session, "Base", slug="base-game")
            await _deck(session, "Family", slug="family-edition")
            await _deck(session, "Mine", owner=users[0].id)
            assert await DeckService.room_deck_ids(session, room.id) == [base.id]

    asyncio.run(_run())


def test_default_selection_is_core_packs_once_packs_have_categories(test_db):
    async def _run():
        async with test_db() as session:
            users = await _create_users(session, 3, "core")
            room = await _create_room_with_players(session, users)
            base = await _deck(session, "Base", slug="base-game", category="core")
            first = await _deck(session, "First", slug="the-first-expansion", category="core")
            await _deck(session, "Holiday", slug="2012-holiday-pack", category="holiday")
            await _deck(session, "Family", slug="family-edition", category="family")
            assert set(await DeckService.room_deck_ids(session, room.id)) == {base.id, first.id}
            usable = {d["name"]: d for d in await DeckService.usable_decks(session, users[0].id)}
            assert usable["Holiday"]["category"] == "holiday" and not usable["Holiday"]["is_default"]
            assert usable["First"]["is_default"]

    asyncio.run(_run())


def test_host_can_use_builtin_own_and_coedited_decks_only(test_db):
    async def _run():
        async with test_db() as session:
            users = await _create_users(session, 3, "acc")
            room = await _create_room_with_players(session, users)
            base = await _deck(session, "Base", slug="base-game")
            own = await _deck(session, "Own", owner=users[0].id)
            shared = await _deck(session, "Shared", owner=users[1].id)
            session.add(DeckMember(deck_id=shared.id, user_id=users[0].id))
            other = await _deck(session, "Other", owner=users[2].id, public=True)
            await session.flush()

            await DeckService.set_room_decks(session, room, [base.id, own.id, shared.id], users[0].id)
            assert set(await DeckService.room_deck_ids(session, room.id)) == {base.id, own.id, shared.id}
            with pytest.raises(HTTPException) as err:
                await DeckService.set_room_decks(session, room, [other.id], users[0].id)
            assert err.value.status_code == 404

            usable = {d["name"]: d for d in await DeckService.usable_decks(session, users[0].id)}
            assert set(usable) == {"Base", "Own", "Shared"}
            assert usable["Base"]["is_default"] and not usable["Own"]["is_default"]
            assert usable["Own"]["is_owner"] and not usable["Shared"]["is_owner"]
            assert usable["Own"]["white_count"] == 30

    asyncio.run(_run())
