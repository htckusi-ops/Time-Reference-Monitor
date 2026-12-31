# Time Reference Monitor – Studio Bundeshaus

Monitoring-Tool für Zeitreferenzen in professionellen Broadcast-Umgebungen.
Überwacht **PTP (IEEE 1588)**, **NTP (chrony)** und optional **LTC (Linear Timecode)** — ohne die Systemzeit zu disziplinieren.

---

## Übersicht

| Signal | Quelle | Anzeige |
|--------|--------|---------|
| PTP | `pmc` (linuxptp) → `offsetFromMaster` | PTP-Grandmaster-Zeit, Offset, Delay, Port-State, GM-Identity |
| NTP | `chronyc tracking` → `System time: X slow/fast` | NTP-Referenzzeit, Synchronisationsstatus, Stratum |
| LTC | `alsaltc` / `ltcdump -d -F` (ALSA + libltc) | Timecode HH:MM:SS:FF, Präsenz, Decode-Fehler, Sprünge, Delta zu PTP/NTP, Datum + Timezone (SMPTE 309M User Bits), rohe User Bits |

Alle Werte werden nur **angezeigt und bewertet** — keine Zeitdisziplinierung, kein Eingriff in laufende Dienste.

### Zeitquellen — messtechnische Trennung

Jede der drei Zeitreihen zeigt die **direkte Messung ihrer eigenen Referenz**, nicht den Systemclock:

| Anzeige | Berechnung | Basis |
|---------|-----------|-------|
| **PTP** | `Systemclock − offsetFromMaster` | ptp4l misst `offsetFromMaster = Slave − Master` → Grandmaster-Zeit |
| **NTP** | `Systemclock + system_offset_s` | `chronyc tracking` liefert `"X seconds slow/fast of NTP time"` |
| **LTC** | direkter dekodierter Timecode | ltcdump → ALSA-Capture → libltc, Lokalzeit des LTC-Generators |

Das setzt voraus, dass:
- **chrony** den Systemclock ausschliesslich über NTP diszipliniert (keine PTP-Refclock — siehe `rpi/chrony/chrony.conf`)
- **ptp4l** im Monitor-Modus (`ptp4l@<iface>.service`, Konfiguration über `Einstellungen > PTP-Empfang`) läuft — misst Offset, greift aber **nicht** in den Systemclock ein

Beide Bedingungen werden durch `setup.sh` / `update.sh` automatisch konfiguriert.

**Δ(NTP-PTP):** Wenn chrony `system_offset_s` liefert und ptp4l `offset_ns` meldet:
```
Δ(NTP-PTP) = chrony_system_offset_s × 1000 + ptp_offset_ns / 1e6  [ms]
```
Andernfalls Fallback auf `offset_ns / 1e6` allein (= Δ(Systemclock − PTP)).

---

## Architektur

### Systemaufbau

Die drei Zeitquellen werden unabhängig voneinander abgetastet und im gemeinsamen `StatusBus` zusammengeführt. Flask dient ausschliesslich als Read-Only-API — alle Messungen laufen in Hintergrund-Threads.

```mermaid
flowchart TB
    subgraph ext["Externe Zeitquellen"]
        GM["PTP-Grandmaster<br/>(GPS / Switch)"]
        NTP_SRV["NTP-Server<br/>(pool.ntp.org)"]
        LTC_GEN["LTC-Generator"]
    end

    subgraph rpi["Raspberry Pi"]
        ptp4l["ptp4l<br/>(Monitor-Modus)"]
        chrony["chrony"]

        subgraph alsa["ALSA — Tascam US-2x2HR"]
            dsnoop["dsnoop_ltc<br/>Shared Capture"]
            plug["ltc_left_mono<br/>plug · mono · Kanal 0"]
        end

        subgraph backend["Python-Backend (run.py)"]
            ptp_poll["PTP-Poller<br/>pmc · 0.25 s"]
            ntp_poll["NTP-Poller<br/>chronyc · 0.25 s"]
            ltc_mon["LTCMonitor<br/>alsaltc subprocess"]
            ltc_lvl["LtcLevelPoller<br/>arecord · 150 ms"]
            spec["SpectrumManager<br/>on-demand"]
            bus["StatusBus"]
            db[("SQLite Events")]
            flask["Flask :8088"]
        end
    end

    subgraph clients["Clients"]
        kiosk["Chromium-Kiosk<br/>VT7"]
        browser["Browser<br/>Netzwerk"]
        led["LED-Matrix<br/>optional"]
    end

    GM -->|"PTP v2"| ptp4l
    NTP_SRV -->|"NTP"| chrony
    LTC_GEN -->|"Audio"| dsnoop
    dsnoop --> plug

    ptp4l -->|"pmc socket"| ptp_poll
    chrony -->|"chronyc tracking"| ntp_poll
    plug -->|"S32_LE · 48 kHz"| ltc_mon
    plug -->|"S32_LE · 48 kHz"| ltc_lvl
    plug -.->|"on-demand"| spec

    ptp_poll --> bus
    ntp_poll --> bus
    ltc_mon --> bus
    bus --> db
    bus --> flask
    ltc_lvl --> flask
    spec --> flask

    flask -->|"HTTP"| kiosk
    flask -->|"HTTP"| browser
    flask -->|"/api/status"| led
```

### LTC-Signalfluss

Drei parallele ALSA-Clients greifen auf dasselbe physische Interface zu. `dsnoop_ltc` serialisiert den Hardware-Zugriff; `ltc_left_mono` (type plug) übernimmt Format- und Kanalkonvertierung. `stderr` des alsaltc-Subprozesses wird im separaten Drain-Thread verworfen — ALSA-Fehlermeldungen erreichen so nicht den stdout-Watchdog und blockieren ihn nicht.

```mermaid
flowchart LR
    LTC_GEN["LTC-Generator"]

    subgraph usb["USB-Audio (Tascam US-2x2HR)"]
        HW["hw:US2x2HR,0<br/>S32_LE · 48 kHz · 2ch"]
    end

    subgraph asound["/etc/asound.conf"]
        DSNOOP["dsnoop_ltc<br/>Shared Capture"]
        PLUG["ltc_left_mono<br/>plug · Kanal 0 · mono"]
    end

    subgraph ltc_box["LTCMonitor — sources_ltc.py"]
        ALSALTC["alsaltc<br/>libltc · SMPTE 309M"]
        WDOG["stdout-Watchdog<br/>60 s Silence → killpg()"]
        DRAIN["stderr-Drain<br/>Daemon-Thread"]
        BACKOFF["Restart-Backoff<br/>0.5 s → 30 s"]
    end

    subgraph lvl_box["LtcLevelPoller — ltc_level.py"]
        AREC["arecord<br/>150 ms · gecacht"]
        LVL_BO["Fehler-Backoff<br/>bis 30 s"]
    end

    subgraph spec_box["SpectrumManager — spectrum.py"]
        SAREC["arecord<br/>5–60 s · on-demand"]
        SOX["sox<br/>FFT → PNG · /dev/shm"]
    end

    LTC_GEN -->|"Audio (XLR)"| HW
    HW -->|"USB"| DSNOOP
    DSNOOP --> PLUG

    PLUG -->|"S32_LE · 48 kHz"| ALSALTC
    ALSALTC -->|"stdout: HH:MM:SS:FF<br/>Datum · TZ · User Bits<br/>NO_LTC"| WDOG
    ALSALTC -->|"stderr: ALSA-Fehler"| DRAIN
    WDOG -->|"Timeout"| BACKOFF
    BACKOFF -.->|"Neustart"| ALSALTC

    PLUG -->|"S32_LE · 48 kHz"| AREC
    AREC -.->|"schnelle Fehler"| LVL_BO
    LVL_BO -.->|"Backoff"| AREC

    PLUG -.->|"on-demand"| SAREC
    SAREC --> SOX
```

---

## Web-Interface & Analysetools

Das Web-Interface ist unter `http://<host>:8088/` erreichbar und besteht aus fünf Seiten:

| Seite | URL | Funktion |
|-------|-----|----------|
| **Haupt-Dashboard** | `/` | PTP/NTP/LTC-Status, 7-Seg-Zeitanzeige, 6 historische Balkendiagramme, rollende Fehlerzähler, Ereignisprotokoll |
| **Screen Clock** | `/ltc-clock` | Vollbild-Uhr (LTC/PTP/Local), konfigurierbare Schrift/Farbe/Breite, Close-Button |
| **LTC Spektrum** | `/spectrum` | On-Demand-WAV-Aufnahme (arecord) + FFT-Spektrogramm (sox), PNG- und WAV-Download |
| **LTC Raw Output** | `/ltc-raw` | Live-Ausgabe des LTC-Decoder-Prozesses (`ltcdump`/`alsaltc`), Ring-Buffer 500 Zeilen, Pause-Button, Diagnosewerkzeug |
| **PTP Capture** | `/tcpdump` | Echtzeit-tcpdump von PTP-Paketen (UDP 319/320 + EtherType 0x88F7), Live-Terminal mit Colorierung, PCAP-Download |
| **Einstellungen** | `/settings` | Netzwerk (DHCP/statisch), NTP-Server, WLAN, PTP-Empfang (Multicast/Unicast, Domain, Scanner), PTP/NTP-Simulation, Gerät/Standort |

### Haupt-Dashboard (`/`)

Das Dashboard zeigt alle drei Zeitquellen gleichzeitig in Echtzeit.

**Layout — 3-Spalten Full-HD:** Auf Displays ≥ 1440 px Breite (Kiosk: 1920×1080) wird das Dashboard in drei Spalten angeordnet:

| Spalte | Breite | Inhalt |
|--------|--------|--------|
| Links | 634 px | PTP- und NTP-Status-Karten |
| Mitte | 518 px | LTC-Status, Δ-Werte, Fehlerzähler, Ereignisprotokoll |
| Rechts | flex (≥ 260 px) | Historische Balkendiagramme (Grafik-Panel) |

Unterhalb 1440 px (Laptop, Tablet) wird das Grafik-Panel über die volle Breite gestreckt; unterhalb 980 px wird auf eine einzelne Spalte umgebrochen.

**CONNECTION LOST-Badge:** Wenn das Dashboard länger als 4 Sekunden kein gültiges API-Ergebnis erhält (z.B. Backend nicht erreichbar, Netzwerktimeout), erscheint ein pulsierendes `⚠ CONNECTION LOST`-Badge in der Mitte der Kopfzeile. Das Fetch-Timeout beträgt 3 Sekunden — damit ist die Badge-Reaktionszeit auch bei TCP-Hangup zuverlässig (4 s Anzeigeschwelle > 3 s Fetch-Timeout).

**Header-Navigation:** Ein `☰ Menu`-Button in der Kopfzeile öffnet beim Hover ein Dropdown mit allen Navigationslinks (Screen Clock, LTC Spektrum, PTP Capture, Einstellungen) sowie den Systemaktionen Reload, Reboot und Shutdown. Die Zeitanzeige-Karte wird dadurch von Buttons freigehalten.

**7-Segment-Zeitanzeige:** PTP-, NTP- und LTC-Zeit in Echtzeit, client-seitig monoton interpoliert:
- Kein Rückläufer bei Netzwerk-Jitter (neue Serverzeit wird nur übernommen wenn ≥ aktuelle interpolierte Zeit)
- Stabile Spaltenbreite durch Platzhalter `00:00:00.00` (Seg7-Schrift hat gleiche Zeichenbreite für Ziffern und `0`)
- Status-Spalte mit fixer Breite (140 px); lange Texte wie `present 25fps` oder `stale 200s` umbrechen innerhalb der Spalte ohne Layout-Verschiebung
- **TZ-Badge** direkt unter dem Status-Indikator jeder Quelle: zeigt den effektiven UTC-Offset, der auf die angezeigte Zeit angewendet wird (`UTC+02:00` in Blau wenn TZ-Korrektur aktiv, gedämpft wenn UTC, `—` wenn keine Daten). LTC zeigt den aus dem Stream stammenden Offset (unabhängig von der System-Timezone).

**PTP-Status** (zweispaltig):

| Linke Spalte | Rechte Spalte |
|---|---|
| State, Port state, PTP valid, GM present | Source (real/mock), Time source (GPS/NTP/…) |
| Interface, Domain, PTP version | UTC offset, Time/Freq traceable, PTP timescale |
| Offset (ns), Path delay (ns), Poll age (ms) | GM identity, Parent port |
| GM changes, NO PTP since | GM priority1/2, GM clock class/accuracy |

Zusätzliche PTP-Felder werden aus `GET TIME_PROPERTIES_DATA_SET` (via `pmc`) gewonnen: Time Source (dekodiert, z.B. `GPS`, `NTP`, `ATOMIC_CLOCK`), Traceability-Flags, UTC-Offset, PTP-Timescale. `PTP version` zeigt nur `v2` wenn PTP tatsächlich aktiv ist.

**NTP-Status** (zweispaltig, getrennt von PTP durch horizontale Linie):

| Linke Spalte | Rechte Spalte |
|---|---|
| Status, Stratum, Reference | System offset (ms) |
| Last update (Ref time UTC), Update age | RMS offset (ms) |
| | Frequency (ppm) |

**NTP-Staleness-Erkennung:** Wenn `Ref time (UTC)` länger als `--ntp-stale-threshold-s` (Standard 1200 s) nicht aktualisiert wurde, wird der Status auf `stale` gesetzt — auch wenn chrony intern noch `synced` meldet. Hintergrund: chrony's adaptives Polling kann bei stabilem Systemclock bis auf `maxpoll=10` (= 2^10 = 1024 s ≈ 17 min) ansteigen. Ein Threshold unterhalb dieses Werts löst Fehlalarme während normaler Langpoll-Zyklen aus. Der Standard von 1200 s liegt ~3 min über dem maximalen Poll-Intervall. Die NTP 7-Seg-Anzeige graut bei `stale` oder `unsynced` aus. Status-Werte: `synced` (grün) / `stale <Ns>` (gelb) / `unsynced` (rot) / `unknown` (grau).

**LTC-Status** (zweispaltig, nach NTP):

| Linke Spalte | Rechte Spalte |
|---|---|
| Timecode (raw, HH:MM:SS:FF), Frame rate, ALSA delay, Update age | Date (YYYY-MM-DD), Timezone (UTC±HH:MM), User Bits (Hex, z.B. `64 26 04 08`) |

Die LTC-7-Seg-Anzeige zeigt den rohen Timecode des LTC-Generators — LTC kodiert nach Konvention **Lokalzeit**. Wenn die Timezone aus den User Bits bekannt ist (SMPTE 309M) oder aus dem Datum-vs.-PTP-Vergleich abgeleitet wurde, erscheint der erkannte UTC-Offset als Badge direkt unter dem `present`-Statusindikator.

`alsaltc` dekodiert Datum und Timezone via `ltc_frame_to_time(..., LTC_USE_DATE)` (libltc SMPTE 309M) und gibt sie als `YYYY-MM-DD ±HHMM HH:MM:SS:FF` aus — dasselbe Format wie `ltcdump -d -F`. Fallback-Parser-Kette für alle ltcdump-Ausgabeformate vorhanden (siehe Konzept).

**LTC-Pegel:** Kompakter LED-Bargraph (30 Segmente, −60 dBFS bis 0 dBFS) mit inline dBFS-Textanzeige rechts daneben. Farbbereiche: grün (< −18 dBFS), orange (−18 bis −6 dBFS), rot (> −6 dBFS). Peak-Hold 800 ms.

**Δ-Werte:** Vier Paare im Delta-Raster: NTP Date / PTP Date, NTP TZ / System TZ (PTP), Δ(NTP-PTP) / Δ(LTC-NTP), Δ(LTC-PTP) adj / Δ(LTC-PTP) raw. ALSA delay wird im LTC-Status-Block angezeigt (nicht im Delta-Raster). Die Δ-Textwerte werden ~1 Hz aktualisiert (unabhängig vom UI-Refresh-Takt), um die Browserlast auf dem Kiosk zu reduzieren.

**Historische Balkendiagramme (rechtes Panel):** Sechs kontinuierlich mitlaufende Balkendiagramme visualisieren die Zeitquell-Metriken. Alle Diagramme haben eine Y-Achsen-Skala mit Rasterlinien (4 Intervalle) und automatischer Einheitenskalierung:

| Diagramm | Quelle | Einheit | Farbe |
|----------|--------|---------|-------|
| **PTP Offset** | `status.offset_ns` | ns / µs / ms (auto) | positiv blau, negativ orange |
| **NTP Offset** | `ntp.system_offset_s` | ms / µs (auto) | positiv blau, negativ orange |
| **NTP Frequenz** | `ntp.frequency_ppm` | ppm | positiv blau, negativ orange |
| **Δ(NTP−PTP)** | berechnet | ms / µs (auto) | positiv blau, negativ orange |
| **LTC Pegel** | `/api/ltc/level` dBFS RMS | dBFS | grün < −18, orange −18…−6, rot > −6 |
| **Δ(LTC−PTP)** | berechnet (delay-kompensiert) | ms / µs (auto) | positiv blau, negativ orange |

Abtastintervall und Anzahl Balken sind in **Einstellungen → Offset-Grafik** konfigurierbar (Standard: 1 s / 60 Balken). Die Einstellungen werden im Browser-LocalStorage gespeichert und gelten pro Gerät. Ein neuer Balken wird nur hinzugefügt wenn das konfigurierte Intervall abgelaufen ist — unabhängig vom allgemeinen UI-Refresh-Takt.

**Rollende Fehlerzähler:** Alle Ereignisse (PTP_LOST, NTP_STALE, NTP_LOST, LTC_LOST, GM_CHANGED, Offset-Sprünge, Drift) fliessen in das Rolling-Error-Summary ein. Ein **Reset-Button** setzt alle rollenden Zähler sofort auf 0 zurück. Nach einem Reset werden die internen LTC-Basis-Zähler (`ltc_jumps_total`, `ltc_decode_errors_total`) auf die aktuellen akkumulierten Werte neu gesetzt — damit löst der Reset selbst keinen `LTC_JUMP`- oder `LTC_DECODE_ERROR`-Folgeevent aus. Fehlerfenster konfigurierbar via `--error-window-s` (Standard 1 h).

