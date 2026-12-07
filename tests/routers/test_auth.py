"""
Auth tests
"""
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from bson import ObjectId

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.dependencies import get_main_db
from app.main import app
from app.services.authentication.authentication import COOKIE, get_password_hash


@asynccontextmanager
async def _no_lifespan(_):
    yield

app.router.lifespan_context = _no_lifespan

def _matches(document: dict, query: dict) -> bool:
    for key, condition in query.items():
        value = document.get(key)
        if isinstance(condition, dict) and "$gt" in condition:
            if value is None or value <= condition["$gt"]:
                return False
        elif value != condition:
            return False
    return True


class FakeCursor:
    """A mock MongoDB cursor."""
    def __init__(self, documents):
        self.documents = documents

    async def to_list(self):
        """
        Mock to_list
        """
        return self.documents


class FakeCollection:
    """A mock MongoDB collection, in memory."""
    def __init__(self):
        self.documents = []

    async def create_index(self, *args, **kwargs):
        """
        Mock create_index
        """

    async def insert_one(self, document):
        """
        Mock insert_one
        """
        self.documents.append(dict(document))

    async def find_one(self, query):
        """
        Mock find_one
        """
        return next((d for d in self.documents if _matches(d, query)), None)

    def find(self, query, projection=None):
        """
        Mock find
        """
        documents = [d for d in self.documents if _matches(d, query)]
        if projection:
            documents = [{k: d[k] for k, v in projection.items() if v and k in d}
                         for d in documents]
        return FakeCursor(documents)

    async def find_one_and_delete(self, query):
        """
        Mock find_one_and_delete
        """
        document = await self.find_one(query)
        if document is not None:
            self.documents.remove(document)
        return document

    async def delete_one(self, query):
        """
        Mock delete_one
        """
        document = await self.find_one(query)
        if document is not None:
            self.documents.remove(document)


class FakeDb:
    """A mock MongoDB database, in memory."""
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, FakeCollection())

    def __getattr__(self, name):
        return self[name]


@pytest.fixture(name="db")
def fixture_db(fake_settings):
    """A main database with one user, used by the app."""
    db = FakeDb()
    db["users"].documents.append({"_id": ObjectId(), "username": "alice",
                                  "password_hash": get_password_hash("secret")})
    app.dependency_overrides[get_main_db] = lambda: db
    app.dependency_overrides[get_settings] = lambda: fake_settings
    yield db
    app.dependency_overrides.clear()


@pytest.fixture(name="client")
# pylint: disable=unused-argument
def fixture_client(db):
    """A client for the admin domain, that doesn't follow redirects."""
    return TestClient(app, base_url="https://admin.test", follow_redirects=False)


def log_in(client, password="secret", **headers):
    """Log in as alice."""
    return client.post("/api/auth/login", data={"username": "alice", "password": password},
                       headers=headers)


def get_users(client):
    """Call an endpoint that requires a login."""
    return client.get("/api/auth/users")


class TestLogin:
    """Logging in and out."""

    def test_login_sets_session_cookie_that_authenticates(self, client):
        """Log in, and use the session cookie."""
        response = log_in(client)

        assert response.status_code == 200
        cookie = response.headers["set-cookie"]
        assert cookie.startswith(f"{COOKIE}=")
        for attribute in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"):
            assert attribute in cookie
        assert get_users(client).json() == ["alice"]

    def test_session_token_is_stored_hashed(self, client, db):
        """Don't store the session token itself."""
        log_in(client)

        assert db["sessions"].documents[0]["_id"] != client.cookies[COOKIE]

    def test_wrong_password_is_refused(self, client):
        """Refuse wrong credentials, without setting a cookie."""
        response = log_in(client, password="wrong")

        assert response.status_code == 401
        assert "set-cookie" not in response.headers

    def test_login_from_other_origin_is_refused(self, client):
        """Refuse a login from another (sub)domain."""
        response = log_in(client, origin="https://tenant.admin.test")

        assert response.status_code == 403

    def test_login_replaces_existing_session(self, client, db):
        """Delete the old session on login, against session fixation."""
        log_in(client)
        log_in(client)

        assert len(db["sessions"].documents) == 1

    def test_not_logged_in_is_refused(self, client):
        """Refuse a request without a session."""
        assert get_users(client).status_code == 401

    def test_expired_session_is_refused(self, client, db):
        """Refuse a request with an expired session."""
        log_in(client)
        db["sessions"].documents[0]["expires_at"] = datetime(2000, 1, 1, tzinfo=timezone.utc)

        assert get_users(client).status_code == 401

    def test_logout_ends_session(self, client, db):
        """Delete the session and the cookie on logout."""
        log_in(client)
        cookie = client.cookies[COOKIE]

        response = client.post("/api/auth/logout")

        assert response.status_code == 200
        assert db["sessions"].documents == []
        client.cookies.set(COOKIE, cookie)
        assert get_users(client).status_code == 401
