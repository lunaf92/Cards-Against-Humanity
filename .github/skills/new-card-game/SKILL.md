---
name: new-card-game
description: Add a new turn-based card game on the game framework (rules, registration, tests, screen). Use when starting or changing a game other than the framework itself.
---

# Add a new card game

## When to Use

Use this when Federico wants a new game (or a variant) on the framework in
`app/core/game/`. CAH (`app/games/cah/rules.py`) is the reference
implementation; `tests/core/toy_game.py` is the smallest complete example.

## Before writing code

Agree the rules with Federico first, one decision at a time (see "Working With
Federico" in AGENT.md). Pin down at least:

- Players: minimum, maximum, teams or individuals, any secret roles.
- Turn shape: everyone at once (like CAH) or one player at a time; how many
  steps a round has.
- Hidden information: what each player may and may not see. This becomes `view`.
- Cards: kinds (`CardInfo.kind`), extra fields (`CardInfo.data`), hand size,
  what happens when a deck runs out.
- Timers: which phases are timed and what happens when time runs out.
- Leaving: what a departure does in each phase, and when the game can't go on.
- End and scoring: who wins, and the `EndGame` summary the screen will show.

Write these down as a short rules summary and get his OK. Names, card texts
and art must be original: borrowing mechanics is fine, copying a published
game's name, cards or look is not.

## Steps

1. **Rules** in `app/games/<game_id>/rules.py`: subclass `GameRules`, set
   `game_id`, `name`, `min_players`, `max_players`, and implement
   `validate_config`, `setup`, `view`, `apply`, `on_timer`, `on_player_left`,
   and `bot_move` if the game should support host-added bots.
   - Plain functions over a JSON-friendly dict. Player ids are strings.
   - Randomness only from `ctx.rng`; time only from `ctx.now`.
   - Refuse moves with `RuleError(code, message, details)`.
   - Return effects: `Broadcast` / `Private` events for sounds and notices,
     `StartTimer` / `CancelTimer`, `EndGame(winners, summary)`.
   - If the room screen shows final scores, put `scoreboard:
     [{player_id, score}]` and `reason` in the `EndGame` summary; the room
     saves the scoreboard on the roster.
2. **Register** it in `app/games/__init__.py` with `register(MyRules())`.
3. **Rule tests** in `tests/games/test_<game_id>_rules.py`, with no server: call
   `setup` with a fixed `random.Random`, then `apply` / `on_timer` /
   `on_player_left`, and assert on state, effects and `view`. Cover every
   `RuleError`, every timer, departures in each phase, the end of the game,
   and that `view` never leaks another player's secrets.
4. **Room wiring**: rooms don't choose a game yet (`ROOM_GAME_ID` in
   `app/services/room_games.py`). Letting a room pick its game is a product
   and schema decision (a `rooms.game_id` column, lobby UI); propose it to
   Federico before doing it.
5. **Cards**: today cards come from decks as `Card(type, text, pick)`. A game
   needing other card fields needs a deck/card model change; propose it first.
6. **Frontend module** in `frontend/src/games/<game_id>/`, following
   `games/cah/`:
   - `types.ts`: the view and summary shapes, matching `view` and `EndGame`.
   - `<Game>Screen.tsx` (default export): draws from
     `useRoomStore((s) => s.game)!.view` and sends moves with
     `useRoomStore((s) => s.sendCommand)(command, payload)`. Reuse `Card`,
     `CardZoom`, `PlayerList`, `Reactions` and `useCountdown`.
   - `index.ts`: the `GameModule` (id, name, minPlayers, lazy `Screen`,
     `onEvent` for sounds and notices, `errorText`, optional `resultTitle`).
   - Register it in `games/index.ts`. Mobile-first: check at phone width.
7. **Docs**: add the game's commands, view and event types to
   `docs/websocket-protocol.md`, and anything new about the framework to
   `docs/framework.md`.

## Validation

- `poetry run pytest tests/games tests/core` (rules and runtime), then the full
  suite (see AGENT.md for running it without Docker).
- In `frontend/`: `npx tsc -b`, `npm run lint`, `npm test`, `npm run build`.
- Play a full game in a browser with three contexts at phone width (Playwright
  works well), including a page reload mid-game and a player leaving.
