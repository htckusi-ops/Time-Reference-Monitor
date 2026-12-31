"""
network_mgr.py – read and apply eth0 / WiFi / NTP configuration.

Uses NetworkManager (nmcli) for network config — standard on Bookworm.
All write operations require sudo (configured via sudoers in setup.sh).
"""
from __future__ import annotations
import ipaddress
import json
import os
import re
import subprocess
from typing import List, Optional, Dict, Any, Tuple

_LOCATION_PATH = "/var/lib/time-reference-monitor/device_location"
_ALLOWLIST_PATH = "/var/lib/time-reference-monitor/api_allowlist.json"


def _run(*args: str, timeout: int = 10) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)


def _sudo(*args: str, timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo"] + list(args), capture_output=True, text=True, timeout=timeout)


# ── helpers ───────────────────────────────────────────────────────────────────

def prefix_to_netmask(prefix: int) -> str:
    """Convert CIDR prefix length to dotted netmask (e.g. 24 → '255.255.255.0')."""
    prefix = max(0, min(32, int(prefix)))
    mask = (0xFFFFFFFF >> (32 - prefix)) << (32 - prefix) if prefix else 0
    return ".".join(str((mask >> (24 - 8 * i)) & 0xFF) for i in range(4))


def netmask_to_prefix(netmask: str) -> int:
    """Convert dotted netmask to CIDR prefix length."""
    try:
        return sum(bin(int(x)).count("1") for x in netmask.split("."))
    except Exception:
        return 24


def _get_active_connection(iface: str) -> Optional[str]:
    """Return the NM connection name active on *iface*, or None."""
    r = _run("nmcli", "-t", "-f", "NAME,DEVICE", "con", "show", "--active")
    for line in r.stdout.splitlines():
        # line: "Wired connection 1:eth0"  (name may contain colons)
        if ":" in line and line.rsplit(":", 1)[-1] == iface:
            return line.rsplit(":", 1)[0]
    return None


# ── read ──────────────────────────────────────────────────────────────────────

def get_network_status(iface: str = "eth0") -> Dict[str, Any]:
    """Return current network config for *iface*."""
    result: Dict[str, Any] = {
        "iface": iface,
        "method": "dhcp",   # 'dhcp' | 'static' | 'unknown'
        "ip": "",
        "prefix": "24",
        "netmask": "255.255.255.0",
        "gateway": "",
        "dns": "",
        "connection": "",
        "error": None,
    }

    # Live IP / prefix from kernel
    r = _run("ip", "-4", "addr", "show", iface)
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", r.stdout)
    if m:
        result["ip"] = m.group(1)
        result["prefix"] = m.group(2)
        result["netmask"] = prefix_to_netmask(int(m.group(2)))

    # Live default gateway
    r = _run("ip", "route", "show", "dev", iface)
    m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", r.stdout)
    if m:
        result["gateway"] = m.group(1)

    # NM: method + stored DNS
    conn = _get_active_connection(iface)
    if conn:
        result["connection"] = conn
        r = _run("nmcli", "-t", "-f", "ipv4.method,ipv4.dns", "con", "show", conn)
        for line in r.stdout.splitlines():
            key, _, val = line.partition(":")
            if key == "ipv4.method":
                result["method"] = "static" if val == "manual" else "dhcp"
            elif key == "ipv4.dns":
                result["dns"] = val.replace(",", ", ")
    else:
        result["error"] = "No active NetworkManager connection found for " + iface

    return result


def get_wifi_status() -> Dict[str, Any]:
    """Return WiFi radio status."""
    r = _run("nmcli", "radio", "wifi")
    enabled = r.stdout.strip() == "enabled"
    return {
        "enabled": enabled,
        "config_hint": "/etc/NetworkManager/system-connections/  (SSID/Passwort)",
    }


_CHRONY_SOURCES_FILE = "/etc/chrony/sources.d/time-reference-monitor.sources"
_NTP_PERSIST_PATH = "/var/lib/time-reference-monitor/ntp_server"

_CHRONY_CONF = (
    "/etc/chrony/chrony.conf" if os.path.isdir("/etc/chrony") else "/etc/chrony.conf"
)


def get_ntp_server() -> str:
    """Return the configured NTP server.

    Reads from the persist file first (set via Settings UI), then falls back
    to the first uncommented server/pool entry in chrony.conf.
    """
    # Primary: persist file written by set_ntp_server()
    try:
        with open(_NTP_PERSIST_PATH) as f:
            v = f.read().strip()
            if v:
                return v
    except FileNotFoundError:
        pass
    except Exception:
        pass

    # Fallback: first active server/pool line in chrony.conf
    for path in (_CHRONY_CONF, "/etc/chrony/chrony.conf", "/etc/chrony.conf"):
        try:
            with open(path) as f:
                for line in f:
                    s = line.strip()
                    if s and not s.startswith("#") and s.startswith(("server ", "pool ")):
                        parts = s.split()
                        if len(parts) >= 2:
                            return parts[1]
        except FileNotFoundError:
            continue
        except Exception:
            break
    return ""


def set_ntp_server(server: str) -> Tuple[bool, str]:
    """Set a custom NTP server as the exclusive NTP source.

    Rewrites chrony.conf: comments out all existing server/pool lines and
    inserts the custom server in their place.  This ensures no pool servers
    remain active after a restart.

    Persists the server name to _NTP_PERSIST_PATH so update.sh can re-apply
    it after pulling a new chrony.conf from the repository.
    """
    # One host name or IP address: line breaks or spaces would add chrony directives.
    if not re.fullmatch(r"[A-Za-z0-9:][A-Za-z0-9.:_-]{0,252}", server):
        return False, "Ungültiger Servername (Hostname oder IP-Adresse)."

    # Read current chrony.conf
    try:
        with open(_CHRONY_CONF) as f:
            original_lines = f.readlines()
    except Exception as e:
        return False, f"Konnte {_CHRONY_CONF} nicht lesen: {e}"

    # Rewrite: comment out all server/pool lines, insert custom server once
    # at the position of the first pool/server line.
    new_lines: list = []
    inserted = False
    for line in original_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and stripped.startswith(("server ", "pool ")):
            if not inserted:
                new_lines.append(f"server {server} iburst\n")
                inserted = True
            new_lines.append(f"# {line}" if not line.startswith("#") else line)
        else:
            new_lines.append(line)
    if not inserted:
        new_lines.append(f"server {server} iburst\n")

    content = "".join(new_lines)

    # Write back via sudo tee (allowed by sudoers without password)
    r = subprocess.run(
        ["sudo", "tee", _CHRONY_CONF],
        input=content, capture_output=True, text=True, timeout=10,
    )
    if r.returncode != 0:
        return False, f"Schreiben von {_CHRONY_CONF} fehlgeschlagen: " + (r.stderr or r.stdout).strip()

    # Persist for update.sh (re-applied after every git pull)
    try:
        os.makedirs(os.path.dirname(_NTP_PERSIST_PATH), exist_ok=True)
        with open(_NTP_PERSIST_PATH, "w") as f:
            f.write(server + "\n")
    except Exception:
        pass  # Non-fatal

    # Restart chrony to pick up the new config
    r = _sudo("systemctl", "restart", "chrony", timeout=15)
    if r.returncode != 0:
        return True, f"NTP-Server auf {server} gesetzt (chrony restart: {(r.stderr or r.stdout).strip()})"

    return True, f"NTP-Server auf {server} gesetzt."


# ── timezone ──────────────────────────────────────────────────────────────────

_tz_list_cache: list = []
_tz_offset_cache: dict = {"offset_s": 0, "expires": 0.0}


def get_timezone() -> str:
    r = _run("timedatectl", "show", "--property=Timezone", "--value")
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    try:
        with open("/etc/timezone") as f:
            return f.read().strip()
    except Exception:
        return ""


def get_tz_offset_s() -> int:
    """Return current timezone UTC offset in seconds, cached for 30 s.

    Spawns `date +%z` in a fresh process — always reads the current
    /etc/localtime regardless of the Python process startup timezone.
    (time.localtime().tm_gmtoff stays at startup timezone after timedatectl
    changes /etc/localtime; a subprocess always sees the current value.)
    """
    import time as _t
    now = _t.monotonic()
    if now < _tz_offset_cache["expires"]:
        return _tz_offset_cache["offset_s"]
    offset_s = 0
    try:
        r = _run("date", "+%z")           # e.g. "+0100", "-0530", "+0000"
        tz_str = r.stdout.strip()          # always 5 chars: ±HHMM
        if len(tz_str) == 5 and tz_str[0] in ('+', '-'):
            sign = 1 if tz_str[0] == '+' else -1
            offset_s = sign * (int(tz_str[1:3]) * 3600 + int(tz_str[3:5]) * 60)
    except Exception:
        pass
    _tz_offset_cache.update({"offset_s": offset_s, "expires": now + 30.0})
    return offset_s


def list_timezones() -> list:
    global _tz_list_cache
    if _tz_list_cache:
        return _tz_list_cache
    r = _run("timedatectl", "list-timezones", timeout=15)
    if r.returncode == 0:
        _tz_list_cache = [z for z in r.stdout.splitlines() if z.strip()]
    return _tz_list_cache


def set_timezone(tz: str) -> Tuple[bool, str]:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+/-]{0,63}", tz):
        return False, "Ungültige Zeitzone."
    r = _sudo("timedatectl", "set-timezone", tz, timeout=10)
    if r.returncode != 0:
        return False, f"Timezone konnte nicht gesetzt werden: {(r.stderr or r.stdout).strip()}"
    # Invalidate offset cache so next meta_provider() call picks up the new offset.
    _tz_offset_cache["expires"] = 0.0
    return True, f"Timezone auf {tz} gesetzt."


