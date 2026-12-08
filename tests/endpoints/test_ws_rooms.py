"""WebSocket room endpoint tests."""

import asyncio
from uuid import UUID, uuid4

from fastapi import status
from starlette.websockets import WebSocketDisconnect

from app.models import Card, Room
from app.routers import rooms as rooms_router
from app.services.rooms import RoomService
from app.routers import ws_rooms as ws_rooms_router


class _FakeRedisClient:
    """Minimal async fake Redis client supporting sorted-set queue operations."""

    def __init__(self):
        self._queue: dict[str, float] = {}
        self._data: dict[str, str] = {}

    async def zadd(self, key: str, mapping: dict[str, float]):
        assert key == "matchmaking:queue"
        self._queue.update(mapping)

    async def zcard(self, key: str):
        assert key == "matchmaking:queue"
        return len(self._queue)

    async def zrange(self, key: str, start: int, end: int):
        assert key == "matchmaking:queue"
        ordered = sorted(self._queue.items(), key=lambda item: (item[1], item[0]))
        if end == -1:
            items = ordered[start:]
        else:
            items = ordered[start : end + 1]
        return [member for member, _ in items]

    async def zrem(self, key: str, member: str):
        assert key == "matchmaking:queue"
        if member in self._queue:
            self._queue.pop(member)
            return 1
        return 0

    async def setex(self, key: str, seconds: int, value: str):
        self._data[key] = value

    async def exists(self, key: str) -> int:
        return 1 if key in self._data else 0

    async def delete(self, key: str) -> int:
        if key in self._data:
            del self._data[key]
            return 1
        return 0

    async def set(self, key: str, value: str, ex: int | None = None):
        self._data[key] = value

    async def get(self, key: str) -> str | None:
        return self._data.get(key)

    async def aclose(self):
        pass

    async def close(self):
        pass


def _register_and_get_access_token(client, username: str, email: str | None = None) -> str:
    """Create a user through API and return access token."""
    payload = {
        "username": username,
        "password": "securepass123",
    }
    if email:
        payload["email"] = email

    response = client.post("/auth/register", json=payload)
    assert response.status_code == status.HTTP_201_CREATED
    return response.json()["access_token"]


def _auth_headers(token: str) -> dict[str, str]:
    """Build bearer auth headers for protected endpoints."""
    return {"Authorization": f"Bearer {token}"}


def _create_private_room(client, token: str) -> str:
    """Create a private room and return room ID."""
    room_id, _room_code = _create_private_room_with_code(client, token)
    return room_id


def _create_private_room_with_code(
    client,
    token: str,
    *,
    winning_score: int = 8,
) -> tuple[str, str]:
    """Create a private room and return room ID and join code."""
    response = client.post(
        "/rooms",
        headers=_auth_headers(token),
        json={
            "password": "roompass",
            "max_players": 6,
            "winning_score": winning_score,
            "round_timer_seconds": 90,
        },
    )
    assert response.status_code == status.HTTP_201_CREATED
    payload = response.json()
    return payload["id"], payload["code"]


def _join_room(client, token: str, code: str, password: str) -> None:
    """Join existing room by invite code."""
    response = client.post(
        "/rooms/join",
        headers=_auth_headers(token),
        json={"code": code, "password": password},
    )
    assert response.status_code == status.HTTP_200_OK


def _seed_cards(test_db, *, black_cards: list[tuple[str, int]], white_cards: list[str]) -> list[str]:
    """Seed cards needed by websocket tests and return white card ids."""

    async def _seed() -> list[str]:
        async with test_db() as session:
            cards = [
                Card(type="black", text=text, pick=pick, is_default=True)
                for text, pick in black_cards
            ]
            cards.extend(Card(type="white", text=text, is_default=True) for text in white_cards)
            session.add_all(cards)
            await session.flush()
            await session.commit()
            return {str(card.id): card.text for card in cards if card.type == "white"}

    return asyncio.run(_seed())


def _consume_bootstrap(websocket) -> dict:
    """Consume initial connect and sync events for a websocket client."""
    for _ in range(8):
        event = websocket.receive_json()
        if event["event"] == "room.state_sync":
            return event
    assert False, "Expected room.state_sync during websocket bootstrap"


def _get_player_id(sync_event: dict, username: str) -> str:
    """Resolve a player's ID from the room state sync payload."""
    return next(
        player["player_id"]
        for player in sync_event["payload"]["players"]
        if player["display_name"] == username
    )


