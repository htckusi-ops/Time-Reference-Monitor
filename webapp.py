# webapp.py
#
# Flask app factory for ptp-monitor v02
# - Uses StatusBus.snapshot(meta) which returns a dict:
#     {"meta": {...}, "status": {...}, "ntp": {...}, "ltc": {...}, "events": [...]}
# - UI HTML generators live in web_ui.py:
#     ui_html() -> str
#     spectrum_html() -> str
#
from __future__ import annotations

import io
from datetime import datetime, timezone
from typing import Any, Callable, Dict

import subprocess

import ipaddress
from flask import Flask, Response, jsonify, request, send_file
import os
from flask import send_from_directory
from web_ui import ui_html, spectrum_html
from web_clock_ui import ltc_clock_html
from web_settings import settings_html
from web_tcpdump import tcpdump_html
from web_ltc_raw import ltc_raw_html
from tcpdump_mgr import TcpdumpCapture
from domain_scanner import DomainScanner
from ltc_level import read_ltc_level, LtcLevelPoller
from network_mgr import (
    get_network_status, apply_static, apply_dhcp,
    get_wifi_status, set_wifi,
    get_ntp_server, set_ntp_server,
    get_device_location, set_device_location,
    get_timezone, list_timezones, set_timezone,
    get_api_allowlist, set_api_allowlist, is_ip_allowed,
)
import web_security
from auth import AuthStore
from ptp_config import _IFACE_RE
from config import LTC_ALSA_DEVICE, SPECTRUM_DEFAULT_DEVICE

def _utc_iso_ms() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


SYSTEM_ENDPOINTS = frozenset({
    "api_system_reboot", "api_system_shutdown", "api_settings_network_post", "api_settings_wifi_post",
    "api_settings_ntp_post", "api_settings_tz_post", "api_tcpdump_start", "api_tcpdump_stop", "api_domain_scan_start",
    "api_access_post",
})

_tcpdump        = TcpdumpCapture()
_domain_scanner = DomainScanner()


