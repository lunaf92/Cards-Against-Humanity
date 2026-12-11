# 13) Architecture Decision Log

This chapter records key architectural choices and why they were made.

## ADR-001: Docker-First Execution

Decision:

- run backend app, tests, and migrations via Docker Compose

Why:

- consistent runtime across developers
- avoids host-environment drift
- keeps service dependencies (Postgres/Redis) predictable

Where this is encoded:

- [../../AGENT.md](../../AGENT.md)
- [../../docker-compose.yml](../../docker-compose.yml)

## ADR-002: Thin Routers, Service-Centric Business Logic

Decision:

- routers manage transport concerns only; service layer owns domain logic

Why:

- testability of state transitions
- cleaner separation of concerns
- easier protocol evolution

Where this is encoded:

- routers: [../../app/routers](../../app/routers)
- services: [../../app/services](../../app/services)

## ADR-003: JWT + Server-Side Revocation

Decision:

- use JWT access/refresh tokens, with JTI revocation table for immediate invalidation

Why:

- supports real logout and token invalidation before expiry
- improves security for compromised tokens

Tradeoff:

- revocation lookup on protected requests

Where this is encoded:

- [../../app/services/auth.py](../../app/services/auth.py)
- [../../app/core/dependencies.py](../../app/core/dependencies.py)
- [../../app/models/token_revocation.py](../../app/models/token_revocation.py)

## ADR-004: PostgreSQL for Durable State, Redis for Ephemeral Game State

Decision:

- keep durable business entities in PostgreSQL
- keep deck/hand/reconnect markers/matchmaking queue in Redis

Why:

- fast read/write loop for real-time gameplay
- reduced DB contention on high-frequency card operations
- natural fit for TTL and queue semantics

Tradeoff:

- Redis state is operationally separate from SQL state

Where this is encoded:

- SQL models: [../../app/models](../../app/models)
- Redis state logic: [../../app/services/rooms.py](../../app/services/rooms.py)

## ADR-005: Redis Pub/Sub for Cross-Instance WebSocket Fanout

Decision:

- publish room events to `ws:room:{room_id}` and bridge to local sockets in each instance

Why:

- supports horizontal scaling without sticky event routing logic
- keeps event fanout simple and room-scoped

Tradeoff:

- pub/sub is not durable messaging

Where this is encoded:

- [../../app/services/ws_connection_manager.py](../../app/services/ws_connection_manager.py)
- startup lifecycle in [../../app/main.py](../../app/main.py)

## ADR-006: Matchmaking Countdown Driven by Background Worker

Decision:

- evaluate matchmaking lobby transitions in a periodic worker tick

Why:

- server-authoritative countdown behavior
- independent from any specific websocket client connection

Tradeoff:

- eventual consistency bounded by poll interval

Where this is encoded:

- [../../app/workers/matchmaking.py](../../app/workers/matchmaking.py)
- [../../app/services/rooms.py](../../app/services/rooms.py)

## ADR-007: Round Timers as In-Process Async Tasks

Decision:

- create one asyncio timer task per active round in websocket layer

Why:

- simple coupling to round lifecycle
- easy cancelation when all submissions arrive

Tradeoff:

- timer lifecycle tied to app process instance

Where this is encoded:

- [../../app/routers/ws_rooms.py](../../app/routers/ws_rooms.py)

## ADR-008: Czar Timeout Skips Waiting Round

Decision:

- if active czar times out during waiting state, skip the round and rotate czar

Why:

- prevents gameplay deadlock
- preserves momentum for remaining players

Where this is encoded:

- [../../app/services/rooms.py](../../app/services/rooms.py)
- regression test in [../../tests/services/test_rooms_gameplay.py](../../tests/services/test_rooms_gameplay.py)

## ADR-009: Contract Stability via Pydantic Schemas and WS Envelope

Decision:

- enforce explicit request/response models and a standard websocket event envelope

