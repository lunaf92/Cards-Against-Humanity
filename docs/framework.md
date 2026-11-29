# Game framework core

`app/core/game/` lets the server host turn-based card games other than CAH.
A game supplies only its rules; the framework handles storage, locking, timers,
delivery to players and reconnects.

Status: **step 3 of 4 done**. CAH runs on the core (`app/games/cah/rules.py`),
the room socket talks to the runtime, and the frontend is a shared room shell
with one plug-in screen per game (`frontend/src/games/`). Step 4, a throwaway
second game to prove the plug-in, is optional.

The old CAH tables (`game_rounds`, `submissions`) and Redis hand/deck keys are
no longer written. The tables stay until a later migration drops them.

## Pieces

| File | What it does |
| --- | --- |
| `rules.py` | `GameRules`, the contract a game implements, plus the effects it can return |
| `registry.py` | `register()` / `get_rules()` by `game_id` |
| `runtime.py` | `GameRuntime`: runs a game in a room and sends messages |
| `timers.py` | Named per-room timers that survive restarts |
| `app/models/game_state.py` | One `game_states` row per room (migration 008) |
| `app/games/` | The games; importing it registers them (`cah/rules.py`) |
| `app/services/room_games.py` | Rooms ↔ runtime: start a room's game, finish the room on game over, pass on departures |

## Writing a game

A game is a `GameRules` subclass of plain functions over a JSON `state` dict.
Player ids are strings. Rules never touch the database or sockets.

```python
class MyGame(GameRules):
    game_id = "my_game"
    name = "My game"
    min_players, max_players = 3, 10

    def validate_config(self, config): ...          # room settings, raise RuleError if bad
    def setup(self, ctx: SetupContext) -> Outcome: ...  # deal: ctx.players, ctx.cards, ctx.rng
    def view(self, state, player_id) -> dict: ...   # what this player may see
    def apply(self, state, player_id, command, payload, ctx) -> Outcome: ...  # a move
    def on_timer(self, state, name, ctx) -> Outcome: ...         # optional
    def on_player_left(self, state, player_id, ctx) -> Outcome: ...  # optional

register(MyGame())
```

An `Outcome` is the new state plus a list of effects:

- `Broadcast(event, payload)`: tell everyone something happened (sounds, animations).
- `Private(player_id, event, payload)`: tell one player something secret.
- `StartTimer(name, seconds)` / `CancelTimer(name)`: `on_timer` runs when it ends.
- `EndGame(winners, summary)`: one winner, a team, or nobody.

Refuse a move with `RuleError(code, message)`; only that player hears about it.

Hidden information lives in `view`: hands, secret roles, an answer only some
players know. Players never receive the raw state.

Randomness comes from `ctx.rng`, so tests can fix the seed.

## What the runtime guarantees

- Each change locks the room's row, calls the rules on a copy of the state,
  saves, commits, and only then arms timers and sends messages.
- After every change each player gets `game.state` with their own `view`,
  the version, the players and the timer deadlines. Clients can always just
  render the latest `game.state`.
- Effects arrive as `game.event` `{type, data}`, and the end as `game.over`.
- A timer that was replaced or cancelled is ignored if it fires anyway.
  `restore_timers()` re-arms timers on startup with the time they had left.
- If a player leaves and fewer than `min_players` remain, the game ends with
  `{"reason": "not_enough_players"}` unless the rules ended it themselves.
- A finished game can be replaced by calling `start` again (rematch).

## How a room plays a game

- The host sends `lobby.start_game`. `start_room_game` checks the room, loads the
  chosen decks' cards as `CardInfo`, seats players in join order and calls
  `GameRuntime.start`. Rooms don't choose a game yet; all play `ROOM_GAME_ID`.
- Players send `game.command` `{command, payload}`; the runtime hands it to the
  rules' `apply`.
- When a player's reconnect window runs out they leave the room, and the rules'
  `on_player_left` decides what happens to the game.
- On game over the room becomes `finished` and the summary's `scoreboard` (if
  the game provides one) is saved on the roster.

See docs/websocket-protocol.md for the message shapes.

## The frontend side of a game

The room page is a shared shell: lobby, socket, notices, reactions and a plain
game-over screen. Each game plugs in a `GameModule` from
`frontend/src/games/<game_id>/index.ts`, registered in `frontend/src/games/index.ts`:

```ts
export const myGame: GameModule = {
  id: 'my_game',               // same as GameRules.game_id
  name: 'My game',
  minPlayers: 3,
  Screen: lazy(() => import('./MyGameScreen')),   // loaded only when played
  onEvent({ type, data }, { meId, notify }) { ... },  // sounds and notices
  errorText: { NOT_YOUR_TURN: "It's not your turn." },
  resultTitle(result, { meId, players }) { ... },      // optional game-over heading
}
```

- The room page shows the `Screen` of the `game_id` in the latest `game.state`.
- A screen reads `useRoomStore((s) => s.game)!.view` (type it with the game's
  own view interface, as `games/cah/types.ts` does) and sends moves with
  `useRoomStore((s) => s.sendCommand)(command, payload)`.
- Shared building blocks: `Card`, `CardZoom`, `PlayerList`, `Reactions`
  (`AvatarRow`, `MuteButton`, `ReactionButton`), `useCountdown`, `playSound`.
- The game-over screen names the winners (or a team), shows the room's scores,
  and uses the module's `resultTitle` if it has one.

## Testing a game

Rules are plain functions, so most tests need no server:

```python
outcome = MyGame().setup(SetupContext(players, config, cards, random.Random(1), now))
outcome = MyGame().apply(outcome.state, players[0].id, "play", {...}, ctx)
```

For end-to-end tests, build a `GameRuntime` with the `test_db` session factory
and a recording sender, as in `tests/core/test_game_runtime.py`.
