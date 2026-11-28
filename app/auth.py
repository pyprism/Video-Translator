"""Single-admin auth: password from .env, stateless HMAC-signed session cookie."""
import hashlib
import hmac
import secrets
import threading
import time

from fastapi import HTTPException, Request

from . import config

COOKIE = "vt_session"
MAX_FAILURES, WINDOW = 5, 300      # login attempts per client address

_key = (config.SECRET_KEY or secrets.token_hex(32)).encode()
_failures: dict[str, list[float]] = {}
_lock = threading.Lock()


def _sign(expires: str) -> str:
    # Password is part of the signature, so changing it ends existing sessions.
    msg = f"{expires}\0{config.ADMIN_PASSWORD}".encode()
    return hmac.new(_key, msg, hashlib.sha256).hexdigest()


def new_session() -> str:
    expires = str(int(time.time()) + config.SESSION_HOURS * 3600)
    return f"{expires}.{_sign(expires)}"


def is_admin(request: Request) -> bool:
    expires, _, sig = request.cookies.get(COOKIE, "").partition(".")
    if not (expires.isdigit() and hmac.compare_digest(sig.encode(), _sign(expires).encode())):
        return False
    return int(expires) > time.time()


def require_admin(request: Request) -> None:
    """Dependency for admin routes. Writes also need htmx's header, which blocks cross-site forms."""
    if not is_admin(request):
        if request.headers.get("hx-request"):
            raise HTTPException(401, "Session expired", headers={"HX-Redirect": "/login"})
        if request.method == "GET":
            raise HTTPException(303, headers={"Location": "/login"})
        raise HTTPException(401, "Login required")
    if request.method not in ("GET", "HEAD") and request.headers.get("hx-request") != "true":
        raise HTTPException(403, "Bad request origin")


def check_password(client: str, password: str) -> bool:
    with _lock:      # parallel requests must not all pass the limit before any failure is counted
        now = time.time()
        for key in [k for k, v in _failures.items() if now - v[-1] >= WINDOW]:
            del _failures[key]
        recent = [t for t in _failures.get(client, []) if now - t < WINDOW]
        if len(recent) >= MAX_FAILURES:
            raise HTTPException(429, "Too many attempts. Wait a few minutes.")
        if hmac.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode()):
            _failures.pop(client, None)
            return True
        _failures[client] = recent + [now]
        return False