def _next_event(websocket, match, limit: int = 15) -> dict:
    """Read events until one matches; game.state and presence events may come first."""
    for _ in range(limit):
        event = websocket.receive_json()
        if match(event):
            return event
    assert False, "Expected event did not arrive"


def _receive_next_matching_event(websocket, expected_event: str, allowed_events: set[str]) -> dict:
    """Read up to six events and return the first matching expected event."""
    for _ in range(6):
        event = websocket.receive_json()
        if event["event"] == expected_event:
            return event
        assert event["event"] in allowed_events
    assert False, f"Expected {expected_event} event"


def _is_game_event(kind: str):
    return lambda e: e["event"] == "game.event" and e["payload"]["type"] == kind


def _is_state(e: dict) -> bool:
    return e["event"] == "game.state"


def _receive_game_event(websockets, kind: str) -> list[dict]:
    """The next game.event of this kind on every socket."""
    return [_next_event(ws, _is_game_event(kind)) for ws in websockets]


def _receive_state(websockets) -> list[dict]:
    """The next game.state on every socket (each player's own view)."""
    return [_next_event(ws, _is_state) for ws in websockets]


def _send_command(websocket, command: str, correlation_id: str | None = None, **payload) -> None:
    message = {"event": "game.command", "payload": {"command": command, "payload": payload}}
    if correlation_id:
        message["correlation_id"] = correlation_id
    websocket.send_json(message)


def test_ws_lobby_presence_events_and_host_transfer_on_disconnect(client):
    """Lobby sockets receive join/leave presence updates and host transfer on disconnect."""
    host_token = _register_and_get_access_token(client, "ws_presence_host")
    guest_token = _register_and_get_access_token(client, "ws_presence_guest")

    room_id, room_code = _create_private_room_with_code(client, host_token)
    _join_room(client, guest_token, room_code, "roompass")

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as host_socket:
        host_sync = _consume_bootstrap(host_socket)
        host_player_id = _get_player_id(host_sync, "ws_presence_host")
        guest_player_id = _get_player_id(host_sync, "ws_presence_guest")

        with client.websocket_connect(f"/ws/rooms/{room_id}?token={guest_token}") as guest_socket:
            _consume_bootstrap(guest_socket)

            joined_event = host_socket.receive_json()
            assert joined_event["event"] == "room.player_joined"
            assert joined_event["payload"]["player"]["player_id"] == guest_player_id
            assert joined_event["payload"]["player"]["is_connected"] is True

        left_event = _receive_next_matching_event(
            host_socket,
            "room.player_left",
            {"player.reconnect_window_started"},
        )
        assert left_event["event"] == "room.player_left"
        assert left_event["payload"]["player_id"] == guest_player_id
        assert left_event["payload"]["reason"] == "disconnect"

    transfer_room_id, transfer_room_code = _create_private_room_with_code(client, host_token)
    _join_room(client, guest_token, transfer_room_code, "roompass")

    with client.websocket_connect(f"/ws/rooms/{transfer_room_id}?token={guest_token}") as guest_socket:
        guest_sync = _consume_bootstrap(guest_socket)
        transfer_host_player_id = _get_player_id(guest_sync, "ws_presence_host")
        transfer_guest_player_id = _get_player_id(guest_sync, "ws_presence_guest")

        with client.websocket_connect(f"/ws/rooms/{transfer_room_id}?token={host_token}") as host_socket:
            _consume_bootstrap(host_socket)

            joined_event = guest_socket.receive_json()
            assert joined_event["event"] == "room.player_joined"
            assert joined_event["payload"]["player"]["player_id"] == transfer_host_player_id

        left_event = _receive_next_matching_event(
            guest_socket,
            "room.player_left",
            {"player.reconnect_window_started"},
        )
        assert left_event["event"] == "room.player_left"
        assert left_event["payload"]["player_id"] == transfer_host_player_id

        host_changed = guest_socket.receive_json()
        assert host_changed["event"] == "room.host_changed"
        assert host_changed["payload"]["previous_host_id"] == transfer_host_player_id
        assert host_changed["payload"]["new_host_id"] == transfer_guest_player_id