def create_app(
    bus,
    meta_provider: Callable[[], Dict[str, Any]],
    spectrum=None,
    *,
    ltc_mon=None,
    ltc_device: str = LTC_ALSA_DEVICE,
    ui_refresh_ms: int = 50,
    ui_api_poll_ms: int = 250,
    get_ptp_source: Callable = None,
    set_ptp_source: Callable = None,
    mock_presets: Dict = None,
    ptp_domain: int = 0,
    get_ptp_domain: Callable = None,
    get_ptp_config: Callable = None,
    update_ptp_config: Callable = None,
    get_ntp_source: Callable = None,
    set_ntp_source: Callable = None,
    ntp_mock_presets: Dict = None,
    auth: AuthStore = None,
    tls=None,
    https_port: int = 0,
    system_changes: bool = True,
) -> Flask:
    app = Flask(__name__)
    BASE_DIR = os.path.dirname(__file__)
    FONT_DIR_1 = os.path.join(BASE_DIR, "font")
    FONT_DIR_2 = os.path.join(BASE_DIR, "fonts")

    # ALSA device strings are not plain names: plugins in them can write files or
    # start programs. Only ever pass names from our own configuration to arecord.
    allowed_audio_devices = {LTC_ALSA_DEVICE, SPECTRUM_DEFAULT_DEVICE, ltc_device}

    @app.before_request
    def _check_ip_access():
        ip = request.remote_addr or ""
        try:
            if ipaddress.ip_address(ip).is_loopback:
                return None  # local web interface always allowed
        except ValueError:
            pass
        if not is_ip_allowed(ip, get_api_allowlist()):
            return Response("Forbidden", status=403, mimetype="text/plain")
        return None

    # Runs after the IP check above: login, localhost exemption, cross-site protection.
    web_security.install(app, auth or AuthStore(), tls=tls, https_port=https_port)

    @app.before_request
    def _no_system_changes_in_mock_mode():
        # A test run on a developer machine must not reboot or reconfigure that machine.
        if not system_changes and request.method == "POST" and request.endpoint in SYSTEM_ENDPOINTS:
            return jsonify({"ok": False, "message": "Mock-Modus: Das System wird nicht verändert."}), 409
        return None

    @app.get("/font/<path:filename>")
    def serve_font(filename: str):
        # akzeptiert sowohl ./font als auch ./fonts
        if os.path.isdir(FONT_DIR_1) and os.path.exists(os.path.join(FONT_DIR_1, filename)):
            return send_from_directory(FONT_DIR_1, filename)
        return send_from_directory(FONT_DIR_2, filename)

    # ---------------------------
    # UI pages
    # ---------------------------

    @app.get("/")
    def index() -> Response:
        # web_ui.ui_html() takes no args (kept stable)
        return Response(ui_html(), mimetype="text/html")

    @app.get("/spectrum")
    def spectrum_page() -> Response:
        return Response(spectrum_html(), mimetype="text/html")

    # ---------------------------
    # Core API used by web_ui.py
    # ---------------------------

    @app.get("/api/status")
    def api_status() -> Response:
        meta = meta_provider() if callable(meta_provider) else {}
        return jsonify(bus.snapshot(meta))

    @app.post("/api/reset-summaries")
    def api_reset_summaries() -> Response:
        bus.reset_summaries()
        return jsonify({"ok": True, "ts_utc": _utc_iso_ms()})

    @app.post("/api/pause")
    def api_pause() -> Response:
        bus.set_paused(True)
        return jsonify({"ok": True, "paused": True, "ts_utc": _utc_iso_ms()})

    @app.post("/api/resume")
    def api_resume() -> Response:
        bus.set_paused(False)
        return jsonify({"ok": True, "paused": False, "ts_utc": _utc_iso_ms()})

    @app.get("/api/events")
    def api_events() -> Response:
        meta = meta_provider() if callable(meta_provider) else {}
        snap = bus.snapshot(meta)
        return jsonify(snap.get("events", []))

    @app.get("/ltc-clock")
    def ltc_clock_page() -> Response:
        return Response(ltc_clock_html(), mimetype="text/html")

    @app.get("/settings")
    def settings_page() -> Response:
        return Response(settings_html(), mimetype="text/html")

    # ---------------------------
    # Settings API
    # ---------------------------

    @app.get("/api/settings/network")
    def api_settings_network_get() -> Response:
        iface = request.args.get("iface", "eth0")
        return jsonify(get_network_status(iface))

    @app.post("/api/settings/network")
    def api_settings_network_post() -> Response:
        body = request.get_json(silent=True) or {}
        iface = str(body.get("iface", "eth0"))
        method = str(body.get("method", ""))
        if not _IFACE_RE.match(iface) or method not in ("dhcp", "static"):
            return jsonify({"ok": False, "message": "Ungültiger Modus oder Interface-Name."}), 400
        if method == "dhcp":
            ok, msg = apply_dhcp(iface)
        else:
            ok, msg = apply_static(
                iface=iface,
                ip=str(body.get("ip", "")),
                prefix=str(body.get("mask", "24")),
                gateway=str(body.get("gateway", "")),
                dns=str(body.get("dns", "")),
            )
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/settings/wifi")
    def api_settings_wifi_get() -> Response:
        return jsonify(get_wifi_status())

    @app.post("/api/settings/wifi")
    def api_settings_wifi_post() -> Response:
        body = request.get_json(silent=True) or {}
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            return jsonify({"ok": False, "message": "enabled muss true oder false sein."}), 400
        ok, msg = set_wifi(enabled)
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/settings/ntp")
    def api_settings_ntp_get() -> Response:
        return jsonify({"server": get_ntp_server()})

    @app.post("/api/settings/ntp")
    def api_settings_ntp_post() -> Response:
        body = request.get_json(silent=True) or {}
        server = str(body.get("server", "")).strip()
        if not server:
            return jsonify({"ok": False, "message": "Kein Server angegeben."}), 400
        ok, msg = set_ntp_server(server)
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/settings/timezone")
    def api_settings_tz_get() -> Response:
        return jsonify({"timezone": get_timezone(), "zones": list_timezones()})

    @app.post("/api/settings/timezone")
    def api_settings_tz_post() -> Response:
        body = request.get_json(silent=True) or {}
        tz = str(body.get("timezone", "")).strip()
        if not tz:
            return jsonify({"ok": False, "message": "Keine Timezone angegeben."}), 400
        ok, msg = set_timezone(tz)
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/settings/location")
    def api_settings_location_get() -> Response:
        return jsonify({"location": get_device_location()})

    @app.post("/api/settings/location")
    def api_settings_location_post() -> Response:
        body = request.get_json(silent=True) or {}
        location = str(body.get("location", "")).strip()
        ok, msg = set_device_location(location)
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/settings/api-access")
    def api_access_get() -> Response:
        return jsonify({"entries": get_api_allowlist()})

    @app.post("/api/settings/api-access")
    def api_access_post() -> Response:
        body = request.get_json(silent=True) or {}
        entries = body.get("entries")
        if not isinstance(entries, list):
            return jsonify({"ok": False, "message": "entries muss eine Liste sein."}), 400
        ok, msg = set_api_allowlist([str(e) for e in entries])
        return jsonify({"ok": ok, "message": msg})

    # ---------------------------
    # PTP source / simulation API
    # ---------------------------

    @app.get("/api/ptp-source")
    def api_ptp_source_get() -> Response:
        if get_ptp_source is None:
            return jsonify({"source": "real", "params": None, "presets": {}})
        info = get_ptp_source()
        preset_names = list(mock_presets.keys()) if mock_presets else []
        return jsonify({**info, "preset_names": preset_names})

    @app.post("/api/ptp-source")
    def api_ptp_source_post() -> Response:
        if set_ptp_source is None:
            return jsonify({"ok": False, "message": "Source switching not available."}), 400
        from mock_sim import MockParams, MockPTP
        import dataclasses
        body = request.get_json(silent=True) or {}
        source = str(body.get("source", "real")).strip().lower()

        if source == "real":
            set_ptp_source(None, None)
            return jsonify({"ok": True, "source": "real"})

        if source == "mock":
            preset = str(body.get("preset", "")).strip()
            if preset and mock_presets and preset in mock_presets:
                mp = mock_presets[preset]
            else:
                # Custom params — pick from body, fall back to clean defaults
                mp = MockParams(
                    jitter_ns=int(body.get("jitter_ns", 50)),
                    wander_ns=int(body.get("wander_ns", 0)),
                    wander_period_s=float(body.get("wander_period_s", 10.0)),
                    drift_ppb=float(body.get("drift_ppb", 0.0)),
                    step_every_s=float(body.get("step_every_s", 0.0)),
                    step_ns=int(body.get("step_ns", 0)),
                    dropout_every_s=float(body.get("dropout_every_s", 0.0)),
                    dropout_duration_s=float(body.get("dropout_duration_s", 0.0)),
                    gm_flap_every_s=float(body.get("gm_flap_every_s", 0.0)),
                )
                preset = "custom"
            instance = MockPTP(mp)
            set_ptp_source(instance, {**dataclasses.asdict(mp), "preset": preset})
            return jsonify({"ok": True, "source": "mock", "preset": preset,
                            "params": dataclasses.asdict(mp)})

        return jsonify({"ok": False, "message": f"Unknown source: {source}"}), 400

    # ---------------------------
    # NTP source / simulation API
    # ---------------------------

    @app.get("/api/ntp-source")
    def api_ntp_source_get() -> Response:
        if get_ntp_source is None:
            return jsonify({"source": "real", "params": None, "preset_names": []})
        info = get_ntp_source()
        preset_names = list(ntp_mock_presets.keys()) if ntp_mock_presets else []
        return jsonify({**info, "preset_names": preset_names})

    @app.post("/api/ntp-source")
    def api_ntp_source_post() -> Response:
        if set_ntp_source is None:
            return jsonify({"ok": False, "message": "NTP source switching not available."}), 400
        from mock_sim import MockNTPParams, MockNTP
        import dataclasses
        body = request.get_json(silent=True) or {}
        source = str(body.get("source", "real")).strip().lower()

        if source == "real":
            set_ntp_source(None, None)
            return jsonify({"ok": True, "source": "real"})

        if source == "mock":
            preset = str(body.get("preset", "")).strip()
            if preset and ntp_mock_presets and preset in ntp_mock_presets:
                mp = ntp_mock_presets[preset]
            else:
                mp = MockNTPParams(
                    jitter_s=float(body.get("jitter_s", 5e-6)),
                    wander_s=float(body.get("wander_s", 0.0)),
                    wander_period_s=float(body.get("wander_period_s", 60.0)),
                    drift_ppm=float(body.get("drift_ppm", 0.0)),
                    step_every_s=float(body.get("step_every_s", 0.0)),
                    step_s=float(body.get("step_s", 0.0)),
                    ref_flap_every_s=float(body.get("ref_flap_every_s", 0.0)),
                    unsynced_every_s=float(body.get("unsynced_every_s", 0.0)),
                    unsynced_duration_s=float(body.get("unsynced_duration_s", 0.0)),
                    stratum=int(body.get("stratum", 2)),
                )
                preset = "custom"
            instance = MockNTP(mp)
            set_ntp_source(instance, {**dataclasses.asdict(mp), "preset": preset})
            return jsonify({"ok": True, "source": "mock", "preset": preset,
                            "params": dataclasses.asdict(mp)})

        return jsonify({"ok": False, "message": f"Unknown source: {source}"}), 400

    # ---------------------------
    # Spectrum endpoints (on-demand)
    # ---------------------------

    @app.get("/api/spectrum/status")
    def api_spectrum_status() -> Response:
        if spectrum is None:
            return jsonify(
                {
                    "state": "disabled",
                    "message": "Spectrum is not configured.",
                    "device": "",
                    "duration_s": 0,
                    "has_image": False,
                    "last_generated_utc": None,
                }
            )
        return jsonify(spectrum.status())

    @app.post("/api/spectrum/generate")
    def api_spectrum_generate() -> Response:
        if spectrum is None:
            return jsonify({"ok": False, "message": "Spectrum is not configured.", "ts_utc": _utc_iso_ms()}), 400

        body = request.get_json(silent=True) or {}
        device = str(body.get("device", "")).strip()
        duration_s = int(body.get("duration_s", 0) or 0)

        if not device:
            return jsonify({"ok": False, "message": "Missing 'device'.", "ts_utc": _utc_iso_ms()}), 400
        if device not in allowed_audio_devices:
            return jsonify({"ok": False, "message": "Unknown audio device.", "ts_utc": _utc_iso_ms()}), 400
        if duration_s <= 0 or duration_s > spectrum.max_duration_s:
            return jsonify({"ok": False, "message": "Invalid 'duration_s'.", "ts_utc": _utc_iso_ms()}), 400

        out = spectrum.generate(duration_s=duration_s, device=device)
        if isinstance(out, dict):
            out.setdefault("ts_utc", _utc_iso_ms())
            return jsonify(out)
        return jsonify({"ok": True, "message": str(out), "ts_utc": _utc_iso_ms()})

    @app.get("/api/spectrum/image")
    def api_spectrum_image() -> Response:
        if spectrum is None:
            return jsonify({"ok": False, "message": "Spectrum is not configured."}), 400

        b = spectrum.image_bytes()
        if not b:
            return jsonify({"ok": False, "message": "No image available yet."}), 404

        return send_file(io.BytesIO(b), mimetype="image/png")

    @app.get("/api/spectrum/audio")
    def api_spectrum_audio() -> Response:
        if spectrum is None:
            return jsonify({"ok": False, "message": "Spectrum is not configured."}), 400

        b = spectrum.wav_bytes()
        if not b:
            return jsonify({"ok": False, "message": "No audio available yet."}), 404

        return send_file(
            io.BytesIO(b),
            mimetype="audio/wav",
            download_name="ltc_capture.wav",
            as_attachment=False,
        )

    # ---------------------------
    # Debug / diagnostics
    # ---------------------------

    @app.get("/api/debug/logs")
    def api_debug_logs() -> Response:
        # Reads directly from the in-memory deque — no locks, no StatusBus.
        # Stays reachable even when /api/status is deadlocked.
        import mem_log as _ml
        n = min(int(request.args.get("n", 200)), 500)
        return jsonify({"lines": _ml.get_lines(n), "total_buffered": len(_ml._buffer)})

    # ---------------------------
    # System control (kiosk)
    # ---------------------------

    @app.post("/api/system/reboot")
    def api_system_reboot() -> Response:
        subprocess.Popen(["sudo", "/sbin/reboot"])
        return jsonify({"ok": True, "ts_utc": _utc_iso_ms()})

    @app.post("/api/system/shutdown")
    def api_system_shutdown() -> Response:
        subprocess.Popen(["sudo", "/sbin/poweroff"])
        return jsonify({"ok": True, "ts_utc": _utc_iso_ms()})

    @app.get("/api/ltc/level")
    def api_ltc_level():
        device = (request.args.get("device") or "").strip() or LTC_ALSA_DEVICE
        if device not in allowed_audio_devices:
            return jsonify({"ok": False, "message": "Unknown audio device."}), 400
        # Use background poller: one arecord per device, result cached.
        # Prevents thread exhaustion when arecord hangs in D-state.
        level = LtcLevelPoller.for_device(device).get()
        return jsonify(level)

    @app.get("/ltc-raw")
    def ltc_raw_page() -> Response:
        return Response(ltc_raw_html(), mimetype="text/html")

    @app.get("/api/ltc/raw-lines")
    def api_ltc_raw_lines() -> Response:
        try:
            since = int(request.args.get("since", "0"))
        except ValueError:
            since = 0
        if ltc_mon is None:
            return jsonify({"lines": [], "seq": 0, "cmd": "", "enabled": False})
        lines, seq = ltc_mon.get_raw_lines(since)
        return jsonify({
            "lines": lines,
            "seq": seq,
            "cmd": ltc_mon.cmd,
            "enabled": ltc_mon.enabled,
        })

    # ---------------------------
    # tcpdump / PTP capture
    # ---------------------------

    @app.get("/tcpdump")
    def tcpdump_page() -> Response:
        return Response(tcpdump_html(), mimetype="text/html")

    @app.get("/api/tcpdump/status")
    def api_tcpdump_status() -> Response:
        return jsonify(_tcpdump.status())

    @app.post("/api/tcpdump/start")
    def api_tcpdump_start() -> Response:
        body = request.get_json(silent=True) or {}
        iface = str(body.get("iface", "eth0")).strip() or "eth0"
        if not _IFACE_RE.match(iface):
            return jsonify({"ok": False, "message": "Ungültiger Interface-Name."}), 400
        ok, msg = _tcpdump.start(iface=iface)
        return jsonify({"ok": ok, "message": msg})

    @app.post("/api/tcpdump/stop")
    def api_tcpdump_stop() -> Response:
        ok, msg = _tcpdump.stop()
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/tcpdump/lines")
    def api_tcpdump_lines() -> Response:
        try:
            since = int(request.args.get("since", "0"))
        except ValueError:
            since = 0
        lines, seq = _tcpdump.get_lines_since(since)
        return jsonify({"lines": lines, "seq": seq})

    @app.get("/api/tcpdump/download")
    def api_tcpdump_download() -> Response:
        data = _tcpdump.pcap_bytes()
        if not data:
            return jsonify({"ok": False, "message": "Keine pcap-Datei vorhanden."}), 404
        return send_file(
            io.BytesIO(data),
            mimetype="application/vnd.tcpdump.pcap",
            as_attachment=True,
            download_name="ptp_capture.pcap",
        )

    # ---------------------------
    # PTP Domain scan + apply
    # ---------------------------

    @app.post("/api/domain-scan/start")
    def api_domain_scan_start() -> Response:
        body  = request.get_json(silent=True) or {}
        iface = str(body.get("iface", "eth0")).strip() or "eth0"
        try:
            duration_s = int(body.get("duration_s", 10))
        except (TypeError, ValueError):
            duration_s = 10
        if not _IFACE_RE.match(iface):
            return jsonify({"ok": False, "message": "Ungültiger Interface-Name."}), 400
        ok, msg = _domain_scanner.start(iface=iface, duration_s=duration_s)
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/domain-scan/status")
    def api_domain_scan_status() -> Response:
        return jsonify(_domain_scanner.status())

    @app.post("/api/domain-scan/stop")
    def api_domain_scan_stop() -> Response:
        _domain_scanner.stop()
        return jsonify({"ok": True})

    @app.get("/api/domain/current")
    def api_domain_current() -> Response:
        domain = get_ptp_domain() if callable(get_ptp_domain) else ptp_domain
        return jsonify({"domain": domain})

    @app.post("/api/domain/apply")
    def api_domain_apply() -> Response:
        # Used by the domain scan: only the domain changes, other PTP settings stay.
        if not callable(update_ptp_config):
            return jsonify({"ok": False, "message": "Domain switching not available."}), 400
        body = request.get_json(silent=True) or {}
        try:
            domain = int(body["domain"])
        except (KeyError, TypeError, ValueError):
            return jsonify({"ok": False, "message": "Ungültige Domain-Nummer."}), 400
        if not (0 <= domain <= 127):
            return jsonify({"ok": False, "message": "Domain muss zwischen 0 und 127 liegen."}), 400
        ok, msg, _cfg = update_ptp_config({"domain": domain})
        return jsonify({"ok": ok, "message": msg})

    @app.get("/api/ptp-config")
    def api_ptp_config_get() -> Response:
        if not callable(get_ptp_config):
            return jsonify({"ok": False, "message": "PTP config not available."}), 400
        return jsonify({"ok": True, "config": get_ptp_config()})

    @app.post("/api/ptp-config")
    def api_ptp_config_set() -> Response:
        if not callable(update_ptp_config):
            return jsonify({"ok": False, "message": "PTP config not available."}), 400
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"ok": False, "message": "JSON-Objekt erwartet."}), 400
        ok, msg, cfg = update_ptp_config(body)
        return jsonify({"ok": ok, "message": msg, "config": cfg}), (200 if ok else 400)

    return app
