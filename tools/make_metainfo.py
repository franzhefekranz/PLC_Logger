#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""AppStream-Metadaten (metainfo/appdata) für AppImage und Debian-Paket erzeugen.

Softwarezentren (GNOME Software, KDE Discover) und der AppImage-Katalog (appimage.github.io) zeigen damit
Beschreibung, Bilder des Hauptfensters, Lizenz und Versionen. Die Bilder kommen aus der englischen Anleitung
(doc/images/en) und werden über GitHub verlinkt; die Versionen stehen in CHANGELOG.md.

    python tools/make_metainfo.py [--desktop-id PLCDatenlogger.desktop] [-o Datei]
"""
import argparse
import os
import re
import struct
import sys
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

APP_ID = "io.github.franzhefekranz.PLC_Logger"
REPO = "franzhefekranz/PLC_Logger"
# Bilder (Datei in doc/images/en, Beschriftung englisch/deutsch); das erste ist das Hauptfenster
SCREENSHOTS = (
    ("logger_hauptfenster.png", "Logger main window: live charts, value table and status",
     "Hauptfenster des Loggers: Diagramme, Wertetabelle und Status"),
    ("config_gesamt.png", "Configuration program: PLCs, variables and charts",
     "Konfigurationsprogramm: Steuerungen, Variablen und Diagramme"),
    ("iocheck_fenster.png", "IO check: commissioning test of inputs and outputs",
     "IO-Check: Prüfung der Ein- und Ausgänge bei der Inbetriebnahme"),
    ("prozessbild.png", "Process display with live values", "Prozessbild mit Live-Werten"),
)
MAX_RELEASES = 10


def png_size(path):
    """(Breite, Höhe) einer PNG-Datei oder None."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", head[16:24])


def releases(changelog):
    """[(Version, Datum)] aus CHANGELOG.md, neueste zuerst."""
    try:
        text = open(changelog, encoding="utf-8").read()
    except OSError:
        return []
    return re.findall(r"^## \[(\d+\.\d+\.\d+)\] \S+ (\d{4}-\d{2}-\d{2})", text, re.M)[:MAX_RELEASES]


def metainfo(desktop_id="PLCDatenlogger.desktop", ref="main"):
    from plc_common import APP_VERSION
    rel = releases(os.path.join(ROOT, "CHANGELOG.md"))
    if not any(v == APP_VERSION for v, _d in rel):
        rel = [(APP_VERSION, "")] + rel
    raw = f"https://raw.githubusercontent.com/{REPO}/{ref}/doc/images/en"
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           "<!-- Erzeugt von tools/make_metainfo.py -->",
           '<component type="desktop-application">',
           f"  <id>{APP_ID}</id>",
           "  <metadata_license>CC0-1.0</metadata_license>",
           "  <project_license>LGPL-3.0-or-later</project_license>",
           "  <name>PLC Datenlogger</name>",
           "  <summary>Record and display PLC data</summary>",
           '  <summary xml:lang="de">SPS-Daten aufzeichnen und anzeigen</summary>',
           "  <developer id=\"io.github.franzhefekranz\">",
           "    <name>Taxis Instruments</name>",
           "  </developer>",
           "  <description>",
           "    <p>Records process values from PLCs (Siemens S7, TIA, Rockwell ControlLogix, Modbus, OPC UA, MQTT, "
           "Beckhoff ADS and more) and shows them live in charts like an oscilloscope.</p>",
           '    <p xml:lang="de">Zeichnet Prozesswerte aus Steuerungen auf (Siemens S7, TIA, Rockwell ControlLogix, '
           "Modbus, OPC UA, MQTT, Beckhoff ADS u. a.) und zeigt sie live in Diagrammen wie ein Oszilloskop.</p>",
           "    <ul>",
           "      <li>Live charts with rulers, triggers, FFT and XY view; recording to CSV or databases</li>",
           "      <li>Configuration program with symbol import, process displays and web access</li>",
           "      <li>IO check for commissioning: test inputs and outputs with protocol and photos</li>",
           "      <li>Control table to monitor and write PLC values</li>",
           "    </ul>",
           "  </description>",
           f"  <launchable type=\"desktop-id\">{escape(desktop_id)}</launchable>",
           "  <screenshots>"]
    for k, (name, cap_en, cap_de) in enumerate(SCREENSHOTS):
        size = png_size(os.path.join(ROOT, "doc", "images", "en", name))
        if size is None:
            continue
        default = ' type="default"' if k == 0 else ""
        out += [f"    <screenshot{default}>",
                f"      <caption>{escape(cap_en)}</caption>",
                f'      <caption xml:lang="de">{escape(cap_de)}</caption>',
                f'      <image type="source" width="{size[0]}" height="{size[1]}">{raw}/{name}</image>',
                "    </screenshot>"]
    out += ["  </screenshots>",
            f'  <url type="homepage">https://github.com/{REPO}</url>',
            f'  <url type="bugtracker">https://github.com/{REPO}/issues</url>',
            "  <categories>",
            "    <category>Utility</category>",
            "    <category>Engineering</category>",
            "  </categories>",
            '  <content_rating type="oars-1.1" />',
            "  <releases>"]
    for v, d in rel:
        date = f' date="{d}"' if d else ""
        out.append(f'    <release version="{v}"{date}>')
        out.append(f"      <url>https://github.com/{REPO}/releases/tag/v{v}</url>")
        out.append("    </release>")
    out += ["  </releases>", "</component>", ""]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--desktop-id", default="PLCDatenlogger.desktop", help="Name der .desktop-Datei")
    ap.add_argument("--ref", default="main", help="Git-Stand für die Bild-Adressen (Vorgabe main)")
    ap.add_argument("-o", "--output", help="Zieldatei (Vorgabe: Ausgabe)")
    a = ap.parse_args()
    text = metainfo(a.desktop_id, a.ref)
    if a.output:
        os.makedirs(os.path.dirname(os.path.abspath(a.output)), exist_ok=True)
        with open(a.output, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
