# PLC Datenlogger

🇬🇧 English · 🇩🇪 [Deutsch](README.de.md)

[![Release](https://img.shields.io/github/v/release/franzhefekranz/PLC_Logger)](https://github.com/franzhefekranz/PLC_Logger/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/franzhefekranz/PLC_Logger/total)](https://github.com/franzhefekranz/PLC_Logger/releases)
[![Tests](https://github.com/franzhefekranz/PLC_Logger/actions/workflows/tests.yml/badge.svg)](https://github.com/franzhefekranz/PLC_Logger/actions/workflows/tests.yml)
[![License: LGPL v3](https://img.shields.io/badge/license-LGPL--3.0--or--later-blue)](LICENSE)

**Free data logger for PLCs of many manufacturers – Siemens S7 / TIA, Allen-Bradley, Beckhoff, Modbus, OPC UA,
Mitsubishi, Omron and more.** Reads variables cyclically, records them to CSV and/or a database and shows them as live
trend charts – on the desktop, in the browser, or headless on a Raspberry Pi. Controllers of different manufacturers
can be mixed in **one** recording.

![Demo mode: live trends with trigger marks, then offline with rulers](doc/images/en/demo.gif)

## Highlights

* **15 built-in drivers** (including MQTT), more as a single Python file (see below).
* **Recording** to CSV (millisecond timestamps, size limit with ZIP archive) and/or **SQLite, MariaDB/MySQL, PostgreSQL/TimescaleDB, QuestDB,
  InfluxDB 3, VictoriaMetrics, Prometheus** – with a ready-made **Grafana** dashboard export.
* **Live trends** with zoom, rulers, value table, bar graphs, Bool signals, several pages and charts.
* **Triggers and event log**: alarms/warnings with acknowledgement, notes, marks on the time axis,
  **notifications** by e-mail, Teams, Slack, webhook, ntfy push or Telegram.
* **Recording by trigger** with pre- and post-trigger (like an oscilloscope).
* **Analysis**: XY chart, FFT, **PID controller tuning** from recorded step responses, formulas (computed variables).
* **PDF reports** per shift, day, week or month.
* **Web server** (HTTPS, users with read/write rights): full analysis in the browser on PC, tablet and phone,
  process view, CSV/Excel export.
* **Client mode**: a second logger (or the browser) shows the recording of a headless logger – no own configuration.
* **OPC UA server**: provides the recorded values to SCADA/HMI systems.
* **MQTT**: sends the values to a broker (Home Assistant discovery, Node-RED, IoT platforms) and records values from
  a broker (driver `mqtt`, also JSON messages).
* **IO check for commissioning**: signal list, matrix, swapped wires, analog test points, protocol – also on the phone.
* **Raspberry Pi**: headless service, touchscreen panel for network, Wi-Fi, time (from the PLC), display dimming.
* **Demo mode** without a PLC, English and German user interface.

<p align="center">
  <img src="doc/images/raspberry_pi.jpg" width="70%" alt="Headless logger on a Raspberry Pi 4 with touchscreen panel">
  <br><sub>Headless on a Raspberry Pi 4 with a touchscreen: network, Wi-Fi, time, logger service and web address
  at a glance</sub>
</p>
<p align="center">
  <img src="doc/images/en/web_tablet.png" width="49%" alt="Web client in the browser">
  <img src="doc/images/en/iocheck_matrix.png" width="49%" alt="IO check matrix">
</p>
<p align="center">
  <img src="doc/images/en/pid_optimierung.png" width="49%" alt="PID controller tuning">
  <img src="doc/images/en/grafana_dashboard.png" width="49%" alt="Grafana dashboard">
</p>

## Supported controllers

| Driver | Controllers / protocol | Tested |
|---|---|---|
| `s7` | Siemens S7-300/400/1200/1500, PUT/GET (python-snap7) | ✅ real PLC · 🧪 PLCSIM via NetToPLCsim · CI: snap7 server |
| `tia` | Siemens S7-1200/1500 **symbolic**, also optimized blocks, without PUT/GET (s7commplus) | ✅ real S7-1516-3 PN/DP and S7-1511F-1 PN (optimized DBs), FW 2.9 (user reports) · 🧪 S7-PLCSIM Advanced (Windows) · CI: s7commplus emulator |
| `logo` | Siemens LOGO! 0BA7/0BA8 (python-snap7) | ✅ real LOGO! 8.4: digital inputs and AI1 (feedback) |
| `s5as511` | Siemens S5 via the PG interface (AS511) | ⬜ untested |
| `clx` | Allen-Bradley ControlLogix, CompactLogix, Micro800 (libplctag, pycomm3) | ✅ real PLC (Windows, Linux, Raspberry Pi, macOS) |
| `pccc` | Allen-Bradley MicroLogix 1100/1400, SLC 500 (pycomm3) | ⬜ untested |
| `ads` | Beckhoff TwinCAT 2/3 via ADS, with symbol browser | ✅ TwinCAT 3.1.4026 on the same PC and remote via route (user reports) |
| `opcua` | OPC UA – Beckhoff, B&R, Codesys, Siemens, Omron, Kepware … (asyncua), cyclic or subscription | 🧪 over the network against the logger's own OPC UA server (Raspberry Pi → Kubuntu VM; read, subscription, reconnect, Basic256Sha256 with login) · CI: asyncua server |
| `modbus` | Modbus TCP | 🧪 CI: pymodbus server |
| `modbus_rtu` | Modbus RTU serial, several devices per port (pymodbus) | ⬜ untested |
| `slmp` | Mitsubishi MELSEC iQ-R, iQ-F, Q, L (SLMP/MC protocol) | ⬜ untested |
| `fins` | Omron CJ, CS, CP, NJ/NX (FINS/TCP, FINS/UDP) | ⬜ untested |
| `kvhostlink` | KEYENCE KV (Host Link) | ⬜ untested |
| `toyopuc` | JTEKT TOYOPUC (Computer Link) | ⬜ untested |
| `mqtt` | MQTT broker: topics, also numbers in JSON messages (paho-mqtt), with topic browser | 🧪 CI: Mosquitto and test broker |

✅ tested with a real controller · 🧪 tested against a simulator or emulator (automatically on every push) ·
⬜ implemented from the protocol documentation, not yet tested with hardware – **feedback very welcome**
([Discussions](../../discussions)). Databases: all seven tested automatically against real servers (SQLite, MariaDB,
PostgreSQL/TimescaleDB, QuestDB, InfluxDB 3, VictoriaMetrics, Prometheus) plus Grafana. Packages for Windows, Linux
and macOS are built and tested automatically on every release; in use on Windows, Linux (Ubuntu Studio) and a Raspberry Pi 4 (Ubuntu 24.04),
the macOS app tested on a Mac Neo with a ControlLogix.

Your controller is missing? A driver is a single Python file in the `treiber` folder of the data folder (template
`src/plc_treiber/_vorlage.py`, chapter *Developing drivers* of the manual). Pull requests welcome.

## Try it in 2 minutes

1. Download the installer or package for your system from the
   **[latest release](https://github.com/franzhefekranz/PLC_Logger/releases/latest)**:
   Windows (installer or portable ZIP), Linux (AppImage, `.deb` for x86_64 and arm64/Raspberry Pi), macOS (`.dmg`).
2. Start *PLC Datenlogger* and click **Demo** in the start window – simulated values, no PLC needed.
3. Then create your own configuration with **New configuration …**: add a controller, pick variables (symbol
   browser for TIA, ADS and OPC UA, network scan), start.

From source:

```console
pip install -r requirements.txt     # only the libraries of the drivers you need are required
python src/plc_logger.py --demo     # logger with simulated values
python src/plc_config.py            # configuration program
```

## Documentation

* **[User manual (web)](https://franzhefekranz.github.io/PLC_Logger/en/)** ·
  [Bedienungsanleitung (Web)](https://franzhefekranz.github.io/PLC_Logger/de/) – also as PDF in every release and
  via F1 in the program.
* [Wiki](../../wiki/en-Home) · [Architecture](ARCHITEKTUR.md) (German) · [Changelog](CHANGELOG.md) (German)
* Questions, ideas, show your setup: **[Discussions](../../discussions)** · Bugs: [Issues](../../issues)

## Building

* **Windows:** `build.bat` → `.exe`, installer (Inno Setup) and portable ZIP.
* **macOS:** `build_macos.sh` → app as `.dmg` for Apple Silicon or Intel.
* **Linux:** `build_appimage.sh` → AppImage and Debian package (also for Raspberry Pi) for x86_64 or arm64.
* **GitHub Actions:** a tag `v*` builds all packages and publishes them as a GitHub release.

The project language (code comments, commits) is German; the user interface and the manual are available in English
and German.

## License

Copyright (C) 2026 Michael Taxis. PLC Logger is licensed under the
[GNU Lesser General Public License v3.0 or later](LICENSE) (`LGPL-3.0-or-later`, building on the [GPL v3](COPYING)).
Licenses of the bundled components: [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).