def test_ws_matchmaking_events_on_connect_to_random_lobby(client, monkeypatch):
    """Random lobby sockets receive matchmaking.match_found and countdown_started on connect."""
    fake_redis = _FakeRedisClient()
    monkeypatch.setattr(rooms_router.redis, "from_url", lambda *_args, **_kwargs: fake_redis)

    t1 = _register_and_get_access_token(client, "mm_user_1")
    t2 = _register_and_get_access_token(client, "mm_user_2")
    t3 = _register_and_get_access_token(client, "mm_user_3")

    r1 = client.post("/rooms/queue", headers=_auth_headers(t1))
    r2 = client.post("/rooms/queue", headers=_auth_headers(t2))
    r3 = client.post("/rooms/queue", headers=_auth_headers(t3))

    assert r3.json()["matched_room_id"] is not None
    room_id = r3.json()["matched_room_id"]

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={t1}") as socket:
        _consume_bootstrap(socket)

        match_found = socket.receive_json()
        assert match_found["event"] == "matchmaking.match_found"
        assert match_found["payload"]["room_id"] == room_id
        assert match_found["payload"]["player_count"] == 3

        countdown_started = socket.receive_json()
        assert countdown_started["event"] == "matchmaking.countdown_started"
        assert countdown_started["payload"]["player_count"] == 3
        assert 0 <= countdown_started["payload"]["seconds_remaining"] <= 10


def test_ws_matchmaking_locked_when_host_starts_from_random_lobby(client, monkeypatch, test_db):
    """Random lobby emits matchmaking.locked event when host starts game."""
    _seed_cards(
        test_db,
        black_cards=[("Start prompt _", 1)],
        white_cards=[f"Filler {index}" for index in range(30)],
    )
    fake_redis = _FakeRedisClient()
    monkeypatch.setattr(rooms_router.redis, "from_url", lambda *_args, **_kwargs: fake_redis)

    t1 = _register_and_get_access_token(client, "mm_host_start")
    t2 = _register_and_get_access_token(client, "mm_guest_start_1")
    t3 = _register_and_get_access_token(client, "mm_guest_start_2")

    client.post("/rooms/queue", headers=_auth_headers(t1))
    client.post("/rooms/queue", headers=_auth_headers(t2))
    r3 = client.post("/rooms/queue", headers=_auth_headers(t3))
    room_id = r3.json()["matched_room_id"]

    with (
        client.websocket_connect(f"/ws/rooms/{room_id}?token={t1}") as host_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={t2}") as guest_socket,
    ):
        _consume_bootstrap(host_socket)
        _consume_bootstrap(guest_socket)

        for socket in [host_socket, guest_socket]:
            seen_events = set()
            for _ in range(8):
                event = socket.receive_json()
                event_name = event["event"]
                if event_name in {"matchmaking.match_found", "matchmaking.countdown_started"}:
                    seen_events.add(event_name)
                    if len(seen_events) == 2:
                        break
                    continue
                assert event_name in {"room.connected", "room.player_joined", "room.player_left", "room.host_changed"}
            assert seen_events == {"matchmaking.match_found", "matchmaking.countdown_started"}

        host_socket.send_json({"event": "lobby.start_game", "payload": {}})

        locked_event = _next_event(host_socket, lambda e: e["event"] == "matchmaking.locked")
        assert locked_event["payload"]["reason"] == "host_started"
        assert locked_event["payload"]["player_count"] == 3
        state = _next_event(guest_socket, _is_state)
        assert state["payload"]["game_id"] == "cah"
        assert state["payload"]["status"] == "active"


def test_ws_reconnect_window_events_and_flow(client):
    """Reconnect window is started on disconnect and cleared on reconnect."""
    host_token = _register_and_get_access_token(client, "reconnect_host")
    guest_token = _register_and_get_access_token(client, "reconnect_guest")

    room_id, room_code = _create_private_room_with_code(client, host_token)
    _join_room(client, guest_token, room_code, "roompass")

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as host_socket:
        host_sync = _consume_bootstrap(host_socket)
        guest_player_id = _get_player_id(host_sync, "reconnect_guest")

        with client.websocket_connect(f"/ws/rooms/{room_id}?token={guest_token}") as guest_socket:
            _consume_bootstrap(guest_socket)

            joined_event = host_socket.receive_json()
            assert joined_event["event"] == "room.player_joined"

        reconnect_window_event = host_socket.receive_json()
        assert reconnect_window_event["event"] == "player.reconnect_window_started"
        assert reconnect_window_event["payload"]["player_id"] == guest_player_id
        assert reconnect_window_event["payload"]["seconds_remaining"] == 60

        left_event = host_socket.receive_json()
        assert left_event["event"] == "room.player_left"
        assert left_event["payload"]["player_id"] == guest_player_id

        with client.websocket_connect(f"/ws/rooms/{room_id}?token={guest_token}") as guest_socket:
            _consume_bootstrap(guest_socket)

            reconnected_event = host_socket.receive_json()
            assert reconnected_event["event"] == "player.reconnected"
            assert reconnected_event["payload"]["player_id"] == guest_player_id