_battery_cache: dict = {"data": "_unset", "expires": 0.0}

# Sysfs paths to try for CR2032 RTC battery voltage (RPi CM5 / RPi 5).
# On RPi 4 and non-RPi hardware none of these exist → get_rtc_battery() returns None.
_BATTERY_CANDIDATES = [
    "/sys/class/power_supply/rpi-rtc/voltage_now",  # RPi 5 / CM5 rpi-rtc driver
    "/sys/class/power_supply/BAT0/voltage_now",      # generic Linux
    "/sys/class/power_supply/BAT1/voltage_now",
]


def _read_rtc_battery():
    """Read CR2032 voltage from sysfs; return dict or None (not available)."""
    import glob as _glob

    # Try known fixed paths first, then any power_supply with voltage_now
    candidates = _BATTERY_CANDIDATES + sorted(
        _glob.glob("/sys/class/power_supply/*/voltage_now")
    )
    seen = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        try:
            raw = open(path).read().strip()
            uv = int(raw)
            v = uv / 1_000_000.0
            if not (1.0 <= v <= 4.5):   # sanity: CR2032 range
                continue
            if v >= 2.75:
                status = "ok"
            elif v >= 2.5:
                status = "warn"
            else:
                status = "alarm"
            return {"present": True, "voltage_v": round(v, 3), "status": status}
        except Exception:
            pass

    # hwmon fallback: look for hwmon device named 'rpi_volt' or 'rtc'
    for hwmon_dir in sorted(_glob.glob("/sys/class/hwmon/hwmon*/")):
        try:
            name = open(os.path.join(hwmon_dir, "name")).read().strip().lower()
        except Exception:
            continue
        if "bat" not in name and "rtc" not in name:
            continue
        for inp in sorted(_glob.glob(os.path.join(hwmon_dir, "in*_input"))):
            try:
                mv = int(open(inp).read().strip())
                v = mv / 1000.0
                if not (1.0 <= v <= 4.5):
                    continue
                if v >= 2.75:
                    status = "ok"
                elif v >= 2.5:
                    status = "warn"
                else:
                    status = "alarm"
                return {"present": True, "voltage_v": round(v, 3), "status": status}
            except Exception:
                pass

    return None


