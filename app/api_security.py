"""Erişim ve güvenlik uçları (4.5.3; kurallar security.py'de): giriş / çıkış, parola, durum.

Parola isteğe bağlıdır (Admin > Ayarlar > Erişim ve güvenlik). Ara katman (main.security_guard) her isteği denetler:
Host, siteler arası yazan istek, oturum; yanıtlara güvenlik başlıklarını ekler.
"""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import security
from core import DATA_DIR, log_event, settings_store

router = APIRouter()
guard = security.Guard(settings_store, DATA_DIR / "session.key")


def _cookie(resp, value: str | None) -> None:
    if value is None:
        resp.delete_cookie(security.COOKIE, path="/", samesite="strict", httponly=True)
    else:
        resp.set_cookie(security.COOKIE, value, max_age=security.SESSION_DAYS * 86400, path="/", httponly=True,
                        samesite="strict")


def reset_from_env() -> None:
    """KASGHAR_RESET_PASSWORD=1 ile başlatılırsa parola kaldırılır (parolayı unutan kullanıcı için; kabuk gerekmez)."""
    if os.environ.get("KASGHAR_RESET_PASSWORD", "").strip().lower() in ("1", "true", "yes", "evet") and guard.enabled():
        guard.clear_password(None, force=True)
        log_event("events", "password_reset", "Erişim parolası KASGHAR_RESET_PASSWORD ile kaldırıldı")
        print("Erişim parolası kaldırıldı (KASGHAR_RESET_PASSWORD).", flush=True)


@router.get("/api/auth/state")
def auth_state(request: Request):
    return {"enabled": guard.enabled(), "authenticated": guard.session_ok(request.cookies.get(security.COOKIE))}


class LoginIn(BaseModel):
    password: str = Field(..., max_length=200)
    next: str | None = Field(None, max_length=2000)


@router.post("/api/auth/login")
def auth_login(body: LoginIn, request: Request):
    if not guard.enabled():
        return {"next": security.safe_next(body.next)}
    try:
        value = guard.login(body.password, request.client.host if request.client else "?")
    except security.AuthError as e:
        log_event("events", "login_failed", "Erişim parolası: başarısız giriş denemesi")
        raise HTTPException(401, str(e))
    resp = JSONResponse({"next": security.safe_next(body.next)})
    _cookie(resp, value)
    return resp


@router.post("/api/auth/logout")
def auth_logout():
    resp = JSONResponse({"ok": True, "enabled": guard.enabled()})
    _cookie(resp, None)
    return resp


@router.get("/api/security")
def security_state(request: Request):
    allowed = security.allowed_hosts()
    host = request.headers.get("host") or ""
    return {"password": guard.enabled(), "password_min": security.PASSWORD_MIN,
            "host": host, "loopback": security.host_name(host) in security.LOOPBACK,
            "allowed_hosts": None if allowed is None else sorted(allowed),
            "extra_hosts": None if allowed is None else sorted(allowed - security.LOOPBACK),
            "headers": sorted(security.HEADERS) + ["Content-Security-Policy"]}


class PasswordIn(BaseModel):
    new: str | None = Field(None, max_length=200)   # yoksa parola kaldırılır
    current: str | None = Field(None, max_length=200)


@router.put("/api/security/password")
def password_set(body: PasswordIn):
    try:
        if body.new:
            guard.set_password(body.new, body.current)
        else:
            guard.clear_password(body.current)
    except security.AuthError as e:
        raise HTTPException(422, str(e))
    on = guard.enabled()
    log_event("events", "password", "Erişim parolası " + ("ayarlandı" if on else "kaldırıldı"))
    resp = JSONResponse({"password": on})
    _cookie(resp, guard.new_session() if on else None)   # parolayı değiştiren oturum açık kalır
    return resp
