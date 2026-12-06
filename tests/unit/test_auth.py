from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from carney.api import auth
from carney.api.app import create_app
from carney.config import Settings


def test_password_hash_roundtrip() -> None:
    encoded = auth.hash_password("correct horse battery")
    assert encoded.startswith("scrypt$")
    assert auth.verify_password("correct horse battery", encoded)
    assert not auth.verify_password("wrong", encoded)
    assert not auth.verify_password("x", "not-a-hash")


def test_session_tokens_expire_and_resist_tampering() -> None:
    token = auth.make_session_token("hash-a", now=1_000)
    assert auth.session_valid(token, "hash-a", now=1_001)
    assert not auth.session_valid(token, "hash-a", now=1_000 + auth.SESSION_SECONDS + 1)
    assert not auth.session_valid(token, "hash-b", now=1_001)  # password changed
    expires, mac = token.split(".")
    assert not auth.session_valid(f"{int(expires) + 1}.{mac}", "hash-a", now=1_001)
    assert not auth.session_valid(None, "hash-a")
    assert not auth.session_valid("garbage", "hash-a")


@pytest.fixture
def exposed_client(tmp_path) -> TestClient:
    settings = Settings(
        _env_file=None,
        server={"host": "0.0.0.0", "password_hash": auth.hash_password("s3cret-password")},
        general={"data_dir": tmp_path},
    )
    return TestClient(create_app(settings))


def test_exposed_api_requires_sign_in(exposed_client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    assert exposed_client.get("/api/auth/session").json() == {
        "auth_required": True,
        "authenticated": False,
    }
    assert exposed_client.get("/api/openapi.json").status_code == 401
    assert exposed_client.post("/api/auth/login", json={"password": "nope"}).status_code == 401

    response = exposed_client.post("/api/auth/login", json={"password": "s3cret-password"})
    assert response.status_code == 204
    assert auth.COOKIE_NAME in response.cookies
    assert exposed_client.get("/api/openapi.json").status_code == 200
    assert exposed_client.get("/api/auth/session").json()["authenticated"] is True

    exposed_client.post("/api/auth/logout")
    exposed_client.cookies.clear()
    assert exposed_client.get("/api/openapi.json").status_code == 401


def test_local_api_needs_no_sign_in(tmp_path) -> None:
    client = TestClient(create_app(Settings(_env_file=None, general={"data_dir": tmp_path})))
    assert client.get("/api/auth/session").json() == {
        "auth_required": False,
        "authenticated": True,
    }
    assert client.get("/api/openapi.json").status_code == 200
