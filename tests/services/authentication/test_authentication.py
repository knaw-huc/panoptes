"""
Tests for app.services.authentication.authentication.
"""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from bson import ObjectId
from fastapi import HTTPException
from starlette.requests import Request

from app.models import User
from app.services.authentication.authentication import (
    InvalidCredentialsException,
    check_origin,
    get_current_user,
    get_password_hash,
    get_user_with_password,
    hash_token,
    now,
    verify_password,
)


class TestPasswordHashing:
    """Password hash verification."""

    def test_verify_password_succeeds_for_matching_password(self):
        """Accept a password that matches its stored hash."""
        hashed = get_password_hash("correct-horse")

        assert verify_password("correct-horse", hashed) is True

    def test_verify_password_fails_for_wrong_password(self):
        """Reject a password that does not match its stored hash."""
        hashed = get_password_hash("correct-horse")

        assert verify_password("wrong-password", hashed) is False


def make_db(users):
    """Build a mock database whose user query returns the supplied records."""
    db = MagicMock()
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=users)
    db.users.find.return_value = cursor
    return db


class TestGetUserWithPassword:
    """User lookup and credential validation."""

    @pytest.mark.asyncio
    async def test_returns_user_for_valid_credentials(self):
        """Return the user when the username and password are valid."""
        hashed = get_password_hash("secret")
        db = make_db([{"_id": "1", "username": "alice", "password_hash": hashed}])

        user = await get_user_with_password("alice", "secret", db)

        assert isinstance(user, User)
        assert user.username == "alice"

    @pytest.mark.asyncio
    async def test_raises_for_unknown_user(self):
        """Reject credentials for a username absent from the database."""
        db = make_db([])

        with pytest.raises(InvalidCredentialsException):
            await get_user_with_password("unknown", "secret", db)

    @pytest.mark.asyncio
    async def test_raises_for_wrong_password(self):
        """Reject an incorrect password for an existing user."""
        hashed = get_password_hash("secret")
        db = make_db([{"_id": "1", "username": "alice", "password_hash": hashed}])

        with pytest.raises(InvalidCredentialsException):
            await get_user_with_password("alice", "wrong-password", db)


def make_request(origin=None):
    """Build a request, optionally with an Origin header."""
    headers = [(b"origin", origin.encode())] if origin else []
    return Request({"type": "http", "headers": headers})


class TestCheckOrigin:
    """CSRF protection: only the admin domain may use the session cookie."""

    @pytest.mark.parametrize("origin", [None, "https://admin.test", "https://ADMIN.test:8443"])
    def test_allows_admin_domain_or_no_origin(self, origin):
        """Allow requests from the admin domain, or without an Origin header."""
        check_origin(make_request(origin))

    @pytest.mark.parametrize("origin", ["https://tenant.admin.test", "https://evil.test", "null"])
    def test_rejects_other_origins(self, origin):
        """Reject requests from other (sub)domains."""
        with pytest.raises(HTTPException) as exc:
            check_origin(make_request(origin))

        assert exc.value.status_code == 403


USER_ID = ObjectId()
SESSION_TOKEN = "session-token"


def make_session_db(session, user):
    """Build a mock database with at most one session and user."""
    collections = {"sessions": MagicMock(), "users": MagicMock()}
    collections["sessions"].find_one = AsyncMock(return_value=session)
    collections["users"].find_one = AsyncMock(return_value=user)
    db = MagicMock()
    db.__getitem__.side_effect = collections.__getitem__
    return db, collections


class TestGetCurrentUser:
    """Resolving the user from the session cookie."""

    SESSION = {"_id": hash_token(SESSION_TOKEN), "user_id": str(USER_ID)}
    USER = {"_id": USER_ID, "username": "alice", "password_hash": "x"}

    @pytest.mark.asyncio
    async def test_returns_user_of_session(self):
        """Return the user of a valid session, looked up by the hash of the token."""
        db, collections = make_session_db(self.SESSION, self.USER)

        user = await get_current_user(db, make_request(), SESSION_TOKEN)

        assert user.username == "alice"
        query = collections["sessions"].find_one.call_args.args[0]
        assert query["_id"] == hash_token(SESSION_TOKEN)
        assert query["expires_at"]["$gt"] > now() - timedelta(minutes=1)
        collections["users"].find_one.assert_awaited_once_with({"_id": USER_ID})

    @pytest.mark.asyncio
    @pytest.mark.parametrize("session, user, sid", [
        (None, None, None),        # no cookie
        (None, None, "unknown"),   # unknown or expired session
        ({"_id": "x", "user_id": str(USER_ID)}, None, SESSION_TOKEN),  # user was deleted
    ])
    async def test_rejects_without_valid_session(self, session, user, sid):
        """Refuse a request without a valid session."""
        db, _ = make_session_db(session, user)

        with pytest.raises(HTTPException) as exc:
            await get_current_user(db, make_request(), sid)

        assert exc.value.status_code == 401

    @pytest.mark.asyncio
    async def test_rejects_cookie_from_other_origin(self):
        """Ignore the session cookie on a request from another (sub)domain."""
        db, collections = make_session_db(self.SESSION, self.USER)

        with pytest.raises(HTTPException) as exc:
            await get_current_user(db, make_request("https://tenant.admin.test"), SESSION_TOKEN)

        assert exc.value.status_code == 401
        collections["sessions"].find_one.assert_not_called()
