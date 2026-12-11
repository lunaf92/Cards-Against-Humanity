"""User schemas for request/response validation."""
from pydantic import BaseModel, EmailStr, Field, TypeAdapter, field_validator, model_validator
from uuid import UUID
from datetime import datetime
from typing import Optional

# Username must fit the DB column (String(50)); password capped at 72 to stay
# within bcrypt's effective input limit.
USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 50
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 72
DISPLAY_NAME_MIN_LENGTH = 1
DISPLAY_NAME_MAX_LENGTH = 24
LOGIN_MAX_LENGTH = 255

_email = TypeAdapter(EmailStr)
# Bot accounts use usernames with this prefix (app/services/bots.py); people can't take them.
BOT_USERNAME_PREFIX = "__bot__"


def _refuse_bot_username(value: Optional[str]) -> Optional[str]:
    if value is not None and value.strip().lower().startswith(BOT_USERNAME_PREFIX):
        raise ValueError("That username is reserved")
    return value


def _clean_display_name(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = " ".join(value.split())
    if not value:
        raise ValueError("Display name can't be empty")
    return value


class UserCreate(BaseModel):
    """User registration request.

    The app sends ``login`` (a username, or an email when it contains @) and a
    ``display_name``. ``username`` + optional ``email`` still work for API callers.
    """
    login: Optional[str] = Field(default=None, max_length=LOGIN_MAX_LENGTH)
    username: Optional[str] = Field(
        default=None, min_length=USERNAME_MIN_LENGTH, max_length=USERNAME_MAX_LENGTH
    )
    email: Optional[EmailStr] = None
    display_name: Optional[str] = Field(
        default=None, min_length=DISPLAY_NAME_MIN_LENGTH, max_length=DISPLAY_NAME_MAX_LENGTH
    )
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)

    _clean_name = field_validator("display_name")(_clean_display_name)

    @model_validator(mode="after")
    def _split_login(self):
        if self.login is not None:
            login = self.login.strip()
            if "@" in login:
                try:
                    self.email = _email.validate_python(login)
                except ValueError:
                    raise ValueError("That email address doesn't look right")
                # The email is the login; the username column just has to be unique.
                self.username = str(self.email)[:USERNAME_MAX_LENGTH]
            else:
                if not USERNAME_MIN_LENGTH <= len(login) <= USERNAME_MAX_LENGTH:
                    raise ValueError(
                        f"Username must be {USERNAME_MIN_LENGTH}-{USERNAME_MAX_LENGTH} characters"
                    )
                self.username = login
        if not self.username:
            raise ValueError("A username or email is required")
        _refuse_bot_username(self.username)
        return self

    class Config:
        json_schema_extra = {
            "example": {
                "login": "player1@example.com",
                "display_name": "Player One",
                "password": "securepassword123"
            }
        }


class UserUpdate(BaseModel):
    """User profile update request."""
    display_name: Optional[str] = Field(
        default=None, min_length=DISPLAY_NAME_MIN_LENGTH, max_length=DISPLAY_NAME_MAX_LENGTH
    )
    username: Optional[str] = Field(
        default=None, min_length=USERNAME_MIN_LENGTH, max_length=USERNAME_MAX_LENGTH
    )
    email: Optional[EmailStr] = None
    password: Optional[str] = Field(
        default=None, min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH
    )
    # Required with a new password, so a stolen access token can't lock the owner out.
    current_password: Optional[str] = Field(default=None, max_length=PASSWORD_MAX_LENGTH)

    _clean_name = field_validator("display_name")(_clean_display_name)
    _not_bot = field_validator("username")(_refuse_bot_username)

    class Config:
        json_schema_extra = {
            "example": {
                "username": "newusername",
                "email": "newemail@example.com"
            }
        }


class UserResponse(BaseModel):
    """User profile response."""
    id: UUID
    username: str
    display_name: str
    email: Optional[str]
    created_at: datetime

    class Config:
        from_attributes = True
