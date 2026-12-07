"""
Services and functions for dealing with authentication.

Users log in with a username and password (see app.routers.auth), which creates a session. The
session token is set as an HttpOnly cookie; only its hash is stored in the database.
"""

import hashlib
from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import urlsplit
from bson import ObjectId
from fastapi import Cookie, Depends, HTTPException, Request
from pwdlib import PasswordHash
from pymongo.synchronous.database import Database
from starlette import status
from app.config import get_settings
from app.dependencies import MainDbDep
from app.models import User

password_hash = PasswordHash.recommended()
DUMMY_PASSWORD = password_hash.hash("dummy")
COOKIE = "__Host-sid"

class InvalidCredentialsException(Exception):
    """
    Exception raised for invalid credentials
    """

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """
    Verifies password against hashed password
    :param plain_password:
    :param hashed_password:
    :return:
    """
    return password_hash.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    """
    Get password hash
    :param password:
    :return:
    """
    return password_hash.hash(password)


async def get_user_with_password(username: str, password: str, db: Database) -> User:
    """
    Get user by username and password
    :param username:
    :param password:
    :param db:
    :return:
    """
    results = await db.users.find({"username": username}).to_list()
    userdata = results[0] if len(results) > 0 else None
    if not userdata:
        verify_password(password, DUMMY_PASSWORD)
        raise InvalidCredentialsException
    user = User(**userdata)
    if not verify_password(password, user.password_hash):
        raise InvalidCredentialsException
    return user


def now() -> datetime:
    """
    The current time, in UTC.
    """
    return datetime.now(timezone.utc)


def hash_token(token: str) -> str:
    """
    Hash a session token, for storing it in the database.
    """
    return hashlib.sha256(token.encode()).hexdigest()


def origin_allowed(request: Request) -> bool:
    """
    CSRF protection for the session cookie. Browsers send an Origin header with cross-origin
    requests, and with same-origin requests other than GET/HEAD, so a request from another
    (sub)domain is recognizable. Only the admin domain may use the session cookie. Requests
    without an Origin are same-origin GETs, or not from a browser.
    """
    origin = request.headers.get("origin")
    if origin is None:
        return True
    return urlsplit(origin).hostname == get_settings().admin_domain.strip().lower()


def check_origin(request: Request):
    """
    Dependency that rejects requests from origins other than the admin domain.
    """
    if not origin_allowed(request):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Origin not allowed")


async def get_current_user(db: MainDbDep, request: Request,
                           sid: Annotated[str | None, Cookie(alias=COOKIE)] = None) -> User:
    """
    Get the logged-in user from the session cookie, or 401 if there is no valid session.
    """
    not_authenticated = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                                      detail="Not authenticated")
    if sid is None or not origin_allowed(request):
        raise not_authenticated
    session = await db["sessions"].find_one({"_id": hash_token(sid), "expires_at": {"$gt": now()}})
    if session is None:
        raise not_authenticated
    userdata = await db["users"].find_one({"_id": ObjectId(session["user_id"])})
    if userdata is None:
        raise not_authenticated
    return User(**userdata)

UserDep = Annotated[User, Depends(get_current_user)]

def is_admin(user: UserDep):
    """
    For now, only admins have accounts. So if someone is logged in that user is an admin
    :param user:
    :return:
    """
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return True