**Ereignisprotokoll:** Alle Statusübergänge mit UTC-Timestamp, Schweregrad (INFO/WARN/ALARM) und Typ.

### Screen Clock (`/ltc-clock`)

Vollbild-Uhr für den Kiosk-Betrieb oder als separates Display:
- Zeitquelle per Dropdown wählbar: **LTC** (dekodierter Timecode), **PTP** (UTC, API-gestützt), **Local** (Browser-Systemzeit)
- Schriftgrösse, Farbe und Breite individuell konfigurierbar — persistiert im Browser-Localstorage
- Close-Button für Kiosk-Betrieb (kehrt zum Dashboard zurück)
- Monotone Interpolation verhindert Zeitrückläufer auch bei Netzwerk-Jitter

### LTC Spektrum (`/spectrum`) — Signalqualitäts-Diagnose

On-Demand-Werkzeug zur Diagnose des LTC-Audiosignals:

**Ablauf:** `arecord` (ALSA, `dsnoop_ltc`) → `sox` FFT → PNG-Spektrogramm. Alle Dateien landen in `/dev/shm` (RAM-Disk) — **keine SD-Karten-Schreibzugriffe**.

**Analysenutzen:**
- LTC-Signal bei 25 fps SMPTE liegt im Bereich ~600 Hz – 2,4 kHz. Das Spektrogramm zeigt sofort, ob das Signal im richtigen Frequenzband liegt
- Rauschen (breitbandig), Netzbrumm (50/100 Hz-Peaks), oder falsche Pegel sind direkt sichtbar
- **WAV-Download und PNG-Download**: Beide Dateien werden mit Zeitstempel im Format `YYYYMMDD-HH_MM_SS_UTC-LTC_Capture.{wav,png}` benannt — so können mehrere Aufnahmen unterschieden werden, ohne Überschreiben
- Typische Befunde: Kabeldefekt (Rauschteppich), Pegelregler falsch (zu leise → Dekodierungsfehler), Erder-Schleife (50-Hz-Brumm)

### PTP Capture (`/tcpdump`) — Protokollanalyse

Echtzeit-Erfassung und Analyse von PTP-Paketen direkt im Browser:

**Erfasste Pakete:**
- UDP Port 319 (Event Messages: Sync, Delay_Req, Pdelay_Req/Resp)
- UDP Port 320 (General Messages: Announce, Follow_Up, Delay_Resp)
- EtherType 0x88F7 (PTP over Ethernet Layer 2, Multicast)

**Darstellung:**
- Live-Terminal mit farblicher Hervorhebung nach Nachrichtentyp
- Ring-Buffer 500 Zeilen
- PCAP-Download für Analyse mit Wireshark

**Lehrwert und Analysenutzen:**
- **Protokollverständnis ohne Spezialhardware**: Sichtbar, welche Nachrichtentypen ausgetauscht werden (Sync/Follow_Up für Two-Step-Clocks, Delay_Req/Resp für Path-Delay-Messung, Announce für GM-Election)
- **Alle aktiven PTP-Domains**: Pakete aus verschiedenen Domains sind sichtbar — nützlich in Broadcast-Umgebungen mit mehreren parallelen PTP-Domains (AES67, ST 2110, DANTE)
- **Grandmaster-Identität**: Announce-Pakete enthalten Clock Identity, Priority1/2, Clock Class — erkennbar ohne pmc
- **Asymmetrische Pfade erkennen**: Delay_Req/Resp-Verhältnis gibt Hinweise auf asymmetrische Switch-Latenz
- **Multicast-Gruppen**: 224.0.1.129 (PTP v2 General), 224.0.0.107 (Peer Delay), 01:1b:19 (L2 Multicast)

### Einstellungen (`/settings`)

Die Einstellungsseite bündelt alle Konfigurationsoptionen, die zur Laufzeit geändert werden können:

Ohne Anmeldung offen sind **Gerät / Standort** und **Offset-Grafik**, alle anderen Karten brauchen eine Anmeldung (siehe [Anmeldung und HTTPS](#anmeldung-und-https)).

| Karte | Funktion |
|-------|----------|
| **Anmeldung** | Passwort ändern, Localhost-Ausnahme ein-/ausschalten |
| **HTTPS-Zertifikat** | Eigenes Zertifikat (PEM) hochladen oder das selbst signierte verwenden |
| **Gerät / Standort** | Freitext-Bezeichnung des Geräts (erscheint im Dashboard) |
| **PTP-Empfang** | Multicast/Unicast, Domain, Master-IP, Intervalle und Timestamping einstellen; Domain-Scan (siehe unten) |
| **Netzwerk** | DHCP / statische IP, Subnetzmaske, Gateway, DNS |
| **NTP-Server** | Exklusiven NTP-Server zur Laufzeit setzen — ersetzt alle pool/server-Einträge in `chrony.conf`; persistiert in `/var/lib/time-reference-monitor/ntp_server` |
| **Zeitzone** | System-Zeitzone via `timedatectl set-timezone` setzen; Offset im Dashboard erscheint nach ≤ 30 s |
| **WLAN** | WiFi-Radio ein-/ausschalten |
| **API-Zugriff** | IP/Subnet-Allowlist für Web-Interface und API; leer = alle erlaubt; `127.0.0.1`/`::1` immer erlaubt |
| **NTP-Simulation** | Synthetischen NTP-Ausfall oder -Sprung simulieren |
| **PTP-Simulation** | Synthetische PTP-Fehler erzeugen (GM-Flap, Dropout, Offset-Sprung, Wander, Drift) |
| **Offset-Grafik** | Abtastintervall der historischen Diagramme (0.5 s / **1 s** / 2 s / 5 s / 10 s / 30 s / 1 min) und Anzahl Balken (**60** / 30 / 120); Einstellungen werden im Browser-LocalStorage gespeichert |

#### PTP-Simulation (Mock-Modus)

Im Mock-Modus (`--source mock`) können synthetische Fehler gezielt ausgelöst werden — nützlich für:
- Training von Alarm-Schwellwerten ohne echte Fehler
- Test von Monitoring-Setups (reagiert das Alerting korrekt?)
- Dokumentation von Fehlerbildern

Verfügbare Fault-Typen: **Dropout** (PTP-Signal fällt weg), **GM-Flap** (Grandmaster wechselt), **Step Jump** (Offset-Sprung), **Wander** (langsames Offset-Driften), **Drift** (kontinuierliches Wegdriften).

### PTP-Empfang (Multicast / Unicast, Domain)

`Einstellungen > PTP-Empfang` steuert die lokale `ptp4l`-Instanz (`ptp4l@<iface>.service`), mit der der Monitor den Grandmaster misst. «Übernehmen» speichert die Werte in `/var/lib/time-reference-monitor/ptp_config.json`, erzeugt `/etc/linuxptp/ptp4l.conf` neu (`ptp_config.py`) und startet `ptp4l` neu. Die Datei `ptp4l.conf` wird also **nicht von Hand gepflegt**.

| Feld | Bedeutung |
|------|-----------|
| **Nachrichtenmodus** | `Multicast` (Gruppe 224.0.1.129) oder `Unicast` (feste Master-IP, Unicast-Negotiation nach IEEE 1588) |
| **Domain** | PTP-Domain 0–127; bestimmt die Domain von `ptp4l` **und** der `pmc`-Abfragen |
| **Master-/GM-IP** | Nur Unicast: IPv4 des Grandmasters; der Monitor fragt Announce, Sync und Delay-Resp per Signaling an |
| **Delay-Mechanismus** | Nur Multicast: E2E oder P2P (Unicast ist immer E2E) |
| **Timestamping** | Automatisch (Hardware, wenn `ethtool -T` eine PHC meldet), Software oder Hardware |
| **Intervalle** | Announce / Sync / Delay-Request (log₂ s), Announce-Timeout, Unicast: Grant-Dauer und Abfrageintervall |

**Unicast:** Der Grandmaster muss Unicast-Negotiation annehmen (linuxptp: `unicast_listen 1`). Der Monitor wählt den Master erst, wenn Announce-Pakete ankommen; danach fordert er Sync und Delay-Resp an. Mit Multicast-Announce-Intervall 2 s wurde der Master im Test nicht gewählt, mit 1 s (`log_announce_interval 0`) und Timeout 10 funktionierte es.

**Monitor-Modus:** Der Monitor misst nur. Mit Software-Timestamping läuft `ptp4l` mit `free_running 1`: Es berechnet Offset und Laufzeit, schreibt aber nie in die Systemuhr, die allein chrony führt. Der Port bleibt dabei im Zustand UNCALIBRATED, das ist richtig so. Mit Hardware-Timestamping führt `ptp4l` nur die Uhr der Netzwerkkarte. Die Priorität 255 verhindert, dass der Monitor selbst Master wird (Meldung «master state recommended in slave only mode»).

**Wichtig – Bedingungen für den Lock:**
- `domainNumber` muss zur Domain des Grandmasters passen, sonst ignoriert `ptp4l` alle Pakete (der Domain-Scan zeigt die vorhandenen Domains).
- Der Grandmaster muss Delay-Requests beantworten. Ohne Delay-Resp bleibt der Offset 0.
- Mehrere NICs im selben Subnetz (am Master) führen zu ARP-Flux und verlorenen Rückantworten (`arp_ignore=1`, `arp_announce=2` oder eigenes PTP-Subnetz).

**Domain-Scan:** `tcpdump` erfasst 500 PTP-Pakete (L2 EtherType 0x88F7, UDP 319/320); ein reiner Python-PCAP-Parser liest `domainNumber` (Byte 4 des PTP-Headers). Unterstützt L2, IPv4, IPv6 und VLAN-Frames. «Übernehmen» in der Ergebnisliste setzt die Domain und startet `ptp4l` neu.

**Persistenz:** `/var/lib/time-reference-monitor/ptp_config.json`. Beim ersten Start übernimmt der Monitor eine ältere `ptp_domain`-Datei oder das `--domain`-CLI-Argument.

**pmc-Aufruf:** Der Monitor ruft `pmc` mit `-d N` auf (Domain-Nummer), **nicht** `-b N` (Boundary Hops — ein anderer Parameter, der die Hop-Tiefe bei pmc-Abfragen steuert).

#### Δ-Berechnungen — Zeitquellen in Relation

Die drei Δ-Werte zeigen die tatsächlichen Beziehungen zwischen den Zeitquellen in einer Broadcast-Umgebung:

| Delta | Formel | Bedeutung |
|-------|--------|-----------|
| **Δ(NTP–PTP)** | `chrony_offset_ms + ptp_offset_ms` | Differenz zwischen NTP-Referenzzeit und PTP-Grandmaster |
| **Δ(LTC–PTP) adj** | `ltc_s − ptp_s − alsa_delay_ms/1000` | LTC-Generator vs. PTP-Grandmaster, Capture-Delay kompensiert |
| **Δ(LTC–PTP) raw** | `ltc_s − ptp_s` | LTC vs. PTP ohne Delay-Kompensation |
| **Δ(LTC–NTP)** | `ltc_s − ntp_s − alsa_delay_ms/1000` | LTC-Generator vs. NTP-Referenz, Capture-Delay kompensiert |

Die ALSA-Capture-Latenz (`alsa_delay_ms`) wird automatisch beim ersten LTC-Frame gemessen (`period_size / sample_rate`) und von den kompensierten LTC-Deltas subtrahiert. Der Wert wird im LTC-Status-Block angezeigt (nicht mehr im Delta-Raster).

---

## Voraussetzungen

### Hardware-Kompatibilität (Raspberry Pi + PTP)

PTP-Genauigkeit hängt direkt davon ab, ob das Netzwerk-Interface **Hardware-Timestamping** unterstützt. Folgende RPi-Modelle unterscheiden sich grundlegend:

| Modell | PTP Hardware-Timestamping | Empfehlung |
|--------|--------------------------|------------|
| **RPi 4 Model B** | Nein (BCM54213PE, kein IEEE 1588) | Funktioniert nur mit Software-Timestamps (`-S`), ~10–100 µs Genauigkeit |
| **RPi 5** | Ja (MAC-Level via RP1-Chip) — aber **wiederholte Kernel-Regressionen** | Nicht empfohlen für unbeaufsichtigten Produktionsbetrieb |
| **RPi CM4** | Ja (PHY-Level, BCM54210PE) | Stabil, ~5–15 ns auf direktem Link, ~5–6 µs über Switches |
| **RPi CM5** | Ja (PHY + MAC) | Beste Option; vollständige Unterstützung ab Kernel 6.12; `setup.sh` erkennt HW-Timestamping automatisch via `ethtool -T` |

**RPi 4 Model B:** ptp4l muss im Software-Timestamp-Modus betrieben werden. Die generierte `ptp4l.conf` setzt bei fehlender PHC `time_stamping software` — das passt für den RPi 4. Kein `-S`-Flag auf der Kommandozeile nötig. Für ein reines Monitoring-Tool (kein Grandmaster) ist die resultierende Genauigkeit von ~10–50 µs oft ausreichend.

**RPi 5:** Hardware-Timestamping ist im Kernel vorhanden (MAC-Level via RP1-Chip), aber seit 2024 gibt es wiederholte Regressionen. **Raspberry Pi OS Bookworm (Stand Anfang 2026) ist betroffen** — Kernel 6.12.25–6.12.35 funktioniert nicht. Kernel 6.12.10 und 6.15 sind stabil. Workaround bis ein Fix landet: `sudo rpi-update` für einen neueren Pre-Release-Kernel, oder Software-Timestamps mit `-S`.

Hardware-Timestamping auf RPi 5 / CM5 erfordert zwei Einträge in `ptp4l.conf` (sonst werden Timestamps stillschweigend verworfen):
```ini
time_stamping  hardware
hwts_filter    full
```
Die Konfiguration erzeugt diese Einträge **automatisch** (`Timestamping: Automatisch`), sofern `ethtool -T eth0` Hardware-Timestamping und eine PHC meldet. Anpassung über `Einstellungen > PTP-Empfang`; die Datei `/etc/linuxptp/ptp4l.conf` wird dabei überschrieben.

**Prüfen ob Hardware-Timestamping verfügbar ist:**
```bash
ethtool -T eth0
# Hardware-Timestamping: "PTP Hardware Clock: 0" muss erscheinen
# Software-only: "PTP Hardware Clock: none"
```

### System
- Raspberry Pi OS Bookworm (64-bit) empfohlen, oder Debian/Ubuntu
- Python 3.10+

### Laufzeitabhängigkeiten
```
apt install linuxptp chrony alsa-utils
```

### Python-Pakete
```
pip install -r requirements.txt   # Flask>=2.2
```

### Für LTC-Dekodierung (alsaltc)
```
apt install libasound2-dev libltc-dev gcc make pkg-config
cd alsaltc-v02 && make && sudo make install
```

`alsaltc` muss auf dem Zielsystem (ARM) aus den Quellen kompiliert werden. Der Decoder gibt Datum, Timezone und User Bits direkt aus dem LTC-Frame aus (SMPTE 309M via `ltc_frame_to_time(..., LTC_USE_DATE)`):

**Ausgabeformat:** `YYYY-MM-DD ±HHMM HH:MM:SS:FF AABBCCDD`
- `YYYY-MM-DD` — Datum aus User Bits
- `±HHMM` — Timezone aus User Bits
- `HH:MM:SS:FF` — SMPTE-Timecode
- `AABBCCDD` — rohe User Bits (8 Hex-Nibbles), für den Fall dass User Bits nicht für Datum/TZ genutzt werden

Wenn Datum oder Timezone in den User Bits fehlt, werden die fehlenden Felder weggelassen.

```bash
cd alsaltc-v02 && make && sudo make install
```

`setup.sh` kompiliert `alsaltc` automatisch beim Deployment — manuelles Neubauen ist nur nötig, wenn `alsaltc` nach einem Update des Source-Codes aktualisiert werden soll.

### ALSA-Capture-Delay

Die LTC-Capture-Latenz (`alsa_delay_ms`) wird beim ersten LTC-Frame automatisch via `arecord --verbose` gemessen. Basis ist `period_size / sample_rate` (= ein ALSA-Interrupt-Periode = tatsächliche Capture-Latenz). Der Wert wird von allen Δ(LTC-*)-Berechnungen abgezogen.

Falls der Wert beim Start `—` zeigt (Gerät war beim Booten noch nicht bereit), wird beim nächsten empfangenen LTC-Frame automatisch nachgemessen.

### Wichtige Startparameter

| Parameter | Standard | Bedeutung |
|-----------|----------|-----------|
| `--poll` | 0.5 s | PTP-Abfrageintervall (`pmc`) |
| `--ntp-refresh-s` | 0.25 s | Wie oft `chronyc tracking` gelesen wird (unabhängig von chrony's eigenem NTP-Poll-Zyklus von 64–1024 s) |
| `--ntp-stale-threshold-s` | 1200 s | Ab welchem Alter von `Ref time (UTC)` NTP als `stale` gilt. Chrony's adaptives Polling kann bis auf `maxpoll=10` (1024 s ≈ 17 min) ansteigen; der Threshold muss darüber liegen. 1200 s = ~3 min Puffer über dem maximalen Poll-Intervall |
| `--error-window-s` | 3600 s | Zeitfenster für rollende Fehlerzähler |
| `--gm-window-s` | 172800 s | Zeitfenster für GM-Wechsel-Zähler (48 h) |
| `--stale-threshold-ms` | 2000 ms | Wie lange ohne frische API-Antwort bis Dashboard-Status auf ALARM wechselt |
| `--startup-grace-s` | 6 s | Startphase: WARN/ALARM-Events werden als `suppressed` markiert bis erster PTP-Lock |
| `--domain` | 0 | Start-Domain, solange keine `ptp_config.json` existiert (danach gilt die Einstellung aus «PTP-Empfang») |

---

## Schnellstart (Entwicklung / Test)

```bash
# Mock-Modus: simuliert PTP, kein Hardware-Zugriff nötig
python3 run.py \
  --source mock \
  --http --http-host 0.0.0.0 --http-port 8088 \
  --poll 0.25 \
  --mock-jitter-ns 80000 --mock-dropout-every-s 30
```

Dann im Browser: `http://localhost:8088/`

### Mit realer Hardware

```bash
# PTP4L als Slave starten (separates Terminal)
sudo ptp4l -i eth0 -m -q

# Monitor starten
python3 run.py \
  --source real \
  --iface eth0 \
  --domain 0 \
  --http --http-host 0.0.0.0 --http-port 8088 \
  --poll 0.25
```

### Mit LTC (dsnoop für parallelen Zugriff)

```bash
# ALSA-Config installieren (einmalig)
sudo cp rpi/alsa/asound.conf /etc/asound.conf
# → Standard: hw:US2x2HR,0 (Tascam US-2x2HR)
# → Anderes Interface: arecord -l → Kurzname → /etc/asound.conf anpassen

python3 run.py \
  --source real --iface eth0 \
  --http --http-host 0.0.0.0 --http-port 8088 \
  --poll 0.25 \
  --ltc \
  --ltc-device dsnoop_ltc \
  --ltc-fps 25 \
  --ltc-cmd "alsaltc -d ltc_left_mono -r 48000 -c 1 -f 25 --dropout-ms 800" \
  --ltc-dropout-timeout-ms 800 \
  --ltc-jump-tolerance-frames 5
```

---

## Raspberry Pi Kiosk-Deployment

Für den stabilen Gerätebetrieb: Raspberry Pi OS nativ, systemd-Dienste, Chromium-Kiosk beim Booten.

### Betriebsuser `ptp`

Alle Dienste laufen unter dem dedizierten User **`ptp`**. Dieser User existiert auf einem frischen Raspberry Pi OS nicht — das Setup-Script legt ihn automatisch an:

- Home-Verzeichnis: `/home/ptp` (benötigt von X11/xinit)
- Gruppen: `audio`, `video`
- Passwort gesperrt (kein direkter Login)

Der Standardname `ptp` kann überschrieben werden:
```bash
sudo APP_USER=anderer-user bash rpi/setup.sh
```

### Erstinstallation — Schritt für Schritt

Dieser Abschnitt beschreibt den vollständigen Weg von der leeren SD-Karte bis zum laufenden Kiosk.

#### Schritt 1 — Raspberry Pi OS Lite (64-bit) installieren

1. **Raspberry Pi Imager** herunterladen: [raspberrypi.com/software](https://www.raspberrypi.com/software/)
2. Ziel-OS wählen: **Raspberry Pi OS Lite (64-bit)** (kein Desktop)
3. Im Imager **Advanced Options** (`Ctrl+Shift+X`) konfigurieren:
   - Hostname setzen (z.B. `studioref-01`)
   - SSH aktivieren (Public-Key-Authentifizierung empfohlen)
   - Standard-User: `pi` (wird später durch `ptp` ersetzt)
   - WLAN **nicht** konfigurieren — Kiosk läuft ausschliesslich über Ethernet
4. SD-Karte schreiben, einlegen, Pi starten

#### Schritt 2 — Erstzugang via SSH

```bash
ssh pi@<ip-adresse>        # oder: ssh pi@studioref-01.local
```

IP-Adresse im Router-DHCP-Log oder via `nmap -sn 192.168.1.0/24` ermitteln.

#### Schritt 3 — Repository klonen

```bash
sudo apt-get update && sudo apt-get install -y git
git clone https://github.com/<org>/Time-Reference-Monitor.git
cd Time-Reference-Monitor
```

#### Schritt 4 — Setup-Skript ausführen

```bash
sudo bash rpi/setup.sh
```

Das Skript erledigt vollautomatisch:

| Schritt | Aktion |
|---------|--------|
| 1 | User `ptp` anlegen (Home `/home/ptp`, Gruppen `audio`, `video`, `input`; Passwort gesperrt) |
| 2 | System-Pakete installieren: `chromium`, `xorg`, `openbox`, `linuxptp`, `chrony`, `libltc-dev`, `ethtool`, … |
| 3 | `alsaltc` aus Quellen kompilieren und nach `/usr/local/bin/` installieren |
| 4 | `/opt/time-reference-monitor/` anlegen, Python-venv erstellen, Abhängigkeiten installieren |
| 5 | `/etc/asound.conf` installieren (dsnoop-Config für LTC-Capture) |
| 6 | `/etc/chrony/chrony.conf` installieren (NTP-only, kein PTP-Refclock) |
| 7 | `/etc/linuxptp/ptp4l.conf` aus den PTP-Einstellungen erzeugen (`ptp_config.py render`); **Hardware-Timestamping automatisch erkennen** via `ethtool -T eth0` — CM5/RPi5: `time_stamping hardware` + `hwts_filter full`; RPi4: `time_stamping software`; `ptp4l@<iface>.service` aktivieren |
| 8 | `/etc/X11/Xwrapper.config` schreiben (`needs_root_rights=yes` für rootless Xorg auf VT7) |
| 9 | systemd-Dienste installieren und aktivieren |
| 10 | sudoers-Regeln für `ptp` (reboot, poweroff, nmcli, timedatectl, …) |
| 11 | WirePlumber maskieren (falls installiert — belegt sonst das ALSA-Device) |
| 12 | `/etc/time-reference-monitor.conf` erstellen (Kiosk-Konfiguration) |
| 13 | HDMI-Modus in `config.txt` setzen (Standard: 1080i50 für SDI-Konverter) |
| 14 | Console-Autologin auf VT1 konfigurieren (Fallback) |

#### Schritt 5 — Konfiguration anpassen

**PTP-Interface** (Standard: `eth0`):
```bash
sudo nano /etc/time-reference-monitor.conf
# PTP_IFACE=eth0   ← nur anpassen wenn abweichend
sudo systemctl daemon-reload
sudo systemctl restart ptp4l time-reference-monitor
```

**LTC-Soundkarte** (Standard: Tascam US-2x2HR):
```bash
arecord -l        # vorhandene Karten auflisten
# Zeile: "card 1: US2x2HR [TASCAM US-2x2HR], device 0: ..."
sudo nano /etc/asound.conf    # pcm "hw:US2x2HR,0" → anpassen
```

**LTC-Framerate** (Standard: 25 fps):
```bash
sudo nano /etc/systemd/system/time-reference-monitor.service
# --ltc-fps 25  →  29 für 29.97/30 fps
sudo systemctl daemon-reload && sudo systemctl restart time-reference-monitor
```

**HDMI-Modus** (Standard: 1080i50 für SDI-Konverter):
```bash
sudo nano /etc/time-reference-monitor.conf
# HDMI_MODE=sdi-1080i50   ← Optionen: sdi-1080i50, sdi-1080p50, auto
sudo bash rpi/update.sh   # aktualisiert config.txt und startet Dienste neu
```

**PTP-Domain** (Standard: 0):
```bash
sudo nano /etc/systemd/system/time-reference-monitor.service
# --domain 0  →  anpassen
```
Oder zur Laufzeit: **Settings → PTP-Empfang → Übernehmen** (kein Neustart des Monitors nötig).

#### Schritt 6 — SSH-Key für `ptp`-User hinterlegen

Da der `ptp`-User kein Passwort hat, ist SSH-Key-Authentifizierung erforderlich:

```bash
sudo mkdir -p /home/ptp/.ssh
sudo sh -c 'echo "ssh-ed25519 AAAA...dein-public-key" >> /home/ptp/.ssh/authorized_keys'
sudo chown -R ptp:ptp /home/ptp/.ssh
sudo chmod 700 /home/ptp/.ssh && sudo chmod 600 /home/ptp/.ssh/authorized_keys
```

#### Schritt 7 — Neustart und Verifikation

```bash
sudo reboot
```

Nach dem Neustart:

```bash
# Dienste prüfen
ssh ptp@<ip>
systemctl status time-reference-monitor ptp4l chrony chromium-kiosk

# PTP-Offset prüfen
journalctl -fu time-reference-monitor | grep offset

# Hardware-Timestamping prüfen (CM5/RPi5)
ethtool -T eth0
# → "PTP Hardware Clock: 0" = Hardware-Timestamps aktiv
# → "PTP Hardware Clock: none" = Software-Timestamps (RPi4 normal)

# Web-Interface
curl http://localhost:8088/api/status | python3 -m json.tool
```

Das Chromium-Kiosk öffnet automatisch `http://localhost:8088/` auf dem HDMI-Ausgang.

---

### Installation (Zusammenfassung)

```bash
# Einmalig als root ausführen:
sudo bash rpi/setup.sh
```

Vollständige Anleitung: siehe **Erstinstallation — Schritt für Schritt** oben.

### Netzwerk-Interface konfigurieren

Das PTP-Interface wird **einmalig** in `/etc/time-reference-monitor.conf` gesetzt — beide Dienste lesen es von dort:

```bash
sudo nano /etc/time-reference-monitor.conf
# PTP_IFACE=eth0   ← anpassen
sudo systemctl daemon-reload
sudo systemctl restart ptp4l time-reference-monitor
```

`time-reference-monitor.service` liest `PTP_IFACE` via `EnvironmentFile`; `setup.sh`/`update.sh` aktivieren damit `ptp4l@${PTP_IFACE}.service` (Debian-Template-Unit) und tragen die Schnittstelle in die sudoers-Regel ein.

### Konfiguration des Monitor-Dienstes

Die aktiven Start-Parameter stehen in:
```
/etc/systemd/system/time-reference-monitor.service
```

Das Template dazu liegt im Repository unter `rpi/systemd/time-reference-monitor.service` und wird von `setup.sh` / `update.sh` nach `/etc/systemd/system/` kopiert. **Anpassungen immer in `/etc/systemd/system/` vornehmen**, nicht im Repo-Template — sonst werden sie beim nächsten `update.sh` überschrieben.

Nach jeder Änderung:
```bash
sudo systemctl daemon-reload
sudo systemctl restart time-reference-monitor
```

**Aktuelle Defaults nach setup.sh:**

| Parameter | Default | Anmerkung |
|-----------|---------|-----------|
| `--source` | `real` | `mock` nur für Tests ohne PTP-Hardware |
| `--iface` | `${PTP_IFACE:-eth0}` | Wird aus `/etc/time-reference-monitor.conf` gelesen |
| `--domain` | `0` | Start-Domain; danach gilt die Einstellung unter `Einstellungen > PTP-Empfang` (`/var/lib/time-reference-monitor/ptp_config.json`) |
| `--poll` | `0.25` s | PTP-Abfrageintervall |
| `--http-host` | `0.0.0.0` | von allen Interfaces erreichbar |
| `--http-port` | `8088` | Anzeige und allgemeine Einstellungen |
| `--https-port` | `8443` | Zusätzlich mit Anmeldung; `0` schaltet HTTPS (und damit die Anmeldung) ab |
| `--data-dir` | `/var/lib/time-reference-monitor` | Ablage für Login (`auth.json`) und Zertifikate (`tls/`) |
| `--ltc` | aktiviert | LTC deaktivieren: Zeile entfernen |
| `--ltc-device` | `dsnoop_ltc` | ALSA-Gerät (aus asound.conf) |
| `--ltc-fps` | `25` | **anpassen** bei 29.97/30 fps LTC |
| `--ltc-cmd` | `alsaltc -d ltc_left_mono -r 48000 -c 1 -f 25 --dropout-ms 800 --format S16_LE` | |
| `--ltc-dropout-timeout-ms` | `800` | |
| `--ltc-jump-tolerance-frames` | `5` | Bei 25 fps: 1 Frame = 40 ms → 5 Frames = 200 ms Toleranz. Einzelne Ausreisser bis 200 ms lösen keine `LTC_JUMP`-Warnung aus; nur echte Sprünge > 5 Frames werden gemeldet. |
| `--db` | `/var/lib/time-reference-monitor/events.sqlite` | |

### Performance-Tuning (Kiosk)

Die Browser-seitigen Refresh-Intervalle sind auf den Kiosk-Betrieb auf einem Raspberry Pi optimiert:

| Parameter | Default | Beschreibung |
|-----------|---------|-------------|
| `--ui-refresh-ms` | `100` ms | Takt der UI-Animation und Zeitinterpolation (10 Hz). Niedrigere Werte erhöhen die Canvas-Render-Last erheblich. |
| `--ui-api-poll-ms` | `1000` ms | Wie oft der Browser `/api/status` abfragt (1 Hz). |

Der LTC-Audiopegel (`/api/ltc/level`) wird browser-seitig alle 500 ms abgefragt.

Delta-Textwerte (NTP−PTP, LTC−PTP usw.) werden im Browser ~1 Hz in den DOM geschrieben, unabhängig vom `ui-refresh-ms`-Takt — dadurch bleibt der Canvas-Takt flüssig, ohne den DOM mit zu vielen Writes zu belasten.

Auf einem Raspberry Pi 4 kann ein zu niedriges `--ui-refresh-ms` (< 50 ms) den Kiosk-Chromium-Prozess bis an die CPU-Grenze bringen und zu Stocken führen.

### Dienste

| Dienst | Beschreibung |
|--------|-------------|
| `ptp4l@<iface>.service` | PTP-Client (Monitor-Modus: misst Offset, keine Clockdisziplinierung; Konfiguration aus «PTP-Empfang») |
| `chrony.service` | NTP-Synchronisation des Systemclocks (NTP-only, kein PTP-Refclock) |
| `time-reference-monitor.service` | Python-Backend (PTP/NTP/LTC), Port 8088 |
| `chromium-kiosk.service` | X11 auf VT7 + Chromium im Kiosk-Modus |
| `ssh.service` | SSH-Server (wird durch setup.sh aktiviert) |

```bash
# Logs beobachten
journalctl -fu time-reference-monitor
journalctl -fu chromium-kiosk

# Dienste manuell starten (ohne Reboot)
sudo systemctl start time-reference-monitor
sudo systemctl start chromium-kiosk
```

### SSH-Zugang

`setup.sh` installiert und aktiviert `openssh-server` automatisch. Nach dem ersten Boot ist der Pi per SSH erreichbar:

```bash
ssh ptp@<ip-adresse>
```

Da der `ptp`-User kein Passwort hat, muss die Authentifizierung über SSH-Key erfolgen. SSH-Key vor dem ersten Reboot hinterlegen:

```bash
# Auf dem Pi (als root, nach setup.sh):
mkdir -p /home/ptp/.ssh
echo "ssh-ed25519 AAAA... dein-public-key" >> /home/ptp/.ssh/authorized_keys
chown -R ptp:ptp /home/ptp/.ssh
chmod 700 /home/ptp/.ssh
chmod 600 /home/ptp/.ssh/authorized_keys
```

### Konsolenzugang / Kiosk beenden

Der Chromium-Kiosk läuft auf **Virtual Terminal 7** (VT7). Folgende Wege führen zurück auf eine Textkonsole:

| Methode | Aktion |
|---------|--------|
| Tastatur am Gerät | `Ctrl+Alt+F1` → VT1 (autologin als `ptp`) |
| Tastatur am Gerät | `Ctrl+Alt+F2` → VT2 (Login-Prompt) |
| Zurück zum Kiosk | `Ctrl+Alt+F7` |
| SSH | `ssh ptp@<ip>` von einem anderen Rechner |
| Kiosk-Service stoppen | `sudo systemctl stop chromium-kiosk` (via SSH oder Konsole) |

`Ctrl+Alt+Fn` wird vom Linux-Kernel verarbeitet — Chromium kann diese Tastenkombination nicht blockieren, auch nicht im `--kiosk`-Modus.

**Browser-Absturz:** `chromium-kiosk.service` ist mit `Restart=always` konfiguriert und startet den Kiosk nach jedem Absturz oder sauberem Beenden automatisch neu (nach 10 s). Um den Kiosk dauerhaft zu beenden:
```bash
sudo systemctl stop chromium-kiosk
```

### Fehlerdiagnose: chromium-kiosk startet nicht (VT-Permission)

**Symptom:** `chromium-kiosk.service` startet, beendet sich sofort mit `code=exited, status=1/FAILURE`, Neustart-Zähler steigt an.

**Ursache:** Auf Raspberry Pi OS Bookworm läuft Xorg standardmässig **rootless** (ohne SUID). Damit Xorg ein bestimmtes Virtual Terminal (VT7) öffnen darf, muss `/etc/X11/Xwrapper.config` mit den richtigen Berechtigungen existieren.

**Fehlermeldung im Xorg-Log:**
```
(EE) xf86OpenConsole: Cannot open virtual console 7 (Permission denied)
```

**Log-Pfad auf Bookworm** (nicht `/tmp/Xorg.0.log`!):
```bash
cat /home/ptp/.local/share/xorg/Xorg.0.log | grep EE
```

**Sofort-Fix:**
```bash
sudo mkdir -p /etc/X11
printf 'allowed_users=anybody\nneeds_root_rights=yes\n' | sudo tee /etc/X11/Xwrapper.config
sudo systemctl restart chromium-kiosk
```

`setup.sh` und `update.sh` legen diese Datei automatisch an; auf bestehenden Installationen einmalig manuell ausführen.

### HDMI-Auflösung konfigurieren

Die gewünschte HDMI-Ausgabeauflösung wird in `/etc/time-reference-monitor.conf` festgelegt:

```bash
sudo nano /etc/time-reference-monitor.conf
```

| `HDMI_MODE` | Auflösung | CEA | Pixelclock | Verwendung |
|-------------|-----------|-----|-----------|-----------|
| `sdi-1080i50` | 1920×1080i 50 Hz | 20 | 74.25 MHz | **Standard** — Broadcast-HD für HDMI→SDI-Konverter |
| `sdi-1080p50` | 1920×1080p 50 Hz | 31 | 148.5 MHz | Progressiv-HD für Konverter die p-Signal erfordern |
| `sdi-720p50` | 1280×720p 50 Hz | 19 | 74.25 MHz | HD-Light; gleicher Pixelclock wie 1080i50 |
| `auto` | Monitor-Präferenz | — | — | **PC-Monitor** — native Auflösung des Bildschirms |

Nach der Änderung:
```bash
# Kiosk neu starten (wirksam sofort, kein Reboot nötig):
sudo systemctl restart chromium-kiosk

# config.txt + kiosk gleichzeitig aktualisieren:
sudo bash rpi/update.sh
```

> **PC-Monitor vs. SDI-Konverter:**
> PC-Monitore unterstützen meist 1080p@60Hz, nicht @50Hz. Wenn das Bild an der linken Seite klebt oder nur teilweise angezeigt wird, `HDMI_MODE=auto` setzen. Für den SDI-Konverter `sdi-1080i50` (Standard-Broadcast) oder `sdi-1080p50` verwenden.

Der HDMI-Output wird beim Start automatisch erkannt. Zur Diagnose via SSH:
```bash
DISPLAY=:0 xrandr --query
```

**Hinweis RPi 4 vs. RPi 5:**
- RPi 4: Output heisst `HDMI-1` (erster Anschluss) / `HDMI-2` (zweiter)
- RPi 5 / neuere Kernel: `HDMI-A-1` / `HDMI-A-2`
- Das Script probiert alle Varianten automatisch durch

**RPi Firmware-Konfiguration (`/boot/firmware/config.txt`):**

`setup.sh` und `update.sh` setzen diese Zeilen automatisch basierend auf `HDMI_MODE`:

```ini
hdmi_force_hotplug=1   # HDMI aktiv halten, auch wenn SDI-Konverter kein EDID sendet
hdmi_group=1           # CEA (Broadcast), nicht DMT (PC-Monitor)
hdmi_mode=20           # 1080i50 (Standard) — oder 31 für 1080p50
```

`hdmi_force_hotplug=1` ist besonders wichtig: Viele HDMI→SDI-Konverter (inkl. Blackmagic) schicken kein EDID zurück — ohne diesen Parameter gibt der RPi gar kein Bildsignal aus.

**Wie RPi + Blackmagic HDMI→SDI zusammenarbeiten:**

```
config.txt hdmi_mode=20
    ↓  GPU gibt 1080i50 HDMI-Signal aus (nach Reboot)
Blackmagic Mini Converter HDMI→SDI
    ↓  konvertiert HDMI 1080i50 → SDI 1080i50
SDI-Monitor / Mischer
```

- Der **X-Framebuffer läuft immer progressiv** (1920×1080p) — die GPU erledigt das Interlacing bei der HDMI-Ausgabe intern
- `kiosk.sh` setzt daher nur `--mode 1920x1080` (progressiv), **kein** interlaced-xrandr-Modeline
- **Nach `setup.sh` oder Änderung von `HDMI_MODE` muss einmalig neu gestartet werden**, damit `config.txt` wirksam wird:
  ```bash
  sudo reboot
  ```
- Ohne Reboot: kein korrektes HDMI-Signal → Blackmagic gibt kein SDI aus

**Diagnose HDMI-Signal:**
```bash
# Aktuell gesetzter GPU-Modus (wirksam seit letztem Reboot):
vcgencmd hdmi_status_show
vcgencmd get_config hdmi_mode
vcgencmd get_config hdmi_group

# Aktuelle xrandr-Auflösung im Kiosk (via SSH):
DISPLAY=:0 xrandr --query
```

---

### Software-Update

```bash
sudo bash rpi/update.sh
```

Das Script führt folgende Schritte aus (kein vollständiges Re-Setup nötig):

1. `git pull` im Repository
2. Rsync der Applikationsdateien nach `/opt/time-reference-monitor/`
3. Python-Abhängigkeiten aktualisieren (`pip install -r requirements.txt`; kein `pip install --upgrade pip` — das löst auf Raspberry Pi OS oft SSL-Zertifikatswarnungen aus und ist nicht nötig)
4. `alsaltc` neu kompilieren — **nur wenn der C-Source neuer als das installierte Binary ist**
5. Systemd-Service-Dateien aktualisieren + `daemon-reload` (Kiosk-Restart nur bei Änderung)
6. ptp4l Drop-Ins aktualisieren (`uds-permissions.conf`, `time-reference-monitor.conf`)
7. ptp4l: alte Drop-ins von `ptp4l.service` entfernen, Socket-Drop-in für `ptp4l@.service` installieren, `ptp4l.conf` aus den gespeicherten PTP-Einstellungen erzeugen (nur bei Erstinstallation oder altem `max_frequency`-Stand); sudoers ergänzen
8. `/etc/chrony/chrony.conf` aktualisieren — NTP-only; Backup nach `.bak`; anschliessend Custom-NTP-Server aus Persistenz-Datei wiederherstellen (alle pool/server-Einträge werden ersetzt); chrony neu starten
9. ALSA-Konfiguration aktualisieren (Backup nach `/etc/asound.conf.bak`)
10. `/etc/X11/Xwrapper.config` aktualisieren (idempotent — nur bei Abweichung)
11. Kiosk-Konfigurationsdatei erstellen (nur wenn `/etc/time-reference-monitor.conf` fehlt)
12. `config.txt` HDMI-Mode synchronisieren basierend auf `HDMI_MODE` in der Konfigurationsdatei
13. sudoers-Regel aktualisieren (`ptp` darf `reboot` / `poweroff` ohne Passwort)
14. `time-reference-monitor` neu starten

Chromium muss nicht neugestartet werden — es lädt das UI automatisch neu, sobald der Backend-Dienst wieder antwortet.

---

### Debian-System-Upgrade (z.B. Bookworm → Trixie)

Ein vollständiges Betriebssystem-Upgrade erfordert nach dem `apt dist-upgrade` einige manuelle Nachschritte, da sich Python-Version und Systembibliotheken ändern.

#### 1. Upgrade durchführen

```bash
sudo apt update && sudo apt full-upgrade
sudo apt dist-upgrade
sudo reboot
```

Während des Upgrades können dpkg-Konflikte bei Konfigurationsdateien auftreten. Empfehlung:

| Datei | Aktion | Begründung |
|-------|--------|-----------|
| `/etc/chromium/master_preferences` | **`Y` (Maintainer-Version)** | Kiosk-Konfiguration steckt in `kiosk.sh`, nicht in dieser Datei |
| `/etc/X11/Xwrapper.config` | **`N` (eigene Version behalten)** | Enthält `needs_root_rights=yes` — wird sonst zurückgesetzt und Kiosk startet nicht |
| `/etc/asound.conf` | **`N` (eigene Version behalten)** | Enthält `dsnoop_ltc` / `ltc_left_mono` Gerätedefinitionen |
| `/etc/chrony/chrony.conf` | **`N` (eigene Version behalten)** | NTP-only Konfiguration ohne PTP-Refclock |

#### 2. Python-venv neu aufbauen

Nach einem Debian-Upgrade ändert sich die Python-Version (z.B. 3.11 → 3.13). Das bestehende venv ist danach unbrauchbar und muss neu erstellt werden:

```bash
cd /home/ptp/git/Time-Reference-Monitor

# Neuesten Code holen
git pull origin claude/setup-raspberry-pi-kiosk-1sK3G   # oder main

# Altes venv entfernen und neu erstellen
rm -rf venv
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

#### 3. alsaltc neu kompilieren

```bash
cd /home/ptp/git/Time-Reference-Monitor/alsaltc-v02
make clean && make
sudo make install   # → /usr/local/bin/alsaltc
```

#### 4. Service-Dateien deployen

```bash
sudo cp rpi/systemd/time-reference-monitor.service /etc/systemd/system/
sudo cp rpi/systemd/chromium-kiosk.service /etc/systemd/system/
sudo systemctl daemon-reload
```

#### 5. Xwrapper.config prüfen

Das Paket `xserver-xorg-legacy` überschreibt `/etc/X11/Xwrapper.config` gelegentlich beim Upgrade. Prüfen:

```bash
cat /etc/X11/Xwrapper.config
# Muss enthalten:
#   allowed_users=anybody
#   needs_root_rights=yes
```

Falls nicht vorhanden oder falsch:
```bash
printf 'allowed_users=anybody\nneeds_root_rights=yes\n' | sudo tee /etc/X11/Xwrapper.config
```

#### 6. Dienste neu starten

```bash
sudo systemctl restart time-reference-monitor chromium-kiosk
```

#### 7. Verifizieren

```bash
# Backend antwortet?
curl -s --max-time 5 http://localhost:8088/api/status | head -c 200

# Dienste aktiv?
sudo systemctl status time-reference-monitor chromium-kiosk --no-pager

# venv zeigt richtige Python-Version?
venv/bin/python3 --version
```

---

### PTP-Synchronisation lokal testen (Software-Grandmaster)

Um PTP-Synchronisation unabhängig von einem externen Grandmaster zu testen, kann `ptp4l` auf dem RPi selbst als Grandmaster betrieben werden (Software-Timestamps, ohne dedizierte PTP-Hardware):

```bash
# Temporärer Software-Grandmaster (läuft im Vordergrund, Ctrl+C zum Beenden)
sudo ptp4l -i eth0 -m -S --priority1 1 --masterOnly 1

# Mit explizitem Domain (muss mit time-reference-monitor --domain übereinstimmen):
sudo ptp4l -i eth0 -m -S --priority1 1 --masterOnly 1 --domainNumber 0
```

| Flag | Bedeutung |
|------|-----------|
| `-i eth0` | Netzwerkinterface (ggf. `eth0` → `enp3s0` o.ä. anpassen) |
| `-m` | Meldungen auf stdout (für Diagnose) |
| `-S` | Software-Timestamps (kein Hardware-PTP nötig) |
| `--priority1 1` | Niedrigster Wert = höchste Priorität → Grandmaster |
| `--masterOnly 1` | Wird nie Slave, immer Grandmaster |

**Erwartete Ausgabe:**
```
ptp4l[…]: port 1: MASTER
ptp4l[…]: master offset   0 s0 freq +0 path delay 0
```

Sobald `ptp4l` als Grandmaster läuft, sollte der Time-Monitor unter `PTP` einen Offset-Wert zeigen (nicht `NO_PTP`). Bei Loopback auf demselben Gerät typischerweise < 1 µs.

**Permanenter Test-Grandmaster (systemd-Service):**
```bash
cat > /tmp/gm-test.conf << 'EOF'
[global]
domainNumber    0
priority1       1
priority2       1
masterOnly      1
logAnnounceInterval    -3
logSyncInterval        -4
logMinDelayReqInterval -4
EOF

sudo ptp4l -i eth0 -m -S -f /tmp/gm-test.conf
```

> **Hinweis:** Ein Software-Grandmaster ist für Funktionstests geeignet. Für präzise Broadcast-Synchronisation ist ein Hardware-Grandmaster (GPS-locked PTP-Uhr) erforderlich — Software-Timestamps schwanken je nach CPU-Last um 10–100 µs.

---

## LED-Matrix Zeitanzeige (optional)

Optionale Hardware-Erweiterung: MAX7219 8×8 LED-Matrix Module zeigen PTP-, LTC- oder NTP-Zeit direkt am Gerät an — unabhängig vom Kiosk-Browser, als eigenständiger systemd-Dienst.

### Hardware

**Empfohlen:** MAX7219 8×8 LED-Matrix Module (cascaded)

| Eigenschaft | Wert |
|-------------|------|
| Module für ~32cm | 10 Stück (10 × 32mm = 320mm) |
| Module für ~38cm | 12 Stück |
| Interface | SPI (5 Kabel) |
| Preis | ~1–2 CHF/Modul, als 4er-Strip erhältlich |
| Lesbarkeit | Gut bis ~5m Abstand |

**Verkabelung (SPI):**

| Display-Pin | RPi GPIO | RPi Pin |
|-------------|----------|---------|
| VCC | 5V | Pin 2 |
| GND | GND | Pin 6 |
| DIN | GPIO 10 (MOSI) | Pin 19 |
| CS | GPIO 8 (CE0) | Pin 24 |
| CLK | GPIO 11 (CLK) | Pin 23 |

Bei mehreren Modulen (Daisy-Chain): `DOUT` des ersten Moduls → `DIN` des nächsten. VCC/GND/CLK/CS parallel.

### Installation

```bash
# Nach setup.sh ausführen:
sudo bash display/setup-display.sh
```

Das Script:
1. Aktiviert SPI in `/boot/firmware/config.txt`
2. Fügt User `ptp` zu Gruppen `spi` und `gpio` hinzu
3. Installiert `luma.led_matrix` ins Python-venv
4. Aktiviert `time-display.service`

```bash
# Falls SPI neu aktiviert wurde:
sudo reboot

# Danach startet der Dienst automatisch. Manuell:
sudo systemctl start time-display
journalctl -fu time-display
```

### Konfiguration

Aktive Parameter in `/etc/systemd/system/time-display.service`:

| Parameter | Default | Bedeutung |
|-----------|---------|-----------|
| `--modules` | `10` | Anzahl 8×8 Module |
| `--source` | _(keiner)_ | `PTP`, `LTC` oder `NTP` fix; ohne Angabe: automatisch wechseln |
| `--cycle-s` | `5` | Sekunden pro Quelle beim automatischen Wechsel |
| `--brightness` | `64` | Helligkeit 0–255 (64 = angenehm für Innenraum) |
| `--scroll` | _(aus)_ | Text bei jedem Wechsel einmal durchscrollen |

Nach Änderungen:
```bash
sudo systemctl daemon-reload && sudo systemctl restart time-display
```

### Anzeigeformat

```
PTP 10:23:45    ← PTP-Zeit (nur wenn ptp_valid=true)
LTC 10:23:45    ← LTC-Zeit ohne Frames (nur wenn present=true)
NTP 10:23:45    ← Systemzeit (von chrony diszipliniert)

PTP ------      ← Quelle nicht verfügbar
NO API          ← Backend nicht erreichbar
```

Das Script `display/display_driver.py` läuft vollständig unabhängig vom Monitor-Backend und pollt nur `GET /api/status`.

---

## Web-UI und API

| URL | Inhalt |
|-----|--------|
| `http://<host>:8088/` | Haupt-Dashboard (PTP/NTP/LTC, Events) |
| `http://<host>:8088/ltc-clock` | **Screen Clock** — Vollbild-Uhr (LTC / PTP / Local, wählbar) |
| `http://<host>:8088/spectrum` | Spektrum-Analyse (on-demand) |
| `http://<host>:8088/api/status` | JSON-Snapshot aller Status-Werte |
| `http://<host>:8088/api/ltc/level` | Audio-Pegel (RMS/Peak in dBFS) |
| `http://<host>:8088/api/events` | Event-Liste |
| `POST /api/system/reboot` | System neu starten (Kiosk-Funktion) |
| `POST /api/system/shutdown` | System herunterfahren (Kiosk-Funktion) |

### Screen Clock (`/ltc-clock`)

Die Screen Clock zeigt die Zeit in grosser 7-Segment-Schrift (Font: `Segment7Standard.otf`). Quelle per Dropdown wählbar:

| Quelle | Anzeige |
|--------|---------|
| LTC | `HH:MM:SS` aus dem aktuellen LTC-Timecode; `NO LTC` wenn kein Signal |
| PTP (fallback) | UTC-Zeit aus dem PTP-Status (API) |
| Local | Browser-Systemzeit |

Die Zeitanzeige verwendet die gleiche Schriftart wie das Haupt-Dashboard — ein einzelnes `textContent`-Update pro Tick, ohne DOM-Klassen-Manipulation. Dadurch läuft der Kiosk flüssig, auch auf dem Raspberry Pi.

Über die Menüleiste (ausgeblendet im Kiosk, sichtbar bei Hover) sind Farbe, Schrift, Breite und Skalierung einstellbar. Der **RELOAD**-Button lädt die Seite neu (z.B. nach Netzwerkausfall). Mit **Menus** wird die Menüleiste dauerhaft aus-/eingeblendet.

### Anmeldung und HTTPS

| Zugang | Anzeige, Standort, Offset-Grafik | Systemeinstellungen, tcpdump, Neustart |
|--------|:---:|:---:|
| `http://<host>:8088` | ja | nein, führt zur Anmeldung über HTTPS |
| `https://<host>:8443` | ja | ja, nach Anmeldung |
| `http://localhost:8088` am Gerät (Kiosk) | ja | ja, ohne Anmeldung (abschaltbar) |

**Passwort setzen:** Es gibt kein Standardpasswort. Bis eines gesetzt ist, sind die Systemeinstellungen im Netz gesperrt. Auf dem Gerät (mindestens 10 Zeichen, gespeichert wird nur ein scrypt-Hash):

```bash
cd /opt/time-reference-monitor
sudo -u ptp venv/bin/python3 auth.py set-password      # setzen oder vergessenes Passwort ersetzen
sudo -u ptp venv/bin/python3 auth.py local-login-on    # auch am Gerät eine Anmeldung verlangen
sudo -u ptp venv/bin/python3 auth.py local-login-off   # am Gerät wieder ohne Anmeldung
```

Eine Sitzung endet nach 30 Minuten ohne Aktivität, spätestens nach 12 Stunden, bei einem Passwortwechsel und beim Neustart des Dienstes. Nach 5 Fehlversuchen ist die Absender-IP 15 Minuten gesperrt.

**Localhost-Ausnahme:** Sie gilt nur, wenn die Verbindung wirklich vom Gerät selbst kommt, die Adresse `localhost`, `127.0.0.1` oder `[::1]` lautet. Wer am Gerät eine Tastatur anschliesst oder einen SSH-Tunnel öffnet, gilt als lokal. **Reverse Proxy auf demselben Gerät (z. B. nginx): die Ausnahme vorher ausschalten**, sonst können alle Besucher als lokal gelten.

**Zertifikat:** Beim ersten Start entsteht ein selbst signiertes Zertifikat, der Browser zeigt dafür eine Warnung. Ein eigenes Zertifikat wird unter `Einstellungen > HTTPS-Zertifikat` hochgeladen: Zertifikat mit Kette (Serverzertifikat zuoberst) und privater Schlüssel, beide im PEM-Format, der Schlüssel ohne Passwort. Es wird vor dem Aktivieren geprüft und gilt sofort. Der Schlüssel ist danach nicht mehr abrufbar. Aus einer PFX-Datei:

```bash
openssl pkcs12 -in server.pfx -clcerts -nokeys -out server.crt
openssl pkcs12 -in server.pfx -cacerts -nokeys >> server.crt
openssl pkcs12 -in server.pfx -nocerts -nodes -out server.key
```

### Reboot / Shutdown im Kiosk

Im Haupt-Dashboard sind zwei Buttons **REBOOT** und **SHUTDOWN** vorhanden (rot hervorgehoben). Beide zeigen einen Browser-Bestätigungsdialog bevor der Befehl ausgeführt wird.

Voraussetzung: Die sudoers-Regel aus `setup.sh` muss installiert sein (`/etc/sudoers.d/time-reference-monitor`), damit der `ptp`-User `sudo /sbin/reboot` und `sudo /sbin/poweroff` ohne Passwort ausführen darf.

---

## API-Referenz

Alle Endpunkte sind über HTTP auf Port 8088 und HTTPS auf Port 8443 erreichbar. Alle Antworten sind JSON (`Content-Type: application/json`).

**Ohne Anmeldung:** `/api/status`, `/api/events`, `/api/domain/current`, `/api/ltc/*`, `/api/spectrum/*`, `/api/settings/location`, `/api/reset-summaries`, `/api/auth/status|login|logout`. Alle anderen Endpunkte antworten ohne Anmeldung mit HTTP 401 und `"login_required": true`; am Gerät selbst gilt die [Localhost-Ausnahme](#anmeldung-und-https).

**Schreibende Endpunkte (POST)** verlangen immer den Header `X-TRM-Request: 1` und, falls ein Body mitkommt, ein JSON-Objekt mit `Content-Type: application/json`. Das hält fremde Webseiten ab. Beispiel am Gerät:

```bash
curl -X POST -H 'X-TRM-Request: 1' http://localhost:8088/api/pause
```

| Methode | Endpunkt | Body | Beschreibung |
|---------|---------|------|-------------|
| GET | `/api/auth/status` | — | Anmeldestatus, HTTPS-Port |
| POST | `/api/auth/login` | `{"password":"…"}` | Nur über HTTPS; setzt das Sitzungs-Cookie |
| POST | `/api/auth/logout` | — | Sitzung beenden |
| POST | `/api/auth/password` | `{"current":"…","new":"…"}` | Passwort ändern |
| POST | `/api/auth/local-exempt` | `{"current":"…","enabled":true}` | Localhost-Ausnahme |
| GET | `/api/tls` | — | Angaben zum aktiven Zertifikat |
| POST | `/api/tls/certificate` | `{"certificate":"PEM","key":"PEM"}` | Eigenes Zertifikat prüfen und aktivieren |
| POST | `/api/tls/self-signed` | — | Selbst signiertes Zertifikat verwenden |

Im Mock-Modus (`--source mock`) werden Netzwerk, NTP, Zeitzone, WLAN, API-Zugriff, tcpdump und Neustart nicht ausgeführt (HTTP 409).

### `GET /api/status` — Haupt-Monitoringendpunkt

Liefert einen vollständigen Snapshot aller Zeitquellen und Metadaten. Wird vom Dashboard alle 250 ms (konfigurierbar) abgefragt.

```json
{
  "meta": {
    "ts_utc":              "2026-04-01T10:00:00.123+00:00",
    "iface":               "eth0",
    "domain":              0,
    "source":              "real",
    "poll_s":              0.25,
    "stale_threshold_ms":  2000,
    "tz_offset_s":         7200,
    "device_location":     "Regie Studio 3, Rack B",
    "startup_active":      false,
    "paused":              false,
    "summaries": {
      "errors_total":             12,
      "warnings_total":            8,
      "alarms_total":              2,
      "gm_changes_total":          1,
      "ptp_loss_total":            0,
      "ntp_flaps_total":           3,
      "ltc_loss_total":            0,
      "ltc_decode_errors_total":   0,
      "ltc_jumps_total":           0
    },
    "summaries_rolling": {
      "errors_rolling":            0,
      "warnings_rolling":          0,
      "alarms_rolling":            0,
      "gm_changes_rolling":        0,
      "ptp_loss_rolling":          0,
      "ntp_flaps_rolling":         0,
      "ltc_loss_rolling":          0,
      "ltc_decode_errors_rolling": 0,
      "ltc_jumps_rolling":         0
    }
  },
  "status": {
    "ptp_valid":             true,
    "gm_present":            true,
    "port_state":            "SLAVE",
    "ptp_versions":          "v2",
    "gm_identity":           "AC-DE-48-FF-FE-12-34-56",
    "parent_port_identity":  "AC-DE-48-FF-FE-12-34-56-1",
    "offset_ns":             -523,
    "mean_path_delay_ns":    8978,
    "ptp_time_utc_iso":      "2026-04-01T10:00:00.118+00:00",
    "poll_age_ms":           248,
    "no_ptp_since_utc":      null,
    "gm_priority1":          128,
    "gm_priority2":          128,
    "gm_clock_class":        6,
    "gm_clock_accuracy":     "0x21",
    "time_source":           "GPS",
    "time_traceable":        true,
    "frequency_traceable":   true,
    "utc_offset":            37,
    "ptp_timescale":         true
  },
  "ntp": {
    "status":               "synced",
    "stratum":              2,
    "ref":                  "195.148.127.77",
    "last_update_utc":      "2026-04-01T09:58:43.000+00:00",
    "last_update_age_s":    77.4,
    "system_offset_s":      0.000023456,
    "rms_offset_s":         0.000008123,
    "frequency_ppm":        -1.234
  },
  "ltc": {
    "enabled":              true,
    "present":              true,
    "timecode":             "12:00:12:08",
    "fps":                  "25",
    "alsa_delay_ms":        85.3,
    "ltc_date":             "2026-04-01",
    "ltc_tz":               "+0200",
    "user_bits":            "64 26 04 08",
    "last_update_age_s":    0.04,
    "decode_errors_total":  0,
    "jumps_total":          0
  },
  "events": [
    {
      "ts_utc":     "2026-04-01T09:45:12.000+00:00",
      "severity":   "INFO",
      "type":       "START",
      "message":    "Started (source=real, iface=eth0, domain=0)",
      "suppressed": false
    }
  ]
}
```

#### Feldbeschreibungen `meta`

| Feld | Typ | Beschreibung |
|------|-----|-------------|
| `ts_utc` | ISO-8601 | Zeitstempel des Snapshots (RPi-Systemclock) |
| `tz_offset_s` | int | UTC-Offset des RPi in Sekunden; via `date +%z`, 30-s-Cache; 7200 = UTC+2 |
| `device_location` | string | Standortbeschreibung aus `/var/lib/time-reference-monitor/device_location` |
| `startup_active` | bool | `true` während Startphase (~6 s bis erster PTP-Lock); WARN/ALARM in dieser Phase als `suppressed` markiert |
| `paused` | bool | `true` wenn manuell pausiert (Zeit-Interpolation eingefroren, API antwortet weiter) |
| `summaries` | object | Kumulierte Gesamtzähler seit Start (werden nicht zurückgesetzt) |
| `summaries_rolling` | object | Zähler im konfigurierten Zeitfenster (`--error-window-s`, Standard 1 h); werden durch `POST /api/reset-summaries` auf 0 gesetzt |

#### Feldbeschreibungen `status` (PTP)

| Feld | Typ | Beschreibung |
|------|-----|-------------|
| `ptp_valid` | bool | PTP wird empfangen (Port `SLAVE`, `UNCALIBRATED`, `MASTER` oder `PASSIVE`); `false` bei `LISTENING`: kein Grandmaster hörbar |
| `port_state` | string | ptp4l Port-State: `SLAVE`, `MASTER`, `LISTENING`, `FAULTY`, `UNCALIBRATED`, `UNKNOWN` |
| `gm_present` | bool | Grandmaster in Announce-Daten vorhanden (`false` bei `LISTENING`, auch wenn `gm_identity` noch den letzten nennt) |
| `offset_ns` | int\|null | `offsetFromMaster` in ns; positiv = Slave ist zu schnell |
| `mean_path_delay_ns` | int\|null | Mittlere Pfad-Latenz in ns (Delay_Req/Resp-Messung) |
| `ptp_time_utc_iso` | ISO-8601\|null | Berechnete Grandmaster-UTC-Zeit: `Systemclock − offsetFromMaster` |
| `poll_age_ms` | int\|null | Millisekunden seit letztem erfolgreichen pmc-Poll |
| `gm_identity` | string\|null | EUI-64 des Grandmasters (z.B. `AC-DE-48-FF-FE-12-34-56`) |
| `time_source` | string\|null | `GET TIME_PROPERTIES_DATA_SET`: `GPS`, `NTP`, `ATOMIC_CLOCK`, `HAND_SET`, … |
| `gm_clock_class` | int\|null | Clock Class des Grandmasters: 6 = GPS-locked (höchste Güte), 135 = unbekannt |
| `utc_offset` | int\|null | TAI−UTC Offset in Sekunden (aktuell 37 s seit Jan 2017) |
| `time_traceable` | bool\|null | Zeit ist rückverfolgbar zur primären Referenz (GPS) |

#### Feldbeschreibungen `ntp`

| Feld | Typ | Beschreibung |
|------|-----|-------------|
| `status` | string | `synced` / `stale` / `unsynced` / `unknown` |
| `stratum` | int\|null | Stratum-Stufe; 1 = direkte Hardwareuhr, 2 = via Stratum-1-Server |
| `ref` | string\|null | NTP-Referenz-IP oder Kürzel (z.B. `PPS`, `GPS`) |
| `last_update_utc` | ISO-8601\|null | `Ref time (UTC)` aus chronyc — letztes NTP-Update der Systemuhr |
| `last_update_age_s` | float\|null | Sekunden seit `last_update_utc`; > 1200 s löst `stale` aus |
| `system_offset_s` | float\|null | `NTP_Zeit − Systemclock`; positiv = Systemclock geht nach; aus `chronyc tracking` |
| `rms_offset_s` | float\|null | RMS-Offset (Jitter-Mass der letzten chrony-Messungen) |
| `frequency_ppm` | float\|null | Frequenzfehler der Systemuhr in ppm; positiv = Uhr geht langsam |

#### Feldbeschreibungen `ltc`

| Feld | Typ | Beschreibung |
|------|-----|-------------|
| `enabled` | bool | LTC-Dekodierung aktiviert (`--ltc` Flag) |
| `present` | bool | LTC-Signal aktuell vorhanden (innerhalb `--ltc-dropout-timeout-ms`) |
| `timecode` | string\|null | Roher SMPTE-Timecode `HH:MM:SS:FF` — Lokalzeit des LTC-Generators |
| `fps` | string\|null | Framerate des LTC-Signals: `"25"`, `"29"`, `"30"` |
| `alsa_delay_ms` | float\|null | ALSA-Capture-Latenz (`period_size / sample_rate`); von allen Δ(LTC-*) subtrahiert |
| `ltc_date` | string\|null | Datum aus SMPTE 309M User Bits: `YYYY-MM-DD` |
| `ltc_tz` | string\|null | Timezone aus SMPTE 309M User Bits: `+0200`, `-0500` etc. |
| `user_bits` | string\|null | Rohe User Bits als Hex: `"64 26 04 08"` |
| `decode_errors_total` | int | Gesamtzahl LTC-Dekodierungsfehler seit Start |
| `jumps_total` | int | Anzahl erkannter Zeitsprünge > `--ltc-jump-tolerance-frames` |

#### Feldbeschreibungen `events` (Array)

| Feld | Typ | Beschreibung |
|------|-----|-------------|
| `ts_utc` | ISO-8601 | Zeitstempel des Ereignisses |
| `severity` | string | `INFO` / `WARN` / `ALARM` |
| `type` | string | Ereignistyp: `START`, `PTP_LOST`, `PTP_OK`, `GM_CHANGED`, `NTP_STALE`, `NTP_LOST`, `NTP_OK`, `LTC_LOST`, `LTC_OK`, `LTC_JUMP`, `LTC_DECODE_ERROR`, `DOMAIN_CHANGED`, `SOURCE_CHANGED`, … |
| `message` | string | Lesbare Beschreibung |
| `suppressed` | bool | `true` wenn während Startphase aufgetreten (zählt nicht in rollende Fehlerzähler) |

---

### `GET /api/ltc/level` — Audio-Pegel

Liefert den aktuellen LTC-Audiopegel (Hintergrund-Poller, 500-ms-Intervall browser-seitig, gecacht).

**Query-Parameter:**
- `device` — ALSA-Gerät (Standard: konfiguriertes LTC-Gerät)
- `duration_ms` — Messdauer (Standard: 100 ms, ignoriert vom Cache-Poller)

**Antwort:**
```json
{ "dbfs_peak": -18.3, "dbfs_rms": -24.1 }
```

| Feld | Beschreibung |
|------|-------------|
| `dbfs_peak` | Peak-Pegel in dBFS (0 = Vollaussteuerung) |
| `dbfs_rms` | RMS-Pegel in dBFS |

---

### `GET /api/events` — Ereignisliste

Liefert das Ereignisarray aus dem letzten `/api/status`-Snapshot (identisches Format). Nützlich wenn nur Ereignisse benötigt werden.

---

### `GET /api/ptp-config` / `POST /api/ptp-config` — PTP-Empfangskonfiguration

`GET` liefert die aktive Konfiguration, `POST` ändert die übergebenen Felder (Validierung, Speichern, `ptp4l.conf` neu schreiben, `ptp4l` neu starten).

```json
{ "mode": "unicast", "domain": 127, "master_ip": "192.168.1.50", "delay_mechanism": "E2E",
  "time_stamping": "auto", "log_announce_interval": 0, "log_sync_interval": -3,
  "log_min_delay_req_interval": -3, "announce_receipt_timeout": 10,
  "unicast_req_duration": 60, "log_query_interval": 2 }
```

Fehler (`HTTP 400`): `{"ok": false, "message": "…"}`, z. B. Unicast ohne gültige Master-IP.

---

### `GET /api/domain/current` — Aktive PTP-Domain

```json
{ "domain": 0 }
```

---

### `GET /api/debug/logs` — In-Memory-Log

Liest direkt aus dem zirkulären In-Memory-Puffer — **bleibt erreichbar auch wenn `/api/status` blockiert ist** (z.B. bei Deadlock-Diagnose).

**Query:** `?n=200` (max. 500 Zeilen)

```json
{ "lines": ["2026-04-01 10:00:00 [ptp-loop] …"], "total_buffered": 500 }
```

---

### Einstellungs-API (`/api/settings/*`)

| Methode | Endpunkt | Request-Body | Antwort |
|---------|---------|-------------|---------|
| GET | `/api/settings/network?iface=eth0` | — | Aktueller Netzwerkstatus (IP, Prefix, GW, DNS, Methode) |
| POST | `/api/settings/network` | `{"method":"dhcp"}` oder `{"method":"static","ip":"…","mask":"…","gateway":"…","dns":"…"}` | `{"ok":true,"message":"…"}` |
| GET | `/api/settings/wifi` | — | `{"enabled":true}` |
| POST | `/api/settings/wifi` | `{"enabled":false}` | `{"ok":true,"message":"…"}` |
| GET | `/api/settings/ntp` | — | `{"server":"pool.ntp.org"}` |
| POST | `/api/settings/ntp` | `{"server":"ntp.example.com"}` | `{"ok":true,"message":"…"}` |
| GET | `/api/settings/timezone` | — | `{"timezone":"Europe/Zurich","zones":["Africa/Abidjan",…]}` |
| POST | `/api/settings/timezone` | `{"timezone":"Europe/Zurich"}` | `{"ok":true,"message":"…"}` |
| GET | `/api/settings/location` | — | `{"location":"Regie Studio 3"}` |
| POST | `/api/settings/location` | `{"location":"Regie Studio 3, Rack B"}` | `{"ok":true,"message":"…"}` |
| GET | `/api/settings/api-access` | — | `{"entries":["192.168.1.0/24","10.0.0.5"]}` — leer = alle erlaubt |
| POST | `/api/settings/api-access` | `{"entries":["192.168.1.0/24"]}` | `{"ok":true,"message":"1 Eintrag gespeichert."}` |

**API-Zugriffskontrolle:** Wird via `before_request`-Hook in Flask durchgesetzt. `127.0.0.1` und `::1` (Loopback) sind immer erlaubt — das lokale Kiosk kann sich nie aussperren. Nicht erlaubte Anfragen erhalten HTTP 403. Persistenz: `/var/lib/time-reference-monitor/api_allowlist.json`.

Alle Schreiboperationen (`POST`) rufen `nmcli`, `timedatectl` bzw. `tee` über `sudo` auf — die notwendigen sudoers-Regeln werden von `setup.sh` / `update.sh` angelegt.

---

### Simulations-API

| Methode | Endpunkt | Beispiel-Body | Beschreibung |
|---------|---------|--------------|-------------|
| GET | `/api/ptp-source` | — | `{"source":"real","params":null,"preset_names":["clean","jitter",…]}` |
| POST | `/api/ptp-source` | `{"source":"real"}` | Zurück auf echten ptp4l |
| POST | `/api/ptp-source` | `{"source":"mock","preset":"dropout"}` | Mock mit Preset |
| POST | `/api/ptp-source` | `{"source":"mock","preset":"custom","jitter_ns":5000,"dropout_every_s":30}` | Benutzerdefiniert |
| GET | `/api/ntp-source` | — | Analog PTP |
| POST | `/api/ntp-source` | `{"source":"mock","preset":"jitter"}` | NTP-Mock |

**PTP-Presets:** `clean`, `jitter`, `wander`, `dropout`, `gm_flap`, `drift`, `step`, `combo_gm`, `combo_drift`, `combo_storm`

**NTP-Presets:** `clean`, `jitter`, `drift`, `step`, `ref_flap`, `unsynced`, `combo`

---

### Domain-API

| Methode | Endpunkt | Body / Params | Beschreibung |
|---------|---------|--------------|-------------|
| GET | `/api/domain/current` | — | `{"domain":0}` |
| GET | `/api/ptp-config` | — | `{"ok":true,"config":{"mode":"unicast","domain":127,"master_ip":"192.168.1.50",…}}` |
| POST | `/api/ptp-config` | `{"mode":"unicast","master_ip":"192.168.1.50","domain":127}` | Validiert, speichert, schreibt `ptp4l.conf`, startet `ptp4l` neu; nur angegebene Felder ändern sich |
| POST | `/api/domain/apply` | `{"domain":4}` | Setzt nur die Domain (wie `/api/ptp-config`), `ptp4l` wird neu gestartet |
| POST | `/api/domain-scan/start` | `{"iface":"eth0","duration_s":10}` | Startet Scan nach PTP-Paketen (tcpdump) |
| GET | `/api/domain-scan/status` | — | `{"state":"scanning","elapsed_s":3,"duration_s":10,"domains":{"0":42}}` |
| POST | `/api/domain-scan/stop` | — | Bricht laufenden Scan ab |

---

### Steuerungs-API

| Methode | Endpunkt | Beschreibung |
|---------|---------|-------------|
| POST | `/api/reset-summaries` | Setzt alle rollenden Fehlerzähler auf 0 |
| POST | `/api/pause` | Friert Zeitinterpolation ein (API antwortet weiter) |
| POST | `/api/resume` | Hebt Pause auf |
| POST | `/api/system/reboot` | Raspberry Pi neu starten (`sudo reboot`) |
| POST | `/api/system/shutdown` | Raspberry Pi herunterfahren (`sudo poweroff`) |

---

### Diagnose-API (Werkzeuge)

| Methode | Endpunkt | Beschreibung |
|---------|---------|-------------|
| GET | `/api/ltc/raw-lines?since=<seq>` | Rohe LTC-Decoder-Ausgabe (Ring-Buffer, Long-Poll-kompatibel) |
| GET | `/api/tcpdump/status` | Capture-State: `idle`, `capturing`, `done` |
| POST | `/api/tcpdump/start` | `{"iface":"eth0"}` — startet tcpdump |
| POST | `/api/tcpdump/stop` | Stoppt tcpdump |
| GET | `/api/tcpdump/lines?since=<seq>` | Live-Ausgabe-Zeilen |
| GET | `/api/tcpdump/download` | PCAP-Datei als Binary-Download |
| POST | `/api/spectrum/generate` | `{"device":"ltc_left_mono","duration_s":5}` (nur das konfigurierte Audiogerät) — startet Spektrum-Aufnahme |
| GET | `/api/spectrum/status` | `{"state":"done","has_image":true,"has_audio":true}` |
| GET | `/api/spectrum/image` | PNG-Bild als Binary |
| GET | `/api/spectrum/audio` | WAV-Datei als Binary |
| GET | `/api/debug/logs?n=200` | In-Memory-Log (unabhängig von StatusBus) |

---

## PRTG-Integration

PRTG Network Monitor kann den Time Reference Monitor über den HTTP-API-Endpunkt `/api/status` überwachen. Die wichtigsten Monitoring-Werte sind direkt als JSON verfügbar.

### Welche Felder sind relevant

#### PTP — Primärquelle

| Feld | JSON-Pfad | Monitoring-Nutzen |
|------|-----------|-------------------|
| Sync-Status | `status.ptp_valid` | Grundlegender Alarmierungspunkt: `false` = kein PTP-Sync |
| Port-Status | `status.port_state` | `SLAVE` = korrekt; `MASTER`/`FAULTY` = Konfigurationsproblem |
| Offset | `status.offset_ns` | Präzision gegenüber Grandmaster; typisch ±50 ns (Hardware-TS) bis ±50 µs (Software-TS) |
| Pfad-Latenz | `status.mean_path_delay_ns` | Sprung deutet auf Netzwerkänderung / Routenwechsel hin |
| Grandmaster-Wechsel | `meta.summaries_rolling.gm_changes_rolling` | > 0 im Rollfenster = Grandmaster-Instabilität |
| PTP-Verbindungsabbrüche | `meta.summaries_rolling.ptp_loss_rolling` | Verbindungsabbrüche im Zeitfenster |
| Clock Class | `status.gm_clock_class` | 6 = GPS-locked (höchste Güte); 135 = unbekannt/freiwillig |
| Zeitquelle GM | `status.time_source` | `GPS` erwünscht; `NTP` oder `HAND_SET` = degradierter GM |

#### NTP — Sekundärquelle / Systemclock-Drift

| Feld | JSON-Pfad | Monitoring-Nutzen |
|------|-----------|-------------------|
| Sync-Status | `ntp.status` | `synced` = OK; `stale` = Warn; `unsynced` = Alarm |
| Stratum | `ntp.stratum` | ≤ 3 = nah am GPS-Master; > 5 = viele Hop-Stufen |
| System-Offset | `ntp.system_offset_s` | Abweichung der Systemuhr vom NTP-Server (in ms × 1000) |
| RMS-Offset | `ntp.rms_offset_s` | Jitter-Mass der NTP-Messungen; sollte stabil sein |
| Update-Alter | `ntp.last_update_age_s` | > 1200 s = chrony im langen Poll-Zyklus (ggf. Verbindungsproblem) |
| NTP-Referenzwechsel | `meta.summaries_rolling.ntp_flaps_rolling` | Häufige Referenzwechsel = instabiler NTP-Server |

#### LTC — Timecode-Signal

| Feld | JSON-Pfad | Monitoring-Nutzen |
|------|-----------|-------------------|
| Signal vorhanden | `ltc.present` | Alarm wenn `false` und LTC-Quelle konfiguriert ist |
| Capture-Latenz | `ltc.alsa_delay_ms` | Sprung deutet auf ALSA-Konfigurationsproblem hin |
| Dekodierungsfehler | `meta.summaries_rolling.ltc_decode_errors_rolling` | Pegel zu leise, Kabeldefekt, Rauschen |
| Zeitsprünge | `meta.summaries_rolling.ltc_jumps_rolling` | LTC-Generator hat Timecode-Sprung produziert |

#### System-Gesamtstatus

| Feld | JSON-Pfad | Monitoring-Nutzen |
|------|-----------|-------------------|
| Gesamtalarme | `meta.summaries_rolling.alarms_rolling` | Sammel-Alarm im Rollfenster |
| Startphase | `meta.startup_active` | `true` ~ 6 s nach Start — Alarme ignorieren |
| Backend erreichbar | HTTP-Statuscode 200 | Monitor-Prozess läuft |

### PRTG HTTP Advanced Sensor (eingebaut)

PRTG kann `/api/status` mit dem integrierten **HTTP Advanced Sensor** direkt abfragen. Dieser unterstützt JSON-Pfade für Zahlenwerte. Konfiguration:

- **URL:** `http://<host>:8088/api/status`
- **Methode:** GET
- **Authentifizierung:** keine (internes Netz)
- **Timeout:** 5 s

Empfohlene Kanäle (JSON-Pfad → Kanal):

| Kanal | JSON-Pfad | Einheit | Warn-Grenze | Alarm-Grenze |
|-------|-----------|---------|------------|-------------|
| PTP Valid | `status.ptp_valid` | Custom | — | < 1 |
| PTP Offset | `status.offset_ns` | Custom (ns) | ±1 000 | ±10 000 |
| PTP Path Delay | `status.mean_path_delay_ns` | Custom (ns) | — | — |
| NTP Synced | *(Script, s.u.)* | Custom | — | = 0 |
| NTP Offset | *(Script, s.u.)* | ms | ±1 | ±10 |
| NTP Stratum | `ntp.stratum` | Custom | > 5 | — |
| NTP Update Age | `ntp.last_update_age_s` | s | > 600 | > 1200 |
| LTC Present | `ltc.present` | Custom | — | < 1 |
| Alarms Rolling | `meta.summaries_rolling.alarms_rolling` | Custom | — | > 0 |
| PTP Losses | `meta.summaries_rolling.ptp_loss_rolling` | Custom | > 0 | > 3 |
| GM Changes | `meta.summaries_rolling.gm_changes_rolling` | Custom | > 1 | > 5 |

> **Hinweis:** PRTG HTTP Advanced unterstützt keine direkte Arithmetik auf JSON-Werten. Für `ntp.system_offset_s × 1000` (→ ms) oder String-zu-Zahl-Konversionen (`ntp.status` → 0/1) empfiehlt sich ein Script-Sensor.

### PRTG Custom Python-Sensor (EXE/Script Advanced)

Vollständiges Script für einen PRTG EXE/Script Advanced Sensor. Deploy nach: `%PRTG%\Custom Sensors\EXEXML\prtg_time_reference.py`

```python
#!/usr/bin/env python3
"""
prtg_time_reference.py  –  PRTG Custom Sensor for Time Reference Monitor
Sensor type:  EXE/Script Advanced
Parameters:   %host %8088
"""
import json, sys, urllib.request, urllib.error

HOST = sys.argv[1] if len(sys.argv) > 1 else "localhost"
PORT = sys.argv[2] if len(sys.argv) > 2 else "8088"
URL  = f"http://{HOST}:{PORT}/api/status"

def out_err(msg):
    print(json.dumps({"prtg": {"error": "1", "text": msg}}))
    sys.exit(1)

try:
    with urllib.request.urlopen(URL, timeout=5) as r:
        d = json.load(r)
except Exception as e:
    out_err(f"API not reachable: {e}")

st   = d.get("status", {})
ntp  = d.get("ntp", {})
ltc  = d.get("ltc", {})
roll = d.get("meta", {}).get("summaries_rolling", {})

# ntp.status → 1 (synced), 0.5 (stale), 0 (unsynced/unknown)
ntp_ok = {"synced": 1, "stale": 0.5}.get(ntp.get("status", ""), 0)

channels = [
    {
        "channel": "PTP Valid",
        "value": 1 if st.get("ptp_valid") else 0,
        "unit": "Custom", "CustomUnit": "bool",
        "LimitMode": 1, "LimitMinError": 1
    },
    {
        "channel": "PTP Offset",
        "value": st.get("offset_ns") or 0,
        "unit": "Custom", "CustomUnit": "ns", "Float": 1,
        "LimitMode": 1,
        "LimitMaxWarning": 1000,  "LimitMinWarning": -1000,
        "LimitMaxError":   10000, "LimitMinError":   -10000
    },
    {
        "channel": "PTP Path Delay",
        "value": st.get("mean_path_delay_ns") or 0,
        "unit": "Custom", "CustomUnit": "ns", "Float": 1
    },
    {
        "channel": "NTP Status",
        "value": ntp_ok,
        "unit": "Custom", "Float": 1,
        "LimitMode": 1, "LimitMinWarning": 0.5, "LimitMinError": 1
    },
    {
        "channel": "NTP Offset",
        "value": round((ntp.get("system_offset_s") or 0) * 1000, 4),
        "unit": "Custom", "CustomUnit": "ms", "Float": 1,
        "LimitMode": 1,
        "LimitMaxWarning": 1, "LimitMinWarning": -1,
        "LimitMaxError":  10, "LimitMinError":  -10
    },
    {
        "channel": "NTP Stratum",
        "value": ntp.get("stratum") or 0,
        "unit": "Custom",
        "LimitMode": 1, "LimitMaxWarning": 5
    },
    {
        "channel": "NTP Update Age",
        "value": round(ntp.get("last_update_age_s") or 0),
        "unit": "TimeSeconds",
        "LimitMode": 1, "LimitMaxWarning": 600, "LimitMaxError": 1200
    },
    {
        "channel": "LTC Present",
        "value": 1 if ltc.get("present") else 0,
        "unit": "Custom", "CustomUnit": "bool"
    },
    {
        "channel": "Alarms Rolling",
        "value": roll.get("alarms_rolling") or 0,
        "unit": "Custom",
        "LimitMode": 1, "LimitMaxError": 0
    },
    {
        "channel": "PTP Losses Rolling",
        "value": roll.get("ptp_loss_rolling") or 0,
        "unit": "Custom",
        "LimitMode": 1, "LimitMaxWarning": 0, "LimitMaxError": 3
    },
    {
        "channel": "GM Changes Rolling",
        "value": roll.get("gm_changes_rolling") or 0,
        "unit": "Custom",
        "LimitMode": 1, "LimitMaxWarning": 1, "LimitMaxError": 5
    },
    {
        "channel": "NTP Flaps Rolling",
        "value": roll.get("ntp_flaps_rolling") or 0,
        "unit": "Custom"
    },
    {
        "channel": "LTC Losses Rolling",
        "value": roll.get("ltc_loss_rolling") or 0,
        "unit": "Custom"
    },
]

# Nur gültige Felder ausgeben (None-Werte ausblenden)
channels = [c for c in channels if c.get("value") is not None]
print(json.dumps({"prtg": {"result": channels}}))
```

**Verwendung als PRTG-Sensor:**
1. Script nach `%PRTG%\Custom Sensors\EXEXML\` kopieren
2. Neuen Sensor anlegen: **EXE/Script Advanced**
3. Script: `prtg_time_reference.py`
4. Parameter: `%host 8088`
5. Timeout: 10 s

**Typische Schwellwert-Empfehlungen je nach Umgebung:**

| Szenario | PTP Offset Warn | PTP Offset Alarm | NTP Offset Warn | Hinweis |
|----------|----------------|-----------------|-----------------|---------|
| RPi 4 (Software-TS) | ±10 µs | ±100 µs | ±1 ms | Software-TS: höhere Varianz normal |
| RPi CM4 (Hardware-TS) | ±1 µs | ±10 µs | ±1 ms | Direktverbindung zum GM |
| Broadcast-Netz (Switch) | ±5 µs | ±50 µs | ±1 ms | Latenz durch managed Switches |

---

## Analyse: Messdaten deuten und Fehler erkennen

Dieser Abschnitt beschreibt, wie die Messwerte des Time Reference Monitor zu interpretieren sind — von einzelnen Zahlenwerten bis hin zu typischen Fehlerbildern.

### A1 — PTP Offset interpretieren (`status.offset_ns`)

Der PTP-Offset ist der wichtigste Einzelwert: Er gibt an, wie weit die lokale Systemzeit vom Grandmaster abweicht.

| Bereich | Bewertung | Typische Ursache |
|---------|-----------|-----------------|
| 0…±500 ns | Exzellent | Hardware-Timestamps, direkter GM-Link (kein Switch) |
| ±500 ns…±5 µs | Gut | Managed Switch mit Transparent Clock oder Boundary Clock |
| ±5 µs…±50 µs | Akzeptabel | Software-Timestamps (RPi 4) oder mehrere Switch-Hops |
| > ±50 µs | Problematisch | Network-Congestion, falscher Timestamp-Modus, schlechter GM |

**Hinweis:** Die erreichbare Genauigkeit hängt stark vom eingesetzten Hardware-Typ ab. Ein Raspberry Pi CM5 mit Hardware-Timestamping erzielt unter optimalen Bedingungen < 500 ns; ein RPi 4 ohne Hardware-PTP liegt typischerweise im Bereich ±10–100 µs.

### A2 — Path Delay interpretieren (`status.mean_path_delay_ns`)

Der mittlere Laufzeitverzögerungswert (Round-Trip/2) zwischen TRM und Grandmaster:

| Verhalten | Bewertung | Mögliche Ursache |
|-----------|-----------|-----------------|
| Stabil (geringe Schwankung) | Gesund | Normalbetrieb |
| Plötzlicher Sprung | Untersuchen | Routing-Änderung, Trunk-Failover, Switch-Reboot |
| Langsam driftend | Beobachten | Temperaturbedingte Asymmetrie, Lastspitzen |

**Asymmetrie:** TRM misst immer Round-Trip/2. Asymmetrien im Netz (unterschiedliche Laufzeiten in Sende- und Empfangsrichtung) sind nicht direkt sichtbar, deuten sich aber an, wenn Δ(NTP−PTP) konstant einseitig ist (immer positiv oder immer negativ).

### A3 — GM Clock Class (`status.gm_clock_class`)

Die Clock Class gibt Auskunft über die Qualität und Rückverfolgbarkeit des Grandmasters:

| Clock Class | Bedeutung |
|-------------|-----------|
| 6 | GPS-gesperrt — höchste Güte, Stratum-1-äquivalent |
| 52 | Arbiträr — nicht auf eine externe Referenz rückverfolgbar |
| 135 | Holdover — GM im freien Lauf, GPS-Signal verloren |
| 140 | Default/unklar — schwaches Signal oder undefinierter Zustand |
| 187 | Degradierter GM — aktiv aber in degradiertem Zustand |

**Empfehlung:** In Broadcast-Produktionsumgebungen sollte die Clock Class dauerhaft 6 sein. Clock Class 135 (Holdover) bedeutet, dass der GM sein GPS-Signal verloren hat und auf dem internen Oszillator läuft — die Qualität nimmt mit der Zeit ab.

### A4 — Δ(NTP−PTP) deuten

Die Differenz zwischen NTP-Offset (chrony) und PTP-Offset zeigt, wie konsistent beide Zeitquellen sind:

| Bereich | Bewertung | Mögliche Ursache |
|---------|-----------|-----------------|
| ~0 ms | Sehr gut | PTP und NTP konsistent, chrony synchronisiert korrekt |
| ±1…±5 ms | Normal | Typische Streuung bei Internet-NTP-Quellen |
| > ±10 ms | Ungewöhnlich | Falscher NTP-Server, Netzprobleme, GM-Fehler |
| Konstant einseitig (immer +X ms) | Systematisch | Falscher UTC-Offset im GM, GPS-Antenne nicht synchronisiert |

### A5 — Δ(LTC−PTP) deuten

Die Differenz zwischen dekodiertem LTC-Timecode und PTP-Zeit (nach ALSA-Delay-Kompensation):

| Bereich | Bewertung | Mögliche Ursache |
|---------|-----------|-----------------|
| < ±5 ms | Gut | LTC und PTP konsistent, normales ALSA-Delay bereits kompensiert |
| ±5…±50 ms | Untersuchen | Falscher ALSA-Delay-Wert oder LTC-Generator-Problem |
| > ±100 ms | Problematisch | LTC-Generator auf falscher Zeitzone oder manuell gesetzt, Datum/TZ-Mismatch |
| ~ ±500 ms oder ±1000 ms | Klassischer Fehler | Frame-Slip oder UTC/Lokalzeit-Verwechslung |

**Halbe- und Ganzsekunden-Offset:** Ein Δ von genau ±500 ms deutet auf einen Frame-Slip hin (LTC-Generator hat einen Frame verloren oder gewonnen). Ein Δ von ±1000 ms oder einem Vielfachen davon ist ein starker Hinweis auf eine UTC/Lokalzeit-Verwechslung — der LTC-Generator sendet Lokalzeit statt UTC oder umgekehrt.

### A6 — NTP-Frequenzfehler (`ntp.frequency_ppm`)

Der Frequenzfehler des lokalen Quarzoszillators, gemessen und kompensiert von chrony:

| Bereich | Bewertung |
|---------|-----------|
| \|f\| < 5 ppm | Gut — stabiler Oszillator |
| 5…50 ppm | Akzeptabel — normaler Quarzoszillator |
| > 100 ppm | Uhr driftet stark — prüfen ob chrony noch reguliert oder NTP-Verbindung unterbrochen |

**Hintergrund:** Jeder Quarzoszillator hat eine inhärente Frequenzabweichung von typischerweise ±20–100 ppm. chrony lernt diesen Wert und kompensiert ihn kontinuierlich. Ein plötzlicher Sprung des Frequenzfehlers deutet auf einen Neustart von chrony oder eine deutliche Temperaturänderung hin.

### A7 — LTC-Audiopegel (`/api/ltc/level`, `dbfs_rms`)

Der RMS-Audiopegel des LTC-Eingangssignals in dBFS (Dezibel relativ zu Full Scale):

| Bereich | Bewertung |
|---------|-----------|
| −18…−6 dBFS | Optimaler Arbeitsbereich |
| < −30 dBFS | Zu leise — erhöhte Dekodierungsfehlerrate |
| > −3 dBFS | Zu laut — Clipping-Artefakte, mögliche Dekodierungsfehler |

**Spektrum:** LTC bei 25 fps liegt im Frequenzband ca. 600 Hz – 2,4 kHz. Das Spektrum-Tool (unter `/spectrum`) zeigt, ob das Signal in diesem Band konzentriert ist oder ob Störsignale (Netzbrumm, Rauschen) vorhanden sind.

### A8 — Typische Fehlerbilder

| Fehlerbild | Typische Events | Ursache | Massnahme |
|---|---|---|---|
| PTP fällt periodisch aus | PTP_LOST, PTP_OK im Wechsel | GM-Instabilität, Switch-Problem, Kabel | PTP Capture → Announce-Pakete untersuchen |
| GM wechselt unerwartet | GM_CHANGED | Zweiter GM im Netz, Priority-Konflikt | PTP Domain Scanner, tcpdump Announce-Pakete |
| NTP stale, PTP aktiv | NTP_STALE | NTP-Server nicht erreichbar, Firewall | Einstellungen → NTP-Server prüfen |
| LTC-Sprünge bei Betrieb | LTC_JUMP | LTC-Generator Frame-Slip, Timecode-Reset | LTC Raw Output beobachten, Pegel prüfen |
| LTC-Dekodierungsfehler | LTC_DECODE_ERROR | Zu leiser Pegel, Kabeldefekt | Spektrum-Analyse, Pegel auf −18…−6 dBFS |
| Δ(NTP−PTP) wächst langsam | — | chrony hat NTP verloren, Drift | NTP-Status prüfen, frequency_ppm beobachten |
| Δ(LTC−PTP) ≈ ±1000 ms | — | UTC/Lokalzeit-Verwechslung | LTC-Generator TZ-Setting prüfen |
| path_delay springt | — | Routing-Änderung im Switch | PTP Capture, Switch-Logs |
| GM clock_class = 135 | — | GPS-Signal verloren (Holdover) | GM-Hardware und GPS-Antenne prüfen |

### A9 — API-Abfragebeispiele (Shell / curl)

```bash
# Vollständiger Status-Snapshot
curl -s http://raspberrypi.local:8088/api/status | python3 -m json.tool

# Nur PTP-Offset (jq)
curl -s http://raspberrypi.local:8088/api/status | jq '.status.offset_ns'

# Nur Fehlerzähler (Rolling Window)
curl -s http://raspberrypi.local:8088/api/status | jq '.meta.summaries_rolling'

# LTC-Audiopegel
curl -s http://raspberrypi.local:8088/api/ltc/level

# Letzten 10 Events
curl -s http://raspberrypi.local:8088/api/status | jq '.events[:10]'

# Einfaches Health-Check-Script (exit 0 = OK, exit 1 = Alarm)
curl -sf http://raspberrypi.local:8088/api/status \
  | python3 -c "import sys,json; d=json.load(sys.stdin); \
    sys.exit(0 if d['status']['ptp_valid'] and d['ntp']['status']=='synced' else 1)"

# GM Clock Class überwachen
curl -s http://raspberrypi.local:8088/api/status | jq '.status.gm_clock_class'

# Δ(NTP-PTP) in ms berechnen
curl -s http://raspberrypi.local:8088/api/status | python3 -c "
import sys, json
d = json.load(sys.stdin)
off_ns = d['status'].get('offset_ns') or 0
ntp_off_s = d['ntp'].get('system_offset_s') or 0
print(f'Δ(NTP-PTP): {ntp_off_s*1000 - off_ns/1e6:.3f} ms')
"

# Kontinuierliches Monitoring (alle 5 s)
watch -n5 "curl -s http://raspberrypi.local:8088/api/status | jq '{ptp_offset_ns:.status.offset_ns, ntp_status:.ntp.status, ltc_present:.ltc.present, alarms:.meta.summaries_rolling.alarms_rolling}'"
```

### A10 — PRTG: Erweiterte Konfiguration

**Empfohlene Schwellwerte je nach Umgebung:**

| Umgebung | Beschreibung | PTP Offset Warn | PTP Offset Alarm |
|----------|-------------|----------------|-----------------|
| Direktlink zu GPS-GM (HW-TS) | Kein Switch, CM4/CM5 | ±200 ns | ±1 µs |
| 1 Managed Switch (BC/TC) | CM4/CM5, HW-TS | ±2 µs | ±10 µs |
| Mehrstufige Switch-Topologie | CM4/CM5 | ±10 µs | ±50 µs |
| Software-Timestamps (RPi 4) | Kein HW-PTP | ±20 µs | ±100 µs |

**PRTG HTTP Push Data Sensor — Bash-Script:**

```bash
#!/bin/bash
# prtg_push.sh – push TRM data to PRTG HTTP Push Data Sensor
TRM_HOST="raspberrypi.local:8088"
PRTG_PUSH_URL="http://prtg.example.com/api/push.htm?psn=TOKEN&content="

d=$(curl -sf "http://$TRM_HOST/api/status") || { echo "API unreachable"; exit 1; }

off_ns=$(echo "$d" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['status'].get('offset_ns') or 0)")
ntp_ok=$(echo "$d" | python3 -c "import sys,json; d=json.load(sys.stdin); print(1 if d['ntp']['status']=='synced' else 0)")

json="{\"prtg\":{\"result\":[{\"channel\":\"PTP Offset ns\",\"value\":$off_ns},{\"channel\":\"NTP Synced\",\"value\":$ntp_ok}]}}"
curl -sf "${PRTG_PUSH_URL}$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1]))" "$json")"
```

Das Script kann per Cron (z.B. alle 60 s) oder als systemd-Timer ausgeführt werden und schickt PTP-Offset und NTP-Status direkt in einen PRTG HTTP Push Data Sensor — ohne PRTG-Agent auf dem RPi.

---

### A11 — PTP-Capture und Wireshark-Analyse

#### Capture starten und PCAP herunterladen

Im TRM-Dashboard auf **«PTP Capture»** klicken (oder direkt `/tcpdump` aufrufen). Das Live-Terminal zeigt PTP-Pakete farblich hervorgehoben in Echtzeit. Sobald ausreichend Daten gesammelt sind (empfohlen: mind. 30–60 s im eingeschwungenen Betrieb), den **«Download PCAP»**-Button klicken.

Die PCAP-Datei enthält:
- UDP-Port 319 (Event Messages: Sync, Delay_Req, Pdelay_Req/Resp)
- UDP-Port 320 (General Messages: Announce, Follow_Up, Management)
- EtherType 0x88F7 (Layer-2 PTP, falls im Netz vorhanden)

#### Wireshark: Öffnen und filtern

```
# Nur PTP-Traffic anzeigen
ptp2

# Nur Sync-Nachrichten (messageType == 0)
ptp2 && ptp.v2.messagetype == 0x0

# Nur Announce-Nachrichten (Grandmaster-Erkennung)
ptp2 && ptp.v2.messagetype == 0xb

# PTP auf bestimmter Domain
ptp2 && ptp.v2.domain == 0

# Nur von bestimmter Clock-ID
ptp2 && ptp.v2.clockidentity == ec:46:70:ff:fe:00:11:22

# Path-Delay-Nachrichten
ptp2 && (ptp.v2.messagetype == 0x2 || ptp.v2.messagetype == 0x3)
```

**Nützliche Wireshark-Spalten** (rechtsklick auf Spaltenheader → «Column Preferences»):

| Spalte | Feldname |
|--------|---------|
| Relative Time | `frame.time_relative` |
| Message Type | `ptp.v2.messagetype` |
| Sequence ID | `ptp.v2.sequenceid` |
| Domain | `ptp.v2.domain` |
| Clock ID | `ptp.v2.clockidentity` |
| Correction Field (ns) | `ptp.v2.correctionfield` |

**Statistics → IO Graph** zeigt Paketrate im Zeitverlauf — Lücken deuten auf Netzwerkprobleme oder GM-Ausfall hin.

**Statistics → Expert Information** listet alle Retransmissions, Resets und Anomalien — bei PTP besonders auf «Out-of-Order» und «Duplicate» achten.

#### tshark: Kommandozeilen-Analyse

```bash
# Alle PTP-Nachrichten auflisten (Typ, Seq-ID, Timestamp)
tshark -r capture.pcap -Y ptp2 \
  -T fields -e frame.time_epoch -e ptp.v2.messagetype -e ptp.v2.sequenceid \
  -E separator=, -E header=y

# Grandmaster-Identität aller Announce-Nachrichten
tshark -r capture.pcap -Y "ptp2 && ptp.v2.messagetype==0xb" \
  -T fields -e frame.time_epoch -e ptp.v2.mm.grandmasteridentity \
  -E header=y | sort -k2 | uniq -c -f1

# Sync-Intervall-Jitter: Zeitdifferenzen zwischen aufeinanderfolgenden Sync-Paketen
tshark -r capture.pcap -Y "ptp2 && ptp.v2.messagetype==0x0" \
  -T fields -e frame.time_epoch | awk 'prev{printf "%.6f\n",$1-prev} {prev=$1}'

# Domains im Capture zählen
tshark -r capture.pcap -Y ptp2 -T fields -e ptp.v2.domain | sort | uniq -c

# Two-Step-Flag prüfen (Follow_Up nötig → 1, One-Step → 0)
tshark -r capture.pcap -Y "ptp2 && ptp.v2.messagetype==0x0" \
  -T fields -e ptp.v2.flags.twostep | sort | uniq -c
```

#### Python/Scapy: Sync-Jitter-Berechnung

```python
#!/usr/bin/env python3
"""ptp_sync_jitter.py — Sync-Intervall-Jitter aus PCAP berechnen"""
from scapy.all import rdpcap, PTP
import statistics, sys

pkts = rdpcap(sys.argv[1])
sync_times = [float(p.time) for p in pkts
              if p.haslayer(PTP) and p[PTP].messageType == 0]

if len(sync_times) < 2:
    print("Zu wenige Sync-Pakete"); sys.exit(1)

intervals = [sync_times[i+1] - sync_times[i] for i in range(len(sync_times)-1)]
intervals_ms = [x * 1000 for x in intervals]

print(f"Sync-Pakete:       {len(sync_times)}")
print(f"Intervall Mittel:  {statistics.mean(intervals_ms):.3f} ms")
print(f"Intervall Median:  {statistics.median(intervals_ms):.3f} ms")
print(f"Std-Abw. (Jitter): {statistics.stdev(intervals_ms):.3f} ms")
print(f"Min / Max:         {min(intervals_ms):.3f} / {max(intervals_ms):.3f} ms")
```

```bash
pip install scapy
python3 ptp_sync_jitter.py capture.pcap
```

**Interpretation:** Jitter > 0,5 ms bei IEEE 1588-2008 (1 s Intervall) deutet auf Switch-Überlast oder fehlendes TC/BC hin. Bei Broadcast-Infrastruktur mit BC: Jitter typisch < 50 µs.

---

### A12 — LTC-Signalanalyse mit externen Werkzeugen

#### WAV-Datei herunterladen

Im TRM-Dashboard **«Spectrum…»** öffnen, Dauer wählen (5–60 s), **«Generate»** klicken, dann **«Download WAV»**. Die WAV-Datei enthält die Rohaudiodaten der LTC-Aufnahme (48 kHz, Mono, 16 bit oder je nach `arecord`-Konfiguration).

#### Audacity: Visuelle Analyse

1. **Datei → Öffnen** → WAV importieren
2. **Ansicht → Zoom In** (Ctrl+1) bis einzelne Bits sichtbar sind — LTC erscheint als Bi-Phase-Mark-Code mit typisch 2400 Nulldurchgängen/s bei 25 fps
3. **Clipping prüfen:** Waveform-Anzeige → rote Linien am oberen/unteren Rand = Übersteuerung → LTC-Decoder-Fehler wahrscheinlich
4. **Analysieren → Plot Spectrum:** 
   - Algorithmus: Welch, Fenstergrösse 4096
   - LTC bei 25 fps hat Energie zwischen 800 Hz und 2400 Hz (Grundfrequenz = fps × 2 × Bitrate/fps)
   - Peak bei ~1200 Hz = typisches LTC-Spektrum bei 25 fps
5. **Analysieren → Stille finden:** Dropouts werden als Stille-Segmente erkannt
6. **RMS messen:** Spur markieren → Analysieren → Stärke-Statistiken → RMS-Wert (Ziel: −20 bis −6 dBFS)

#### sox: Kommandozeilenanalyse

```bash
# Grundlegende Statistiken (RMS, Peak, Clipping)
sox ltc_recording.wav -n stat 2>&1

# Spektrogramm als PNG (X=Zeit, Y=Frequenz, Farbe=Pegel)
sox ltc_recording.wav -n spectrogram -o ltc_spectrogram.png

# Bandpassfilter auf LTC-Bereich (800–2400 Hz) und Statistik
sox ltc_recording.wav filtered.wav sinc 800-2400
sox filtered.wav -n stat 2>&1

# In Segmente aufteilen (hier: 5-Sekunden-Segmente)
sox ltc_recording.wav segment_%03d.wav trim 0 5 : newfile : restart

# Stille (Dropouts) erkennen: Pause länger als 100 ms unter −40 dBFS
sox ltc_recording.wav -n silence 1 0.1 -40d 1 0.1 -40d stat 2>&1

# Frequenzanalyse via FFT ausgeben
sox ltc_recording.wav -n stat -freq 2>&1 | head -40
```

#### ltcdump: LTC aus WAV dekodieren

```bash
# ltcdump installieren (Debian/Ubuntu/Raspberry Pi OS)
sudo apt-get install ltcsmpte

# WAV direkt dekodieren (gibt Timecodes + User Bits aus)
ltcdump ltc_recording.wav

# Mit expliziter Framerate
ltcdump -f 25 ltc_recording.wav

# Nur Frames mit Datum (User Bits) ausgeben
ltcdump ltc_recording.wav | grep -E "^[0-9]{4}-"
```

#### ffmpeg: Konvertierung und Vorverarbeitung

```bash
# WAV auf Mono reduzieren (falls Stereo-Aufnahme)
ffmpeg -i ltc_stereo.wav -ac 1 ltc_mono.wav

# Resample auf 48000 Hz (ltcdump-kompatibel)
ffmpeg -i ltc_input.wav -ar 48000 ltc_48k.wav

# Aus Audio-Interface direkt aufnehmen (alternativ zu TRM-Spektrum)
ffmpeg -f alsa -i hw:2,0 -t 30 -ar 48000 -ac 1 ltc_30s.wav
```

#### Python (numpy/scipy): RMS, FFT und LTC-Band-SNR

```python
#!/usr/bin/env python3
"""ltc_analyse.py — RMS, Peak-Frequenz und LTC-Band-SNR aus WAV"""
import sys, numpy as np, scipy.io.wavfile as wav, scipy.signal as sig

rate, data = wav.read(sys.argv[1])
if data.ndim > 1:
    data = data[:, 0]          # Mono: ersten Kanal nehmen
data = data.astype(np.float64) / np.iinfo(data.dtype).max

# RMS in dBFS
rms = np.sqrt(np.mean(data**2))
rms_dbfs = 20 * np.log10(rms) if rms > 0 else -np.inf
peak_dbfs = 20 * np.log10(np.max(np.abs(data))) if np.max(np.abs(data)) > 0 else -np.inf
print(f"RMS:        {rms_dbfs:.1f} dBFS")
print(f"Peak:       {peak_dbfs:.1f} dBFS")
print(f"Clipping:   {'JA' if peak_dbfs >= -0.1 else 'nein'}")

# FFT: Peak-Frequenz im LTC-Band (800–2400 Hz)
freqs, psd = sig.welch(data, rate, nperseg=4096)
ltc_band = (freqs >= 800) & (freqs <= 2400)
peak_freq = freqs[ltc_band][np.argmax(psd[ltc_band])]
print(f"Peak-Freq:  {peak_freq:.0f} Hz (LTC-Band 800–2400 Hz)")

# SNR: LTC-Band vs. Rest
band_power = np.sum(psd[ltc_band])
noise_power = np.sum(psd[~ltc_band & (freqs > 20)])
snr = 10 * np.log10(band_power / noise_power) if noise_power > 0 else np.inf
print(f"Band-SNR:   {snr:.1f} dB")
print(f"Samplerate: {rate} Hz, Samples: {len(data)}, Dauer: {len(data)/rate:.1f} s")
```

```bash
pip install numpy scipy
python3 ltc_analyse.py ltc_recording.wav
```

**Interpretation:**

| Messwert | Gut | Warnung | Problem |
|----------|-----|---------|---------|
| RMS | −20 bis −6 dBFS | −30 bis −20 dBFS | < −30 oder > −3 dBFS |
| Peak | < −3 dBFS | −3 bis −1 dBFS | ≥ −1 dBFS (Clipping) |
| Band-SNR | > 20 dB | 10–20 dB | < 10 dB |
| Peak-Freq | nahe fps × 96 Hz | ±200 Hz Abweichung | kein klarer Peak |

---

### A13 — KPI-Referenz für Dauerbetrieb

Die folgende Tabelle listet alle empfohlenen KPIs für ein automatisiertes Monitoring (PRTG, Zabbix, Grafana) mit Berechnungsformel, API-Quelle und Schwellwerten.

| KPI | Formel / Quelle | API-Feld | Gut | Warn | Alarm |
|-----|----------------|----------|-----|------|-------|
| **PTP Offset** | Absolutwert Offset zu GM | `status.offset_ns` | < 1 µs | 1–10 µs | > 10 µs |
| **PTP Path Delay** | Mittlere Laufzeit PTP-Pakete | `status.mean_path_delay_ns` | < 10 µs | 10–100 µs | > 100 µs |
| **PTP Verfügbarkeit** | % Zeit mit `status = "locked"` | `status.status == "locked"` | > 99,9 % | 99–99,9 % | < 99 % |
| **GM-Stabilität** | Anzahl GM-Wechsel / Stunde | `meta.summaries_rolling.gm_changes_rolling` | 0 | 1–2 | ≥ 3 |
| **GM Clock-Klasse** | Klasse des Grandmaster | `status.clock_class` | 6 (GPS-locked) | 7–52 | ≥ 135 |
| **NTP Offset** | Systemoffset zu NTP-Server | `ntp.system_offset_s × 1000` ms | < 5 ms | 5–50 ms | > 50 ms |
| **NTP Sync-Status** | `status == "synced"` | `ntp.status` | synced | — | not_synced / stale |
| **NTP Frequency** | Frequenzfehler der Systemuhr | `ntp.frequency_ppm` | < 5 ppm | 5–50 ppm | > 50 ppm |
| **LTC Präsenz** | LTC dekodierbar | `ltc.present` | true | — | false |
| **LTC Dropouts / h** | Dropout-Events im Rollfenster | `meta.summaries_rolling.ltc_dropouts_rolling` | 0 | 1–5 | > 5 |
| **LTC Jump-Rate / h** | Timecode-Sprünge > Toleranz | `meta.summaries_rolling.ltc_jumps_rolling` | 0 | 1–3 | > 3 |
| **LTC Audio Level** | RMS-Pegel des LTC-Signals | `ltc.level_dbfs` | −20 bis −6 | −30 bis −20 | < −30 oder > −3 |
| **Δ(NTP − PTP)** | NTP-Systemoffset minus PTP-Offset | `meta.delta_ntp_ptp_ms` | < 5 ms | 5–20 ms | > 20 ms |
| **Δ(LTC − PTP)** | LTC-Timecode minus PTP-Sekunde | `meta.delta_ltc_ptp_ms` | < 100 ms | 100–500 ms | > 500 ms |
| **Alarms Rolling** | Alarme im konfigurierten Zeitfenster | `meta.summaries_rolling.alarms_rolling` | 0 | 1–5 | > 5 |
| **Error Events / h** | Alle Fehlerereignisse | `meta.summaries_rolling.errors_rolling` | 0 | 1–10 | > 10 |

**Hinweise zur Berechnung in PRTG:**

- **Verfügbarkeit:** Per Custom HTTP Sensor + Script über mehrere Intervalle mitteln; alternativ PRTG Uptime-Sensor auf den TRM-Dienst.
- **GM-Stabilität:** `gm_changes_rolling` zählt Wechsel im konfigurierten Fenster (`--gm-window-s`, Standard 86400 s = 1 Tag). Schwellwert auf > 0 setzen für sofortige Alarmierung.
- **Δ-Werte:** Nicht immer direkt im API vorhanden — können client-seitig aus `offset_ns` (PTP) und `system_offset_s` (NTP) berechnet werden.
- **LTC Audio Level:** Wird nur aktualisiert, wenn LTC-Decoder läuft (`ltc.enabled == true`). Bei deaktiviertem LTC ignorieren.

**Beispiel: PRTG-Script mit allen KPIs**

```bash
#!/bin/bash
# prtg_full.sh — alle TRM-KPIs als PRTG HTTP Push Data
TRM_HOST="raspberrypi.local:8088"
PRTG_URL="http://prtg.example.com/api/push.htm?psn=TOKEN&content="

d=$(curl -sf "http://$TRM_HOST/api/status") || { echo "API unreachable"; exit 1; }
P() { echo "$d" | python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }

off_ns=$(P   "abs(d['status'].get('offset_ns') or 0)")
path_ns=$(P  "d['status'].get('mean_path_delay_ns') or 0")
locked=$(P   "1 if d['status'].get('status')=='locked' else 0")
gm_chg=$(P   "d['meta']['summaries_rolling'].get('gm_changes_rolling',0)")
clk_cls=$(P  "d['status'].get('clock_class') or 255")
ntp_ok=$(P   "1 if d['ntp'].get('status')=='synced' else 0")
ntp_ms=$(P   "round(abs((d['ntp'].get('system_offset_s') or 0)*1000),3)")
ntp_ppm=$(P  "abs(d['ntp'].get('frequency_ppm') or 0)")
ltc_ok=$(P   "1 if d['ltc'].get('present') else 0")
ltc_db=$(P   "d['ltc'].get('level_dbfs') or -99")
alarms=$(P   "d['meta']['summaries_rolling'].get('alarms_rolling',0)")

json="{\"prtg\":{\"result\":["
json+=" {\"channel\":\"PTP Offset ns\",\"value\":$off_ns},"
json+=" {\"channel\":\"PTP Path Delay ns\",\"value\":$path_ns},"
json+=" {\"channel\":\"PTP Locked\",\"value\":$locked},"
json+=" {\"channel\":\"GM Changes Rolling\",\"value\":$gm_chg},"
json+=" {\"channel\":\"GM Clock Class\",\"value\":$clk_cls},"
json+=" {\"channel\":\"NTP Synced\",\"value\":$ntp_ok},"
json+=" {\"channel\":\"NTP Offset ms\",\"value\":$ntp_ms},"
json+=" {\"channel\":\"NTP Freq Error ppm\",\"value\":$ntp_ppm},"
json+=" {\"channel\":\"LTC Present\",\"value\":$ltc_ok},"
json+=" {\"channel\":\"LTC Level dBFS\",\"value\":$ltc_db},"
json+=" {\"channel\":\"Alarms Rolling\",\"value\":$alarms}"
json+="]}}"

enc=$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1]))" "$json")
curl -sf "${PRTG_URL}${enc}" && echo "OK" || echo "Push fehlgeschlagen"
```

---

## Systemvergleich: TRM vs. professionelle Messgeräte

Dieser Abschnitt positioniert den Time Reference Monitor ehrlich gegenüber professionellen Broadcast-Messgeräten wie Phabrix Qx/SxE, Tektronix SPG8000A/TSG200, Leader LV5600, Gennum/Semtech-basierte Timing-Analyzer und Meinberg LANTIME.

### B1 — Was professionelle Geräte besser können

| Merkmal | Profi-Gerät (Phabrix/Tektronix) | TRM (Raspberry Pi) |
|---------|--------------------------------|-------------------|
| Timestamping-Genauigkeit | < 1 ns (dedizierte Hardware, FPGA) | 5–15 ns (CM5 HW-TS) / 10–100 µs (RPi4 SW-TS) |
| PTP-Protokoll-Tiefenanalyse | Sync-Jitter, Follow_Up-Differenz, Two-Step-Analyse, TC-Kompensation | Offset und Path-Delay via pmc |
| SDI/Video-Analyse | H-Phase, SC/H, Black Burst, Tri-Level Sync, AES3, MADI | Nicht vorhanden (reine IT-Schicht) |
| Mehrkanal / parallele Interfaces | Mehrere simultane PTP-Domains, Redundanzpfade | Eine PTP-Domain, ein Interface |
| Kalibrierung | NIST-rückverfolgbar, Kalibrier-Zertifikat, normkonform | Kein Kalibrier-Zertifikat |
| Formfaktor | 19"-Rackmount, 1–2 HE, lüfterlos oder mit Lüfter | Raspberry Pi + Tascam USB, ~170 g |
| Anschaffungskosten | CHF 20'000–80'000+ | CHF 150–400 (RPi + Tascam) |
| Laufende Kosten | Wartungsvertrag, Kalibrierung (CHF 500–2000/Jahr) | Keine |
| Einrichtungsaufwand | Hoch (IT-Integration, SNMP-Config) | Moderat (setup.sh, ~30 min) |
| Support | Herstellersupport, SLA möglich | Community / self-service |

### B2 — Was TRM besser kann oder einzigartig ist

- **Drei Quellen gleichzeitig und korreliert:** Phabrix und Tektronix sind primär PTP/SDI-orientiert. TRM überwacht PTP, NTP und LTC gleichzeitig und berechnet Delta-Werte zwischen allen drei — ein direkter Systemvergleich in einer Ansicht ist mit Profi-Geräten ohne separate Tools nicht ohne Weiteres möglich.
- **24/7-Hintergrundmonitoring:** Profi-Geräte werden meist manuell am Messplatz bedient. TRM läuft autonom, sendet Alarme über PRTG/API, protokolliert Ereignisse mit Timestamp und erstellt Rolling-Counter für Trend-Erkennung — ohne Benutzereingriff.
- **Offene REST-API:** Vollständiger Zugriff auf alle Messwerte via JSON, scriptbar, integrierbar in eigene Dashboards, Grafana, PRTG, Zabbix — ohne proprietäre Protokolle oder Lizenzkosten.
- **Anpassbarkeit:** GPLv3 Quellcode, vollständig anpassbar. Neue Sensoren, andere Schwellwerte, eigene Auswertungen — kein Hersteller-Lock-in.
- **LTC-Pegel und Spektrum:** Integrierter dBFS-Pegelmesser und on-demand FFT-Spektrogramm für das LTC-Audiosignal — eine Funktion, die in PTP-Profi-Geräten typischerweise fehlt.
- **Lehrwert und Transparenz:** Alle Berechnungen sind im offenen Python-Code nachvollziehbar. Ideal für Ausbildung und als Referenz für eigene Implementierungen.
- **Günstiger Redundanzeinsatz:** Für CHF 400 kann ein TRM pro Studio oder Rack installiert werden — dezentrales Monitoring ohne Kostenexplosion. Ein Phabrix Qx pro Standort wäre wirtschaftlich nicht vertretbar.

### B3 — Empfohlene Kombination

TRM und professionelle Messgeräte schliessen sich nicht aus — sie ergänzen sich. Der Time Reference Monitor eignet sich ideal als **permanentes Hintergrundmonitoring-System**: Er läuft rund um die Uhr, erkennt Anomalien frühzeitig, protokolliert Ereignisse mit Timestamp und löst Alarme aus, bevor ein Problem eskaliert. Wenn TRM ein Problem meldet — etwa einen wiederholten GM-Wechsel, einen ansteigenden PTP-Offset-Trend oder ein periodisches LTC-Dropout — kommt das Profi-Gerät ins Spiel: Phabrix Qx oder Tektronix SPG8000A liefern dann die forensische Tiefenanalyse mit Sub-Nanosekunden-Auflösung, Two-Step-Differenzanalyse und SDI-Videodiagnose. TRM ist das **Frühwarnsystem**, das Probleme auffängt; Phabrix/Tektronix erledigen die Ursachenforschung.

### B4 — Bekannte Grenzen von TRM

- **Software-Timestamps (RPi 4):** ±10–100 µs Genauigkeit, abhängig von Systemlast — nicht geeignet für Nanosekunden-genaue Messungen.
- **pmc-basierte Messung:** Poll-basiert (500 ms), nicht kontinuierlich wie dediziertes Hardware-Timestamping. Kurze Offset-Spitzen zwischen zwei Polls sind unsichtbar.
- **Kein SDI/HD-SDI-Interface:** TRM sieht nur die IT-Netzwerkschicht (PTP/NTP) und das LTC-Audiosignal. SDI-Videosignale, Black Burst, H-Phase sind nicht messbar.
- **Kein Kalibrier-Zertifikat:** TRM ist nicht für messtechnisch rückverfolgbare Dokumentation geeignet (keine NIST-Rückverfolgbarkeit, kein ISO-17025-Kalibrierschein).
- **Ein Interface, eine Domain gleichzeitig:** Kein Multi-Domain-Simultanvergleich; kein redundantes Pfad-Monitoring.
- **Keine aktive PTP-Rolle:** TRM ist ein reiner Slave/Observer. Es kann nicht als Grandmaster oder Boundary Clock für Testzwecke konfiguriert werden.

---

## ALSA-Konfiguration (LTC)

Die Datei `rpi/alsa/asound.conf` definiert zwei ALSA-Geräte:

| ALSA-Gerät | Typ | Verwendung |
|-----------|-----|-----------|
| `dsnoop_ltc` | dsnoop (shared capture) | Multiplexing: mehrere Prozesse lesen gleichzeitig vom Interface |
| `ltc_left_mono` | plug (mono, Kanal 0 links) | `alsaltc` + `ltc_level.py`: konvertiert Hardware-Format → S16_LE mono |

**Wichtig:** `alsaltc` muss das Gerät `ltc_left_mono` verwenden, **nicht** `dsnoop_ltc` direkt. Der `plug`-Typ von `ltc_left_mono` übernimmt automatisch Format- und Kanalkonvertierung. Das Hardware-Format (S24_3LE oder S32_LE) wird in `asound.conf` **nicht** fest vorgegeben — ALSA auto-negotiiert es. Damit wird der Fehler `Slave PCM not usable / no configurations available` vermieden.

Das Interface ist auch als **ALSA-Standardgerät** gesetzt (`defaults.pcm.card US2x2HR`), sodass `arecord` ohne `-D` automatisch den US-2x2HR verwendet.

**Hardware-Konfiguration (Tascam US-2x2HR):**

`/etc/asound.conf` verwendet den stabilen Kartennamen `hw:US2x2HR,0` (statt des fragilen Index `hw:3,0`):
```
pcm.dsnoop_ltc {
    slave {
        pcm "hw:US2x2HR,0"  # stabiler Name, überlebt USB-Neuenumeration
        rate 48000
        channels 2
        # format: nicht gesetzt → ALSA auto-negotiiert (S24_3LE oder S32_LE)
    }
}
```

**Anderes Interface:** Kurzname aus `arecord -l` ablesen (Spalte `card X: ShortName`) und in `/etc/asound.conf` eintragen:
```bash
arecord -l
# → card 3: US2x2HR [US-2x2HR], device 0: …
sudo nano /etc/asound.conf   # pcm "hw:US2x2HR,0" und card US2x2HR anpassen
```

**LTC-Kabel:** am linken Eingang (Input 1) anschliessen — der linke Kanal (Kanal 0) wird dekodiert. Für rechten Kanal: Kabel auf rechten Eingang oder `route_policy` in `ltc_left_mono` anpassen.

**ALSA-Diagnose bei Problemen:**
```bash
# Welche Formate unterstützt das Interface nativ?
arecord --dump-hw-params -D hw:US2x2HR,0 /dev/null 2>&1 | grep -E "^FORMAT|^ACCESS|^CHANNELS|^RATE"

# dsnoop testen (auto-Format):
arecord -D dsnoop_ltc -r 48000 -c 2 -d 2 /tmp/test_stereo.wav

# Mono-Plug testen (was alsaltc sieht, S16_LE via plug):
arecord -D ltc_left_mono -r 48000 -f S16_LE -c 1 -d 2 /tmp/test_mono.wav

# alsaltc direkt testen:
/usr/local/bin/alsaltc -d ltc_left_mono -r 48000 -c 1 -f 25 --dropout-ms 800 --format S16_LE
```

---

## LTC-Decoder (alsaltc)

`alsaltc` liest ALSA-Audio und dekodiert LTC über libltc.

```bash
# Korrekte Verwendung: ltc_left_mono (plug übernimmt Format-/Kanalkonvertierung)
alsaltc -d ltc_left_mono -r 48000 -c 1 -f 25 --dropout-ms 800 --format S16_LE
# Ausgabe: 10:00:12:08
#          10:00:12:09
#          NO_LTC          ← bei Signalausfall
```

Optionen:

| Option | Beschreibung | Standard |
|--------|-------------|---------|
| `-d DEVICE` | ALSA-Capture-Gerät | `hw:0,0` |
| `-r RATE` | Sample-Rate | `48000` |
| `-c CHANNELS` | Kanäle (ALSA) | `1` |
| `-f FPS` | Erwartete Framerate | `25` |
| `--channel N` | Kanal dekodieren (0=links, 1=rechts) | `0` |
| `--dropout-ms MS` | Timeout für NO_LTC-Ausgabe | `0` (deaktiviert) |
| `--format FMT` | Sample-Format (S16_LE, S32_LE) | `S16_LE` |

Kompilieren auf dem Pi:
```bash
cd alsaltc-v02
make
sudo make install   # → /usr/local/bin/alsaltc
```

---

## Datenbankretention

Events werden in SQLite gespeichert (`ptp_monitor.sqlite`).
Standardmäßig werden die letzten 5000 Events behalten.
Im Dauerbetrieb empfohlen: `--db /var/lib/time-reference-monitor/events.sqlite`
(kein Schreiben ins Projektverzeichnis, SD-Karte schonen).

Spektrum-Bilder landen in `/dev/shm` (RAM), nie auf der SD-Karte.

---

## CLI-Referenz (Kurzform)

```
run.py [--source mock|real] [--iface IFACE] [--domain N] [--poll S]
       [--http] [--http-host HOST] [--http-port PORT]
       [--ui-refresh-ms MS] [--ui-api-poll-ms MS] [--stale-threshold-ms MS]
       [--ltc] [--ltc-device DEV] [--ltc-fps FPS] [--ltc-cmd CMD]
       [--ltc-dropout-timeout-ms MS] [--ltc-jump-tolerance-frames N]
       [--db PATH] [--db-max-events N]
       [--startup-grace-s S] [--error-window-s S] [--gm-window-s S]
       [--trace]
```

Vollständige Beschreibung: `Time_Reference_Monitor_Anleitung_DE.txt`

---

*Markus Gerber &lt;dev@npn.ch&gt;*

## License

This project is licensed under the GNU General Public License v3.0 (GPL-3.0-only).
See the [LICENSE](LICENSE) file for the full license text.

## Disclaimer

This software was created privately by Markus Gerber in personal time and as an independent side project.

It is not a commissioned work and was not developed as part of an employer-assigned deliverable.

The software is tested and used within a professional environment for training, evaluation, and monitoring purposes. Such use does not by itself change the private origin of the project.

All rights to this repository and its source code remain with the author, unless explicitly agreed otherwise in writing.
---