def test_ws_room_rejects_missing_token(client):
    """WebSocket room channel rejects unauthenticated connections."""
    host_token = _register_and_get_access_token(client, "ws_missing_token_host")
    room_id = _create_private_room(client, host_token)

    with client.websocket_connect(f"/ws/rooms/{room_id}") as websocket:
        error_message = websocket.receive_json()
        assert error_message["event"] == "error"
        assert error_message["payload"]["code"] == "UNAUTHORIZED"

        try:
            websocket.receive_json()
            assert False, "Expected websocket close after unauthorized error"
        except WebSocketDisconnect as exc:
            assert exc.code == 4401


def test_ws_room_rejects_non_member(client):
    """WebSocket room channel rejects authenticated users not in room."""
    host_token = _register_and_get_access_token(client, "ws_non_member_host")
    outsider_token = _register_and_get_access_token(client, "ws_non_member_outsider")
    room_id = _create_private_room(client, host_token)

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={outsider_token}") as websocket:
        error_message = websocket.receive_json()
        assert error_message["event"] == "error"
        assert error_message["payload"]["code"] == "FORBIDDEN"

        try:
            websocket.receive_json()
            assert False, "Expected websocket close after forbidden error"
        except WebSocketDisconnect as exc:
            assert exc.code == 4403


def test_ws_room_connect_sends_connected_and_state_sync(client):
    """Room members receive connection ack followed by room state snapshot."""
    host_token = _register_and_get_access_token(client, "ws_sync_host")
    room_id = _create_private_room(client, host_token)

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as websocket:
        connected_event = websocket.receive_json()
        assert connected_event["event"] == "room.connected"
        assert connected_event["payload"]["room_status"] == "lobby"

        sync_event = websocket.receive_json()
        assert sync_event["event"] == "room.state_sync"
        assert sync_event["payload"]["room"]["id"] == room_id
        assert len(sync_event["payload"]["players"]) == 1
        assert sync_event["payload"]["game"] is None


def test_ws_room_ping_returns_pong_with_correlation_id(client):
    """Ping command returns pong event carrying correlation id and timestamps."""
    host_token = _register_and_get_access_token(client, "ws_ping_host")
    room_id = _create_private_room(client, host_token)
    correlation_id = str(uuid4())

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as websocket:
        websocket.receive_json()  # room.connected
        websocket.receive_json()  # room.state_sync

        websocket.send_json(
            {
                "event": "client.ping",
                "correlation_id": correlation_id,
                "payload": {"sent_at": "2026-04-26T12:30:45.812Z"},
            }
        )

        pong_event = websocket.receive_json()
        assert pong_event["event"] == "server.pong"
        assert pong_event["correlation_id"] == correlation_id
        assert pong_event["payload"]["sent_at"] == "2026-04-26T12:30:45.812Z"
        assert pong_event["payload"]["received_at"] is not None


def test_ws_malformed_messages_return_errors_without_dropping_the_socket(client):
    """Bad frames get an INVALID_PAYLOAD error and the connection stays usable."""
    host_token = _register_and_get_access_token(client, "ws_malformed_host")
    room_id = _create_private_room(client, host_token)

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as websocket:
        _consume_bootstrap(websocket)

        for bad_frame in ("not json", "[1, 2]", '{"event": "client.ping", "payload": 5}'):
            websocket.send_text(bad_frame)
            error_event = websocket.receive_json()
            assert error_event["event"] == "error"
            assert error_event["payload"]["code"] == "INVALID_PAYLOAD"

        # A game command needs a command name and an object payload.
        for bad_payload in ({}, {"command": 7}, {"command": "submit_cards", "payload": "abc"}):
            websocket.send_json({"event": "game.command", "correlation_id": 12, "payload": bad_payload})
            error_event = websocket.receive_json()
            assert error_event["payload"]["code"] == "INVALID_PAYLOAD"

        websocket.send_json({"event": "client.ping", "payload": {}})
        assert websocket.receive_json()["event"] == "server.pong"


