"""
web_security.py – decides who may call which route, plus login and certificate API.

Every route needs a login unless its endpoint is listed in PUBLIC_ENDPOINTS, so a new
route is protected by default.  A request is authorised by
  * a session (created over HTTPS only), or
  * coming from the device itself, if that exemption is switched on.
Every changing request, public or not, must come from our own pages or from a client
that sends the X-TRM-Request header; other web sites cannot do that.
"""
from __future__ import annotations

import ipaddress
from typing import Optional
from urllib.parse import quote, urlsplit

from flask import Flask, Response, jsonify, redirect, request

from auth import AuthStore
from tls_mgr import TlsManager
from web_login import TRM_JS, login_html

COOKIE = "__Host-trm-session"
MAX_BODY = 256 * 1024
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded", "Via")

PUBLIC_ENDPOINTS = frozenset({
    # pages
    "index", "spectrum_page", "ltc_clock_page", "ltc_raw_page", "settings_page", "serve_font",
    "login_page", "trm_js",
    # display data
    "api_status", "api_events", "api_domain_current", "api_ltc_level", "api_ltc_raw_lines",
    "api_spectrum_status", "api_spectrum_generate", "api_spectrum_image", "api_spectrum_audio",
    # general settings
    "api_settings_location_get", "api_settings_location_post", "api_reset_summaries",
    # login itself
    "api_auth_status", "api_auth_login", "api_auth_logout",
})


