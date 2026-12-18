"""Password gate for private catalog reads."""
from hmac import compare_digest
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field


COOKIE = "freight_desk_catalog"
COOKIE_PATH = "/api/v1/catalog"
SESSION_SECONDS = 8 * 60 * 60
MAX_FAILED_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 60
MAX_TRACKED_CLIENTS = 1024
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class CatalogPassword(BaseModel):
    password: str = Field(max_length=256)


def catalog_access(password):
    expected = password.encode("utf-8") if password else None
    sessions = {}
    failures = {}
    lock = Lock()
    router = APIRouter(prefix=COOKIE_PATH)

    def require(request: Request):
        if expected is None:
            raise HTTPException(404, "Katalog internal belum tersedia.")
        session = request.cookies.get(COOKIE)
        with lock:
            active = sessions.get(session, 0) > monotonic()
        if not active:
            raise HTTPException(401, "Masukkan password katalog.")

    @router.get("/access", dependencies=[Depends(require)])
    def access():
        return {"unlocked": True}

    @router.post("/login")
    def login(payload: CatalogPassword, request: Request, response: Response):
        if expected is None:
            raise HTTPException(404, "Katalog internal belum tersedia.")
        now = monotonic()
        with lock:
            for client, (_, until) in tuple(failures.items()):
                if until <= now:
                    del failures[client]
            client = request.client.host if request.client else "unknown"
            count, until = failures.get(client, (0, now + LOGIN_WINDOW_SECONDS))
            if count >= MAX_FAILED_ATTEMPTS:
                raise HTTPException(429, "Terlalu banyak percobaan. Coba lagi sebentar.",
                                    headers={"Retry-After": str(max(1, int(until - now) + 1))})
            if not compare_digest(payload.password.encode("utf-8"), expected):
                if client not in failures and len(failures) >= MAX_TRACKED_CLIENTS:
                    raise HTTPException(429, "Terlalu banyak percobaan. Coba lagi sebentar.")
                failures[client] = (count + 1, until)
                raise HTTPException(401, "Password katalog salah.")
            failures.pop(client, None)
            session = token_urlsafe(32)
            for key, expires in tuple(sessions.items()):
                if expires <= now:
                    del sessions[key]
            sessions.pop(request.cookies.get(COOKIE), None)
            if len(sessions) >= 256:
                del sessions[next(iter(sessions))]
            sessions[session] = now + SESSION_SECONDS
        response.set_cookie(COOKIE, session, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https" or request.url.hostname not in LOOPBACK,
                            path=COOKIE_PATH)
        return {"unlocked": True}

    @router.post("/logout")
    def logout(request: Request, response: Response):
        with lock:
            sessions.pop(request.cookies.get(COOKIE), None)
        response.delete_cookie(COOKIE, path=COOKIE_PATH)
        return {"unlocked": False}

    return router, require
