# AGENT.md

## Purpose

Project-level operating rules for all contributors and coding agents working on this repository.

## Working With Federico (read first)

This is Federico's own project and he wants to shape it. Agents must:

- Work one plan step at a time and stop for his review before starting the next. "Start" or "go" approves the step in front of him, not the whole plan.
- Before building, surface the real choices (libraries, UX flows, visual design, architecture, protocol changes) as short options with a recommendation, and let him pick.
- If he asks a question mid-work, answer it and wait for his reply before continuing.
- Keep v1 scope in mind: friends playing in a browser on a self-hosted server at home. No app-store release.
- Card text, names and art must be original or openly licensed. New games may borrow mechanics from published games, never their names, cards or look.

## Project Status

- **Phase 1** (Backend Foundation) — ✅ Complete
- **Phase 2** (REST API — Cards & Rooms) — ✅ Complete
- **Phase 3** (WebSockets & Game Engine) — ✅ Complete
- **Phase 4** (Frontend Foundation) — ✅ Complete (web, React + Vite)
- **Phase 5** (Frontend Lobby & Matchmaking) — ✅ Complete
- **Phase 6** (Frontend Gameplay) — ✅ Complete
- **Phase 7** (Polish & NFRs) — Not started
- **Game framework** — Step 1 (core) ✅, step 2 (CAH on the core) ✅, step 3 (frontend shell with one screen per game) ✅, step 4 (optional toy second game) not started. Rooms can't choose a game yet; all play CAH. See `docs/framework.md`.
- **Bots** — the host can add server-played bots in a private lobby (`app/services/bots.py`, `GameRules.bot_move`).

Backend services (FastAPI, PostgreSQL, Redis) are fully operational and tested. The web frontend lives in `frontend/`.

## Repository Structure

```
/                        # Repo root
├── app/                 # FastAPI backend
│   ├── core/game/       # Game framework: rules contract, registry, runtime, timers
│   └── games/           # One package per game (cah/); importing app.games registers them
├── tests/               # Backend test suite (pytest, Docker-executed)
├── alembic/             # DB migrations
├── scripts/             # Seed and utility scripts
├── docs/                # Developer guide, protocol reference, roadmap, known risks
├── .envs/               # Environment files for compose services
├── frontend/            # React + Vite web app (games in frontend/src/games/<game_id>/)
└── docker-compose.yml
```

## Game Framework

The server hosts turn-based card games through a small framework (`app/core/game/`, guide in `docs/framework.md`). CAH is the first game on it.