def _hostname() -> str:
    try:
        return (urlsplit("//" + request.host).hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback(ip: Optional[str]) -> bool:
    try:
        return ipaddress.ip_address(ip or "").is_loopback
    except ValueError:
        return False


def _safe_next(target: str) -> str:
    """Only paths on this device: no scheme, no //host, no backslash or control characters."""
    if not target.startswith("/") or target.startswith("//") or "\\" in target \
            or any(ord(c) < 32 for c in target):
        return "/settings"
    return target


def install(app: Flask, auth: AuthStore, tls: Optional[TlsManager] = None, https_port: int = 0) -> None:
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY
    app.config["TRM_HTTPS_PORT"] = https_port    # 0 = HTTPS not running

    def is_local() -> bool:
        # The Host check stops DNS rebinding, the proxy headers a proxy on this device
        # that would make every visitor look local.
        return (_is_loopback(request.remote_addr) and _hostname() in LOCAL_HOSTS
                and not any(h in request.headers for h in PROXY_HEADERS))

    def access() -> str:
        if request.is_secure and auth.session_valid(request.cookies.get(COOKIE)):
            return "session"
        if is_local() and auth.local_exempt():
            return "local"
        return ""

    def login_url(next_path: str) -> str:
        path = "/login?next=" + quote(_safe_next(next_path), safe="/")
        port = app.config["TRM_HTTPS_PORT"]
        host = _hostname()
        if request.is_secure or not port or not host:
            return path
        return f"https://{'[' + host + ']' if ':' in host else host}:{port}{path}"

    def fail(status: int, message: str, **extra):
        return jsonify({"ok": False, "message": message, **extra}), status

    @app.before_request
    def _guard():
        if request.endpoint is None:
            return None   # 404/405
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("Origin")
            if (request.headers.get("X-TRM-Request") != "1"
                    or (origin is not None and origin.lower() != request.host_url.rstrip("/").lower())
                    or request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")):
                return fail(403, "Anfrage abgelehnt: fremde Herkunft oder Header 'X-TRM-Request: 1' fehlt.")
            if request.get_data(cache=True) and not isinstance(request.get_json(silent=True), dict):
                return fail(415, "JSON-Objekt erwartet (Content-Type: application/json).")
        if request.endpoint in PUBLIC_ENDPOINTS or access():
            return None
        if request.path.startswith("/api/"):
            referer = urlsplit(request.headers.get("Referer", "")).path or "/settings"
            return fail(401, "Anmeldung nötig.", login_required=True, login_url=login_url(referer))
        return redirect(login_url(request.path))

    @app.after_request
    def _headers(resp: Response) -> Response:
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        if request.path.startswith(("/api/", "/login", "/settings")):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/trm.js")
    def trm_js() -> Response:
        return Response(TRM_JS, mimetype="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/login")
    def login_page():
        target = _safe_next(request.args.get("next", "/settings"))
        if not request.is_secure and app.config["TRM_HTTPS_PORT"]:
            return redirect(login_url(target))
        return Response(login_html(target), mimetype="text/html")

    # ── login API ────────────────────────────────────────────────────────────

    @app.get("/api/auth/status")
    def api_auth_status():
        how = access()
        out = {"authorized": bool(how), "via": how, "secure": request.is_secure,
               "password_set": auth.password_set(), "https_port": app.config["TRM_HTTPS_PORT"],
               "login_url": login_url("/settings")}
        if how:
            out["local_exempt"] = auth.local_exempt()
        return jsonify(out)

    @app.post("/api/auth/login")
    def api_auth_login():
        if not request.is_secure:
            return fail(403, "Anmeldung nur über HTTPS möglich.", login_url=login_url("/settings"))
        body = request.get_json(silent=True) or {}
        ok, msg = auth.verify(str(body.get("password", "")), request.remote_addr or "")
        if not ok:
            return fail(401, msg)
        resp = jsonify({"ok": True, "message": "Angemeldet."})
        resp.set_cookie(COOKIE, auth.create_session(), secure=True, httponly=True,
                        samesite="Strict", path="/")
        return resp

    @app.post("/api/auth/logout")
    def api_auth_logout():
        auth.end_session(request.cookies.get(COOKIE))
        resp = jsonify({"ok": True, "message": "Abgemeldet."})
        resp.delete_cookie(COOKIE, secure=True, httponly=True, samesite="Strict", path="/")
        return resp

    @app.post("/api/auth/password")
    def api_auth_password():
        body = request.get_json(silent=True) or {}
        ok, msg = auth.verify(str(body.get("current", "")), request.remote_addr or "")
        if not ok:
            return fail(403, msg)
        ok, msg = auth.set_password(str(body.get("new", "")))
        if not ok:
            return fail(400, msg)
        resp = jsonify({"ok": True, "message": msg + " Alle anderen Sitzungen sind beendet."})
        if request.is_secure:
            resp.set_cookie(COOKIE, auth.create_session(), secure=True, httponly=True,
                            samesite="Strict", path="/")
        return resp

    @app.post("/api/auth/local-exempt")
    def api_auth_local_exempt():
        body = request.get_json(silent=True) or {}
        if not isinstance(body.get("enabled"), bool):
            return fail(400, "enabled muss true oder false sein.")
        ok, msg = auth.verify(str(body.get("current", "")), request.remote_addr or "")
        if not ok:
            return fail(403, msg)
        auth.set_local_exempt(body["enabled"])
        return jsonify({"ok": True, "message": "Gespeichert."})

    # ── certificate API (the key can be written, never read) ─────────────────

    @app.get("/api/tls")
    def api_tls_info():
        if tls is None or not app.config["TRM_HTTPS_PORT"]:
            return jsonify({"ok": False, "message": "HTTPS ist nicht aktiv."})
        return jsonify({"ok": True, "port": app.config["TRM_HTTPS_PORT"], **tls.info()})

    @app.post("/api/tls/certificate")
    def api_tls_upload():
        if tls is None:
            return fail(400, "HTTPS ist nicht aktiv.")
        body = request.get_json(silent=True) or {}
        ok, msg = tls.install_custom(str(body.get("certificate", "")), str(body.get("key", "")))
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)

    @app.post("/api/tls/self-signed")
    def api_tls_self_signed():
        if tls is None:
            return fail(400, "HTTPS ist nicht aktiv.")
        ok, msg = tls.use_self_signed()
        return jsonify({"ok": ok, "message": msg}), (200 if ok else 400)
