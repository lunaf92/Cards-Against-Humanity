# Game framework core

`app/core/game/` lets the server host turn-based card games other than CAH.
A game supplies only its rules; the framework handles storage, locking, timers,
delivery to players and reconnects.

Status: **step 1 of 4**. The core exists and is tested with a toy game
(`tests/core/toy_game.py`). CAH still runs on its own code and tables; moving
it onto the core is step 2, and wiring the websocket and the frontend shell
comes with steps 2 and 3.

## Pieces

| File | What it does |
| --- | --- |
| `rules.py` | `GameRules`, the contract a game implements, plus the effects it can return |
| `registry.py` | `register()` / `get_rules()` by `game_id` |
| `runtime.py` | `GameRuntime`: runs a game in a room and sends messages |
| `timers.py` | Named per-room timers that survive restarts |
| `app/models/game_state.py` | One `game_states` row per room (migration 008) |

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

## Testing a game

Rules are plain functions, so most tests need no server:

```python
outcome = MyGame().setup(SetupContext(players, config, cards, random.Random(1), now))
outcome = MyGame().apply(outcome.state, players[0].id, "play", {...}, ctx)
```

For end-to-end tests, build a `GameRuntime` with the `test_db` session factory
and a recording sender, as in `tests/core/test_game_runtime.py`.