- A game is a `GameRules` subclass of **plain functions** over a JSON `state` dict: `setup`, `view`, `apply`, and optionally `validate_config`, `on_timer`, `on_player_left`. Rules never touch the database, Redis or sockets.
- Rules return an `Outcome(state, effects)`. Effects: `Broadcast`, `Private`, `StartTimer`, `CancelTimer`, `EndGame`. Refuse a move by raising `RuleError(code, message)`.
- Hidden information lives in `view(state, player_id)`. Players never receive the raw state.
- `GameRuntime` (`app/core/game/runtime.py`) owns locking, saving to `game_states`, restart-safe timers and delivery. After every change it sends each player their own `game.state`, plus `game.event`s and `game.over`.
- Room glue is `app/services/room_games.py` (start a room's game, finish the room on game over, pass on departures). Rooms don't choose a game yet; all play `ROOM_GAME_ID`.
- Socket protocol: clients send `game.command` `{command, payload}`; see `docs/websocket-protocol.md`.
- To add a game, follow `.github/skills/new-card-game/SKILL.md`.
- Do not put game-specific logic in `RoomService`, `ws_rooms.py` or the runtime. If a game needs something the framework lacks, propose the framework change to Federico first.

## Non-Negotiable Rules

1. Docker-first execution only for backend work.
2. Tests are created early and run for every change.
3. Backward compatibility is preserved unless a breaking change is explicitly approved.
4. Documentation is updated with every non-trivial change.

## Docker-First Policy (Backend)

- Run the backend app, tests, linting, and scripts through Docker/Compose.
- Do not run backend services directly on the host machine.
- Prefer commands in this style:
  - `docker compose up --build`
  - `docker compose run --rm backend pytest`
  - `docker compose run --rm backend ruff check .`
  - `docker compose run --rm backend alembic upgrade head`

If a needed Docker command is missing, add it to project docs/scripts before continuing.

**Exception: cloud agent sessions without Docker.** Run the same commands on the host with local services:

- Start Redis (`redis-server --daemonize yes`) and Postgres, then `export REDIS_URL=redis://localhost:6379/0`.
- `poetry install --no-root`, then `poetry run pytest`. Most tests use in-memory SQLite; the websocket tests need Redis.
- `tests/test_schema_drift.py` needs a migrated Postgres reachable as host `postgres` (user `cah_user` / `cah_password`, db `cah_dev`); it skips itself otherwise.
- To play in a browser: `poetry run python -m scripts.seed_cards`, `poetry run uvicorn app.main:app --port 8000`, and `npx vite` in `frontend/`.

## Frontend Execution Policy

**Decided (2026-11)**: the frontend is a browser web app (React + Vite + TypeScript), not Expo/React Native. v1 target is friends playing in a browser on a self-hosted server; no app-store release.

- Run it from `frontend/`: `npm install`, then `npm run dev` (http://localhost:5173). The backend must be running via `docker compose up`.
- The app only talks to same-origin `/api` (REST, prefix stripped) and `/ws` (room sockets). Vite proxies both to `BACKEND_URL` (default `http://localhost:8000`) in dev; the reverse proxy does the same in production. Override with `VITE_API_BASE` / `VITE_WS_BASE` only if they live on another origin.
- Checks before committing: `npx tsc -b`, `npm run lint`, `npm test`, `npm run build`.

## Frontend State Management

**Decided**: use **Zustand** for all shared client state. Do not introduce Redux.

- Stores: `authStore` (session) and `roomStore` (room, players, game, socket). Server events are folded into state in `roomStore.applyEvent`; add new events there.
- `roomStore.game` holds the latest `game.state` for this player (any game). Game screens draw from `game.view` and send moves with `roomStore.sendCommand(command, payload)`. `game.event`s are for sounds and notices only and go to the game module's `onEvent`.
- Each game's frontend lives in `src/games/<game_id>/` as a `GameModule` (screen, events, error texts, game-over heading), registered in `src/games/index.ts`. Keep game-specific code out of `roomStore`, `RoomPage` and `views/`.
- Tokens live in `src/api/tokenStorage.ts` (localStorage, guarded). Never touch storage directly.
- `src/ws/roomSocket.ts` owns the socket: pings every 25 s, reconnects with backoff, refreshes the access token on close code 4401, and stops on 4403/4404. The server re-sends `room.state_sync` on every connect.

## Frontend Platform Target

- Mobile-first, works on desktop browsers. Test at phone width (e.g. Playwright `devices['iPhone 13']`).
- Card interaction: tap a card to open the zoom viewer (`components/CardZoom.tsx`), swipe between cards, act from there.
- Card visuals are original; do not copy art or branding from any published game.

## Testing and Regression Policy

- Write tests as part of implementation, not after the fact.
- For bug fixes, add a failing regression test first, then fix the code.
- Keep or improve test coverage for touched modules.
- Minimum test expectations per change:
  - Unit tests for business logic.
  - API tests for endpoint behavior and validation.
  - Regression tests for previously broken behavior.
- Do not merge changes that alter behavior without corresponding test updates.

### Backend Tests

- All tests executed via Docker: `docker compose run --rm backend pytest`
- WebSocket/disconnect tests are prone to race conditions in the aiosqlite test harness; prefer service-level tests for timeout/disconnect logic over websocket endpoint tests.
- Never monkeypatch `asyncio.sleep` globally: it also stalls aiosqlite commits. To skip the reconnect wait, patch `ws_rooms.RECONNECT_WINDOW_TTL` to 0.
- Game rules get pure tests with no server (`tests/games/`); the runtime is tested with a toy game (`tests/core/`); rooms running a game in `tests/services/test_room_games.py`.
- In websocket tests, each player receives `game.state` before the `game.event`s of the same change. Read in that order or the test blocks until a timer fires.

### Frontend Tests

- Use **vitest** + **@testing-library/react** for unit and component tests.
- Run from `frontend/`: `npm test`
- Test what the user sees and can interact with; do not test implementation details.
- Mock the WebSocket and API client in unit tests; use real backend for end-to-end validation.

## Compatibility Policy

- Preserve existing API contracts and payload shapes unless explicitly approved.
- If behavior must change, document it clearly and include migration notes.
- Ensure old clients do not break unexpectedly (status codes, required fields, event names).

## Documentation Policy

- Keep documentation in sync with implementation.
- Use FastAPI Swagger/OpenAPI as the API source of truth.
- For each endpoint, provide clear:
  - request/response models
  - status codes
  - validation constraints
  - examples when behavior is not obvious
- Keep `docs/implementation-plan.md` aligned with delivered behavior.
- WebSocket event contracts (event names, payload shapes) are documented in `docs/websocket-protocol.md` and `docs/guide/14-realtime-protocol-quick-reference.md`. Do not change event names without updating those documents and all frontend consumers.
- Known gap: the chapters in `docs/guide/` (05, 06, 10, 14) still describe the pre-framework round events (`game.submit_cards`, `round.started` as a top-level event...). `docs/websocket-protocol.md` and `docs/framework.md` are current.

## Phase-Close Documentation Protocol

- At the end of every completed phase, update `AGENT.md` with any new execution standards, constraints, and quality gates introduced during that phase.
- **Do not create new freestanding `docs/PHASE_N.md`-style files.** That pattern rotted in practice — three of them (covering Phases 1–3) went stale and were deleted once the developer guide superseded them. Route what would have gone into one of those into the existing structure instead:
  - What was implemented, architecture/flow explanations, and file/line references for key logic paths → the relevant chapter under `docs/guide/`. Only add a new chapter if the change doesn't fit any existing one — if you do, update `docs/guide/README.md` and `docs/guide/TOC.md` to index it.
  - Notable design decisions and their tradeoffs → `docs/guide/13-architecture-decision-log.md`.
  - Newly discovered risks, deferred work, or known limitations → `docs/known-risks-and-technical-debt.md`.
  - Protocol/contract changes (WebSocket events, REST payloads) → `docs/websocket-protocol.md` and `docs/guide/14-realtime-protocol-quick-reference.md`.
  - Changes to what's next or milestone sequencing → `docs/development-roadmap.md` and `docs/implementation-plan.md`.
- For non-boilerplate code, include implementation-focused explanations similar in depth to the auth/revocation documentation style already used in `docs/`.
- Keep these updates actionable: include verification steps and expected outcomes, same bar a standalone phase doc would have had.

## Code Comment Policy

- Add a one-line comment above any non-trivial function or complex logic block.
- Keep comments intent-focused (why/constraint), not line-by-line restatements.
- Update comments when behavior changes.

## Definition of Done

A task is complete only when all are true:

1. Implementation works (backend: in Docker; frontend: in the browser at phone width).
2. Relevant tests are added/updated and pass.
3. Regression risk is covered by tests.
4. Swagger/OpenAPI docs are accurate (for backend changes).
5. Project docs are updated for non-trivial changes.
6. When a phase is completed, its documentation is folded into the existing `docs/` structure per the Phase-Close Documentation Protocol above — not written as a new freestanding file.

## PR Checklist

- [ ] Runs fully (backend: Docker/Compose; frontend: `npm run dev` + browser)
- [ ] Tests added early and passing
- [ ] Regression tests included where needed
- [ ] Backward compatibility reviewed
- [ ] Swagger/OpenAPI updated (backend)
- [ ] Non-trivial functions include one-line intent comments
- [ ] `docs/implementation-plan.md` updated if scope changed
- [ ] Non-boilerplate implementations documented in the relevant existing `docs/` file (guide chapter, ADR log, protocol reference, or known-risks doc) — no new freestanding `docs/PHASE_N.md`-style file
