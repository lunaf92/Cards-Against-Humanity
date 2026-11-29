"""User profile endpoint tests."""
from fastapi import status


def _register_and_get_access_token(client, username: str, email: str | None = None) -> str:
    """Create a user through public API and return access token."""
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


def test_get_users_me(client):
    """Authenticated user can fetch own profile."""
    token = _register_and_get_access_token(client, "users_me_user")
    response = client.get("/users/me", headers=_auth_headers(token))
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["username"] == "users_me_user"


def test_patch_users_me_updates_username_and_password(client):
    """Authenticated user can update own profile fields."""
    token = _register_and_get_access_token(client, "users_update_user", "update@example.com")
    patch_response = client.patch(
        "/users/me",
        headers=_auth_headers(token),
        json={
            "username": "users_update_user_new",
            "password": "newsecurepass123",
            "current_password": "securepass123",
        },
    )
    assert patch_response.status_code == status.HTTP_200_OK
    assert patch_response.json()["username"] == "users_update_user_new"

    login_response = client.post(
        "/auth/login",
        json={"username_or_email": "users_update_user_new", "password": "newsecurepass123"},
    )
    assert login_response.status_code == status.HTTP_200_OK

def test_patch_users_me_password_needs_current_password(client):
    """A new password is refused without the right current password."""
    token = _register_and_get_access_token(client, "users_pw_user")
    for body in ({"password": "newsecurepass123"},
                 {"password": "newsecurepass123", "current_password": "wrongpass123"}):
        response = client.patch("/users/me", headers=_auth_headers(token), json=body)
        assert response.status_code == status.HTTP_400_BAD_REQUEST

    login = client.post(
        "/auth/login", json={"username_or_email": "users_pw_user", "password": "securepass123"}
    )
    assert login.status_code == status.HTTP_200_OK


def test_patch_users_me_rename_to_taken_username(client):
    """Renaming to someone else's username is refused."""
    _register_and_get_access_token(client, "users_taken_a")
    token = _register_and_get_access_token(client, "users_taken_b")
    response = client.patch(
        "/users/me", headers=_auth_headers(token), json={"username": "users_taken_a"}
    )
    assert response.status_code == status.HTTP_409_CONFLICT


def test_patch_users_me_display_name(client):
    """The display name changes; the login stays the same."""
    token = _register_and_get_access_token(client, "users_dn_user")
    response = client.patch(
        "/users/me", headers=_auth_headers(token), json={"display_name": " Big   Fede "}
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["display_name"] == "Big Fede"
    assert response.json()["username"] == "users_dn_user"
