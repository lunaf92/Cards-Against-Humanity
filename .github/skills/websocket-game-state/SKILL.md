---
name: websocket-game-state
description: The room WebSocket, game.state / game.event / game.command, and how the web frontend's roomStore folds them into state. Use when touching ws_rooms.py, the runtime's messages, roomStore or a game screen.
---

# Room socket and game state

## When to Use

Use this when changing the room socket (`app/routers/ws_rooms.py`), what the
game runtime sends (`app/core/game/runtime.py`), the frontend socket client
(`frontend/src/ws/roomSocket.ts`), `roomStore`, or a game screen.

The message contract is `docs/websocket-protocol.md`; keep it in sync.

## Server side

- One socket per player per room: `/ws/rooms/{room_id}?token=...`. On connect
  the server sends `room.connected` then `room.state_sync` (room, players and
  this player's own `game` state, or `null` before the first game).
- Room-level events (presence, host, config, matchmaking, reactions,
  reconnect windows) stay in `ws_rooms.py`.
- Everything about a game goes through the runtime. The router only handles
  `lobby.start_game` (via `room_games.start_room_game`) and `game.command`
  (via `game_runtime.command`). Do not add game-specific handlers to the router.
- The runtime commits before it sends anything, then sends, in this order:
  each player's `game.state`, then `game.event`s, then `game.over`.
- Refused moves come back as `error` to the mover only, with their
  `correlation_id`.
- Timers are in-process (`app/core/game/timers.py`), saved with the state and
  re-armed on startup with the time they had left. The app must run as a
  single process.
- When a player's reconnect window (60 s) runs out, `RoomService.remove_player`
  takes them out of the room and the game's `on_player_left` decides the rest.

## Frontend side

- `RoomSocket` owns the connection: ping every 25 s, reconnect with backoff,
  token refresh on close 4401, stop on 4403/4404.
- `roomStore.applyEvent` folds every server event into state:
  - `room.state_sync` replaces room, players and `game`.
  - `game.state` replaces `game`, ignoring a copy older than the current
    `version`.
  - `game.event` goes to the running game's module (`onEvent` in
    `src/games/<game_id>/index.ts`) for sounds and notices only. The screen
    never depends on an event arriving; it draws from `game.view`.
  - `game.over` sets `gameOver` from the result summary and finishes the room.
- `RoomPage` shows the lobby, the running game's `Screen` (picked by
  `game.game_id`, lazy-loaded) or the shared game-over screen.
- Screens read the store and call actions (`sendCommand`, `startGame`,
  `sendReaction`); they never touch the socket.
- Unknown events are ignored, so the server can add new ones.

## Expected Validation

- Store tests in `frontend/src/stores/roomStore.test.ts` for new events.
- Websocket endpoint tests in `tests/endpoints/test_ws_rooms.py` read each
  player's `game.state` before that change's `game.event`s.
- End to end: three browser contexts at phone width through a full round,
  plus a reload mid-game.