def get_rtc_battery():
    """Return CR2032 RTC battery info dict or None. Cached for 60 s."""
    import time as _t
    now = _t.monotonic()
    if now < _battery_cache["expires"] and _battery_cache["data"] != "_unset":
        return _battery_cache["data"]
    result = _read_rtc_battery()
    _battery_cache.update({"data": result, "expires": now + 60.0})
    return result


def get_api_allowlist() -> List[str]:
    """Return saved list of allowed CIDRs/IPs; empty list means allow all."""
    try:
        with open(_ALLOWLIST_PATH) as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def set_api_allowlist(entries: List[str]) -> Tuple[bool, str]:
    validated: List[str] = []
    for raw in entries:
        e = raw.strip()
        if not e:
            continue
        try:
            ipaddress.ip_network(e, strict=False)
            validated.append(e)
        except ValueError:
            return False, f"Ungültiger Eintrag: {e!r} — bitte CIDR (z.B. 192.168.1.0/24) oder einzelne IP."
    try:
        os.makedirs(os.path.dirname(_ALLOWLIST_PATH), exist_ok=True)
        with open(_ALLOWLIST_PATH, "w") as f:
            json.dump(validated, f)
    except Exception as exc:
        return False, str(exc)
    n = len(validated)
    return True, "Zugriffsliste gespeichert (alle erlaubt)." if n == 0 else f"{n} {'Einträge' if n != 1 else 'Eintrag'} gespeichert."


