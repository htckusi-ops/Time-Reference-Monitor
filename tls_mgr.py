"""
tls_mgr.py – certificate handling for the HTTPS port.

An uploaded certificate (PEM chain plus unencrypted key) is used when present and
usable, otherwise a self-signed one created on this device.  Certificate and key are
kept in one file, so replacing them is a single atomic step.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import socket
import ssl
import subprocess
import threading
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

log = logging.getLogger(__name__)

SELF_SIGNED_DAYS = 825
RENEW_BEFORE_S = 30 * 86400
_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----")
_KEY_RE = re.compile(r"-----BEGIN ((?:RSA |EC )?PRIVATE KEY)-----[A-Za-z0-9+/=\s]+-----END \1-----")


class TlsError(Exception):
    """Message is shown to the user."""


def _openssl(*args: str) -> str:
    p = subprocess.run(["openssl", *args], capture_output=True, text=True, timeout=30,
                       stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise TlsError("openssl: " + (p.stderr or p.stdout).strip()[-200:])
    return p.stdout


def _no_password() -> bytes:
    raise TlsError("Der private Schlüssel ist verschlüsselt. Bitte ohne Passwort hochladen.")


def make_context(pem_path: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.load_cert_chain(pem_path, password=_no_password)
    except ssl.SSLError as exc:
        if "MISMATCH" in str(exc).upper():
            raise TlsError("Zertifikat und Schlüssel passen nicht zusammen. "
                           "Das Serverzertifikat muss zuoberst stehen.") from exc
        raise TlsError(f"Zertifikat oder Schlüssel unbrauchbar: {exc.reason or exc}") from exc
    return ctx


def describe(pem_path: str) -> Dict[str, Any]:
    out = _openssl("x509", "-in", pem_path, "-noout", "-subject", "-issuer", "-startdate", "-enddate",
                   "-fingerprint", "-sha256", "-nameopt", "RFC2253,utf8,-esc_msb")
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    fields = {k.strip().lower(): v.strip() for k, v in fields.items()}
    try:
        names = _openssl("x509", "-in", pem_path, "-noout", "-ext", "subjectAltName").splitlines()[1:]
    except TlsError:
        names = []

    def when(key: str) -> datetime:
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(fields[key]), timezone.utc)

    return {
        "subject": fields.get("subject", ""),
        "issuer": fields.get("issuer", ""),
        "names": ", ".join(n.strip() for n in names),
        "not_before": when("notbefore").isoformat(),
        "not_after": when("notafter").isoformat(),
        "expires_in_s": int((when("notafter") - datetime.now(timezone.utc)).total_seconds()),
        "starts_in_s": int((when("notbefore") - datetime.now(timezone.utc)).total_seconds()),
        "fingerprint": fields.get("sha256 fingerprint", ""),
    }


def _local_names() -> Tuple[str, str]:
    host = re.sub(r"[^A-Za-z0-9-]", "", socket.gethostname().split(".")[0]) or "time-reference-monitor"
    names = [f"DNS:{host}", f"DNS:{host}.local", "DNS:localhost", "IP:127.0.0.1", "IP:::1"]
    try:
        ips = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        ips = []
    names += [f"IP:{ip}" for ip in ips[:8] if re.fullmatch(r"[0-9a-fA-F:.]+", ip)]
    return host, ",".join(dict.fromkeys(names))


class TlsManager:
    def __init__(self, data_dir: str) -> None:
        self.dir = os.path.join(data_dir, "tls")
        self.custom_path = os.path.join(self.dir, "custom.pem")
        self.self_signed_path = os.path.join(self.dir, "self-signed.pem")
        self._lock = threading.Lock()
        self.context: Optional[ssl.SSLContext] = None
        self.source = ""
        self.warning = ""

    def load(self) -> None:
        """Select the certificate. Raises TlsError/OSError if not even a self-signed one works."""
        with self._lock:
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
            os.chmod(self.dir, 0o700)
            self.warning = ""
            if os.path.exists(self.custom_path):
                try:
                    self.context, self.source = make_context(self.custom_path), "custom"
                    return
                except (TlsError, OSError) as exc:
                    self.warning = f"Eigenes Zertifikat nicht verwendbar, selbst signiertes aktiv: {exc}"
                    log.warning(self.warning)
            self.context, self.source = self._self_signed(), "self-signed"

    def _self_signed(self) -> ssl.SSLContext:
        try:
            if describe(self.self_signed_path)["expires_in_s"] > RENEW_BEFORE_S:
                return make_context(self.self_signed_path)
        except (TlsError, OSError, KeyError, ValueError):
            pass
        host, names = _local_names()
        key = self._temp_path()
        cert = self._temp_path()
        try:
            _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                     "-nodes", "-days", str(SELF_SIGNED_DAYS), "-subj", f"/CN={host}",
                     "-addext", f"subjectAltName={names}", "-keyout", key, "-out", cert)
            with open(cert) as c, open(key) as k:
                pem = c.read() + k.read()
        finally:
            for path in (key, cert):
                if os.path.exists(path):
                    os.unlink(path)
        return self._install(pem, self.self_signed_path)

    def _temp_path(self) -> str:
        path = os.path.join(self.dir, f"{secrets.token_hex(8)}.tmp")
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        return path

    def _install(self, pem: str, target: str, check: Optional[Callable[[str], None]] = None) -> ssl.SSLContext:
        tmp = self._temp_path()
        try:
            with open(tmp, "w") as f:
                f.write(pem)
            ctx = make_context(tmp)
            if check:
                check(tmp)
            os.replace(tmp, target)
            return ctx
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def install_custom(self, cert_text: str, key_text: str) -> Tuple[bool, str]:
        if "ENCRYPTED" in key_text:
            return False, "Der private Schlüssel ist verschlüsselt. Bitte ohne Passwort hochladen."
        certs = [m.group(0) for m in _CERT_RE.finditer(cert_text)]
        key = _KEY_RE.search(key_text) or _KEY_RE.search(cert_text)
        if not certs:
            return False, "Kein Zertifikat im PEM-Format gefunden (BEGIN CERTIFICATE)."
        if not key:
            return False, "Kein privater Schlüssel im PEM-Format gefunden (BEGIN PRIVATE KEY)."

        def check(path: str) -> None:
            if describe(path)["expires_in_s"] <= 0:
                raise TlsError("Das Zertifikat ist abgelaufen.")

        with self._lock:
            try:
                ctx = self._install("\n".join([*certs, key.group(0)]) + "\n", self.custom_path, check)
            except TlsError as exc:
                return False, str(exc)
            except (OSError, subprocess.SubprocessError) as exc:
                return False, f"Zertifikat konnte nicht gespeichert werden: {exc}"
            self.context, self.source, self.warning = ctx, "custom", ""
        return True, "Zertifikat gespeichert und aktiv. Neue Verbindungen verwenden es sofort."

    def use_self_signed(self) -> Tuple[bool, str]:
        with self._lock:
            try:
                ctx = self._self_signed()
                if os.path.exists(self.custom_path):
                    os.unlink(self.custom_path)
            except (TlsError, OSError, subprocess.SubprocessError) as exc:
                return False, f"Selbst signiertes Zertifikat nicht verfügbar: {exc}"
            self.context, self.source, self.warning = ctx, "self-signed", ""
        return True, "Selbst signiertes Zertifikat aktiv."

    def info(self) -> Dict[str, Any]:
        path = self.custom_path if self.source == "custom" else self.self_signed_path
        try:
            details = describe(path)
        except (TlsError, OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
            details = {"error": str(exc)}
        return {"source": self.source, "warning": self.warning, **details}