def test_ws_round_start_delivers_private_hand_and_resync_snapshot(client, test_db):
    """Each player gets only their own hand in game.state, and again via state sync."""
    white_cards = _seed_cards(
        test_db,
        black_cards=[("Prompt _", 1)],
        white_cards=[f"Hand filler {index}" for index in range(30)],
    )

    host_token = _register_and_get_access_token(client, "ws_hand_host")
    guest_one_token = _register_and_get_access_token(client, "ws_hand_guest_1")
    guest_two_token = _register_and_get_access_token(client, "ws_hand_guest_2")

    room_id, room_code = _create_private_room_with_code(client, host_token)
    _join_room(client, guest_one_token, room_code, "roompass")
    _join_room(client, guest_two_token, room_code, "roompass")

    with (
        client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as host_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={guest_one_token}") as guest_socket,
    ):
        _consume_bootstrap(host_socket)
        _consume_bootstrap(guest_socket)
        host_socket.send_json({"event": "lobby.start_game", "payload": {}})

        host_state, guest_state = _receive_state([host_socket, guest_socket])
        host_view = host_state["payload"]["view"]
        guest_view = guest_state["payload"]["view"]
        assert len(host_view["hand_cards"]) == 10
        assert all(white_cards[card["id"]] == card["text"] for card in host_view["hand_cards"])
        assert not set(host_view["hand"]) & set(guest_view["hand"])
        assert host_view["status"] == "waiting" and host_view["round_number"] == 1
        assert host_state["payload"]["timers"]["submit"] is not None

        host_socket.send_json({"event": "room.state_sync.request", "payload": {}})
        sync = _next_event(host_socket, lambda e: e["event"] == "room.state_sync")
        game = sync["payload"]["game"]
        assert sync["payload"]["room"]["status"] == "in_progress"
        assert game["view"]["hand_cards"] == host_view["hand_cards"]
        assert game["view"]["has_submitted"] is False
        assert game["view"]["submitted_player_ids"] == []
        # The running round timer is exposed so a reconnecting client can show it.
        assert game["view"]["phase_expires_at"] is not None


def test_ws_lobby_start_game_requires_host_and_emits_round_start(client, test_db):
    """Non-host start fails; host start sends game.state and the round-start events."""
    _seed_cards(
        test_db,
        black_cards=[("Prompt _", 1)],
        white_cards=[f"Start filler {index}" for index in range(30)],
    )

    host_token = _register_and_get_access_token(client, "ws_start_host")
    guest_one_token = _register_and_get_access_token(client, "ws_start_guest_1")
    guest_two_token = _register_and_get_access_token(client, "ws_start_guest_2")

    room_id, room_code = _create_private_room_with_code(client, host_token)
    _join_room(client, guest_one_token, room_code, "roompass")
    _join_room(client, guest_two_token, room_code, "roompass")

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={guest_one_token}") as guest_socket:
        _consume_bootstrap(guest_socket)
        guest_socket.send_json(
            {"event": "lobby.start_game", "correlation_id": str(uuid4()), "payload": {}}
        )
        not_host_error = guest_socket.receive_json()
        assert not_host_error["event"] == "error"
        assert not_host_error["payload"]["code"] == "NOT_HOST"

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as host_socket:
        _consume_bootstrap(host_socket)
        host_socket.send_json({"event": "lobby.start_game", "payload": {}})

        state = _next_event(host_socket, _is_state)
        assert state["payload"]["view"]["round_number"] == 1
        game_started = _next_event(host_socket, _is_game_event("game.started"))
        assert game_started["payload"]["data"]["round_number"] == 1
        round_started = _next_event(host_socket, _is_game_event("round.started"))
        assert round_started["payload"]["data"]["black_card"]["text"] == "Prompt _"

        # A second start is refused.
        host_socket.send_json({"event": "lobby.start_game", "payload": {}})
        error = _next_event(host_socket, lambda e: e["event"] == "error")
        assert error["payload"]["code"] == "STATE_CONFLICT"


