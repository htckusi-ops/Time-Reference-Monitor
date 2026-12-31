"""
web_settings.py – Network / WiFi / NTP settings page and API routes.

Accessible at /settings  (link from main dashboard header).
All write operations call network_mgr which uses sudo nmcli / sudo tee.
"""
from __future__ import annotations

_CSS = """
* { box-sizing: border-box; }
:root {
  --bg: #0b0f14; --card: rgba(255,255,255,0.04); --border: rgba(255,255,255,0.10);
  --text: #d7dde7; --muted: #7a8898; --ok: #4ade80; --warn: #fbbf24; --alarm: #f87171;
  --mono: ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --accent: #60a5fa;
}
body { font-family: var(--mono); background: var(--bg); color: var(--text); margin: 0; padding: 0; }
.wrap { max-width: 720px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 20px; margin: 0 0 4px; }
.sub { color: var(--muted); font-size: 13px; margin: 0 0 24px; }
.back { display: inline-flex; align-items: center; gap: 6px; color: var(--accent);
        text-decoration: none; font-size: 13px; margin-bottom: 20px; }
.back:hover { text-decoration: underline; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 16px;
        padding: 20px 22px; margin-bottom: 20px; }
.card h2 { font-size: 14px; color: var(--muted); text-transform: uppercase;
           letter-spacing: 0.08em; margin: 0 0 16px; }
.field { display: flex; flex-direction: column; gap: 5px; margin-bottom: 14px; }
.field label { font-size: 12px; color: var(--muted); }
.field input, .field select, .field textarea {
  background: rgba(0,0,0,0.4); color: var(--text); border: 1px solid var(--border);
  border-radius: 10px; padding: 9px 12px; font-family: var(--mono); font-size: 14px;
  width: 100%;
}
.field textarea { resize: vertical; min-height: 44px; max-height: 84px; line-height: 1.5; }
.field input:disabled { opacity: 0.4; cursor: not-allowed; }
.field input:focus, .field textarea:focus { outline: none; border-color: var(--accent); }
.row-fields { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
@media (max-width: 480px) { .row-fields { grid-template-columns: 1fr; } }
.btn { display: inline-flex; align-items: center; justify-content: center;
       padding: 10px 20px; border-radius: 12px; border: 1px solid var(--border);
       background: rgba(255,255,255,0.07); color: var(--text);
       font-family: var(--mono); font-size: 13px; cursor: pointer; }
.btn:hover { background: rgba(255,255,255,0.12); }
.btn-primary { background: rgba(96,165,250,0.15); border-color: var(--accent); color: var(--accent); }
.btn-primary:hover { background: rgba(96,165,250,0.25); }
.msg { margin-top: 10px; padding: 8px 12px; border-radius: 8px; font-size: 13px; display: none; }
.msg.ok { background: rgba(74,222,128,0.12); border: 1px solid rgba(74,222,128,0.3);
           color: var(--ok); display: block; }
.msg.err { background: rgba(248,113,113,0.12); border: 1px solid rgba(248,113,113,0.3);
            color: var(--alarm); display: block; }
.hint { font-size: 12px; color: var(--muted); margin-top: 6px; line-height: 1.5; }
.toggle-row { display: flex; align-items: center; gap: 14px; }
.toggle { position: relative; width: 44px; height: 24px; flex-shrink: 0; }
.toggle input { opacity: 0; width: 0; height: 0; }
.slider { position: absolute; inset: 0; border-radius: 24px;
          background: rgba(255,255,255,0.15); cursor: pointer; transition: .2s; }
.toggle input:checked + .slider { background: rgba(96,165,250,0.55); }
.slider:before { content: ''; position: absolute; width: 18px; height: 18px; left: 3px; top: 3px;
                 background: #fff; border-radius: 50%; transition: .2s; }
.toggle input:checked + .slider:before { transform: translateX(20px); }
.current { font-size: 12px; color: var(--muted); background: rgba(0,0,0,0.3);
            border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px;
            margin-bottom: 14px; line-height: 1.7; }
.warn-box { background: rgba(251,191,36,0.10); border: 1px solid rgba(251,191,36,0.3);
             border-radius: 10px; padding: 10px 14px; font-size: 12px; color: var(--warn);
             margin-top: 10px; }
.adv { margin: 0 0 14px; }
.adv summary { cursor: pointer; font-size: 13px; color: var(--accent); }
.hr { height: 1px; background: rgba(38,50,71,.7); margin: 14px 0; }
.domain-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
              padding: 7px 10px; border-radius: 10px; margin-bottom: 6px;
              background: rgba(0,0,0,0.25); border: 1px solid var(--border); }
.domain-num { font-size: 14px; min-width: 80px; }
.domain-cnt { font-size: 12px; color: var(--muted); min-width: 70px; }
.domain-row .btn { padding: 6px 12px; font-size: 12px; }
.locked [data-protected] { display: none; }
.auth-bar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.auth-bar p { margin: 0; font-size: 13px; line-height: 1.5; flex: 1 1 260px; }
.auth-bar a.btn { text-decoration: none; }
.btn { min-height: 44px; }
.field input[type=file] { font-size: 12px; }
.current { overflow-wrap: anywhere; }
.scan-progress { font-size: 12px; color: var(--muted); }
.scan-bar-wrap { height: 4px; background: rgba(255,255,255,0.08); border-radius: 4px;
                 margin: 8px 0 12px; overflow: hidden; }
.scan-bar { height: 4px; background: var(--accent); border-radius: 4px;
            transition: width 0.4s linear; width: 0%; }
"""

