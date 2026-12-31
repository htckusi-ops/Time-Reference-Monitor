"""
auth.py – login for the protected settings.

* one administrator password, stored only as a scrypt hash,
* sessions live in memory (a restart or a password change ends them),
* a switch decides whether the device itself (localhost) needs no login,
* repeated wrong passwords lock the sender's IP address for a while.

The first password is set on the device; there is no default password:

    sudo -u ptp /opt/time-reference-monitor/venv/bin/python3 auth.py set-password
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from typing import Any, Dict, Optional, Tuple

from werkzeug.security import check_password_hash, generate_password_hash

DATA_DIR = "/var/lib/time-reference-monitor"
MIN_PASSWORD_LEN = 10
MAX_PASSWORD_LEN = 256
SESSION_IDLE_S = 30 * 60
SESSION_MAX_S = 12 * 3600
MAX_FAILURES = 5
LOCK_S = 15 * 60
_MAX_TRACKED_IPS = 1000


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class AuthStore:
    def __init__(self, data_dir: str = DATA_DIR, clock=time.monotonic) -> None:
        self.path = os.path.join(data_dir, "auth.json")
        self._clock = clock
        self._lock = threading.Lock()
        self._verify_lock = threading.Lock()   # one scrypt run at a time (memory, brute force)
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._failures: Dict[str, Dict[str, float]] = {}

    # ── settings file ────────────────────────────────────────────────────────

    def _load(self) -> Dict[str, Any]:
        """Read on every use, so the command line tool takes effect immediately."""
        try:
            with open(self.path) as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            return {"password_hash": "", "local_exempt": True}
        except (OSError, ValueError):
            return {"password_hash": "", "local_exempt": False}   # damaged file: stay locked
        return {"password_hash": str(data.get("password_hash") or ""),
                "local_exempt": data.get("local_exempt", True) is True}

    def _save(self, data: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.{secrets.token_hex(4)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2)
            if os.geteuid() == 0:   # command line tool run with sudo: the service must read it
                owner = os.stat(os.path.dirname(self.path))
                os.chown(tmp, owner.st_uid, owner.st_gid)
            os.replace(tmp, self.path)
        except BaseException:
            os.unlink(tmp)
            raise

    def password_set(self) -> bool:
        return bool(self._load()["password_hash"])

    def local_exempt(self) -> bool:
        return self._load()["local_exempt"]

    def set_local_exempt(self, enabled: bool) -> None:
        data = self._load()
        data["local_exempt"] = bool(enabled)
        self._save(data)

    def set_password(self, password: str) -> Tuple[bool, str]:
        if len(password) < MIN_PASSWORD_LEN:
            return False, f"Das Passwort braucht mindestens {MIN_PASSWORD_LEN} Zeichen."
        if len(password) > MAX_PASSWORD_LEN:
            return False, f"Das Passwort darf höchstens {MAX_PASSWORD_LEN} Zeichen haben."
        data = self._load()
        data["password_hash"] = generate_password_hash(password)
        self._save(data)
        return True, "Passwort gespeichert."

    # ── password check with lockout ──────────────────────────────────────────

    def _locked_for(self, ip: str) -> int:
        entry = self._failures.get(ip)
        if not entry:
            return 0
        remaining = entry["ts"] + LOCK_S - self._clock()
        if remaining <= 0:
            del self._failures[ip]
            return 0
        return int(remaining) + 1 if entry["count"] >= MAX_FAILURES else 0

    def verify(self, password: str, ip: str) -> Tuple[bool, str]:
        with self._verify_lock:
            with self._lock:
                wait = self._locked_for(ip)
            if wait:
                return False, f"Zu viele Fehlversuche. Bitte in {wait // 60 + 1} Minuten erneut versuchen."
            stored = self._load()["password_hash"]
            if not stored:
                return False, "Es ist noch kein Passwort gesetzt."
            ok = len(password) <= MAX_PASSWORD_LEN and check_password_hash(stored, password)
            with self._lock:
                if ok:
                    self._failures.pop(ip, None)
                    return True, "OK"
                if ip not in self._failures and len(self._failures) >= _MAX_TRACKED_IPS:
                    oldest = min(self._failures, key=lambda k: self._failures[k]["ts"])
                    del self._failures[oldest]
                entry = self._failures.setdefault(ip, {"count": 0, "ts": 0.0})
                entry["count"] += 1
                entry["ts"] = self._clock()
            return False, "Passwort falsch."

    # ── sessions ─────────────────────────────────────────────────────────────

    def create_session(self) -> str:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._sessions = {k: s for k, s in self._sessions.items() if self._alive(s, now)}
            self._sessions[_digest(token)] = {
                "created": now, "seen": now, "pw": _digest(self._load()["password_hash"])}
        return token

    @staticmethod
    def _alive(session: Dict[str, Any], now: float) -> bool:
        return now - session["created"] < SESSION_MAX_S and now - session["seen"] < SESSION_IDLE_S

    def session_valid(self, token: Optional[str]) -> bool:
        if not token:
            return False
        key, now = _digest(token), self._clock()
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return False
            if not self._alive(session, now) or session["pw"] != _digest(self._load()["password_hash"]):
                del self._sessions[key]
                return False
            session["seen"] = now
            return True

    def end_session(self, token: Optional[str]) -> None:
        if token:
            with self._lock:
                self._sessions.pop(_digest(token), None)


def _main(argv=None) -> int:
    import argparse
    import getpass
    ap = argparse.ArgumentParser(description="Time Reference Monitor: Login verwalten")
    ap.add_argument("command", choices=["set-password", "local-login-on", "local-login-off"],
                    help="set-password: Passwort setzen; local-login-on/off: Login auch am Gerät verlangen oder nicht")
    ap.add_argument("--data-dir", default=DATA_DIR)
    args = ap.parse_args(argv)
    store = AuthStore(args.data_dir)
    if args.command != "set-password":
        store.set_local_exempt(args.command == "local-login-off")
        print("Gespeichert.")
        return 0
    password = getpass.getpass("Neues Passwort: ")
    if password != getpass.getpass("Wiederholen: "):
        print("Die Eingaben stimmen nicht überein.")
        return 1
    ok, msg = store.set_password(password)
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(_main())
