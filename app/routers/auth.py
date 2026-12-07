"""
Authentication related endpoints. Users log in with a username and password (/login), which sets
a session cookie.
"""

import secrets
from typing import Annotated
from datetime import timedelta
from fastapi import APIRouter, Depends, HTTPException, Request, Response, Form
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError
from starlette import status
from app.dependencies import MainDbDep, admin_domain
from app.models import User
from app.services.authentication.authentication import get_user_with_password, \
    InvalidCredentialsException, get_password_hash, is_admin, COOKIE, hash_token, now, \
    check_origin

SESSION_TTL = timedelta(minutes=30)

router = APIRouter(
    prefix="/api/auth",
    tags=["auth"],
    dependencies=[Depends(admin_domain)]
)

class Ok(BaseModel):
    """
    Response for a successful login or logout
    """
    ok: bool = True

class LoginForm(BaseModel):
    """
    LoginForm class
    """
    username: str
    # format: password makes the API docs mask the input
    password: str = Field(json_schema_extra={"format": "password"})

@router.post("/login", dependencies=[Depends(check_origin)])
async def login(db: MainDbDep, request: Request, response: Response,
                form_data: Annotated[LoginForm, Form()]) -> Ok:
    """
    Log in with a username and password. Sets a session cookie, and replaces any existing session.
    """
    try:
        user = await get_user_with_password(form_data.username, form_data.password, db)
    except InvalidCredentialsException as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Incorrect username or password") from e

    # Prevent session fixation
    old = request.cookies.get(COOKIE)
    if old is not None:
        await db["sessions"].delete_one({"_id": hash_token(old)})

    token = secrets.token_urlsafe(32)
    # Expired sessions are removed by MongoDB
    await db["sessions"].create_index("expires_at", expireAfterSeconds=0)
    await db["sessions"].insert_one({
        "_id": hash_token(token),
        "user_id": user.id,
        "created_at": now(),
        "expires_at": now() + SESSION_TTL,
    })
    response.set_cookie(COOKIE, token, max_age=int(SESSION_TTL.total_seconds()), httponly=True,
                        secure=True, samesite="strict")
    return Ok()

@router.post("/logout", dependencies=[Depends(check_origin)])
async def logout(db: MainDbDep, request: Request, response: Response) -> Ok:
    """
    Log out: delete the session and remove the cookie.
    """
    sid = request.cookies.get(COOKIE)
    if sid is not None:
        await db["sessions"].delete_one({"_id": hash_token(sid)})
    response.delete_cookie(COOKIE, httponly=True, secure=True, samesite="strict")
    return Ok()

@router.post("/users", dependencies=[Depends(is_admin)])
async def create_user(user: User, db: MainDbDep):
    """
    create a new user.
    """

    user = User(username=user.username, password_hash=get_password_hash(user.password_hash))
    await db['users'].create_index("username", unique=True)
    try:
        await db['users'].insert_one(user.model_dump())
    except DuplicateKeyError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="Username already exists") from e
    return {
        "username": user.username,
        "status": "created",
    }

@router.get("/users", dependencies=[Depends(is_admin)])
async def get_users(db: MainDbDep):
    """
    get all usernames.
    """

    cursor = db.users.find({}, {"username":1, "_id": 0})
    users = await cursor.to_list()

    return [user["username"] for user in users]
