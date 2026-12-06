"""Single-user password auth, active only when the UI is exposed beyond localhost (NF-S1).

The password is stored as an scrypt hash in configuration. Sessions are HMAC-signed cookies whose
key is derived from that hash, so changing the password signs everyone out.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from carney.config import Settings

COOKIE_NAME = "carney_session"
SESSION_SECONDS = 30 * 24 * 3600
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**15, 8, 1
_SCRYPT_MAXMEM = 64 * 1024 * 1024
#: Paths reachable without a session.
_PUBLIC_API_PATHS = {"/api/health", "/api/auth/login", "/api/auth/logout", "/api/auth/session"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(
        password.encode(),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=32,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, expected = encoded.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(
            password.encode(),
            salt=_unb64(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            maxmem=_SCRYPT_MAXMEM,
            dklen=len(_unb64(expected)),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, _unb64(expected))


def _session_key(password_hash: str) -> bytes:
    return hashlib.sha256(b"carney-session:" + password_hash.encode()).digest()


def make_session_token(password_hash: str, *, now: float | None = None) -> str:
    expires = int((now or time.time()) + SESSION_SECONDS)
    mac = hmac.new(_session_key(password_hash), str(expires).encode(), hashlib.sha256).digest()
    return f"{expires}.{_b64(mac)}"


def session_valid(token: str | None, password_hash: str, *, now: float | None = None) -> bool:
    if not token or "." not in token:
        return False
    expires_text, mac_text = token.split(".", 1)
    if not expires_text.isdigit() or int(expires_text) < (now or time.time()):
        return False
    expected = hmac.new(_session_key(password_hash), expires_text.encode(), hashlib.sha256).digest()
    try:
        return hmac.compare_digest(expected, _unb64(mac_text))
    except ValueError:
        return False


def auth_required(settings: Settings) -> bool:
    return settings.server.is_exposed


def _password_hash(settings: Settings) -> str:
    secret = settings.server.password_hash
    if secret is None:  # Settings validation makes this unreachable when auth is required
        raise RuntimeError("server.password_hash is not set")
    return secret.get_secret_value()


class AuthMiddleware(BaseHTTPMiddleware):
    """Rejects API requests without a valid session when auth is required.

    The static UI itself is served without a session (it holds no data) and shows a login form
    when the API answers 401.
    """

    def __init__(self, app, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.url.path
        protected = (
            auth_required(self.settings)
            and path.startswith("/api/")
            and path not in _PUBLIC_API_PATHS
        )
        if protected and not session_valid(
            request.cookies.get(COOKIE_NAME), _password_hash(self.settings)
        ):
            return JSONResponse({"detail": "Not authenticated"}, status_code=401)
        return await call_next(request)


class LoginRequest(BaseModel):
    password: str


class SessionInfo(BaseModel):
    auth_required: bool
    authenticated: bool


def build_router(settings: Settings) -> APIRouter:
    router = APIRouter(prefix="/auth", tags=["auth"])

    @router.get("/session", response_model=SessionInfo)
    def session(request: Request) -> SessionInfo:
        if not auth_required(settings):
            return SessionInfo(auth_required=False, authenticated=True)
        ok = session_valid(request.cookies.get(COOKIE_NAME), _password_hash(settings))
        return SessionInfo(auth_required=True, authenticated=ok)

    @router.post("/login", status_code=204)
    def login(body: LoginRequest, response: Response) -> None:
        if not auth_required(settings):
            return
        password_hash = _password_hash(settings)
        if not verify_password(body.password, password_hash):
            time.sleep(1.0)  # slow down guessing
            raise HTTPException(status_code=401, detail="Wrong password")
        response.set_cookie(
            COOKIE_NAME,
            make_session_token(password_hash),
            max_age=SESSION_SECONDS,
            httponly=True,
            samesite="strict",
        )

    @router.post("/logout", status_code=204)
    def logout(response: Response) -> None:
        response.delete_cookie(COOKIE_NAME)

    return router