Why:

- predictable integration surface for frontend clients
- easier backward-compatibility management

Where this is encoded:

- [../../app/schemas](../../app/schemas)
- protocol docs in [../websocket-protocol.md](../websocket-protocol.md)

## ADR-010: Join-Order Determinism for Host and Czar Rotation

Decision:

- use `join_order` as canonical ordering for host handoff and czar selection

Why:

- deterministic, debuggable multiplayer behavior
- avoids hidden arbitration rules

Where this is encoded:

- [../../app/models/room_player.py](../../app/models/room_player.py)
- [../../app/services/rooms.py](../../app/services/rooms.py)

## ADR-011: Bots Run Inside the Game Server

Decision (2026-12, chosen by Federico):

- bots are room members the server plays itself, not separate clients that log in
- games opt in with `GameRules.bot_move(view, player_id, rng)`; the runtime asks
  after every change and plays the move after a 2 to 4 s pause
- bot accounts are shared `users` rows (`is_bot`), one per name, created on demand

Why:

- nothing extra to run or keep alive on the home server, no password to manage
- bots can't drop out on a socket disconnect (the lobby disconnect gap) or take the host role
- bots decide from their own `view`, so they can't cheat

Tradeoffs:

- pending bot moves are in-process tasks like game timers (single-process
  deployment, see known risks §1); `restore_timers()` re-asks after a restart
- bots play randomly; smarter bots would only change `bot_move`

Where this is encoded:

- [../../app/core/game/runtime.py](../../app/core/game/runtime.py) (`_wake_bots`, `_bot_turn`)
- [../../app/services/bots.py](../../app/services/bots.py)
- [../../app/games/cah/rules.py](../../app/games/cah/rules.py) (`bot_move`)

## ADR-012: Official Packs From json-against-humanity, Grouped by Category

Decision (2026-12, chosen by Federico):

- the English built-in packs are the 71 official packs of
  [json-against-humanity](https://github.com/crhallberg/json-against-humanity)
  (`cah-all-compact.json`, packs with `official: true`); the 134 fan packs are skipped
- they replace the earlier BixelPitch snapshot, including its German pack
- a card that appears in several packs is kept only in the first one, in the order
  Base Set, First to Sixth Expansion, Red/Blue/Green/Absurd box, the rest; "same card"
  ignores case, punctuation and spacing
- each pack has a category; the deck picker and the Packs page fold packs by category
  with a search box, and only the `core` category is on by default in new rooms

Why:

- one consistent source: about 1,540 of our 1,840 old English cards were in it with
  small wording differences, so keeping both would deal near-duplicates
- a card belongs to one deck (`cards.deck_id`), so overlap had to be resolved somewhere;
  the reprint boxes keep only the cards the expansions lack
- 71 packs in a flat list are hard to scan on a phone

Tradeoffs:

- box decks don't hold their full printed contents (Box Expansion has no black cards left)
- reseeding deletes the old English cards and the decks no longer bundled; rooms that
  picked a removed deck fall back to the defaults, past rounds lose their prompt link
- prompts asking for more than 3 answers and one 910-character prompt are skipped

Addendum (2026-12, Federico): the 134 unofficial packs are other publishers'
games with no open license. They stay out of git; `seed_cards --fan-packs`
downloads the source and builds them in memory (`build_fan_packs`), deduplicated
against the official cards, as `fan-` decks with `fan-*` categories shown in an
"Other games" section. Plain reseeds never prune `fan-` decks.

Where this is encoded:

- `scripts/import_official_packs.py` (conversion, dedupe, categories, display order)
- `scripts/seed_cards.py` (sync), `app/services/decks.py` (`DEFAULT_CATEGORY`)
- migration `011` (`decks.category`, `decks.sort_order`)
- `frontend/src/components/deckGroups.ts`, `DeckPicker.tsx`, `pages/PacksPage.tsx`