def is_ip_allowed(ip: str, allowlist: List[str]) -> bool:
    """True if ip matches any allowlist entry, or allowlist is empty (allow all)."""
    if not allowlist:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for entry in allowlist:
        try:
            if addr in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            pass
    return False


_ptp_ts_cache: dict = {"mode": None, "expires": 0.0}
_PTP4L_CONF = "/etc/linuxptp/ptp4l.conf"


def get_ptp_timestamping() -> str:
    """Return 'hardware' or 'software' from /etc/linuxptp/ptp4l.conf, cached 5 min."""
    import time as _t
    now = _t.monotonic()
    if now < _ptp_ts_cache["expires"] and _ptp_ts_cache["mode"] is not None:
        return _ptp_ts_cache["mode"]
    mode = "software"
    try:
        with open(_PTP4L_CONF) as f:
            for line in f:
                s = line.strip()
                if s.startswith("time_stamping") and not s.startswith("#"):
                    parts = s.split()
                    if len(parts) >= 2:
                        mode = parts[-1]
                    break
    except Exception:
        pass
    _ptp_ts_cache.update({"mode": mode, "expires": now + 300.0})
    return mode



# ── write ────────────────────────────────────────────────────────────────────

def apply_static(
    iface: str, ip: str, prefix: str, gateway: str, dns: str
) -> Tuple[bool, str]:
    """Apply static IP configuration via nmcli."""
    conn = _get_active_connection(iface)
    if not conn:
        return False, f"Keine aktive NM-Verbindung für {iface} gefunden."

    # Accept dotted netmask as prefix
    if "." in str(prefix):
        prefix = str(netmask_to_prefix(prefix))

    cidr = f"{ip}/{prefix}"
    r = _sudo(
        "nmcli", "con", "modify", conn,
        "ipv4.method", "manual",
        "ipv4.addresses", cidr,
        "ipv4.gateway", gateway,
        "ipv4.dns", dns.replace(" ", "").replace(";", ","),
    )
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()

    r = _sudo("nmcli", "con", "up", conn)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()

    return True, f"Statische IP {cidr} gesetzt."


def apply_dhcp(iface: str) -> Tuple[bool, str]:
    """Switch interface to DHCP via nmcli."""
    conn = _get_active_connection(iface)
    if not conn:
        return False, f"Keine aktive NM-Verbindung für {iface} gefunden."

    r = _sudo(
        "nmcli", "con", "modify", conn,
        "ipv4.method", "auto",
        "ipv4.addresses", "",
        "ipv4.gateway", "",
        "ipv4.dns", "",
    )
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()

    r = _sudo("nmcli", "con", "up", conn)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()

    return True, "DHCP aktiviert."


def set_wifi(enabled: bool) -> Tuple[bool, str]:
    """Enable or disable WiFi radio via nmcli."""
    state = "on" if enabled else "off"
    r = _sudo("nmcli", "radio", "wifi", state)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()
    return True, f"WiFi {'aktiviert' if enabled else 'deaktiviert'}."


# ── Device location ──────────────────────────────────────────────────────────

def get_device_location() -> str:
    """Return the stored device location string, or empty string if not set."""
    try:
        with open(_LOCATION_PATH) as f:
            return f.read().strip()
    except Exception:
        return ""


def set_device_location(location: str) -> Tuple[bool, str]:
    """Persist device location (max 500 chars)."""
    location = str(location).strip()[:500]
    try:
        os.makedirs(os.path.dirname(_LOCATION_PATH), exist_ok=True)
        with open(_LOCATION_PATH, "w") as f:
            f.write(location + "\n")
        return True, "Standort gespeichert."
    except Exception as exc:
        return False, f"Fehler beim Speichern: {exc}"


