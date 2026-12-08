"""Authentication endpoint tests."""
import pytest
from fastapi import status
from app.routers import health as health_router


def test_health_check(client, monkeypatch):
    """Test health check endpoint."""
    class _FakeRedisClient:
        async def ping(self):
            return True

        async def close(self):
            return None

    monkeypatch.setattr(
        health_router.redis,
        "from_url",
        lambda *_args, **_kwargs: _FakeRedisClient(),
    )

    response = client.get("/health")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["status"] == "healthy"
    assert data["database"] == "connected"
    assert data["redis"] == "connected"


def test_register_user(client):
    """Test user registration."""
    payload = {
        "username": "testuser",
        "email": "test@example.com",
        "password": "securepass123"
    }
    response = client.post("/auth/register", json=payload)
    assert response.status_code == status.HTTP_201_CREATED
    data = response.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"


def test_register_user_without_email(client):
    """Test registration with username/password only (email optional)."""
    payload = {
        "username": "testuser_no_email",
        "password": "securepass123"
    }
    response = client.post("/auth/register", json=payload)
    assert response.status_code == status.HTTP_201_CREATED
    data = response.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"


def test_register_duplicate_username(client):
    """Test registration fails with duplicate username."""
    payload = {
        "username": "testuser",
        "email": "test@example.com",
        "password": "securepass123"
    }
    client.post("/auth/register", json=payload)

    response = client.post("/auth/register", json=payload)
    assert response.status_code == status.HTTP_409_CONFLICT


def test_login_user(client):
    """Test user login."""
    register_payload = {
        "username": "testuser",
        "email": "test@example.com",
        "password": "securepass123"
    }
    client.post("/auth/register", json=register_payload)

    login_payload = {
        "username_or_email": "testuser",
        "password": "securepass123"
    }
    response = client.post("/auth/login", json=login_payload)
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert "access_token" in data
    assert "refresh_token" in data


def test_login_user_with_email_identifier(client):
    """Test login using email via username_or_email field."""
    register_payload = {
        "username": "email_login_user",
        "email": "email_login_user@example.com",
        "password": "securepass123"
    }
    register_response = client.post("/auth/register", json=register_payload)
    assert register_response.status_code == status.HTTP_201_CREATED

    login_payload = {
        "username_or_email": "email_login_user@example.com",
        "password": "securepass123"
    }
    response = client.post("/auth/login", json=login_payload)
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert "access_token" in data
    assert "refresh_token" in data


def test_login_invalid_credentials(client):
    """Test login fails with invalid credentials."""
    login_payload = {
        "username_or_email": "nonexistent",
        "password": "wrongpassword"
    }
    response = client.post("/auth/login", json=login_payload)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_refresh_token(client):
    """Test token refresh."""
    register_payload = {
        "username": "testuser",
        "email": "test@example.com",
        "password": "securepass123"
    }
    register_response = client.post("/auth/register", json=register_payload)
    refresh_token = register_response.json()["refresh_token"]

    refresh_payload = {"refresh_token": refresh_token}
    response = client.post("/auth/refresh", json=refresh_payload)
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert "access_token" in data


def test_refresh_rejects_access_token(client):
    """Access tokens must not be accepted by the refresh endpoint."""
    register_payload = {
        "username": "refresh_misuse_user",
        "password": "securepass123"
    }
    register_response = client.post("/auth/register", json=register_payload)
    access_token = register_response.json()["access_token"]

    response = client.post("/auth/refresh", json={"refresh_token": access_token})
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_logout_with_bearer_header_revokes_token(client):
    """Logout accepts a standard Authorization header and revokes the token."""
    register_payload = {
        "username": "logout_user",
        "password": "securepass123"
    }
    register_response = client.post("/auth/register", json=register_payload)
    access_token = register_response.json()["access_token"]
    headers = {"Authorization": f"Bearer {access_token}"}

    me_before = client.get("/users/me", headers=headers)
    assert me_before.status_code == status.HTTP_200_OK

    logout_response = client.post("/auth/logout", headers=headers)
    assert logout_response.status_code == status.HTTP_204_NO_CONTENT

    me_after = client.get("/users/me", headers=headers)
    assert me_after.status_code == status.HTTP_401_UNAUTHORIZED


def test_register_rejects_weak_password_and_short_username(client):
    """Registration enforces minimum password and username lengths."""
    response = client.post(
        "/auth/register",
        json={"username": "validname", "password": "short"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    response = client.post(
        "/auth/register",
        json={"username": "ab", "password": "securepass123"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_root_endpoint(client):
    """Test root endpoint."""
    response = client.get("/")
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert "message" in data

def test_register_with_email_login_and_display_name(client):
    """The app's form: one login field (an email here) plus a display name."""
    response = client.post(
        "/auth/register",
        json={"login": " Fede@Example.com ", "display_name": "  Fede  ", "password": "securepass123"},
    )
    assert response.status_code == status.HTTP_201_CREATED
    me = client.get(
        "/users/me", headers={"Authorization": f"Bearer {response.json()['access_token']}"}
    ).json()
    assert me["display_name"] == "Fede"
    assert me["email"].lower() == "fede@example.com"

    login = client.post(
        "/auth/login", json={"username_or_email": me["email"], "password": "securepass123"}
    )
    assert login.status_code == status.HTTP_200_OK


def test_register_with_username_login_defaults_display_name(client):
    """A plain login is the username; without a display name, it's used for that too."""
    response = client.post("/auth/register", json={"login": "plainlogin", "password": "securepass123"})
    assert response.status_code == status.HTTP_201_CREATED
    me = client.get(
        "/users/me", headers={"Authorization": f"Bearer {response.json()['access_token']}"}
    ).json()
    assert me["username"] == "plainlogin"
    assert me["email"] is None
    assert me["display_name"] == "plainlogin"


@pytest.mark.parametrize(
    "body",
    [
        {"login": "not-an@email", "password": "securepass123"},
        {"login": "ab", "password": "securepass123"},
        {"login": "okname", "display_name": "   ", "password": "securepass123"},
        {"login": "okname", "display_name": "x" * 25, "password": "securepass123"},
        {"password": "securepass123"},
    ],
)
def test_register_rejects_bad_login_or_display_name(client, body):
    assert client.post("/auth/register", json=body).status_code == 422


def test_register_email_login_taken(client):
    """An email login clashes with an account that already has that email."""
    client.post(
        "/auth/register",
        json={"username": "hasemail", "email": "taken@example.com", "password": "securepass123"},
    )
    response = client.post(
        "/auth/register", json={"login": "taken@example.com", "password": "securepass123"}
    )
    assert response.status_code == status.HTTP_409_CONFLICT


def test_register_refuses_reserved_bot_usernames(client):
    """Bot accounts use the __bot__ prefix; people can't register one."""
    for payload in ({"username": "__bot__botbert", "password": "securepass123"},
                    {"login": "__BOT__gary", "password": "securepass123"}):
        response = client.post("/auth/register", json=payload)
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