_HTML = """<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>Settings – Time Reference Monitor</title>
  <style>{css}</style>
  <script src="/trm.js"></script>
</head>
<body class="locked">
<div class="wrap">
  <a class="back" href="/">&#8592; Zurück zum Monitor</a>
  <h1>Settings</h1>
  <p class="sub">PTP-Empfang · Netzwerk · NTP · WiFi</p>

  <!-- ── Anmeldestatus ── -->
  <div class="card auth-bar">
    <p id="authText" role="status">Lade…</p>
    <a class="btn btn-primary" id="btnToLogin" href="/login" style="display:none">Anmelden</a>
    <button class="btn" id="btnLogout" style="display:none">Abmelden</button>
  </div>

  <!-- ── Gerät / Standort ── -->
  <div class="card">
    <h2>Gerät / Standort</h2>
    <p class="hint" style="margin-bottom:14px;">
      Wo ist dieser Raspberry Pi installiert? Die Angabe wird im Dashboard als Referenz angezeigt
      und hilft bei der Identifikation — Raspberrys sind oft schwer zu finden.
    </p>
    <div class="field">
      <label>Standort / Beschreibung</label>
      <textarea id="deviceLocation" rows="3"
                placeholder="z.B. Regie Studio 3, Rack B, Position 4"
                maxlength="500"></textarea>
    </div>
    <button class="btn btn-primary" id="btnSaveLocation">Speichern</button>
    <div class="msg" id="msgLocation"></div>
  </div>

  <!-- ── PTP-Empfang ── -->
  <div class="card" data-protected>
    <h2>PTP-Empfang</h2>
    <div class="current" id="ptpCfgCurrent">Lade…</div>

    <div class="row-fields">
      <div class="field">
        <label for="ptpMode">Nachrichtenmodus</label>
        <select id="ptpMode">
          <option value="multicast">Multicast</option>
          <option value="unicast">Unicast (feste Master-IP)</option>
        </select>
      </div>
      <div class="field">
        <label for="ptpDomain">Domain (0–127)</label>
        <input id="ptpDomain" type="number" min="0" max="127" placeholder="0"/>
      </div>
    </div>

    <div class="field" id="ptpMasterField" style="display:none;">
      <label for="ptpMasterIp">Master-/GM-IP (Unicast)</label>
      <input id="ptpMasterIp" type="text" inputmode="decimal" placeholder="z.B. 192.168.1.50"/>
    </div>

    <div class="row-fields">
      <div class="field" id="ptpDelayField">
        <label for="ptpDelay">Delay-Mechanismus</label>
        <select id="ptpDelay">
          <option value="E2E">E2E (Delay-Request)</option>
          <option value="P2P">P2P (Peer-Delay)</option>
        </select>
      </div>
      <div class="field">
        <label for="ptpStamping">Timestamping</label>
        <select id="ptpStamping">
          <option value="auto">Automatisch</option>
          <option value="software">Software</option>
          <option value="hardware">Hardware (PHC nötig)</option>
        </select>
      </div>
    </div>

    <details class="adv">
      <summary>Intervalle und Zeitlimits</summary>
      <div class="row-fields" style="margin-top:12px;">
        <div class="field"><label for="ptpAnnounce">Announce (log₂ s)</label>
          <input id="ptpAnnounce" type="number" min="-3" max="4"/></div>
        <div class="field"><label for="ptpSync">Sync (log₂ s)</label>
          <input id="ptpSync" type="number" min="-7" max="4"/></div>
      </div>
      <div class="row-fields">
        <div class="field"><label for="ptpDelayReq">Delay-Request (log₂ s)</label>
          <input id="ptpDelayReq" type="number" min="-7" max="4"/></div>
        <div class="field"><label for="ptpTimeout">Announce-Timeout (Intervalle)</label>
          <input id="ptpTimeout" type="number" min="2" max="255"/></div>
      </div>
      <div class="row-fields" id="ptpUniFields">
        <div class="field"><label for="ptpGrant">Grant-Dauer Unicast (s)</label>
          <input id="ptpGrant" type="number" min="10" max="1000"/></div>
        <div class="field"><label for="ptpQuery">Master-Abfrage (log₂ s)</label>
          <input id="ptpQuery" type="number" min="0" max="8"/></div>
      </div>
      <p class="hint">
        log₂ s: 0 = 1/s, −3 = 8/s, 1 = alle 2 s. Die Werte müssen zum Grandmaster passen
        (SMPTE ST 2059-2: Announce −2, Sync −3, Delay-Req −3).
      </p>
    </details>

    <button class="btn btn-primary" id="btnSavePtpCfg">Übernehmen</button>
    <div class="msg" id="msgPtpCfg"></div>
    <p class="hint">
      «Übernehmen» speichert die Einstellung, schreibt <code>/etc/linuxptp/ptp4l.conf</code> neu und
      startet <code>ptp4l</code> neu (wenige Sekunden ohne Messwerte). Die Systemuhr bleibt bei chrony;
      PTP wird nur gemessen. Im Unicast-Modus fragt der Monitor beim Master Announce, Sync und
      Delay-Resp per Signaling an (der Master muss Unicast-Negotiation erlauben).
    </p>

    <div class="hr"></div>

    <!-- Domain scan -->
    <div style="font-size:12px;color:var(--muted);margin-bottom:8px;">
      Domain-Scan (zeigt die PTP-Pakete, die dieses Interface empfängt – Multicast und Unicast an diese IP)
    </div>
    <div class="row-fields" style="margin-bottom:10px;">
      <div class="field">
        <label>Interface</label>
        <input id="scanIface" type="text" placeholder="eth0" value="eth0"/>
      </div>
      <div class="field">
        <label>Scan-Dauer</label>
        <select id="scanDuration">
          <option value="5">5 s</option>
          <option value="10" selected>10 s</option>
          <option value="15">15 s</option>
          <option value="20">20 s</option>
          <option value="30">30 s</option>
        </select>
      </div>
    </div>

    <div style="display:flex;gap:10px;align-items:center;margin-bottom:6px;flex-wrap:wrap;">
      <button class="btn btn-primary" id="btnScan">&#x25BA; Domain-Scan</button>
      <button class="btn" id="btnScanStop" style="display:none;">&#x25A0; Abbrechen</button>
      <span class="scan-progress" id="scanProgress">—</span>
    </div>
    <div class="scan-bar-wrap" id="scanBarWrap" style="display:none;">
      <div class="scan-bar" id="scanBar"></div>
    </div>

    <div id="scanResults" style="display:none;">
      <div style="font-size:12px;color:var(--muted);margin-bottom:8px;">Gefundene Domains:</div>
      <div id="domainList"></div>
    </div>
  </div>

  <!-- ── Network ── -->
  <div class="card" data-protected>
    <h2>Netzwerk (eth0)</h2>
    <div class="current" id="currentNet">Lade…</div>

    <div class="field">
      <label>Modus</label>
      <select id="netMethod">
        <option value="dhcp">DHCP (automatisch)</option>
        <option value="static">Statisch</option>
      </select>
    </div>

    <div id="staticFields">
      <div class="row-fields">
        <div class="field">
          <label>IP-Adresse</label>
          <input id="netIp" type="text" placeholder="192.168.1.100"/>
        </div>
        <div class="field">
          <label>Subnetzmaske</label>
          <input id="netMask" type="text" placeholder="255.255.255.0"/>
        </div>
      </div>
      <div class="row-fields">
        <div class="field">
          <label>Gateway</label>
          <input id="netGw" type="text" placeholder="192.168.1.1"/>
        </div>
        <div class="field">
          <label>DNS-Server</label>
          <input id="netDns" type="text" placeholder="8.8.8.8, 1.1.1.1"/>
        </div>
      </div>
    </div>

    <button class="btn btn-primary" id="btnSaveNet">Netzwerk speichern</button>
    <div class="msg" id="msgNet"></div>
    <div class="warn-box" id="warnIpChange" style="display:none">
      &#9888; Änderung der IP-Adresse trennt die aktuelle Browser-Verbindung.
      Neue Adresse manuell im Browser eingeben.
    </div>
  </div>

  <!-- ── NTP Server + Timezone ── -->
  <div class="card" data-protected>
    <h2>NTP-Server (chrony)</h2>
    <div class="field">
      <label>NTP-Server</label>
      <input id="ntpServer" type="text" placeholder="pool.ntp.org"/>
    </div>
    <p class="hint">Erster server/pool-Eintrag in chrony.conf wird ersetzt; chrony startet neu.<br>
    Die Einstellung wird in <code>/var/lib/time-reference-monitor/ntp_server</code> gespeichert
    und bei jedem <code>sudo bash rpi/update.sh</code> automatisch wiederhergestellt.<br>
    Falls der Eintrag trotzdem zurückgesetzt wird: NetworkManager-DHCP-Dispatcher prüfen
    (<code>/etc/NetworkManager/dispatcher.d/</code>) — dieser kann NTP-Server aus dem
    DHCP-Lease in chrony.conf schreiben.</p>
    <button class="btn btn-primary" id="btnSaveNtp">NTP speichern</button>
    <div class="msg" id="msgNtp"></div>

    <hr style="margin:16px 0;border:none;border-top:1px solid #333">
    <h3 style="margin:0 0 10px;font-size:1em;font-weight:600">Zeitzone</h3>
    <div class="field">
      <label>Zeitzone (Region / Stadt)</label>
      <select id="tzSelect">
        <option value="">— Lade Zeitzonen…</option>
      </select>
    </div>
    <p class="hint">Setzt die System-Zeitzone via <code>timedatectl set-timezone</code>.
    Die Zeitzone bestimmt die lokale Zeitanzeige im Dashboard (NTP TZ / System TZ).<br>
    <strong>Hinweis:</strong> Nach dem Speichern dauert es bis zu 30 Sekunden, bis der neue UTC-Offset
    im Dashboard übernommen wird (Cache-Intervall).</p>
    <button class="btn btn-primary" id="btnSaveTz">Zeitzone speichern</button>
    <div class="msg" id="msgTz"></div>
  </div>

  <!-- ── WiFi ── -->
  <div class="card" data-protected>
    <h2>WiFi</h2>
    <div class="toggle-row">
      <label class="toggle">
        <input type="checkbox" id="wifiToggle"/>
        <span class="slider"></span>
      </label>
      <span id="wifiLabel">Lade…</span>
    </div>
    <div class="msg" id="msgWifi"></div>
    <p class="hint">
      WLAN-Konfiguration (SSID / Passwort) auf dem Pi bearbeiten:<br>
      <code>sudo nmcli device wifi connect &lt;SSID&gt; password &lt;PW&gt;</code><br>
      oder Dateien in <code>/etc/NetworkManager/system-connections/</code>
    </p>
  </div>

  <!-- ── API-Zugriff ── -->
  <div class="card" data-protected>
    <h2>API-Zugriff</h2>
    <p class="hint" style="margin-bottom:14px;">
      Welche IP-Adressen oder Subnetze dürfen auf das Web-Interface und die API zugreifen?<br>
      <strong>Leer lassen = alle Zugriffe erlaubt</strong> (Standard).<br>
      <code>127.0.0.1</code> und <code>::1</code> (lokales Web-Interface) sind immer erlaubt, unabhängig von dieser Liste.
    </p>
    <div class="field">
      <label>Erlaubte IPs / Subnetze (eine Zeile pro Eintrag, CIDR-Notation)</label>
      <textarea id="apiAllowlist" rows="5"
                placeholder="192.168.1.0/24&#10;10.0.0.5&#10;172.16.0.0/12"></textarea>
    </div>
    <div id="apiAllowlistCurrent" class="current" style="margin-bottom:10px;">Lade…</div>
    <button class="btn btn-primary" id="btnSaveApiAccess">Speichern</button>
    <div class="msg" id="msgApiAccess"></div>
    <p class="hint">
      Einzelne IP: <code>192.168.1.42</code> — Subnetz: <code>192.168.1.0/24</code> —
      Ganzes Netz: <code>10.0.0.0/8</code><br>
      IPv6 wird unterstützt. Nach dem Speichern wird jede neue Anfrage gegen die Liste geprüft.
    </p>
  </div>

  <!-- ── NTP-Simulation ── -->
  <div class="card" data-protected>
    <h2>NTP-Simulation</h2>
    <div class="current" id="ntpSrcCurrent">Lade…</div>

    <div class="field">
      <label>Quelle</label>
      <select id="ntpSrcSelect">
        <option value="real">Real — chrony (live)</option>
        <option value="mock">Simulation (Mock)</option>
      </select>
    </div>

    <div id="ntpMockOptions" style="display:none">
      <div class="field">
        <label>Preset</label>
        <select id="ntpMockPreset">
          <option value="clean">Rein ± 5 µs — normaler NTP-Lock</option>
          <option value="jitter">Jitter ± 500 µs — schlechte NTP-Qualität</option>
          <option value="drift">Drift 0.5 ppm — kontinuierlicher Gangfehler</option>
          <option value="step">Sprung 500 ms alle 30 s — Zeitsprünge</option>
          <option value="ref_flap">Ref-Wechsel alle 20 s — NTP-Server-Failover</option>
          <option value="unsynced">Ausfall alle 30 s — NTP-Verlustereignisse</option>
          <option value="combo">Kombination — Wander + Drift + Ref-Wechsel</option>
          <option value="custom">Benutzerdefiniert…</option>
        </select>
      </div>

      <div id="ntpCustomParams" style="display:none">
        <div class="row-fields">
          <div class="field"><label>Jitter (µs)</label>
            <input id="ncpJitter" type="number" value="5" min="0"/></div>
          <div class="field"><label>Wander (µs)</label>
            <input id="ncpWander" type="number" value="0" min="0"/></div>
        </div>
        <div class="row-fields">
          <div class="field"><label>Drift (ppm)</label>
            <input id="ncpDrift" type="number" value="0" step="0.01"/></div>
          <div class="field"><label>Wander-Periode (s)</label>
            <input id="ncpWanderPeriod" type="number" value="60" min="1"/></div>
        </div>
        <div class="row-fields">
          <div class="field"><label>Ausfall-Intervall (s, 0=aus)</label>
            <input id="ncpUnsyncedEvery" type="number" value="0" min="0"/></div>
          <div class="field"><label>Ausfall-Dauer (s)</label>
            <input id="ncpUnsyncedDur" type="number" value="10" min="1"/></div>
        </div>
        <div class="row-fields">
          <div class="field"><label>Ref-Flap-Intervall (s, 0=aus)</label>
            <input id="ncpRefFlap" type="number" value="0" min="0"/></div>
          <div class="field"><label>Sprung alle (s, 0=aus)</label>
            <input id="ncpStepEvery" type="number" value="0" min="0"/></div>
        </div>
        <div class="row-fields">
          <div class="field"><label>Sprungweite (ms)</label>
            <input id="ncpStepMs" type="number" value="0"/></div>
          <div class="field"><label>Stratum (Basis)</label>
            <input id="ncpStratum" type="number" value="2" min="1" max="15"/></div>
        </div>
      </div>
    </div>

    <button class="btn btn-primary" id="btnSaveNtpSrc">Übernehmen</button>
    <div class="msg" id="msgNtpSrc"></div>
    <p class="hint">
      Im Mock-Modus werden chrony-Abfragen durch einen internen NTP-Simulator ersetzt.<br>
      Der Systemclock und chrony laufen weiter — nur die Monitor-Anzeige nutzt simulierte Werte.<br>
      Rückkehr zu «Real» stellt sofort die echte chrony-Abfrage wieder her.
    </p>
  </div>

  <!-- ── PTP-Quelle / Simulation ── -->
  <div class="card" data-protected>
    <h2>PTP-Quelle / Test-Simulation</h2>
    <div class="current" id="ptpSrcCurrent">Lade…</div>

    <div class="field">
      <label>Quelle</label>
      <select id="ptpSrcSelect">
        <option value="real">Real — ptp4l (live)</option>
        <option value="mock">Simulation (Mock)</option>
      </select>
    </div>

    <div id="mockOptions" style="display:none">
      <div class="field">
        <label>Preset</label>
        <select id="mockPreset">
          <option value="clean">Rein ± 50 ns — normaler PTP-Lock</option>
          <option value="jitter">Jitter ± 2 µs — schlechte Netzwerkqualität</option>
          <option value="wander">Wander ± 10 µs — langsame Temperaturdrift</option>
          <option value="dropout">Ausfall alle 20 s — PTP-Verlustereignisse</option>
          <option value="gm_flap">GM-Wechsel alle 30 s — Grandmaster-Failover</option>
          <option value="drift">Drift 500 ppb — kontinuierlicher Gangfehler</option>
          <option value="step">Sprung ±100 µs alle 30 s — Zeitsprünge</option>
          <option value="combo_gm">GM-Wechsel + Wander — Kombination</option>
          <option value="combo_drift">Drift + Wander — Kombination</option>
          <option value="combo_storm">Sprung + Ausfall + GM — Sturm</option>
          <option value="custom">Benutzerdefiniert…</option>
        </select>
      </div>

      <div id="customParams" style="display:none">
        <div class="row-fields">
          <div class="field"><label>Jitter (ns)</label>
            <input id="cpJitter" type="number" value="50" min="0"/></div>
          <div class="field"><label>Wander (ns)</label>
            <input id="cpWander" type="number" value="0" min="0"/></div>
        </div>
        <div class="row-fields">
          <div class="field"><label>Drift (ppb)</label>
            <input id="cpDrift" type="number" value="0"/></div>
          <div class="field"><label>Wander-Periode (s)</label>
            <input id="cpWanderPeriod" type="number" value="60" min="1"/></div>
        </div>
        <div class="row-fields">
          <div class="field"><label>Ausfall-Intervall (s, 0=aus)</label>
            <input id="cpDropoutEvery" type="number" value="0" min="0"/></div>
          <div class="field"><label>Ausfall-Dauer (s)</label>
            <input id="cpDropoutDur" type="number" value="3" min="1"/></div>
        </div>
        <div class="row-fields">
          <div class="field"><label>GM-Flap-Intervall (s, 0=aus)</label>
            <input id="cpGmFlap" type="number" value="0" min="0"/></div>
          <div class="field"><label>Sprung alle (s, 0=aus)</label>
            <input id="cpStepEvery" type="number" value="0" min="0"/></div>
        </div>
        <div class="field"><label>Sprungweite (ns)</label>
          <input id="cpStepNs" type="number" value="0"/></div>
      </div>
    </div>

    <button class="btn btn-primary" id="btnSavePtpSrc">Übernehmen</button>
    <div class="msg" id="msgPtpSrc"></div>
    <p class="hint">
      Im Mock-Modus werden ptp4l-Abfragen durch einen internen Simulator ersetzt.<br>
      Der Systemclock und ptp4l laufen weiter — nur die Monitor-Anzeige nutzt simulierte Werte.<br>
      Rückkehr zu «Real» stellt sofort die echte ptp4l-Abfrage wieder her.
    </p>
  </div>
  <!-- ── PTP Offset-Grafik ── -->
  <div class="card">
    <h2>PTP Offset-Grafik</h2>
    <p class="hint" style="margin-bottom:14px;">
      Konfiguration der Verlaufsanzeige im Dashboard (offset_ns von ptp4l).
      Die Werte werden im Browser gespeichert.
    </p>
    <div class="row-fields">
      <div class="field">
        <label for="chartIntervalSel">Abtastintervall</label>
        <select id="chartIntervalSel">
          <option value="500">0.5 Sekunden</option>
          <option value="1000">1 Sekunde</option>
          <option value="2000">2 Sekunden</option>
          <option value="5000">5 Sekunden</option>
          <option value="10000">10 Sekunden</option>
          <option value="30000">30 Sekunden</option>
          <option value="60000">1 Minute</option>
        </select>
      </div>
      <div class="field">
        <label for="chartSamplesSel">Anzahl Balken</label>
        <select id="chartSamplesSel">
          <option value="30">30</option>
          <option value="60">60</option>
          <option value="120">120</option>
        </select>
      </div>
    </div>
    <button class="btn btn-primary" id="btnSaveChart">Speichern</button>
    <div class="msg" id="msgChart"></div>
  </div>

  <!-- ── Anmeldung ── -->
  <div class="card" data-protected>
    <h2>Anmeldung</h2>
    <div class="field">
      <label for="authCurrent">Aktuelles Passwort (für beide Änderungen nötig)</label>
      <input id="authCurrent" type="password" autocomplete="current-password" maxlength="256"/>
    </div>
    <div class="row-fields">
      <div class="field">
        <label for="authNew">Neues Passwort (mindestens 10 Zeichen)</label>
        <input id="authNew" type="password" autocomplete="new-password" maxlength="256"/>
      </div>
      <div class="field">
        <label for="authNew2">Wiederholen</label>
        <input id="authNew2" type="password" autocomplete="new-password" maxlength="256"/>
      </div>
    </div>
    <button class="btn btn-primary" id="btnSavePassword">Passwort ändern</button>
    <div class="hr"></div>
    <div class="toggle-row">
      <label class="toggle">
        <input type="checkbox" id="localExempt" aria-label="Am Gerät selbst kein Login nötig"/>
        <span class="slider"></span>
      </label>
      <span>Am Gerät selbst (localhost) kein Login nötig</span>
    </div>
    <div class="msg" id="msgAuth"></div>
    <p class="hint">Wer am Gerät eine Tastatur anschliesst oder sich per SSH anmeldet, gilt als lokal.</p>
  </div>

  <!-- ── HTTPS-Zertifikat ── -->
  <div class="card" data-protected>
    <h2>HTTPS-Zertifikat</h2>
    <div class="current" id="tlsCurrent">Lade…</div>
    <div class="warn-box" id="tlsWarn" style="display:none;margin:0 0 14px"></div>
    <div class="field">
      <label for="tlsCert">Zertifikat (PEM, Serverzertifikat zuoberst, danach Zwischenzertifikate)</label>
      <input id="tlsCert" type="file" accept=".pem,.crt,.cer"/>
    </div>
    <div class="field">
      <label for="tlsKey">Privater Schlüssel (PEM, ohne Passwort)</label>
      <input id="tlsKey" type="file" accept=".pem,.key"/>
    </div>
    <button class="btn btn-primary" id="btnTlsUpload">Hochladen und aktivieren</button>
    <button class="btn" id="btnTlsSelf">Selbst signiertes verwenden</button>
    <div class="msg" id="msgTls"></div>
    <p class="hint">Der Schlüssel wird nur auf dem Gerät gespeichert und nie wieder angezeigt.
    Die Anzeige bleibt zusätzlich über HTTP erreichbar.</p>
  </div>
</div>

<script>
(async () => {{
  // ── helpers ──────────────────────────────────────────────────────────────
  const $ = id => document.getElementById(id);
  function showMsg(id, ok, text) {{
    const el = $(id);
    el.className = 'msg ' + (ok ? 'ok' : 'err');
    el.textContent = text;
    setTimeout(() => {{ el.className = 'msg'; }}, 6000);
  }}

  // ── Location ─────────────────────────────────────────────────────────────
  async function loadLocation() {{
    try {{
      const r = await fetch('/api/settings/location', {{cache:'no-store'}});
      const d = await r.json();
      $('deviceLocation').value = d.location || '';
    }} catch(e) {{}}
  }}

  $('btnSaveLocation').addEventListener('click', async () => {{
    const location = $('deviceLocation').value.trim();
    $('btnSaveLocation').disabled = true;
    try {{
      const r = await fetch('/api/settings/location', {{
        method: 'POST', headers: {{'Content-Type':'application/json'}},
        body: JSON.stringify({{ location }}),
      }});
      const d = await r.json();
      showMsg('msgLocation', d.ok, d.message);
    }} catch(e) {{
      showMsg('msgLocation', false, 'Fehler: ' + e.message);
    }} finally {{
      $('btnSaveLocation').disabled = false;
    }}
  }});

  // ── Network ──────────────────────────────────────────────────────────────
  let origIp = '';
  async function loadNet() {{
    try {{
      const r = await fetch('/api/settings/network', {{cache:'no-store'}});
      const d = await r.json();
      origIp = d.ip || '';
      $('currentNet').textContent =
        `Aktuell: ${{d.ip || '—'}}/${{d.prefix || '?'}}  GW=${{d.gateway || '—'}}  DNS=${{d.dns || '—'}}  (${{d.method}})`;
      $('netMethod').value = d.method === 'static' ? 'static' : 'dhcp';
      $('netIp').value  = d.ip  || '';
      $('netMask').value = d.netmask || '';
      $('netGw').value  = d.gateway || '';
      $('netDns').value = d.dns || '';
      toggleStaticFields();
    }} catch(e) {{
      $('currentNet').textContent = 'Fehler beim Laden der Netzwerkdaten.';
    }}
  }}

  function toggleStaticFields() {{
    const isStatic = $('netMethod').value === 'static';
    $('staticFields').style.display = isStatic ? '' : 'none';
    ['netIp','netMask','netGw','netDns'].forEach(id => $(id).disabled = !isStatic);
  }}

  $('netMethod').addEventListener('change', () => {{
    toggleStaticFields();
    const isStatic = $('netMethod').value === 'static';
    $('warnIpChange').style.display = isStatic ? 'block' : 'none';
  }});

  $('netIp').addEventListener('input', () => {{
    $('warnIpChange').style.display = ($('netIp').value !== origIp) ? 'block' : 'none';
  }});

  $('btnSaveNet').addEventListener('click', async () => {{
    const method = $('netMethod').value;
    let body;
    if (method === 'dhcp') {{
      body = {{ method: 'dhcp' }};
    }} else {{
      body = {{
        method: 'static',
        ip: $('netIp').value.trim(),
        mask: $('netMask').value.trim(),
        gateway: $('netGw').value.trim(),
        dns: $('netDns').value.trim(),
      }};
    }}
    $('btnSaveNet').disabled = true;
    try {{
      const r = await fetch('/api/settings/network', {{
        method: 'POST', headers: {{'Content-Type':'application/json'}},
        body: JSON.stringify(body),
      }});
      const d = await r.json();
      showMsg('msgNet', d.ok, d.message);
      if (d.ok) loadNet();
    }} catch(e) {{
      showMsg('msgNet', false, 'Netzwerkfehler: ' + e.message);
    }} finally {{
      $('btnSaveNet').disabled = false;
    }}
  }});

  // ── NTP ──────────────────────────────────────────────────────────────────
  async function loadNtp() {{
    try {{
      const r = await fetch('/api/settings/ntp', {{cache:'no-store'}});
      const d = await r.json();
      $('ntpServer').value = d.server || '';
    }} catch(e) {{}}
  }}

  $('btnSaveNtp').addEventListener('click', async () => {{
    const server = $('ntpServer').value.trim();
    if (!server) {{ showMsg('msgNtp', false, 'Kein Server angegeben.'); return; }}
    $('btnSaveNtp').disabled = true;
    try {{
      const r = await fetch('/api/settings/ntp', {{
        method: 'POST', headers: {{'Content-Type':'application/json'}},
        body: JSON.stringify({{ server }}),
      }});
      const d = await r.json();
      showMsg('msgNtp', d.ok, d.message);
    }} catch(e) {{
      showMsg('msgNtp', false, 'Fehler: ' + e.message);
    }} finally {{
      $('btnSaveNtp').disabled = false;
    }}
  }});

  // ── Timezone ──────────────────────────────────────────────────────────────
  async function loadTimezone() {{
    try {{
      const r = await fetch('/api/settings/timezone', {{cache:'no-store'}});
      const d = await r.json();
      const sel = $('tzSelect');
      const currentTz = d.timezone || '';
      // Group timezones by region (text before first '/') for usability.
      const groups = {{}};
      for (const z of (d.zones || [])) {{
        const slash = z.indexOf('/');
        const region = slash >= 0 ? z.slice(0, slash) : 'Other';
        if (!groups[region]) groups[region] = [];
        groups[region].push(z);
      }}
      sel.innerHTML = '';
      // If current TZ is not in the list (unusual), add it as first option.
      const allZones = d.zones || [];
      if (currentTz && !allZones.includes(currentTz)) {{
        const o = document.createElement('option');
        o.value = currentTz; o.textContent = currentTz; o.selected = true;
        sel.appendChild(o);
      }}
      for (const region of Object.keys(groups).sort()) {{
        const og = document.createElement('optgroup');
        og.label = region;
        for (const z of groups[region]) {{
          const o = document.createElement('option');
          o.value = z;
          // Show full IANA name (e.g. "Europe/Zurich") with underscores as spaces.
          o.textContent = z.replace(/_/g, ' ');
          if (z === currentTz) o.selected = true;
          og.appendChild(o);
        }}
        sel.appendChild(og);
      }}
    }} catch(e) {{}}
  }}

  $('btnSaveTz').addEventListener('click', async () => {{
    const tz = $('tzSelect').value;
    if (!tz) {{ showMsg('msgTz', false, 'Keine Timezone angegeben.'); return; }}
    $('btnSaveTz').disabled = true;
    try {{
      const r = await fetch('/api/settings/timezone', {{
        method: 'POST', headers: {{'Content-Type':'application/json'}},
        body: JSON.stringify({{ timezone: tz }}),
      }});
      const d = await r.json();
      showMsg('msgTz', d.ok, d.message);
    }} catch(e) {{
      showMsg('msgTz', false, 'Fehler: ' + e.message);
    }} finally {{
      $('btnSaveTz').disabled = false;
    }}
  }});

  // ── WiFi ─────────────────────────────────────────────────────────────────
  async function loadWifi() {{
    try {{
      const r = await fetch('/api/settings/wifi', {{cache:'no-store'}});
      const d = await r.json();
      $('wifiToggle').checked = !!d.enabled;
      $('wifiLabel').textContent = d.enabled ? 'WiFi aktiviert' : 'WiFi deaktiviert';
    }} catch(e) {{
      $('wifiLabel').textContent = 'Status unbekannt';
    }}
  }}

  $('wifiToggle').addEventListener('change', async () => {{
    const enabled = $('wifiToggle').checked;
    $('wifiLabel').textContent = enabled ? 'Aktiviere…' : 'Deaktiviere…';
    try {{
      const r = await fetch('/api/settings/wifi', {{
        method: 'POST', headers: {{'Content-Type':'application/json'}},
        body: JSON.stringify({{ enabled }}),
      }});
      const d = await r.json();
      showMsg('msgWifi', d.ok, d.message);
      loadWifi();
    }} catch(e) {{
      showMsg('msgWifi', false, 'Fehler: ' + e.message);
      $('wifiToggle').checked = !enabled; // revert
      loadWifi();
    }}
  }});

  // ── PTP source / simulation ──────────────────────────────────────────────
  const PRESET_LABELS = {{
    clean:   'Rein ± 50 ns',
    jitter:  'Jitter ± 2 µs',
    wander:  'Wander ± 10 µs',
    dropout: 'Ausfall alle 20 s',
    gm_flap: 'GM-Wechsel alle 30 s',
    drift:       'Drift 500 ppb',
    step:        'Sprung ±100 µs alle 30 s',
    combo_gm:    'GM-Wechsel + Wander',
    combo_drift: 'Drift + Wander',
    combo_storm: 'Sprung + Ausfall + GM',
    custom:      'Benutzerdefiniert',
  }};

  async function loadPtpSource() {{
    try {{
      const r = await fetch('/api/ptp-source', {{cache:'no-store'}});
      const d = await r.json();
      const isMock = d.source === 'mock';
      $('ptpSrcSelect').value = d.source;
      $('mockOptions').style.display = isMock ? '' : 'none';
      if (isMock && d.params && d.params.preset) {{
        $('mockPreset').value = d.params.preset in PRESET_LABELS ? d.params.preset : 'custom';
        $('customParams').style.display = d.params.preset === 'custom' ? '' : 'none';
      }}
      const label = isMock
        ? 'Simulation aktiv: ' + (PRESET_LABELS[d.params?.preset] || d.params?.preset || '—')
        : 'Quelle: Real — ptp4l (live)';
      $('ptpSrcCurrent').textContent = label;
    }} catch(e) {{
      $('ptpSrcCurrent').textContent = 'Nicht verfügbar';
    }}
  }}

  $('ptpSrcSelect').addEventListener('change', () => {{
    $('mockOptions').style.display = $('ptpSrcSelect').value === 'mock' ? '' : 'none';
  }});

  $('mockPreset').addEventListener('change', () => {{
    $('customParams').style.display = $('mockPreset').value === 'custom' ? '' : 'none';
  }});

  $('btnSavePtpSrc').addEventListener('click', async () => {{
    const src = $('ptpSrcSelect').value;
    let body = {{ source: src }};
    if (src === 'mock') {{
      const preset = $('mockPreset').value;
      if (preset === 'custom') {{
        body = {{
          source: 'mock', preset: 'custom',
          jitter_ns: parseInt($('cpJitter').value) || 0,
          wander_ns: parseInt($('cpWander').value) || 0,
          wander_period_s: parseFloat($('cpWanderPeriod').value) || 60,
          drift_ppb: parseFloat($('cpDrift').value) || 0,
          dropout_every_s: parseFloat($('cpDropoutEvery').value) || 0,
          dropout_duration_s: parseFloat($('cpDropoutDur').value) || 3,
          gm_flap_every_s: parseFloat($('cpGmFlap').value) || 0,
          step_every_s: parseFloat($('cpStepEvery').value) || 0,
          step_ns: parseInt($('cpStepNs').value) || 0,
        }};
      }} else {{
        body = {{ source: 'mock', preset }};
      }}
    }}
    try {{
      const r = await fetch('/api/ptp-source', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(body),
      }});
      const d = await r.json();
      showMsg('msgPtpSrc', d.ok, d.ok
        ? (src === 'mock' ? 'Simulation aktiv: ' + (body.preset || '') : 'Zurück auf Real-Quelle.')
        : (d.message || 'Fehler'));
      loadPtpSource();
    }} catch(e) {{
      showMsg('msgPtpSrc', false, 'Fehler: ' + e.message);
    }}
  }});

  // ── NTP source / simulation ──────────────────────────────────────────────
  const NTP_PRESET_LABELS = {{
    clean:    'Rein ± 5 µs',
    jitter:   'Jitter ± 500 µs',
    drift:    'Drift 0.5 ppm',
    step:     'Sprung 500 ms alle 30 s',
    ref_flap: 'Ref-Wechsel alle 20 s',
    unsynced: 'Ausfall alle 30 s',
    combo:    'Kombination',
    custom:   'Benutzerdefiniert',
  }};

  async function loadNtpSource() {{
    try {{
      const r = await fetch('/api/ntp-source', {{cache:'no-store'}});
      const d = await r.json();
      const isMock = d.source === 'mock';
      $('ntpSrcSelect').value = d.source;
      $('ntpMockOptions').style.display = isMock ? '' : 'none';
      if (isMock && d.params && d.params.preset) {{
        $('ntpMockPreset').value = d.params.preset in NTP_PRESET_LABELS ? d.params.preset : 'custom';
        $('ntpCustomParams').style.display = d.params.preset === 'custom' ? '' : 'none';
      }}
      const label = isMock
        ? 'Simulation aktiv: ' + (NTP_PRESET_LABELS[d.params?.preset] || d.params?.preset || '—')
        : 'Quelle: Real — chrony (live)';
      $('ntpSrcCurrent').textContent = label;
    }} catch(e) {{
      $('ntpSrcCurrent').textContent = 'Nicht verfügbar';
    }}
  }}

  $('ntpSrcSelect').addEventListener('change', () => {{
    $('ntpMockOptions').style.display = $('ntpSrcSelect').value === 'mock' ? '' : 'none';
  }});

  $('ntpMockPreset').addEventListener('change', () => {{
    $('ntpCustomParams').style.display = $('ntpMockPreset').value === 'custom' ? '' : 'none';
  }});

  $('btnSaveNtpSrc').addEventListener('click', async () => {{
    const src = $('ntpSrcSelect').value;
    let body = {{ source: src }};
    if (src === 'mock') {{
      const preset = $('ntpMockPreset').value;
      if (preset === 'custom') {{
        body = {{
          source: 'mock', preset: 'custom',
          jitter_s:          (parseFloat($('ncpJitter').value) || 0) * 1e-6,
          wander_s:          (parseFloat($('ncpWander').value) || 0) * 1e-6,
          wander_period_s:   parseFloat($('ncpWanderPeriod').value) || 60,
          drift_ppm:         parseFloat($('ncpDrift').value) || 0,
          unsynced_every_s:  parseFloat($('ncpUnsyncedEvery').value) || 0,
          unsynced_duration_s: parseFloat($('ncpUnsyncedDur').value) || 10,
          ref_flap_every_s:  parseFloat($('ncpRefFlap').value) || 0,
          step_every_s:      parseFloat($('ncpStepEvery').value) || 0,
          step_s:            (parseFloat($('ncpStepMs').value) || 0) * 1e-3,
          stratum:           parseInt($('ncpStratum').value) || 2,
        }};
      }} else {{
        body = {{ source: 'mock', preset }};
      }}
    }}
    try {{
      const r = await fetch('/api/ntp-source', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify(body),
      }});
      const d = await r.json();
      showMsg('msgNtpSrc', d.ok, d.ok
        ? (src === 'mock' ? 'NTP-Simulation aktiv: ' + (body.preset || '') : 'Zurück auf Real-Quelle (chrony).')
        : (d.message || 'Fehler'));
      loadNtpSource();
    }} catch(e) {{
      showMsg('msgNtpSrc', false, 'Fehler: ' + e.message);
    }}
  }});

  // ── PTP Domain ───────────────────────────────────────────────────────────
  const _ptpFields = {{
    mode: 'ptpMode', domain: 'ptpDomain', master_ip: 'ptpMasterIp', delay_mechanism: 'ptpDelay',
    time_stamping: 'ptpStamping', log_announce_interval: 'ptpAnnounce', log_sync_interval: 'ptpSync',
    log_min_delay_req_interval: 'ptpDelayReq', announce_receipt_timeout: 'ptpTimeout',
    unicast_req_duration: 'ptpGrant', log_query_interval: 'ptpQuery',
  }};

  function updatePtpModeVisibility() {{
    const uni = $('ptpMode').value === 'unicast';
    $('ptpMasterField').style.display = uni ? '' : 'none';
    $('ptpUniFields').style.display   = uni ? '' : 'none';
    $('ptpDelayField').style.display  = uni ? 'none' : '';
  }}

  function fillPtpConfig(c) {{
    for (const [k, id] of Object.entries(_ptpFields)) {{ if (c[k] !== undefined) $(id).value = c[k]; }}
    updatePtpModeVisibility();
    $('ptpCfgCurrent').textContent = 'Aktiv: ' + (c.mode === 'unicast'
      ? 'Unicast von ' + c.master_ip : 'Multicast') + ' · Domain ' + c.domain;
  }}

  async function loadPtpConfig() {{
    try {{
      const r = await fetch('/api/ptp-config', {{cache:'no-store'}});
      const d = await r.json();
      if (d.ok) fillPtpConfig(d.config); else $('ptpCfgCurrent').textContent = d.message || 'Fehler beim Laden.';
    }} catch(e) {{ $('ptpCfgCurrent').textContent = 'Fehler beim Laden.'; }}
  }}

  async function savePtpConfig(extra) {{
    const body = {{}};
    for (const [k, id] of Object.entries(_ptpFields)) {{ body[k] = $(id).value; }}
    Object.assign(body, extra || {{}});
    $('btnSavePtpCfg').disabled = true;
    try {{
      const r = await fetch('/api/ptp-config', {{
        method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify(body),
      }});
      const d = await r.json();
      showMsg('msgPtpCfg', !!d.ok, d.message || (d.ok ? 'OK' : 'Fehler'));
      if (d.config) fillPtpConfig(d.config);
    }} catch(e) {{
      showMsg('msgPtpCfg', false, 'Fehler: ' + e.message);
    }} finally {{
      $('btnSavePtpCfg').disabled = false;
    }}
  }}

  $('ptpMode').addEventListener('change', updatePtpModeVisibility);
  $('btnSavePtpCfg').addEventListener('click', () => savePtpConfig());

  function applyDomain(domain) {{
    $('ptpDomain').value = domain;
    return savePtpConfig({{domain}});
  }}

  function renderDomainList(domains) {{
    const entries = Object.entries(domains);
    const list = $('domainList');
    if (entries.length === 0) {{
      list.innerHTML = '<div style="color:var(--muted);font-size:12px;">Keine PTP-Pakete gefunden. Interface korrekt?</div>';
    }} else {{
      list.innerHTML = entries.map(([dom, cnt]) =>
        `<div class="domain-row">
          <span class="domain-num">Domain ${{dom}}</span>
          <span class="domain-cnt">${{cnt}}&nbsp;Pkts</span>
          <button class="btn btn-primary" data-domain="${{dom}}">Übernehmen</button>
        </div>`
      ).join('');
    }}
    $('scanResults').style.display = 'block';
  }}

  // Event delegation for dynamically rendered domain-list buttons
  $('domainList').addEventListener('click', (e) => {{
    const btn = e.target.closest('button[data-domain]');
    if (!btn) return;
    applyDomain(parseInt(btn.dataset.domain, 10));
  }});

  let _scanTimer = null;

  function _stopScanPoll() {{
    if (_scanTimer) {{ clearInterval(_scanTimer); _scanTimer = null; }}
    $('btnScan').disabled = false;
    $('btnScanStop').style.display = 'none';
    $('scanBarWrap').style.display = 'none';
  }}

  async function _pollScan() {{
    try {{
      const r = await fetch('/api/domain-scan/status', {{cache:'no-store'}});
      const d = await r.json();
      const pct = d.duration_s > 0 ? Math.round(d.elapsed_s / d.duration_s * 100) : 0;
      $('scanBar').style.width = pct + '%';

      if (d.state === 'scanning') {{
        $('scanProgress').textContent = `Scanne… ${{d.elapsed_s}} / ${{d.duration_s}} s`;
      }} else if (d.state === 'done') {{
        _stopScanPoll();
        const n = Object.keys(d.domains).length;
        $('scanProgress').textContent = `Fertig – ${{n}} Domain(s) gefunden.`;
        renderDomainList(d.domains);
      }} else if (d.state === 'error') {{
        _stopScanPoll();
        $('scanProgress').textContent = 'Fehler: ' + (d.error || '?');
      }}
    }} catch(e) {{}}
  }}

  $('btnScan').addEventListener('click', async () => {{
    const iface = $('scanIface').value.trim() || 'eth0';
    const duration_s = parseInt($('scanDuration').value) || 10;
    $('btnScan').disabled = true;
    $('btnScanStop').style.display = '';
    $('scanResults').style.display = 'none';
    $('scanProgress').textContent = 'Starte…';
    $('scanBar').style.width = '0%';
    $('scanBarWrap').style.display = 'block';
    try {{
      const r = await fetch('/api/domain-scan/start', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json'}},
        body: JSON.stringify({{iface, duration_s}}),
      }});
      const d = await r.json();
      if (!d.ok) {{
        $('scanProgress').textContent = d.message || 'Fehler';
        _stopScanPoll();
        return;
      }}
      if (_scanTimer) clearInterval(_scanTimer);
      _scanTimer = setInterval(_pollScan, 500);
    }} catch(e) {{
      $('scanProgress').textContent = 'Fehler: ' + e.message;
      _stopScanPoll();
    }}
  }});

  $('btnScanStop').addEventListener('click', async () => {{
    await fetch('/api/domain-scan/stop', {{method:'POST'}});
    _stopScanPoll();
    $('scanProgress').textContent = 'Abgebrochen.';
  }});

  // ── API-Zugriff ──────────────────────────────────────────────────────────
  async function loadApiAccess() {{
    try {{
      const r = await fetch('/api/settings/api-access', {{cache:'no-store'}});
      const d = await r.json();
      const entries = d.entries || [];
      $('apiAllowlist').value = entries.join('\\n');
      $('apiAllowlistCurrent').textContent = entries.length === 0
        ? 'Aktuell: alle Zugriffe erlaubt (keine Einschränkung)'
        : 'Aktuell: ' + entries.join(', ');
    }} catch(e) {{
      $('apiAllowlistCurrent').textContent = 'Fehler beim Laden.';
    }}
  }}

  $('btnSaveApiAccess').addEventListener('click', async () => {{
    const raw = $('apiAllowlist').value;
    const entries = raw.split('\\n').map(s => s.trim()).filter(s => s.length > 0);
    $('btnSaveApiAccess').disabled = true;
    try {{
      const r = await fetch('/api/settings/api-access', {{
        method: 'POST', headers: {{'Content-Type':'application/json'}},
        body: JSON.stringify({{ entries }}),
      }});
      const d = await r.json();
      showMsg('msgApiAccess', d.ok, d.message);
      if (d.ok) loadApiAccess();
    }} catch(e) {{
      showMsg('msgApiAccess', false, 'Fehler: ' + e.message);
    }} finally {{
      $('btnSaveApiAccess').disabled = false;
    }}
  }});

  // ── PTP Offset-Grafik ────────────────────────────────────────────────────
  function loadChartSettings() {{
    const interval = localStorage.getItem('ptpChartIntervalMs') || '10000';
    const samples  = localStorage.getItem('ptpChartSamples')    || '60';
    const iSel = $('chartIntervalSel');
    const sSel = $('chartSamplesSel');
    if(iSel) {{ const opt = iSel.querySelector(`option[value="${{interval}}"]`); if(opt) opt.selected = true; }}
    if(sSel) {{ const opt = sSel.querySelector(`option[value="${{samples}}"]`);  if(opt) opt.selected = true; }}
  }}

  $('btnSaveChart').addEventListener('click', () => {{
    const interval = $('chartIntervalSel').value;
    const samples  = $('chartSamplesSel').value;
    localStorage.setItem('ptpChartIntervalMs', interval);
    localStorage.setItem('ptpChartSamples',    samples);
    showMsg('msgChart', true, 'Gespeichert.');
  }});

  // ── Anmeldung ────────────────────────────────────────────────────────────
  async function post(url, body) {{
    const r = await fetch(url, {{
      method: 'POST', headers: {{'Content-Type':'application/json'}}, body: JSON.stringify(body),
    }});
    return r.json();
  }}

  async function loadAuth() {{
    let s;
    try {{
      s = await (await fetch('/api/auth/status', {{cache:'no-store'}})).json();
    }} catch(e) {{
      $('authText').textContent = 'Anmeldestatus nicht verfügbar: ' + e.message;
      return false;
    }}
    document.body.classList.toggle('locked', !s.authorized);
    $('btnLogout').style.display = s.via === 'session' ? '' : 'none';
    $('btnToLogin').style.display = 'none';
    if (s.via === 'session') $('authText').textContent = 'Angemeldet. Alle Einstellungen sind offen.';
    else if (s.via === 'local') $('authText').textContent = 'Lokaler Zugriff am Gerät: alle Einstellungen ohne Login offen.';
    else if (!s.password_set) $('authText').textContent = 'Systemeinstellungen gesperrt. Es ist noch kein Passwort gesetzt (am Gerät: auth.py set-password).';
    else if (!s.https_port && !s.secure) $('authText').textContent = 'Systemeinstellungen gesperrt. HTTPS ist nicht aktiv, darum ist keine Anmeldung möglich.';
    else {{
      $('authText').textContent = 'Netzwerk, NTP, PTP und weitere Systemeinstellungen brauchen eine Anmeldung (über HTTPS).';
      $('btnToLogin').href = s.login_url;
      $('btnToLogin').style.display = '';
    }}
    $('localExempt').checked = !!s.local_exempt;
    return s.authorized;
  }}

  $('btnLogout').addEventListener('click', async () => {{
    await post('/api/auth/logout', {{}});
    window.location.reload();
  }});

  $('btnSavePassword').addEventListener('click', async () => {{
    if ($('authNew').value !== $('authNew2').value) {{
      showMsg('msgAuth', false, 'Die neuen Passwörter stimmen nicht überein.');
      return;
    }}
    try {{
      const d = await post('/api/auth/password', {{current: $('authCurrent').value, 'new': $('authNew').value}});
      showMsg('msgAuth', d.ok, d.message);
      if (d.ok) ['authCurrent','authNew','authNew2'].forEach(id => {{ $(id).value = ''; }});
    }} catch(e) {{ showMsg('msgAuth', false, 'Fehler: ' + e.message); }}
  }});

  $('localExempt').addEventListener('change', async () => {{
    const enabled = $('localExempt').checked;
    try {{
      const d = await post('/api/auth/local-exempt', {{current: $('authCurrent').value, enabled}});
      if (d.ok) {{ $('authCurrent').value = ''; await loadAuth(); }}
      else $('localExempt').checked = !enabled;
      showMsg('msgAuth', d.ok, d.message);
    }} catch(e) {{
      $('localExempt').checked = !enabled;
      showMsg('msgAuth', false, 'Fehler: ' + e.message);
    }}
  }});

  // ── HTTPS-Zertifikat ─────────────────────────────────────────────────────
  async function loadTls() {{
    try {{
      const d = await (await fetch('/api/tls', {{cache:'no-store'}})).json();
      if (!d.ok || d.error) {{ $('tlsCurrent').textContent = d.message || d.error; return; }}
      const until = new Date(d.not_after).toLocaleDateString('de-CH');
      $('tlsCurrent').textContent = (d.source === 'custom' ? 'Eigenes Zertifikat' : 'Selbst signiert (Browser zeigt eine Warnung)')
        + ' · Port ' + d.port + ' · gültig bis ' + until + ' · ' + d.subject
        + ' · Aussteller: ' + d.issuer + (d.names ? ' · Namen: ' + d.names : '') + ' · SHA-256: ' + d.fingerprint;
      const days = Math.floor(d.expires_in_s / 86400);
      const warn = d.warning || (days < 0 ? 'Das Zertifikat ist abgelaufen.'
        : days < 30 ? 'Das Zertifikat läuft in ' + days + ' Tagen ab.'
        : d.starts_in_s > 0 ? 'Das Zertifikat ist noch nicht gültig.' : '');
      $('tlsWarn').textContent = warn;
      $('tlsWarn').style.display = warn ? 'block' : 'none';
    }} catch(e) {{
      $('tlsCurrent').textContent = 'Fehler beim Laden.';
    }}
  }}

  $('btnTlsUpload').addEventListener('click', async () => {{
    const cert = $('tlsCert').files[0], key = $('tlsKey').files[0];
    if (!cert || !key) {{ showMsg('msgTls', false, 'Bitte Zertifikat und Schlüssel auswählen.'); return; }}
    if (cert.size + key.size > 200000) {{ showMsg('msgTls', false, 'Die Dateien sind zu gross.'); return; }}
    $('btnTlsUpload').disabled = true;
    try {{
      const d = await post('/api/tls/certificate', {{certificate: await cert.text(), key: await key.text()}});
      showMsg('msgTls', d.ok, d.message);
      if (d.ok) {{ $('tlsCert').value = ''; $('tlsKey').value = ''; loadTls(); }}
    }} catch(e) {{
      showMsg('msgTls', false, 'Fehler: ' + e.message);
    }} finally {{
      $('btnTlsUpload').disabled = false;
    }}
  }});

  $('btnTlsSelf').addEventListener('click', async () => {{
    if (!confirm('Eigenes Zertifikat entfernen und das selbst signierte verwenden?')) return;
    try {{
      const d = await post('/api/tls/self-signed', {{}});
      showMsg('msgTls', d.ok, d.message);
      loadTls();
    }} catch(e) {{ showMsg('msgTls', false, 'Fehler: ' + e.message); }}
  }});

  // ── init ─────────────────────────────────────────────────────────────────
  loadLocation();
  loadChartSettings();
  if (!await loadAuth()) return;
  loadTls();
  loadNet();
  loadNtp();
  loadTimezone();
  loadWifi();
  loadPtpSource();
  loadNtpSource();
  loadPtpConfig();
  loadApiAccess();
}})();
</script>
</body>
</html>
"""


def settings_html() -> str:
    return _HTML.format(css=_CSS)