def test_ws_start_is_refused_with_too_few_players(client, test_db):
    """The game's minimum player count is enforced and the room stays in the lobby."""
    _seed_cards(test_db, black_cards=[("Prompt _", 1)], white_cards=[f"w{i}" for i in range(30)])
    host_token = _register_and_get_access_token(client, "ws_few_host")
    room_id = _create_private_room(client, host_token)

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as host_socket:
        _consume_bootstrap(host_socket)
        host_socket.send_json({"event": "lobby.start_game", "payload": {}})
        error = _next_event(host_socket, lambda e: e["event"] == "error")
        assert error["payload"]["code"] == "STATE_CONFLICT"
        host_socket.send_json({"event": "room.state_sync.request", "payload": {}})
        sync = _next_event(host_socket, lambda e: e["event"] == "room.state_sync")
        assert sync["payload"]["room"]["status"] == "lobby"
        assert sync["payload"]["game"] is None


def test_ws_host_adds_and_removes_bots_and_everyone_hears(client):
    """lobby.add_bot / lobby.remove_bot: host only, broadcast as player_joined / player_removed."""
    host_token = _register_and_get_access_token(client, "ws_bot_host")
    guest_token = _register_and_get_access_token(client, "ws_bot_guest")
    room_id, room_code = _create_private_room_with_code(client, host_token)
    _join_room(client, guest_token, room_code, "roompass")

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as host_socket:
        _consume_bootstrap(host_socket)
        host_socket.send_json({"event": "lobby.add_bot", "payload": {}})
        joined = _next_event(host_socket, lambda e: e["event"] == "room.player_joined")
        bot = joined["payload"]["player"]
        assert bot["is_bot"] is True and bot["is_connected"] is True

        host_socket.send_json({"event": "room.state_sync.request", "payload": {}})
        sync = _next_event(host_socket, lambda e: e["event"] == "room.state_sync")
        assert [p["is_bot"] for p in sync["payload"]["players"]] == [False, False, True]

        host_socket.send_json({"event": "lobby.remove_bot", "payload": {"player_id": bot["player_id"]}})
        removed = _next_event(host_socket, lambda e: e["event"] == "room.player_removed")
        assert removed["payload"] == {"player_id": bot["player_id"], "reason": "bot_removed"}

        # Checked while the host is still online, so the host role stays put.
        with client.websocket_connect(f"/ws/rooms/{room_id}?token={guest_token}") as guest_socket:
            _consume_bootstrap(guest_socket)
            guest_socket.send_json({"event": "lobby.add_bot", "payload": {}})
            error = _next_event(guest_socket, lambda e: e["event"] == "error")
            assert error["payload"]["code"] == "NOT_HOST"


def test_ws_game_commands_reject_when_game_not_started(client):
    """Game commands return GAME_NOT_ACTIVE while the room is still a lobby."""
    host_token = _register_and_get_access_token(client, "ws_game_not_started_host")
    room_id = _create_private_room(client, host_token)

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as websocket:
        _consume_bootstrap(websocket)
        correlation_id = str(uuid4())
        _send_command(websocket, "submit_cards", correlation_id, round_id=str(uuid4()),
                      white_card_ids=[str(uuid4())])
        error = websocket.receive_json()
        assert error["event"] == "error"
        assert error["payload"]["code"] == "GAME_NOT_ACTIVE"
        assert error["correlation_id"] == correlation_id


def _start_three_player_game(client, test_db, prefix: str, *, winning_score: int = 8, blacks=1):
    """Seed cards, seat three players, connect them and start. Returns sockets context data."""
    white_cards = _seed_cards(
        test_db,
        black_cards=[(f"Prompt {i} _", 1) for i in range(blacks)],
        white_cards=[f"{prefix} answer {index}" for index in range(34)],
    )
    tokens = [_register_and_get_access_token(client, f"{prefix}_{i}") for i in range(3)]
    room_id, room_code = _create_private_room_with_code(client, tokens[0])
    for token in tokens[1:]:
        _join_room(client, token, room_code, "roompass")

    async def _set_winning_score() -> None:
        # Below the API's minimum, so a test game can end after one round.
        async with test_db() as session:
            room = await session.get(Room, UUID(room_id))
            room.winning_score = winning_score
            await session.commit()

    asyncio.run(_set_winning_score())
    return white_cards, tokens, room_id


def test_ws_submit_cards_happy_path_transitions_room_to_judging(client, test_db):
    """Two player submissions move the round from waiting to anonymous judging."""
    white_cards, tokens, room_id = _start_three_player_game(client, test_db, "ws_submit")

    with (
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[0]}") as host_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[1]}") as guest_one_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[2]}") as guest_two_socket,
    ):
        sockets = [host_socket, guest_one_socket, guest_two_socket]
        for socket in sockets:
            _consume_bootstrap(socket)

        host_socket.send_json({"event": "lobby.start_game", "payload": {}})
        views = [s["payload"]["view"] for s in _receive_state(sockets)]
        round_id = views[0]["round_id"]
        assert views[0]["czar_id"] == views[1]["czar_id"]
        guest_one_card = views[1]["hand"][0]
        guest_two_card = views[2]["hand"][0]

        _send_command(guest_one_socket, "submit_cards", round_id=round_id, white_card_ids=[guest_one_card])
        own = _next_event(guest_one_socket, _is_state)["payload"]["view"]
        assert own["has_submitted"] is True and guest_one_card not in own["hand"]
        accepted = _receive_game_event(sockets, "round.submission_accepted")
        assert accepted[0]["payload"]["data"]["submitted_count"] == 1
        assert accepted[0]["payload"]["data"]["required_count"] == 2

        # The czar can't play, and the same player can't play twice.
        _send_command(host_socket, "submit_cards", round_id=round_id, white_card_ids=[views[0]["hand"][0]])
        error = _next_event(host_socket, lambda e: e["event"] == "error")
        assert error["payload"]["code"] == "NOT_CZAR"

        _send_command(guest_two_socket, "submit_cards", round_id=round_id, white_card_ids=[guest_two_card])
        judging = _receive_state(sockets)[0]["payload"]["view"]
        assert judging["status"] == "judging"
        flattened = {t for s in judging["submissions"] for t in s["white_card_texts"]}
        assert flattened == {white_cards[guest_one_card], white_cards[guest_two_card]}


def test_ws_pick_winner_happy_path_starts_next_round(client, test_db):
    """The czar's pick scores a point and the next round starts with the next czar."""
    white_cards, tokens, room_id = _start_three_player_game(client, test_db, "ws_pick", blacks=2)

    with (
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[0]}") as host_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[1]}") as guest_one_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[2]}") as guest_two_socket,
    ):
        sockets = [host_socket, guest_one_socket, guest_two_socket]
        for socket in sockets:
            _consume_bootstrap(socket)

        host_socket.send_json({"event": "lobby.start_game", "payload": {}})
        views = [s["payload"]["view"] for s in _receive_state(sockets)]
        first = views[0]
        winning_card = views[1]["hand"][0]
        _send_command(guest_one_socket, "submit_cards", round_id=first["round_id"], white_card_ids=[winning_card])
        _receive_state(sockets)
        _send_command(guest_two_socket, "submit_cards", round_id=first["round_id"],
                      white_card_ids=[views[2]["hand"][0]])
        judging = _receive_state(sockets)[0]["payload"]["view"]
        winner = next(s for s in judging["submissions"] if s["white_card_texts"] == [white_cards[winning_card]])

        _send_command(guest_one_socket, "pick_winner", round_id=first["round_id"], submission_id=winner["submission_id"])
        assert _next_event(guest_one_socket, lambda e: e["event"] == "error")["payload"]["code"] == "NOT_CZAR"

        _send_command(host_socket, "pick_winner", round_id=first["round_id"], submission_id=winner["submission_id"])
        next_view = _receive_state(sockets)[1]["payload"]["view"]
        assert next_view["round_number"] == 2
        assert next_view["czar_id"] != first["czar_id"]
        assert len(next_view["hand"]) == 10
        assert next_view["last_result"]["winning_texts"] == [white_cards[winning_card]]
        assert next_view["scores"][next_view["last_result"]["winner_player_id"]] == 1
        assert next_view["black_card"]["text"] != first["black_card"]["text"]
        result = _next_event(host_socket, _is_game_event("round.result"))
        assert result["payload"]["data"]["winning_submission_id"] == winner["submission_id"]


def test_ws_game_over_finishes_the_room_and_keeps_scores(client, test_db):
    """Reaching the winning score ends the game, finishes the room and saves scores."""
    white_cards, tokens, room_id = _start_three_player_game(client, test_db, "ws_over", winning_score=1)

    with (
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[0]}") as host_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[1]}") as guest_one_socket,
        client.websocket_connect(f"/ws/rooms/{room_id}?token={tokens[2]}") as guest_two_socket,
    ):
        sockets = [host_socket, guest_one_socket, guest_two_socket]
        syncs = [_consume_bootstrap(socket) for socket in sockets]
        guest_one_id = _get_player_id(syncs[1], "ws_over_1")
        host_socket.send_json({"event": "lobby.start_game", "payload": {}})
        views = [s["payload"]["view"] for s in _receive_state(sockets)]
        round_id = views[0]["round_id"]
        _send_command(guest_one_socket, "submit_cards", round_id=round_id, white_card_ids=[views[1]["hand"][0]])
        _receive_state(sockets)
        _send_command(guest_two_socket, "submit_cards", round_id=round_id, white_card_ids=[views[2]["hand"][0]])
        judging = _receive_state(sockets)[0]["payload"]["view"]
        pick = next(s for s in judging["submissions"]
                    if s["white_card_texts"] == [white_cards[views[1]["hand"][0]]])
        _send_command(host_socket, "pick_winner", round_id=round_id, submission_id=pick["submission_id"])

        over = _next_event(host_socket, lambda e: e["event"] == "game.over")
        assert over["payload"]["winners"] == [guest_one_id]
        assert over["payload"]["summary"]["reason"] == "winning_score_reached"

        host_socket.send_json({"event": "room.state_sync.request", "payload": {}})
        sync = _next_event(host_socket, lambda e: e["event"] == "room.state_sync")
        assert sync["payload"]["room"]["status"] == "finished"
        scores = {p["player_id"]: p["score"] for p in sync["payload"]["players"]}
        assert scores[guest_one_id] == 1
        assert sync["payload"]["game"]["status"] == "over"


def test_ws_reconnect_timeout_task_emits_removed_timeout(monkeypatch):
    """Reconnect timeout task emits player.removed_timeout when window is still active."""
    fake_redis = _FakeRedisClient()
    room_id = uuid4()
    player_id = uuid4()
    captured_events: list[dict] = []

    monkeypatch.setattr(ws_rooms_router.redis, "from_url", lambda *_args, **_kwargs: fake_redis)

    async def _immediate_sleep(_seconds: int):
        return

    async def _capture_broadcast(_room_id, payload):
        captured_events.append(payload)

    monkeypatch.setattr(ws_rooms_router.asyncio, "sleep", _immediate_sleep)
    monkeypatch.setattr(ws_rooms_router.connection_manager, "broadcast_event", _capture_broadcast)

    async def _run() -> None:
        await RoomService.start_reconnect_window(fake_redis, room_id, player_id)
        await ws_rooms_router._run_reconnect_timeout(room_id, player_id)

    asyncio.run(_run())

    assert len(captured_events) == 1
    removed_event = captured_events[0]
    assert removed_event["event"] == "player.removed_timeout"
    assert removed_event["room_id"] == str(room_id)
    assert removed_event["payload"]["player_id"] == str(player_id)
    assert removed_event["payload"]["reason"] == "reconnect_timeout"


def test_ws_reaction_is_broadcast_and_rate_limited(client):
    """Reactions reach everyone in the room; a second one within the cooldown is refused."""
    ws_rooms_router._last_reaction_at.clear()
    host_token = _register_and_get_access_token(client, "ws_react_host")
    guest_token = _register_and_get_access_token(client, "ws_react_guest")
    room_id, room_code = _create_private_room_with_code(client, host_token)
    _join_room(client, guest_token, room_code, "roompass")

    with client.websocket_connect(f"/ws/rooms/{room_id}?token={host_token}") as host_socket:
        host_sync = _consume_bootstrap(host_socket)
        host_player_id = _get_player_id(host_sync, "ws_react_host")
        with client.websocket_connect(f"/ws/rooms/{room_id}?token={guest_token}") as guest_socket:
            _consume_bootstrap(guest_socket)
            assert host_socket.receive_json()["event"] == "room.player_joined"

            host_socket.send_json({"event": "room.reaction", "payload": {"reaction_id": "oh_come_on"}})
            for sock in (host_socket, guest_socket):
                event = _receive_next_matching_event(sock, "room.reaction", {"room.player_joined"})
                assert event["payload"] == {"player_id": host_player_id, "reaction_id": "oh_come_on"}

            host_socket.send_json({"event": "room.reaction", "payload": {"reaction_id": "gg"}})
            limited = host_socket.receive_json()
            assert limited["event"] == "error"
            assert limited["payload"]["code"] == "RATE_LIMITED"

            host_socket.send_json({"event": "room.reaction", "payload": {"reaction_id": "free text!"}})
            invalid = host_socket.receive_json()
            assert invalid["payload"]["code"] == "INVALID_PAYLOAD"
