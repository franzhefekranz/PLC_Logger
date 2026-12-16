# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Tests ohne Oberfläche: IO-Check, Berichte, Analyse, CSV, Webserver, Sprachdateien, Anleitung, Version."""
import json
import os
import re
import subprocess
import sys

import numpy as np
import pytest

from conftest import ROOT


# ---- IO-Check ---------------------------------------------------------------------------------------------------
def test_iocheck_import_and_kinds():
    import plc_iocheck as io
    hdr = ["Name", "Data Type", "Logical Address", "Comment", "Messbereich", "Schrank"]
    rows = [["B1", "Bool", "%I0.0", "Endlage", "", "+S1"], ["Y1", "Bool", "%Q4.0", "Ventil", "", "+S2"],
            ["PT1", "Int", "%IW256", "Druck", "0 … 10 bar", "+S2"], ["", "", "", "Überschrift", "", ""],
            ["dup", "Bool", "I0.0", "", "", ""]]
    sigs, warnings = io.import_rows(hdr, rows)
    assert [(s.address, s.kind, s.dtype) for s in sigs] == [("I0.0", "DI", "BOOL"), ("Q4.0", "DO", "BOOL"),
                                                           ("IW256", "AI", "INT")]
    assert sigs[2].eng_max == 10 and sigs[2].unit == "bar"
    assert len(warnings) == 1                                        # E0.0 = I0.0 doppelt
    assert io.driver_address("PIW256", "s7") == "EW256"
    assert io.driver_address("Q4.0", "ads") == "%QX4.0"


def test_read_ods(tmp_path):
    """ODS-Tabelle (LibreOffice) ohne Zusatzbibliothek lesen: Zahlen, Text mit Leerzeichen, Wiederholungen."""
    import zipfile
    import plc_export
    import plc_iocheck as io
    t, o, x = ("urn:oasis:names:tc:opendocument:xmlns:table:1.0", "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
               "urn:oasis:names:tc:opendocument:xmlns:text:1.0")

    def cell(v, n=1):
        rep = f' table:number-columns-repeated="{n}"' if n > 1 else ""
        if not v:
            return f"<table:table-cell{rep}/>"
        typ = f'office:value-type="float" office:value="{v}"' if isinstance(v, float) else 'office:value-type="string"'
        return f"<table:table-cell {typ}{rep}><text:p>{v}</text:p></table:table-cell>"
    rows = [["Adresse", "Symbol", "Kommentar", "Messbereich"], ["E0.0", "B1", "Endlage<text:s text:c=\"2\"/>vorn", ""],
            ["EW256", "PT1", "Druck", "0 … 10 bar"], ["AW272", "SV1", 12.0, ""]]
    body = "".join("<table:table-row>" + "".join(cell(v) for v in r) + cell("", 1000) + "</table:table-row>"
                   for r in rows)
    body += '<table:table-row table:number-rows-repeated="1048570">' + cell("", 1024) + "</table:table-row>"
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content xmlns:office="{o}" xmlns:table="{t}" '
           f'xmlns:text="{x}"><office:body><office:spreadsheet><table:table table:name="IO">{body}</table:table>'
           "</office:spreadsheet></office:body></office:document-content>")
    path = tmp_path / "io.ods"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("content.xml", xml)
    header, data = plc_export.read_table(str(path))
    assert header == ["Adresse", "Symbol", "Kommentar", "Messbereich"] and len(data) == 3
    assert data[0][2] == "Endlage  vorn" and data[2][2] == 12.0
    sigs, _w = io.import_file(str(path), aliases={})
    assert [s.address for s in sigs] == ["E0.0", "EW256", "AW272"] and sigs[1].unit == "bar"


def test_export_inf_firstlast_cp1252_and_formula_type(tmp_path):
    """Export/Import: inf in Excel/CSV, Downsampling „Erster/Letzter“ übergeht NaN, CSV aus Excel (cp1252) mit
    mehrzeiligem Feld; berechnete Variablen werden als REAL geladen (sonst schnitte die CSV Nachkommastellen ab)."""
    import openpyxl
    import plc_common as pc
    import plc_export
    from plc_util import fmt_csv
    assert fmt_csv(float("inf"), "INT") == "" and fmt_csv(float("-inf"), "REAL") == "-inf" and fmt_csv(2.5, "REAL") == "2.5"
    nan = float("nan")
    t = [0.0, 0.4, 0.8, 1.0, 1.5]
    y = [[nan, 2.0, 3.0, nan, nan], [1.0, 2.0, nan, 5.0, 6.0]]
    tn, first = plc_export.downsample(t, y, 1.0, "erster")
    _tn, last = plc_export.downsample(t, y, 1.0, "letzter")
    assert list(tn) == [0.0, 1.0] and list(first[0][:1]) == [2.0] and np.isnan(first[0][1]) and list(first[1]) == [1.0, 5.0]
    assert list(last[0][:1]) == [3.0] and list(last[1]) == [2.0, 6.0]
    path = str(tmp_path / "w.xlsx")
    plc_export.write_values(path, [1.79e9, 1.79e9 + 1], ["A", "B"], ["REAL", "INT"], [[1.5, float("inf")], [2, nan]])
    ws = openpyxl.load_workbook(path).active
    assert [c.value for c in ws[2]][2:] == [1.5, 2] and [c.value for c in ws[3]][2:] == [None, None]
    csv_path = tmp_path / "v.csv"
    csv_path.write_bytes("Name;Kommentar\r\nKühler;\"Zeile 1\r\nZeile 2\"\r\n".encode("cp1252"))
    header, rows = plc_export.read_table(str(csv_path))
    assert header == ["Name", "Kommentar"] and rows == [["Kühler", "Zeile 1\r\nZeile 2"]]
    cfg = str(tmp_path / "k.json")
    pc.save_config(pc.default_connection(), [pc.Chart()],
                   [pc.Variable(name="x", dtype="INT", address="VW0"),
                    pc.Variable(name="y", dtype="INT", formula="{x} / 3")], cfg)
    _c, _ch, vs = pc.load_config(cfg)
    assert [v.dtype for v in vs] == ["INT", "REAL"]


def test_formula_deep_nesting_and_running_avg():
    """Tief verschachtelte Formel -> FormulaError (kein RecursionError); avg mit laufender Summe = Mittel des Fensters,
    auch nach vielen Werten; fehlende Variable -> NaN."""
    import random
    import statistics
    from plc_formula import Formula, FormulaError
    with pytest.raises(FormulaError):
        Formula("+".join(["1"] * 499))
    with pytest.raises(FormulaError):
        Formula("-" * 998 + "1")
    f = Formula("avg({a}, 7)")
    xs = [random.uniform(-1e3, 1e3) for _ in range(500)]
    out = [f.evaluate(i * 0.01, {"a": x}) for i, x in enumerate(xs)]
    assert abs(out[2] - statistics.mean(xs[:3])) < 1e-9 and abs(out[-1] - statistics.mean(xs[-7:])) < 1e-9
    g = Formula("{a} * 2 + {b}")
    assert g.evaluate(0, {"a": 1, "b": 3}) == 5.0 and np.isnan(g.evaluate(0, {"a": 2}))


def test_recorder_start_failure_cleans_up(tmp_path, monkeypatch):
    """Abbruch mitten in Recorder.start (hier: Benachrichtigungen): CSV-Datei geschlossen, Datenbank-Thread beendet,
    Recorder nicht „running“ – ein erneuter Start ist möglich."""
    import plc_notify
    from plc_common import Plc, default_connection
    from plc_recorder import Recorder, demo_config
    charts, variables = demo_config()
    conn = default_connection()
    conn.update(csv_ordner=str(tmp_path), db_typ="sqlite", db_datei=str(tmp_path / "w.db"))
    rec = Recorder(conn, [Plc(name="SPS")], charts, variables, demo=True)

    def broken(*a, **k):
        raise RuntimeError("kaputt")
    monkeypatch.setattr(plc_notify, "Notifier", broken)
    with pytest.raises(RuntimeError):
        rec.start()
    assert not rec.running and rec.csv_fh is None and (rec.db is None or not rec.db.is_alive())
    monkeypatch.undo()
    rec.start()
    try:
        assert rec.running and rec.csv_fh is not None
    finally:
        rec.stop()


def test_pid_guess_roles_by_words():
    """PID: Rollen werden über ganze Wörter erkannt – „Spannung“, „Distanz“, „Routing“ sind keine Soll-/Ist-/Stellwerte."""
    from plc_pid import guess_roles
    assert guess_roles(["Spannung", "Distanz", "Temperatur_Ist", "Ventil_Stellung", "Routing"]) == \
        ("", "Temperatur_Ist", "Ventil_Stellung")
    assert guess_roles(["TIC101.SP", "TIC101.PV", "TIC101.OUT"]) == ("TIC101.SP", "TIC101.PV", "TIC101.OUT")
    assert guess_roles(["TempSoll", "TempIst", "Stellgrad"]) == ("TempSoll", "TempIst", "Stellgrad")


def test_iocheck_column_aliases():
    """Eigene Spaltenüberschriften ersetzen die Vorgabe; ein leeres Feld wird nicht eingelesen."""
    import plc_iocheck as io
    hdr = ["E/A", "Klartext", "Kommentar", "Ort"]
    rows = [["E0.0", "Endlage", "wird ignoriert", "+S1"]]
    with pytest.raises(ValueError):
        io.import_rows(hdr, rows, aliases={})                            # „E/A“ ist kein bekannter Name
    aliases = {"address": ["E/A"], "comment": ["Klartext"], "group": []}
    sigs, _w = io.import_rows(hdr, rows, aliases=aliases)
    assert sigs[0].address == "E0.0" and sigs[0].comment == "Endlage" and sigs[0].group == ""
    assert io.disabled_fields(aliases) == {"group"}
    assert io.map_columns(["Logische Adresse"], {}) == {"address": 0}  # Vorgabe ohne eigene Namen


def test_s7_source_array_as_block(tmp_path):
    """S7-DB-Quelle: eindimensionales Array als Block – Startadresse des gewählten Elements, Anzahl begrenzt."""
    from plc_treiber.s7_symbols import SymbolSet, block_spec
    src = tmp_path / "m.db"
    src.write_text('DATA_BLOCK "Messwerte"\nVERSION : 0.1\n   VAR\n      Zaehler : Int;\n'
                   '      Werte : Array[1..20] of Real;\n      Bits : Array[0..15] of Bool;\n   END_VAR\n'
                   'BEGIN\nEND_DATA_BLOCK\n', encoding="utf-8")
    ss = SymbolSet()
    ss.load(str(src) + "#10")
    roots, errors = ss.build()
    assert not errors
    werte, bits = roots[0].children[1], roots[0].children[2]
    assert werte.block_ok and not roots[0].children[0].block_ok
    assert block_spec(werte, 3, 5) == ("Messwerte.Werte", "DB10.DBD10", 0, 5, "REAL")
    assert block_spec(bits, 10, 99) == ("Messwerte.Bits", "DB10.DBX83.2", 0, 6, "BOOL")


def test_event_log_two_programs_and_write_errors(tmp_path):
    """Zwei Programme am selben Ereignisprotokoll (Logger und Viewer): keine doppelten IDs, fremde Quittierung wird vor
    dem eigenen Eintrag übernommen, Zwischenspeicher bleibt aktuell. Schreibfehler: eine Meldung, Auswertung läuft
    weiter. Ungültige Werte in einem Trigger-Abschnitt -> Vorgaben."""
    from plc_common import read_config_store, save_config, default_connection, Chart, write_config_store
    from plc_events import EventLog, Trigger, TriggerEngine, load_triggers, save_triggers
    path = str(tmp_path / "ev.csv")
    logger, viewer = EventLog(path), EventLog(path)
    trig = Trigger(name="T", bedingung="{a} > 1", text="a={a}")
    e1 = logger.come(trig, "x")
    n1 = viewer.note("Notiz")                                  # Viewer weiß noch nichts von e1
    e2 = logger.come(trig, "y")
    assert len({e1, n1, e2}) == 3
    assert viewer.acknowledge([e1]) == 1
    logger.go(e2, trig)                                        # eigener Eintrag nach fremder Quittierung
    assert logger.open_ids == {e2} and not logger.changed_on_disk()
    evs = {e.id: e for e in logger.events()}
    assert evs[e1].quittiert and evs[e2].gegangen and evs[n1].notiz
    assert [e.id for e in EventLog(path).events()] == [e.id for e in logger.events()]   # Zwischenspeicher = Datei

    class Broken(EventLog):
        def come(self, *a):
            raise OSError("Platte voll")
    msgs = []
    eng = TriggerEngine([trig, Trigger(name="U", bedingung="{a} > 1", quittieren=False)],
                        Broken(str(tmp_path / "x" / "ev.csv")), msgs.append, names=["a"])
    for k in range(5):
        eng.evaluate(float(k), {"a": 5.0})
    eng.evaluate(6.0, {"a": 0.0})
    assert sum("nicht beschreibbar" in m for m in msgs) == 1 and all(st.on is False for st in eng.states)

    cfg = str(tmp_path / "k.json")
    save_config(default_connection(), [Chart()], [], cfg)
    save_triggers(cfg, [Trigger(name="T1", bedingung="1", verzoegerung_s=3)])
    cp = read_config_store(cfg)
    cp["Trigger1"]["verzoegerung_s"], cp["Trigger1"]["aktiv"] = "2,5", "vielleicht"
    write_config_store(cp, cfg)
    t = load_triggers(cfg)[0]
    assert t.name == "T1" and t.verzoegerung_s == 0.0


def test_config_save_keeps_triggers_and_unknown(tmp_path):
    """Speichern in einem Schritt: Trigger und unbekannte Abschnitte/Schlüssel der vorhandenen Datei bleiben erhalten,
    mit triggers=… werden sie ersetzt; atomares Schreiben ohne liegengebliebene Temp-Dateien; kaputte Einstellungen
    werden beiseitegelegt; ungültige Zahl nennt den Schlüssel."""
    import json
    import pytest
    import plc_common as pc
    from plc_events import Trigger, load_triggers, save_triggers
    path = str(tmp_path / "k.json")
    conn = pc.default_connection()
    pc.save_config(conn, [pc.Chart()], [], path)
    save_triggers(path, [Trigger(name="T1", bedingung="1", text="x")])
    doc = json.load(open(path, encoding="utf-8"))
    doc["weitere"] = {"Zukunft": {"a": "1"}}
    doc["einstellungen"]["neu_in_v9"] = "ja"
    json.dump(doc, open(path, "w", encoding="utf-8"))
    conn2, charts, variables = pc.load_config(path, alle=True)
    assert conn2["neu_in_v9"] == "ja"
    pc.save_config(conn2, charts, variables, path)                       # ohne triggers: bleiben
    assert [t.name for t in load_triggers(path)] == ["T1"]
    doc = json.load(open(path, encoding="utf-8"))
    assert doc["weitere"]["Zukunft"] == {"a": "1"} and doc["einstellungen"]["neu_in_v9"] == "ja"
    pc.save_config(conn2, charts, variables, path, triggers=[Trigger(name="T2", bedingung="1", text="y")])
    assert [t.name for t in load_triggers(path)] == ["T2"]
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".tmp")]
    doc["einstellungen"]["web_port"] = "achtzig"
    json.dump(doc, open(path, "w", encoding="utf-8"))
    with pytest.raises(pc.ConfigFormatError, match="web_port"):
        pc.load_config(path)
    old = pc.SETTINGS_FILE
    try:
        pc.SETTINGS_FILE = str(tmp_path / "e.json")
        open(pc.SETTINGS_FILE, "w").write("{kaputt")
        assert pc.load_settings()["startbild"] is True and os.path.exists(pc.SETTINGS_FILE + ".defekt")
        pc.save_settings(sprache="en")
        assert pc.load_settings()["sprache"] == "en"
    finally:
        pc.SETTINGS_FILE = old
    assert pc.quick_exists("//server/freigabe/x.json") and not pc.quick_exists(str(tmp_path / "fehlt"))


    from plc_common import Chart, default_connection, load_config, save_config, read_config_store
    from plc_events import load_triggers
    save_config(default_connection(), [Chart()], [], str(path_fresh := tmp_path / "neu.json"))
    from plc_events import Trigger, save_triggers
    save_triggers(str(path_fresh), [Trigger(name="alt", bedingung="1")])
    save_config(default_connection(), [Chart()], [], str(path_fresh), fresh=True)      # „Neue Konfiguration“
    assert load_triggers(str(path_fresh)) == [] and load_config(str(path_fresh))[2] == []
    assert not [n for n in read_config_store(str(path_fresh)).sections() if n.startswith("Trigger")]

def test_cleanup_csv_and_sqlite(tmp_path):
    """Aufräumen: CSV/Archiv nach Alter und Gesamtgröße (aktuelle Datei bleibt), SQLite nach Alter und Größe."""
    import datetime as dt
    import time as _t
    import plc_cleanup as cl
    import plc_db
    csv_dir, arch = tmp_path / "logs", tmp_path / "archiv"
    (arch / "log" / "2026" / "01" / "02").mkdir(parents=True)
    csv_dir.mkdir()
    now = _t.time()
    cur = csv_dir / "log_20261118_080000.csv"
    files = {csv_dir / "log_20251001_120000.csv": 40, csv_dir / "log_20261117_120000.csv": 1, cur: 0,
             csv_dir / "anderer_1.csv": 99, csv_dir / "log_Halle2_20251001_120000.csv": 40,
             csv_dir / "log_notizen.csv": 99, arch / "log" / "2026" / "01" / "02" / "log_20251001_120000.zip": 30}
    for f, age_days in files.items():
        f.write_bytes(b"x" * 600_000)
        os.utime(f, (now - age_days * 86400, now - age_days * 86400))
    n, freed, err = cl.clean_csv(str(csv_dir), str(arch), "log", days=10, keep=[str(cur)])
    assert n == 2 and not err and not (arch / "log" / "2026").exists()          # alte Datei + ZIP, leere Ordner weg
    assert (csv_dir / "anderer_1.csv").exists() and cur.exists()
    assert (csv_dir / "log_Halle2_20251001_120000.csv").exists()               # anderer Logger „log_Halle2“
    assert (csv_dir / "log_notizen.csv").exists()                              # fremde Datei mit gleichem Anfang
    n, _f, _e = cl.clean_csv(str(csv_dir), str(arch), "log", max_mb=1, keep=[str(cur)])
    assert n == 1 and not (csv_dir / "log_20261117_120000.csv").exists()       # 2 × 0,6 MB > 1 MB
    # nie außerhalb der eigenen Dateien: leerer/pfadartiger Name, fehlender Ordner
    for base in ("", "..", "../x"):
        assert cl.csv_files(str(csv_dir), str(arch), base) == []
    assert cl.csv_files("", str(arch), "log") == []
    # alle Dateien wären nach Alter fällig (Uhr vorgestellt): die jüngste bleibt; ganz frische Dateien bleiben immer
    fl = [("a", now - 90 * 86400, 1), ("b", now - 80 * 86400, 1), ("c", now - 10, 1)]
    assert cl.plan(fl, now, days=30) == ["a"]
    assert cl.settings({"aufr_csv_tage": "inf"})["csv_tage"] == 0
    s = plc_db.db_settings({"db_typ": "sqlite", "db_datei": str(tmp_path / "w.db")})
    b = plc_db.SqliteBackend(s)
    b.connect()
    utc = dt.timezone.utc
    old = dt.datetime.now(utc) - dt.timedelta(days=40)
    b.insert([(old + dt.timedelta(seconds=k), "", "A", 1.0) for k in range(100)]
             + [(dt.datetime.now(utc), "", "A", 2.0)])
    assert "100" in b.cleanup(days=30)
    assert b.con.execute("SELECT COUNT(*) FROM messwerte").fetchone()[0] == 1
    b.insert([(old + dt.timedelta(days=d, seconds=k), "", "B" * 50, float(k)) for d in range(5) for k in range(3000)])
    b.cleanup(max_mb=1)
    assert b.used_bytes() <= 1024 * 1024
    assert b.con.execute("SELECT COUNT(*) FROM messwerte").fetchone()[0] > 0     # nur die ältesten Tage gelöscht
    b.close()
    assert cl.settings({"aufr_csv_tage": "7", "aufr_db_mb": None}) == {"csv_tage": 7, "csv_mb": 0, "db_tage": 0,
                                                                       "db_mb": 0}


def test_iocheck_tracker_digital_and_swap():
    """Digitalsignal: Wechsel 0-1-0 ergibt automatisch „ok“; reagiert ein anderes als das erwartete Signal
    (vertauschte Verdrahtung), wird das erwartete Signal beim Wechsel vermerkt."""
    import plc_iocheck as io
    t = io.IoTracker()
    t.auto_ok = True
    a, b = io.IoSignal("E0.0"), io.IoSignal("E0.1")
    for v, ts in ((0, 1), (1, 2), (0, 3)):
        t.feed(a, v, ts)
    assert a.status == "ok"
    t.feed(b, 0, 1)
    t.expected = b
    ch = t.feed(a, 1, 10)
    assert ch.expected is b and "B" not in ch.note[:0]


def test_iocheck_clx_module_tags():
    """Allen-Bradley Modul-Tags im IO-Check: Richtung aus :I/:O, Bit bzw. Pt…Data = digital, Ch… = analog (REAL);
    der Treiber clx nimmt sie als gültige Tag-Namen an."""
    import plc_iocheck as io
    from plc_treiber.clx_common import check_tag_name
    g = io.guess_kind_dtype
    assert g("Local:1:I.Data.0") == ("DI", "BOOL")
    assert g("Local:2:O.Data.15") == ("DO", "BOOL")
    assert g("Remote_IO:1:I.Pt05.Data") == ("DI", "BOOL")
    assert g("Local:3:I.Ch0Data") == ("AI", "REAL")
    assert g("Local:3:I.Ch00.Data") == ("AI", "REAL")
    assert g("Local:4:O.Ch1Data") == ("AO", "REAL")
    assert g("Local:3:I.Ch0Data", dtype_text="INT") == ("AI", "INT")
    assert g("B101_Endlage") == ("DI", "BOOL") and g("FT101_Durchfluss", "AI") == ("AI", "INT")
    for tag in ("Local:1:I.Data.0", "Rack2:3:O.Ch0Data", "Local:1:I.Pt05.Data", "Program:Main.Ventil[2].Auf"):
        assert check_tag_name(tag), tag
    assert not check_tag_name("Local:1") and not check_tag_name("Local:x:I")


def test_iocheck_studio5000_export(tmp_path):
    """Tag-Export aus Studio 5000 (CSV, Windows-1252, Semikolon): Alias-Tags auf E/A-Kanäle werden Signale (Adresse =
    Kanal, Symbol = Alias, Kommentar = Beschreibung, Gruppe = Baugruppe), Diagnose-Aliase und interne Tags entfallen,
    Reihenfolge nach Hardware; REAL-Kanäle ohne Umrechnung."""
    import plc_iocheck as io
    text = (
        'remark;"CSV-Import-Export"\r\n0.3\r\nTYPE;SCOPE;NAME;DESCRIPTION;DATATYPE;SPECIFIER;ATTRIBUTES\r\n'
        'TAG;;Local:1:I;"";"AB:1756_DI:I:0";"";"(ExternalAccess := Read/Write)"\r\n'
        'ALIAS;;B2;"Endlage hinten";;"Local:1:I.Data.10";"(RADIX := Decimal)"\r\n'
        'ALIAS;;B1;"Endlage vorn ä";;"Local:1:I.Data.2";"(RADIX := Decimal)"\r\n'
        'ALIAS;;Y1;"Ventil";;"L:3:O.Pt00.Data";""\r\n'
        'ALIAS;;PT1;"Druck";;"Z1:2:I.Ch3.Data";""\r\n'
        'ALIAS;;PT1_F;"Druck Fehler";;"Z1:2:I.Ch3.Fault";""\r\n'
        'ALIAS;;AO1;"Sollwert";;"Local:5:O.Ch[1].Data";""\r\n'
        'ALIAS;;Intern;"";;"setALF[0]";""\r\n'
        'COMMENT;;Local:1:I;"Not-Halt";;"Local:1:I.Data.0"\r\n')
    f = tmp_path / "Controller_Tags.CSV"
    f.write_bytes(text.encode("cp1252"))
    sigs, warn = io.import_file(str(f))
    assert [s.address for s in sigs] == ["L:3:O.Pt00.Data", "Local:1:I.Data.0", "Local:1:I.Data.2",
                                         "Local:1:I.Data.10", "Local:5:O.Ch[1].Data", "Z1:2:I.Ch3.Data"]
    b1 = sigs[2]
    assert (b1.symbol, b1.comment, b1.group, b1.kind, b1.dtype) == ("B1", "Endlage vorn ä", "Local:1", "DI", "BOOL")
    assert sigs[1].comment == "Not-Halt" and not sigs[1].symbol
    assert (sigs[0].kind, sigs[4].kind, sigs[5].kind, sigs[5].dtype) == ("DO", "AO", "AI", "REAL")
    assert io.scale(sigs[5], 42.0) == 42.0                         # REAL: Rohwert = technischer Wert
    assert "1 " in warn[1] and "Studio" in warn[0]
    assert io.studio5000_rows("Adresse;Symbol\nE0.0;B1") is None


def test_iocheck_location_and_summary(tmp_path):
    """Spalte „Ort“ (eigene Spalte, nicht mehr Gruppe) und Kurzbericht als PDF mit Fortschrittsbalken."""
    import plc_iocheck as io
    sigs, _w = io.import_rows(["Adresse", "Schrank", "Ort"], [["E0.0", "+S1", "Halle 2"], ["A0.0", "+S1", ""]])
    assert (sigs[0].group, sigs[0].location) == ("+S1", "Halle 2")
    assert io.IoSignal.from_dict(sigs[0].to_dict()).location == "Halle 2"
    assert io.new_signal("E1.0", location=" Kesselhaus ").location == "Kesselhaus"
    io.set_status(sigs[0], "ok")
    parts = io.summary_parts(sigs, lambda s: s.location, ["Halle 2", "", "fehlt"])
    assert [(k, c["gesamt"], c["ok"]) for k, c in parts] == [("Halle 2", 1, 1), ("", 1, 0)]
    path = io.write_summary(str(tmp_path / "kurz.pdf"), sigs, "Test")
    assert open(path, "rb").read(5) == b"%PDF-"
    assert io.result_rows(sigs)[0][6] == "Halle 2"


def test_iocheck_raw_text():
    """Rohwert dezimal, hexadezimal und binär in der Breite des Datentyps (Zweierkomplement); REAL immer dezimal."""
    import plc_iocheck as io
    s = io.IoSignal("EW256", kind="AI", dtype="INT")
    assert io.raw_text(s, 27648, "dez") == "27648"
    assert io.raw_text(s, 27648, "hex") == "16#6C00"
    assert io.raw_text(s, 27648, "bin") == "2#0110_1100_0000_0000"
    assert io.raw_text(s, -1, "hex") == "16#FFFF" and io.raw_text(s, 14883.2, "hex") == "16#3A23"
    d = io.IoSignal("ED10", kind="AI", dtype="DINT")
    assert io.raw_text(d, 1, "hex") == "16#00000001"
    r = io.IoSignal("DB1.DBD0", kind="AI", dtype="REAL")
    assert io.raw_text(r, 1.5, "bin") == "1.5" and io.raw_text(r, float("nan"), "hex") == "–"


def test_iocheck_sort_key():
    """Sortieren der Signalliste: Adressen natürlich, Status in Prüfreihenfolge, Werte als Zahl (ohne Wert zuletzt)."""
    import math
    import plc_iocheck as io
    assert sorted(["E0.10", "E0.2", "e1.0", "A4.0"], key=io.natural_key) == ["A4.0", "E0.2", "E0.10", "e1.0"]
    a, b, c = io.IoSignal("E0.0"), io.IoSignal("E0.1"), io.IoSignal("E0.2")
    io.set_status(a, "ok")
    io.set_status(b, "fehler")
    assert sorted([a, b, c], key=lambda s: io.sort_key(s, "status")) == [c, b, a]
    a.value, b.value, c.value = 1.0, 0.0, math.nan
    assert sorted([a, b, c], key=lambda s: io.sort_key(s, "value")) == [b, a, c]


def test_iocheck_analog_points_need_tolerance(tmp_path):
    """Analog-Prüfpunkte: ein von Hand übernommener Punkt außerhalb der Toleranz verhindert das automatische OK und wird
    durch einen stabilen Wert in Toleranz ersetzt; Prüfstand wird sicher geschrieben (atomic_write)."""
    import plc_iocheck as io
    t = io.IoTracker()
    s = io.new_signal("EW258", "PT2", range_text="0..10 bar")
    t.expected = s

    def raw(pct):
        return s.raw_min + (s.raw_max - s.raw_min) * pct / 100.0
    t.feed(s, raw(40), 0.0)
    assert not t.take_point(s, 50)                              # 4 bar statt 5 bar: außerhalb der Toleranz
    ts = 1.0
    for pct in (0, 100):
        for _ in range(3):
            t.feed(s, raw(pct), ts)
            ts += 0.6
    assert set(s.points) == {"0", "50", "100"} and s.status == "offen"    # 50 % falsch: kein OK
    for _ in range(3):
        t.feed(s, raw(50), ts)
        ts += 0.6
    assert abs(s.points["50"] - 5.0) < 1e-6 and s.status == "ok"
    path = str(tmp_path / "a.iocheck.json")
    io.IoProject(signals=[s]).save(path)
    assert io.IoProject.load(path).signals[0].status == "ok" and not [f for f in os.listdir(tmp_path) if "tmp" in f]


def test_iocheck_bridge_versions_unique_and_unit_escaped():
    """Webseite: zwei IO-Check-Fenster (Brücken) vergeben nie dieselbe Version – eine Seite mit der Liste des einen kann
    keinen Befehl an die Liste des anderen schicken; die Einheit aus der IO-Liste wird in der Seite maskiert."""
    import plc_iocheck as io
    from plc_iocheck_web import IO_HTML
    a, b = io.IoWebBridge(), io.IoWebBridge()
    sig = io.new_signal("E0.0", "S1")
    a.publish([sig], io.IoTracker(), "A", [])
    b.publish([io.new_signal("E1.0", "S2")], io.IoTracker(), "B", [])
    assert a.version != b.version and b.command(a.version, "status", 0, {"status": "ok"}, "x") == "version"
    assert "esc(chg(c))" in IO_HTML and "' '+esc(s[6])" in IO_HTML and "+chg(c)+" not in IO_HTML


def test_iocheck_repeat_pulse_and_manual_signals():
    """Status „wiederholen“: zählt nicht als geprüft, setzt Flanken zurück und wird wieder automatisch abgehakt;
    Impulse 0→1→0 und 1→0→1 des gewählten Signals (Signalton); Signal von Hand anlegen und Scan-Signale übernehmen."""
    import plc_iocheck as io
    t = io.IoTracker()
    t.auto_ok, t.only_open = True, True
    a = io.IoSignal("E0.0")
    io.set_status(a, "ok")
    a.seen = io.SEEN_RISE | io.SEEN_FALL
    a.remark = "Ader 12 vertauscht"
    io.set_status(a, "wiederholen")
    assert a.seen == 0 and a.checked_at and io.progress([a])["wiederholen"] == 1
    assert a.remark == "Ader 12 vertauscht"                     # wiederholen: Bemerkung bleibt
    t.expected = a
    for v, ts in ((1, 1), (0, 2), (1, 3), (0, 4)):          # 1 -> 0 -> 1: ein Impuls, 1 -> 0: noch einer
        assert t.feed(a, v, ts) is not None or ts == 1         # „wiederholen“ wird gemeldet
    assert a.pulses == 1 and t.pop_pulses() == 1 and t.pop_pulses() == 0
    assert a.status == "ok"                                     # 0→1→0 gesehen: wieder abgehakt
    io.set_status(a, "offen")
    assert a.remark == "" and a.checked_at == ""                # zurücksetzen: Bemerkung gelöscht
    assert sorted(["ok", "wiederholen", "offen"], key=lambda st: io.STATUS_ORDER[st]) == ["offen", "wiederholen", "ok"]
    s = io.new_signal(" %EW258 ", "PT2", group="+S1", range_text="0..10 bar")
    assert (s.address, s.kind, s.dtype, s.eng_max, s.unit) == ("EW258", "AI", "INT", 10.0, "bar")
    try:
        io.new_signal("")
        raise AssertionError("ValueError erwartet")
    except ValueError:
        pass
    proj = io.IoProject(signals=[s])
    sc = io.IoSignal("E1.0", scanned=True, remark="x")
    proj.scanned = [sc]
    assert io.adopt_scanned(proj, [sc, s]) == 1 and not sc.scanned and proj.signals[-1] is sc and not proj.scanned


def test_iocheck_tracker_only_open():
    """„Nur offene Signale“: Wechsel erledigter Signale (OK, Fehler, übersprungen) werden nicht gemeldet, das gewählte
    Signal aber immer; ohne die Option wie bisher."""
    import plc_iocheck as io
    t = io.IoTracker()
    t.only_open = True
    s = io.IoSignal("EW256", kind="AI", dtype="INT")
    d = io.IoSignal("E0.0")
    io.set_status(s, "uebersprungen")
    t.feed(s, 1000, 1)
    t.feed(d, 0, 1)
    assert t.feed(s, 20000, 2) is None and not t.history
    assert t.feed(d, 1, 2) is not None                       # offen: gemeldet
    t.expected = s
    assert t.feed(s, 5000, 3) is not None                    # gewählt: immer gemeldet
    t.expected, t.only_open = None, False
    assert t.feed(s, 25000, 4) is not None


def test_iocheck_wire_break():
    """Analogsignal: Wert am Anschlag gilt als Drahtbruch, die Rückkehr in den Messbereich als „ok“."""
    import plc_iocheck as io
    t = io.IoTracker()
    t.auto_ok = True
    s = io.IoSignal("EW256", kind="AI", dtype="INT")
    t.feed(s, 13824, 1)
    t.feed(s, 32767, 2)
    assert s.seen & io.SEEN_BREAK
    t.feed(s, 13800, 3)
    assert s.seen & io.SEEN_BACK and s.status == "ok"
    assert not io.analog_broken(s, -100) and io.analog_broken(s, -6912)


def test_iocheck_project_roundtrip_and_protocol(tmp_path):
    """Prüfprojekt speichern und wieder laden (Status, Bemerkung, Prüfer bleiben erhalten); Excel-Ergebnis und
    PDF-Protokoll entstehen.
    """
    import plc_iocheck as io
    sigs = [io.IoSignal(f"E0.{k}", symbol=f"B{k}", group="+S1") for k in range(8)]
    io.set_status(sigs[0], "ok", checker="tablet1")
    io.set_status(sigs[1], "fehler", remark="Kabel", checker="tablet1")
    p = io.IoProject(signals=sigs, scans=[io.ScanRange("E1.0", 16)])
    p.save(str(tmp_path / "x.iocheck.json"))
    q = io.IoProject.load(str(tmp_path / "x.iocheck.json"))
    assert [s.status for s in q.signals[:2]] == ["ok", "fehler"] and q.scans[0].count == 16
    pdf = io.write_protocol(str(tmp_path / "p.pdf"), q.signals, "Anlage")
    assert open(pdf, "rb").read(5) == b"%PDF-"
    io.write_result(str(tmp_path / "r.csv"), q.signals)
    assert "Kabel" in open(tmp_path / "r.csv", encoding="utf-8-sig").read()
    # Excel mit den Statusfarben der Signalliste
    openpyxl = pytest.importorskip("openpyxl")
    io.write_result(str(tmp_path / "r.xlsx"), q.signals)
    ws = openpyxl.load_workbook(tmp_path / "r.xlsx").active
    assert ws.cell(1, 1).font.bold
    assert ws.cell(2, 1).fill.start_color.rgb.endswith("C8E6C9") and ws.cell(3, 3).fill.start_color.rgb.endswith("FFCDD2")
    assert ws.cell(2, 9).font.color.rgb.endswith("1B5E20") and ws.cell(4, 1).fill.fill_type is None
    io.write_result(str(tmp_path / "r2.xlsx"), q.signals, colors=False)
    assert openpyxl.load_workbook(tmp_path / "r2.xlsx").active.cell(2, 1).fill.fill_type is None
    rows = io.matrix_rows(q.signals)
    assert rows[0][1] == "E0" and rows[0][2][1] is q.signals[1]


def test_iocheck_checker_name_and_protocol_layout(tmp_path, monkeypatch):
    """Prüfer: eingestellter Name/Kürzel statt Anmeldename; Protokoll quer, Bemerkung mehrzeilig, „Geprüft am“ ohne
    Uhrzeit."""
    import zlib
    from datetime import datetime
    import plc_common
    import plc_iocheck as io
    import plc_report
    monkeypatch.setattr(plc_report, "_FONTS", ())         # Standardschrift: Texte stehen im Klartext im PDF
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    monkeypatch.setenv("USERNAME", "mtaxis")
    assert io.user_name() == "mtaxis" and not io.protocol_landscape()
    plc_common.save_settings(iocheck_pruefer=" MT ", iocheck_querformat=True)
    assert io.user_name() == "MT" and io.protocol_landscape()
    s = io.IoSignal("E0.0", symbol="B0")
    io.set_status(s, "fehler", remark="Kabel am Klemmenkasten vertauscht, Ader 3 und 4 getauscht, neu aufgelegt "
                                      "und nachgemessen – danach in Ordnung")
    assert s.checker == "MT"
    assert io._short_date("2026-10-21 08:55:01") == "21.10.26"
    lines = plc_report.wrap_text(s.remark, 7.2, 100)
    assert len(lines) > 2 and all(plc_report.text_width(t, 7.2) <= 100 for t in lines)
    assert " ".join(lines) == s.remark
    assert plc_report.wrap_text("x" * 80, 7.2, 30)[0] and len(plc_report.wrap_text("x" * 80, 7.2, 30)) > 3

    def pages(path):
        data = open(path, "rb").read()
        boxes = [tuple(float(v) for v in m.split()[2:4])
                 for m in re.findall(rb"/MediaBox \[([^\]]+)\]", data)]
        text = b""
        for m in re.finditer(rb"stream\n(.*?)\nendstream", data, re.S):
            try:
                text += zlib.decompress(m.group(1))
            except zlib.error:
                pass
        return boxes, text
    boxes, text = pages(io.write_protocol(str(tmp_path / "quer.pdf"), [s], "Anlage"))
    assert boxes[0][0] > boxes[0][1]                       # gespeicherte Wahl: quer
    assert b"nachgemessen" in text
    today = datetime.now().strftime("%d.%m.%y")
    assert today.encode() in text and (today + " ").encode() + datetime.now().strftime("%H").encode() not in text
    boxes, _t = pages(io.write_protocol(str(tmp_path / "hoch.pdf"), [s], "Anlage", landscape=False))
    assert boxes[0][0] < boxes[0][1]


def test_iocheck_update_list_keeps_checks_and_scanned_saved(tmp_path):
    """IO-Liste aktualisieren: neue Texte/BMK, Prüfeinträge gleicher Adressen bleiben (auch andere Schreibweise),
    entfallene Signale werden gemeldet; bearbeitete Scan-Signale werden mit gespeichert."""
    import plc_iocheck as io
    old = [io.IoSignal("E0.0", bmk="-B1"), io.IoSignal("E0.1", bmk="-B2"), io.IoSignal("E0.2", bmk="-B3")]
    io.set_status(old[0], "ok", checker="MT")
    io.set_status(old[2], "fehler", remark="Kabel", checker="MT")
    scan = io.IoSignal("E5.0", scanned=True)
    io.set_status(scan, "ok", checker="MT")
    new = [io.IoSignal("%I0.0", bmk="-B1A"), io.IoSignal("E0.1", bmk="-B2"), io.IoSignal("E5.0", bmk="-S5"),
           io.IoSignal("E0.3")]
    sigs, kept, gone = io.update_list(old + [scan], new)
    assert kept == 2 and [s.address for s in gone] == ["E0.2"]
    assert sigs[0].bmk == "-B1A" and sigs[0].status == "ok" and sigs[0].checker == "MT"
    assert sigs[2].status == "ok" and sigs[2].bmk == "-S5" and sigs[3].status == "offen"
    # Scan-Signale: nur bearbeitete werden gespeichert und beim Laden getrennt gehalten
    s2 = io.IoSignal("E6.0", scanned=True, bmk="-B60")
    p = io.IoProject(signals=sigs[:2], scanned=[s2], scans=[io.ScanRange("E6.0", 8)])
    p.save(str(tmp_path / "s.iocheck.json"))
    q = io.IoProject.load(str(tmp_path / "s.iocheck.json"))
    assert len(q.signals) == 2 and [s.bmk for s in q.scanned] == ["-B60"]
    assert io.worth_saving(s2) and not io.worth_saving(io.IoSignal("E6.1", scanned=True))
    # Adresse ändern: Bereichswechsel leitet Typ neu ab, andere Schreibweise desselben Bereichs nicht
    c = io.IoSignal("E0.3")
    io.change_address(c, "A4.0")
    assert (c.address, c.kind, c.dtype) == ("A4.0", "DO", "BOOL")
    c = io.IoSignal("EW256", kind="AI", dtype="REAL")
    io.change_address(c, "%IW258")
    assert (c.address, c.kind, c.dtype) == ("IW258", "AI", "REAL")


def test_iocheck_scan_addresses():
    """Adressbereich: 10 Bits ab E0.0 enden bei E1.1."""
    import plc_iocheck as io
    assert io.ScanRange("E0.0", 10).addresses("s7")[-1] == "E1.1"


# ---- Berichte, Analyse, CSV ---------------------------------------------------------------------------------------
def test_report_stats_precise_for_large_values():
    """Standardabweichung bleibt bei großen Werten mit kleiner Schwankung genau (add und add_many)."""
    import statistics

    from plc_report import ReportAccumulator
    xs = [1e7 + 0.01 * ((k * 7919) % 13 - 6) for k in range(2000)]
    a = ReportAccumulator(["z"], ["LREAL"], 0, 2000)
    for k, x in enumerate(xs):
        a.add(k, [x])
    b = ReportAccumulator(["z"], ["LREAL"], 0, 2000)
    b.add_many(np.arange(2000.0), np.array([xs]))
    for acc in (a, b):
        _n, _t, c, mn, mx, mean, sd, last, _s, _r = acc.stats()[0]
        assert c == 2000 and abs(mean - statistics.fmean(xs)) < 1e-6
        assert abs(sd - statistics.stdev(xs)) < 1e-6 * statistics.stdev(xs) * 1e3


def test_report_time_ticks_across_dst():
    """Teilstriche eines Wochenberichts über die Zeitumstellung liegen weiter auf 0:00 (kein Tag doppelt)."""
    import time
    from datetime import datetime

    import plc_report
    if not hasattr(time, "tzset"):
        pytest.skip("Zeitzone lässt sich hier nicht umstellen")
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Berlin"
    time.tzset()
    try:
        t0 = datetime(2026, 10, 19).timestamp()
        ticks = plc_report._time_ticks(t0, datetime(2026, 10, 26).timestamp())
        labels = [lab for _t, lab in ticks]
        assert len(labels) == len(set(labels)) and "25.10." in labels and "26.10." in labels
        assert all(datetime.fromtimestamp(t).hour == 0 for t, _l in ticks)
        hours = plc_report._time_ticks(datetime(2026, 10, 25, 0).timestamp(), datetime(2026, 10, 25, 12).timestamp())
        assert all(datetime.fromtimestamp(t).minute == 0 and datetime.fromtimestamp(t).hour % 2 == 0
                   for t, _l in hours)
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


def test_time_ticks_labels_and_svg_segments():
    """Zeitachse: über mehrere Tage mit Datum beschriftet (nicht jeder Strich „00:00“), kurze Bereiche mit Sekunden;
    SVG-Export zerlegt Kurven an NaN-Stellen."""
    from datetime import datetime

    from plc_svg import _segments
    from plc_util import time_ticks
    t0 = datetime(2026, 11, 2).timestamp()
    week = [lab for _t, lab in time_ticks(t0, t0 + 7 * 86400)]
    assert week[0] == "02.11." and len(set(week)) == len(week)
    month = time_ticks(t0, t0 + 30 * 86400)
    assert 3 <= len(month) <= 8 and all(lab.endswith(".") for _t, lab in month)
    two_days = [lab for _t, lab in time_ticks(t0 + 3600, t0 + 2 * 86400)]
    assert "03.11. 00:00" in two_days
    assert time_ticks(t0, t0 + 20)[0][1] == "00:00:00"
    x = np.arange(8.0)
    y = np.array([1, 2, np.nan, 3, np.nan, np.nan, 4, 5.0])
    assert [list(a) for a, _b in _segments(x, y)] == [[0, 1], [3], [6, 7]]
    assert len(_segments(x, np.ones(8))) == 1 and _segments(x, np.full(8, np.nan)) == []


def test_pdf_text_substitutes_missing_characters(monkeypatch):
    """Standardschrift (ohne Schriftdateien): Zeichen außerhalb von Windows-1252 werden ersetzt statt zu „?“; Breite
    passt zur Ersetzung."""
    import plc_report
    monkeypatch.setattr(plc_report, "_FONTS", ())
    assert plc_report._pdf_text("Δp ≥ 5 → OK") == b"Delta p >= 5 -> OK"
    assert plc_report.text_width("Δp", 10) == plc_report.text_width("Delta p", 10)
    assert plc_report._pdf_text("Temperatur 20 °C") == "Temperatur 20 °C".encode("cp1252")


def _png_bytes(px, filters):
    """PNG (RGBA, 8 Bit) aus px[h][w][4] mit den Zeilenfiltern ``filters`` (je Zeile 0 … 4)."""
    import struct
    import zlib
    h, w = px.shape[:2]
    bpp, raw, prev = 4, b"", np.zeros(w * 4, np.int32)
    for y in range(h):
        line = px[y].reshape(-1).astype(np.int32)
        left = np.concatenate([np.zeros(bpp, np.int32), line[:-bpp]])
        upleft = np.concatenate([np.zeros(bpp, np.int32), prev[:-bpp]])
        ft = filters[y % len(filters)]
        if ft == 0:
            enc = line
        elif ft == 1:
            enc = line - left
        elif ft == 2:
            enc = line - prev
        elif ft == 3:
            enc = line - (left + prev) // 2
        else:
            p = left + prev - upleft
            pa, pb, pc = abs(p - left), abs(p - prev), abs(p - upleft)
            pred = np.where((pa <= pb) & (pa <= pc), left, np.where(pb <= pc, prev, upleft))
            enc = line - pred
        raw += bytes([ft]) + (enc & 255).astype(np.uint8).tobytes()
        prev = line

    def chunk(t, b):
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_png_with_alpha_all_filters(tmp_path):
    """PNG mit Transparenz: alle Zeilenfilter richtig entpackt, auf Weiß gerechnet; Bilder werden zwischengespeichert."""
    import zlib

    import plc_report
    rng = np.random.default_rng(1)
    px = rng.integers(0, 256, (10, 7, 4), dtype=np.uint8)
    path = tmp_path / "logo.png"
    path.write_bytes(_png_bytes(px, [0, 1, 2, 3, 4]))
    img = plc_report.load_image(str(path))
    assert img is not None and (img.w, img.h) == (7, 10)
    data = img.obj.split(b"stream\n", 1)[1].rsplit(b"\nendstream", 1)[0]
    got = np.frombuffer(zlib.decompress(data), np.uint8).reshape(10, 7, 3)
    a = px[..., 3:].astype(int)
    want = (px[..., :3].astype(int) * a + 255 * (255 - a)) // 255
    assert np.array_equal(got, want)
    assert plc_report.load_image(str(path)) is img             # zweites Laden aus dem Zwischenspeicher


def test_report_pdf(tmp_path):
    import plc_report
    from plc_recorder import demo_config
    charts, variables = demo_config()
    vs = [v for v in variables if not v.formula]
    t = np.arange(0.0, 3600.0, 5.0) + 1.79e9
    y = np.array([np.sin(t / (100 + k)) * 10 + k for k in range(len(vs))])
    acc = plc_report.ReportAccumulator([v.name for v in vs], [v.dtype for v in vs], t[0], t[-1], kind="tag")
    acc.add_many(t, y)
    xs, ys = acc.series(0)                         # 5-s-Abtastung, Abschnitte 2,4 s: keine Unterbrechungen
    assert len(xs) > 500 and not np.isnan(ys).any()
    path = plc_report.write_report(str(tmp_path / "b.pdf"), acc, charts, vs, project="Test")
    assert os.path.getsize(path) > 2000
    # Logos im Seitenkopf: PNG mit Transparenz (logo.png) und JPEG; nicht lesbare Dateien entfallen still
    import zlib
    jpg = bytes.fromhex("ffd8ffc0000b080002000301011100ffd9")                  # nur Kopf: 3 x 2 Pixel, grau
    (tmp_path / "k.jpg").write_bytes(jpg)
    img = plc_report.load_image(str(tmp_path / "k.jpg"))
    assert (img.w, img.h) == (3, 2) and b"/DCTDecode" in img.obj
    png = plc_report.load_image(os.path.join(ROOT, "logo.png"))
    assert png is not None and png.w > png.h
    raw = b"".join(b"\x00" + bytes([200, 10, 10, 128] * 4) for _ in range(2))  # 4 x 2 RGBA, halb durchsichtig
    chunk = lambda t, d: len(d).to_bytes(4, "big") + t + d + zlib.crc32(t + d).to_bytes(4, "big")  # noqa: E731
    (tmp_path / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", bytes.fromhex("0000000400000002080600000"
                                     "0")) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    a = plc_report.load_image(str(tmp_path / "a.png"))
    assert zlib.decompress(a.obj.split(b"stream\n", 1)[1].rsplit(b"\nendstream", 1)[0])[:3] == bytes([227, 132, 132])
    path = plc_report.write_report(str(tmp_path / "c.pdf"), acc, charts, vs, project="Test",
                                   logos=[str(tmp_path / "a.png"), os.path.join(ROOT, "logo.png"), "fehlt.png"])
    data = open(path, "rb").read()
    assert data.count(b"/Subtype /Image") == 2 and b"/XObject << /Im0" in data


def test_analysis_gaps_sorting_and_limits():
    """FFT-Vorbereitung: unsortierte Zeiten werden sortiert, bei Lücken zählt der längste lückenlose Abschnitt, sehr
    lange Bereiche werden auf höchstens MAX_POINTS Punkte vergröbert; Peaks vektorisiert."""
    import numpy as np
    import plc_analysis as an
    t = np.r_[np.arange(0, 100, 0.1), np.arange(5000, 5200, 0.1)]       # Lücke von über einer Stunde
    y = np.sin(2 * np.pi * 1.0 * t)
    s = an.spectrum(t[::-1], y[::-1])                                  # rückwärts: wird sortiert
    assert s["gap"] and abs(s["n"] - 2000) <= 2 and abs(s["peaks"][0][0] - 1.0) < 0.02
    info = {}
    tu, _yu, _dt = an.resample_uniform(np.array([0.0, 0.001, 0.002, 4000.0]), np.zeros(4), dt=0.001, info=info)
    assert len(tu) == an.MAX_POINTS and info["coarser"]
    f = np.arange(10.0)
    assert an.find_peaks(f, [0, 1, 5, 1, 0, 3, 0, 0.1, 0, 0]) == [(2.0, 5.0), (5.0, 3.0)]

def test_analysis_spectrum():
    """Frequenzanalyse: ein Sinus mit 0,5 Hz ergibt die Spitze bei 0,5 Hz."""
    import plc_analysis as an
    t = np.arange(0, 100, 0.1)
    y = 3 * np.sin(2 * np.pi * 0.5 * t)
    res = an.spectrum(t, y, window="flattop" if "flattop" in an.WINDOWS else "hann")
    peaks = an.find_peaks(res["f"], res["amp"])
    assert abs(peaks[0][0] - 0.5) < 0.02


def test_csv_join(tmp_path):
    """Zwei CSV-Dateien zusammenfügen: nach Zeit sortiert, mit Lücke (NaN) dazwischen."""
    import plc_csvjoin
    for name, t0 in (("a.csv", 0), ("b.csv", 100)):
        with open(tmp_path / name, "w", encoding="utf-8") as f:
            f.write("Zeit;Epoch;A\n")
            for k in range(5):
                f.write(f"x;{1.79e9 + t0 + k:.3f};{k}\n")
    names, t, y, errors = plc_csvjoin.read_and_join([str(tmp_path / "b.csv"), str(tmp_path / "a.csv")])
    assert names == ["A"] and not errors
    assert np.all(np.diff(t[np.isfinite(t)]) > 0)              # nach Zeit sortiert
    assert np.isnan(np.asarray(y)).any()                       # Lücke zwischen den Dateien


def test_csv_join_same_time_keeps_all_columns(tmp_path):
    """Gleicher Zeitpunkt in zwei Dateien mit verschiedenen Variablen: beide Spalten bleiben erhalten; Dezimalkomma,
    leere und ungültige Felder werden zu Zahlen bzw. NaN."""
    import plc_csvjoin
    (tmp_path / "a.csv").write_text("Zeit;Epoch;A;B\nx;1;1,5;\nx;2;kaputt;3\nx;;9;9\nx;3;4;5\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("Zeit;Epoch;C;A\nx;3;7;8\nx;4;1;2\n", encoding="utf-8")
    names, t, y = plc_csvjoin.read_log(str(tmp_path / "a.csv"))
    assert list(t) == [1, 2, 3] and y[0][0] == 1.5 and np.isnan(y[0][1]) and np.isnan(y[1][0])
    names, t, y, errors = plc_csvjoin.read_and_join([str(tmp_path / "a.csv"), str(tmp_path / "b.csv")], gaps=False)
    assert names == ["A", "B", "C"] and list(t) == [1, 2, 3, 4] and not errors
    assert (y[0][2], y[1][2], y[2][2]) == (4, 5, 7)            # t=3: A aus der ersten Datei, C aus der zweiten


def test_db_reader_sqlite_path_with_percent(tmp_path):
    """Lesemodus: SQLite-Datei in einem Ordner mit % und # im Namen (URI-Maskierung); Werte kommen vollständig zurück."""
    import plc_db
    folder = tmp_path / "100% #1"
    path = str(folder / "w.db")
    conn = {"db_typ": "sqlite", "db_datei": path, "db_tabelle": "werte", "projekt": "A"}
    w = plc_db.DbWriter(conn, ["Druck", "Temp"], interval_s=0.05)
    w.start()
    for k in range(10):
        w.put(1.79e9 + k, [k, 2 * k])
    w.stop()
    r = plc_db.create_reader(conn).connect()
    try:
        t, names, cols = r.load(["Druck", "Temp"], 1.79e9 - 1, 1.79e9 + 20, project="A")
    finally:
        r.close()
    assert len(t) == 10 and names == ["Druck", "Temp"] and list(cols[1]) == [2.0 * k for k in range(10)]


# ---- Webserver ----------------------------------------------------------------------------------------------------
def test_web_login_and_iocheck_api():
    import plc_iocheck as io
    import plc_web
    from plc_webauth import hash_password
    app = plc_web.create_app(lambda: None, users={"tablet1": hash_password("geheim123")},
                             logos=[os.path.join(ROOT, "logo.png")])
    c = app.test_client()
    assert c.get("/api/io").status_code == 401
    assert 'src="logo/0"' in c.get("/login").get_data(as_text=True)            # Logo auf der Anmeldeseite …
    assert c.get("/logo/0").data[:4] == b"\x89PNG" and c.get("/logo/1").status_code == 404   # … frei abrufbar
    import plc_i18n
    plc_i18n.load("en")                                                        # Webseiten in der Programmsprache
    try:
        page = c.get("/login").get_data(as_text=True)
        assert '<html lang="en">' in page and ">Log in</button>" in page and "{{" not in page
    finally:
        plc_i18n.load("de")
    assert ">Anmelden</button>" in c.get("/login").get_data(as_text=True)
    assert c.post("/login", data={"benutzer": "tablet1", "passwort": "geheim123"}).status_code == 302
    br = io.IoWebBridge()
    sigs = [io.IoSignal("E0.0"), io.IoSignal("E0.1")]
    br.publish(sigs, io.IoTracker(), "Test", io.matrix_rows(sigs))
    plc_web.set_io_bridge(br)
    try:
        j = c.get("/api/io?ver=-1").get_json()
        assert j["active"] and j["user"] == "tablet1" and len(j["static"]["sig"]) == 2
        r = c.post("/api/io/cmd", json={"ver": j["ver"], "cmd": "status", "i": 1, "status": "ok"})
        assert r.status_code == 200
        cmd = br.commands.get_nowait()
        assert cmd[0] == "status" and cmd[1] is sigs[1] and cmd[3] == "tablet1"
        assert c.post("/api/io/cmd", data="x").status_code == 415
        assert c.get("/api/io/protokoll.pdf").data[:5] == b"%PDF-"
        assert "IO-Check" in c.get("/io").get_data(as_text=True)
        # Fotos: ohne gespeicherten Prüfstand Fehlermeldung, sonst an das Fenster; nur Bild-Inhaltstyp
        png = open(os.path.join(ROOT, "logo.png"), "rb").read()
        url = f"/api/io/foto?ver={j['ver']}&i=0"
        r = c.post(url, data=png, content_type="image/png")
        assert r.status_code == 400 and "speichern" in r.get_json()["error"]
        br.photo_dir = os.path.join(ROOT, "tests", "_fotos_test")
        assert c.post(url, data=png, content_type="image/png").status_code == 200
        cmd = br.commands.get_nowait()
        assert cmd[0] == "photo" and cmd[1] is sigs[0] and cmd[2] == png and cmd[3] == "tablet1"
        assert c.post(url, data=png, content_type="text/plain").status_code == 415
        assert c.post(url, data=b"kein Bild", content_type="image/jpeg").status_code == 400
        assert c.get("/api/io/foto/0/x.jpg").status_code == 404
        import shutil
        try:
            name = io.add_photo(sigs[0], br.photo_dir, png)
            assert c.get(f"/api/io/foto/0/{name}").data == png
            assert c.get(f"/api/io/foto/1/{name}").status_code == 404           # anderes Signal
            assert c.get("/api/io?ver=-1").get_json()["dyn"][0][9] == [name]
            r = c.post("/api/io/cmd", json={"ver": j["ver"], "cmd": "photo_del", "i": 0, "name": name})
            assert r.status_code == 200 and br.commands.get_nowait()[:3] == ("photo_del", sigs[0], name)
        finally:
            shutil.rmtree(br.photo_dir, ignore_errors=True)
        # Benutzer mit Leserecht: sieht alles, ändert nichts (Status, Fotos), wird nicht als Beobachter gezählt
        ro = plc_web.create_app(lambda: None, users={"leser": hash_password("geheim123")},
                                rights={"leser": "lesen"}).test_client()
        assert ro.post("/login", data={"benutzer": "leser", "passwort": "geheim123"}).status_code == 302
        j2 = ro.get("/api/io?ver=-1&sel=1").get_json()
        assert j2["write"] is False and j["write"] is True and 1 not in br.watch
        assert ro.post("/api/io/cmd", json={"ver": j2["ver"], "cmd": "status", "i": 1, "status": "ok"}).status_code == 403
        assert ro.post(f"/api/io/foto?ver={j2['ver']}&i=0", data=png, content_type="image/png").status_code == 403
        assert br.commands.empty()
        assert ro.get("/api/io/protokoll.pdf").data[:5] == b"%PDF-"
    finally:
        plc_web.set_io_bridge(None)


def test_iocheck_photos_project_and_protocol(tmp_path):
    """Fotos: im Ordner neben dem Prüfstand, beim Speichern unter neuem Namen mitkopiert, beim Aktualisieren der Liste
    übernommen, im Protokoll mit Verweis und als Anhang (abschaltbar)."""
    import plc_iocheck as io
    png = open(os.path.join(ROOT, "logo.png"), "rb").read()
    assert io.photo_dir(str(tmp_path / "Anlage.iocheck.json")) == str(tmp_path / "Anlage_fotos")
    assert io.photo_dir("") == ""
    s = io.IoSignal("%I0.0", symbol="B1")
    with pytest.raises(ValueError):
        io.add_photo(s, "", png)                                  # nicht gespeichert
    with pytest.raises(ValueError):
        io.add_photo(s, str(tmp_path / "f"), b"GIF89a")
    p = io.IoProject(signals=[s, io.IoSignal("E0.1")])
    p.save(str(tmp_path / "Anlage.iocheck.json"))
    n1 = io.add_photo(s, io.photo_dir(p.path), png)
    n2 = io.add_photo(s, io.photo_dir(p.path), png)
    assert n1 != n2 and n1.startswith("E0.0_") and n1.endswith(".png")
    p.save()
    q = io.IoProject.load(p.path)
    assert q.signals[0].photos == [n1, n2] and "photos" not in q.signals[1].to_dict()
    q.save(str(tmp_path / "Kopie.iocheck.json"))                  # Fotos mitkopieren
    assert sorted(os.listdir(tmp_path / "Kopie_fotos")) == sorted([n1, n2])
    assert io.remove_photo(q.signals[0], io.photo_dir(q.path), n2) and not (tmp_path / "Kopie_fotos" / n2).exists()
    assert (tmp_path / "Anlage_fotos" / n2).exists()             # Original unberührt
    new, kept, _gone = io.update_list(q.signals, [io.IoSignal("E0.0", bmk="-B1")])
    assert new[0].photos == [n1] and kept == 1
    io.set_status(new[0], "fehler", remark="Sensor verdreht")
    with_ph = io.write_protocol(str(tmp_path / "m.pdf"), new, "Anlage", q.path, photos=True)
    without = io.write_protocol(str(tmp_path / "o.pdf"), new, "Anlage", q.path, photos=False)
    d1, d2 = open(with_ph, "rb").read(), open(without, "rb").read()
    assert d1.count(b"/Subtype /Image") == 1 and b"/Subtype /Image" not in d2
    assert len(d1) > len(d2)
    assert io.protocol_signals([io.IoSignal("E9.0", scanned=True, photos=[n1])])     # Scan-Signal mit Foto


# ---- Sprachdateien, Anleitung, Version --------------------------------------------------------------------------
def _entries(path):
    text = open(path, encoding="utf-8").read()
    return re.findall(r"^@ (.*)\n> ?(.*)$", text, re.M)


def test_english_translation_complete_and_placeholders():
    """Jeder Text in sprachen/en.txt ist übersetzt, und die Übersetzung hat dieselben Platzhalter ({0}, {1:.1f} …) wie
    das Original.
    """
    entries = _entries(os.path.join(ROOT, "sprachen", "en.txt"))
    missing = [k for k, v in entries if not v.strip()]
    assert not missing, f"{len(missing)} Texte ohne Übersetzung, z. B. {missing[:3]}"
    import string

    def fields(text):                                   # Namen der Platzhalter ({0}, {1:%H:%M} -> 0, 1); {{ }} zählt nicht
        """Namen der Platzhalter eines Textes (sortiert; "?" bei ungültiger Formatangabe)."""
        try:
            return sorted({f for _l, f, _s, _c in string.Formatter().parse(text.replace("\\n", "\n")) if f is not None})
        except ValueError:
            return ["?"]
    bad = [k for k, v in entries if fields(k) != fields(v)]
    assert not bad, f"Platzhalter passen nicht: {bad[:3]}"


def test_all_tr_texts_in_language_file():
    """Alle tr()-Texte des Programms stehen in de.txt (sonst: python tools/extract_tr.py plc .)."""
    import ast
    import glob
    keys = {k for k, _v in _entries(os.path.join(ROOT, "sprachen", "de.txt"))}
    unknown = []
    for path in glob.glob(os.path.join(ROOT, "src", "plc_*.py")) + glob.glob(os.path.join(ROOT, "src", "plc_treiber", "*.py")):
        tree = ast.parse(open(path, encoding="utf-8").read())
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("tr", "N_") and n.args \
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                text = n.args[0].value.replace("\\", "\\\\").replace("\n", "\\n")
                if text not in keys:
                    unknown.append((os.path.basename(path), n.args[0].value[:50]))
    assert not unknown, f"{len(unknown)} Texte fehlen in sprachen/de.txt: {unknown[:5]}"


def _headings(path):
    """Überschriften-Ebenen der RST-Datei in Reihenfolge (Zeichen der Unterstreichung, z. B. "=" oder "-")."""
    lines = open(path, encoding="utf-8").read().split("\n")
    return [lines[i][0] for i in range(1, len(lines)) if re.fullmatch(r"[=\-]{5,}", lines[i])
            and lines[i - 1].strip() and not re.fullmatch(r"[=\-]{5,}", lines[i - 1])]


def test_manuals_same_structure_and_images():
    """Deutsche und englische Anleitung sind gleich gegliedert (Kontexthilfe F1), und alle eingebundenen Bilder
    existieren.
    """
    de = os.path.join(ROOT, "doc", "bedienungsanleitung.rst")
    en = os.path.join(ROOT, "doc", "user_manual.rst")
    assert _headings(de) == _headings(en), "Deutsche und englische Anleitung müssen gleich gegliedert sein (F1)"
    for path in (de, en):
        for img in re.findall(r"^\.\. (?:figure|image):: (\S+)", open(path, encoding="utf-8").read(), re.M):
            assert os.path.exists(os.path.join(ROOT, "doc", img)), f"Bild fehlt: {img}"
    assert "images/en/" in open(en, encoding="utf-8").read()


def test_manual_reference_up_to_date():
    """Kapitel „Referenz“ ist aus Mitschrift und referenz_texte erzeugt (tools/make_referenz.py) und vollständig."""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import make_referenz
    make_referenz.MISSING.clear()
    data = {}
    for lang in ("de", "en"):
        with open(os.path.join(ROOT, "doc", "referenz", f"referenz_{lang}.json"), encoding="utf-8") as f:
            data[lang] = json.load(f)
    out = make_referenz.build(data)
    assert not make_referenz.MISSING, f"ohne Beschreibung: {make_referenz.MISSING}"
    for lang, path in make_referenz.FILES.items():
        text = open(path, encoding="utf-8").read()
        a = text.index(make_referenz.START)
        b = text.index(make_referenz.END) + len(make_referenz.END)
        assert text[a:b] == "\n".join(out[lang]).rstrip("\n"), f"Referenz veraltet: python tools/make_referenz.py ({lang})"


def test_manual_html_builds_without_messages(tmp_path):
    """Beide Anleitungen lassen sich mit docutils ohne Warnungen nach HTML umwandeln."""
    docutils = pytest.importorskip("docutils.core")
    import docutils as du
    # ab docutils 0.22 den Namen im Argument „writer“ (writer_name entfällt mit 2.0), davor writer_name
    writer = {"writer": "html5"} if du.__version_info__[:2] >= (0, 22) else {"writer_name": "html5"}
    for name in ("bedienungsanleitung", "user_manual"):
        out = tmp_path / f"{name}.html"
        docutils.publish_file(source_path=os.path.join(ROOT, "doc", f"{name}.rst"), destination_path=str(out),
                              **writer, settings_overrides={"input_encoding": "utf-8",
                                                                      "output_encoding": "utf-8",
                                                                      "syntax_highlight": "none",
                                                                      "report_level": 2, "halt_level": 5,
                                                                      "warning_stream": open(os.devnull, "w")})
        html = out.read_text(encoding="utf-8")
        assert 'class="system-message"' not in html, f"Fehlermeldung in {name}.html"


def test_child_env_frozen(monkeypatch):
    """Programmdatei (PyInstaller/AppImage): zweites Programm startet mit bereinigter Umgebung."""
    import plc_common
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "/tmp/.mount_x/usr/lib/PLCDatenlogger")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_x/usr/lib/PLCDatenlogger/_internal")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/lib")
    monkeypatch.setenv("QT_PLUGIN_PATH", "/tmp/.mount_x/plugins")
    env = plc_common.child_env()
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1" and "_PYI_APPLICATION_HOME_DIR" not in env
    assert env["LD_LIBRARY_PATH"] == "/opt/lib" and "LD_LIBRARY_PATH_ORIG" not in env and "QT_PLUGIN_PATH" not in env


def test_program_command_iocheck():
    """Befehlszeilen für Logger, Konfiguration und IO-Check (Start aus dem Quelltext)."""
    from plc_common import program_command
    assert program_command("iocheck", "a.json")[1:] == [os.path.join(ROOT, "src", "plc_logger.py"), "--iocheck",
                                                         "a.json"]
    assert program_command("config")[1].endswith("plc_config.py")
    assert program_command("logger", "a.json")[2:] == ["a.json"]
    import plc_iocheck_start                                             # Startprogramm PLCIOCheck.exe
    assert callable(plc_iocheck_start.main)


def test_version_consistent():
    """CHANGELOG.md hat einen Abschnitt für die aktuelle APP_VERSION."""
    out = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "bump_version.py")], capture_output=True,
                         text=True, check=True).stdout.strip()
    changelog = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
    assert f"## [{out}]" in changelog, f"CHANGELOG.md hat keinen Abschnitt [{out}]"


def test_qr_code():
    """QR-Code: quadratisch, Größe 17 + 4·Version, Suchmuster oben links; mit OpenCV (falls installiert) lesbar."""
    import plc_qr
    url = "https://192.168.0.20:8080/io?token=abcdef123456"
    m = plc_qr.encode(url)
    n = len(m)
    assert (n - 17) % 4 == 0 and all(len(r) == n for r in m)
    assert all(m[0][x] for x in range(7)) and not m[1][1] and m[2][2]          # Suchmuster oben links
    cv2 = pytest.importorskip("cv2")
    img = np.full(((n + 8) * 6, (n + 8) * 6), 255, np.uint8)
    for y, row in enumerate(m):
        for x, v in enumerate(row):
            if v:
                img[(y + 4) * 6:(y + 5) * 6, (x + 4) * 6:(x + 5) * 6] = 0
    assert cv2.QRCodeDetector().detectAndDecode(img)[0] == url


# ---- Benachrichtigungen -----------------------------------------------------------------------------------------
def _local_servers():
    """HTTP-Server (sammelt POSTs) und minimaler SMTP-Server auf zufälligen Ports -> (http_port, smtp_port, Liste)."""
    import socketserver
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    got = []

    class H(BaseHTTPRequestHandler):
        """HTTP-Empfänger: merkt sich jeden POST (Teams, ntfy, Webhook) in ``got``."""
        def do_POST(self):
            """Anfrage samt Kopfzeilen und Inhalt merken und mit 200 beantworten."""
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            got.append(("http", self.path, dict(self.headers), body))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            """Keine Ausgabe auf der Konsole."""
            pass

    class S(socketserver.StreamRequestHandler):
        """Minimaler SMTP-Server: beantwortet die Befehle eines Mail-Clients und merkt sich die Nachricht."""
        def handle(self):
            """Ein SMTP-Gespräch: Befehle zeilenweise beantworten, zwischen DATA und „.“ die Nachricht sammeln."""
            w = lambda t: self.wfile.write((t + "\r\n").encode())       # noqa: E731
            w("220 test")
            data = False
            lines = []
            for raw in self.rfile:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if data:
                    if line == ".":
                        data = False
                        got.append(("smtp", "\n".join(lines)))
                        w("250 ok")
                    else:
                        lines.append(line)
                    continue
                cmd = line[:4].upper()
                if cmd in ("EHLO", "HELO"):
                    w("250 test")
                elif cmd == "DATA":
                    data = True
                    w("354 go")
                elif cmd == "QUIT":
                    w("221 bye")
                    return
                else:
                    w("250 ok")
    http = HTTPServer(("127.0.0.1", 0), H)
    smtp = socketserver.ThreadingTCPServer(("127.0.0.1", 0), S)
    for srv in (http, smtp):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    return http, smtp, got


def test_notify_channels_and_engine(tmp_path):
    """Benachrichtigungen: Teams, ntfy und E-Mail kommen bei den lokalen Testservern an; mit Triggern gelten Sperrzeit
    und „Gehen nur nach gemeldetem Kommen“.
    """
    import plc_notify as nf
    from plc_events import EventLog, Trigger, TriggerEngine
    http, smtp, got = _local_servers()
    try:
        hp, sp = http.server_address[1], smtp.server_address[1]
        s = nf.settings({"aktiv": True, "gehen": True, "sperre_s": 60,
                         "email": {"aktiv": True, "server": "127.0.0.1", "port": sp, "modus": "keine",
                                   "an": "a@test.de"},
                         "webhook": {"aktiv": True, "art": "teams", "url": f"http://127.0.0.1:{hp}/teams"},
                         "ntfy": {"aktiv": True, "url": f"http://127.0.0.1:{hp}/thema"}})
        res = nf.send_all(s, nf.test_message("Anlage"))
        assert all(not err for _c, err in res), res
        kinds = sorted(g[0] + (g[1] if g[0] == "http" else "") for g in got)
        assert kinds == ["http/teams", "http/thema", "smtp"]
        teams = next(g for g in got if g[0] == "http" and g[1] == "/teams")
        assert b"AdaptiveCard" in teams[3]
        # Trigger -> Notifier mit Sperrzeit; Gehen nur nach gemeldetem Kommen
        sent = []
        nt = nf.Notifier({"benachrichtigung": s}, "Anlage", sender=lambda _s, m: sent.append((m.kind, m.ts)) or [])
        eng = TriggerEngine([Trigger("A", "{T} > 80", "", "Alarm"), Trigger("I", "{T} > 0", "", "Info")],
                            EventLog(str(tmp_path / "ev.csv")), notify=nt.event)
        for ts, v in ((1, 70), (2, 85), (3, 70), (4, 90), (5, 70), (100, 95)):
            eng.evaluate(ts, {"T": v})
        nt.stop()
        assert sent == [("KOMMT", 2), ("GEHT", 3), ("KOMMT", 100)]
    finally:
        http.shutdown()
        smtp.shutdown()


def test_notifier_retries_failed_channel(monkeypatch):
    """Benachrichtigung: ein fehlgeschlagener Kanal wird nachgesendet (bis RETRY_S erschöpft), ein funktionierender nicht
    doppelt; Slack maskiert <, > und &."""
    import time
    import plc_notify as nf
    monkeypatch.setattr(nf, "RETRY_S", (0.05, 0.05))
    calls, msgs = [], []

    def sender(_s, m, channels=None):
        chans = channels or ["email", "ntfy"]
        calls.append(tuple(chans))
        return [(c, "Netz weg" if c == "email" and len(calls) < 3 else "") for c in chans]
    s = {"aktiv": True, "prio_min": "Info", "email": {"aktiv": True}, "ntfy": {"aktiv": True}}
    nt = nf.Notifier({"benachrichtigung": s}, "A", emit=msgs.append, sender=sender)
    assert nt.event("KOMMT", "T", "Alarm", "x", 1.0)
    for _ in range(100):
        if len(calls) >= 3:
            break
        time.sleep(0.02)
    nt.stop()
    assert calls == [("email", "ntfy"), ("email",), ("email",)] and len(msgs) == 2 and "neuer Versuch" in msgs[0]
    m = nf.Message("KOMMT", "T", "Alarm", "Druck < 5 bar & <!channel>", 0.0)
    text = nf.webhook_payload("slack", m)["text"]
    assert "&lt;!channel&gt;" in text and "&lt; 5 bar &amp;" in text


# ---- OPC-UA-Server ----------------------------------------------------------------------------------------------
def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_opcua_plaintext_login_rule():
    """Hinweis „Passwörter im Klartext“: nur mit Web-Benutzern und ausschließlich Endpunkten ohne Sicherheit."""
    import plc_opcua_server as us
    assert us.plaintext_login({"benutzer": "web", "sicherheit": ["none"]}, {"a": "h"})
    assert not us.plaintext_login({"benutzer": "web", "sicherheit": ["none", "Basic256Sha256,SignAndEncrypt"]}, {"a": 1})
    assert not us.plaintext_login({"benutzer": "", "sicherheit": ["none"]}, {"a": "h"})
    assert not us.plaintext_login({"benutzer": "web", "sicherheit": ["none"]}, {})


def test_opcua_server_with_recorder(tmp_path):
    """OPC-UA-Server mit Demo-Aufzeichnung: Anmeldung erforderlich, Werte (auch berechnete) mit passenden Typen,
    Ordnerstruktur, Status; beim Stopp wird der Server beendet.
    """
    pytest.importorskip("asyncua")
    import time

    from asyncua.sync import Client

    import plc_opcua_server as us
    from plc_common import Plc, default_connection
    from plc_recorder import Recorder, demo_config
    from plc_webauth import hash_password
    charts, variables = demo_config()
    port = _free_port()
    conn = default_connection()
    conn.update(csv_ordner=str(tmp_path), csv_aktiv=0, projekt="Testanlage",
                web_benutzer={"pruefer": hash_password("geheim", 1000)},
                opcua_server={"aktiv": True, "host": "127.0.0.1", "port": port, "intervall_ms": 100,
                              "anonym": False, "benutzer": "web"})
    # Namen mit Doppelpunkt (Allen-Bradley „Program:Main.x“): Browse-Name darf nicht als „ns:Name“ gelesen werden
    vs = [v for v in variables if not v.formula]
    vs[-1].name = "Program:My_Test.root"
    rec = Recorder(conn, [Plc(name="Linie:1")], charts, variables, demo=True)
    rec.start()
    try:
        assert rec.opcua is not None, list(rec.messages)
        time.sleep(1.0)
        url = f"opc.tcp://127.0.0.1:{port}/plc-datenlogger/"
        bad = Client(url, timeout=5)                       # ohne Anmeldung: abgewiesen
        bad.set_user("pruefer")
        bad.set_password("falsch")
        with pytest.raises(Exception):
            bad.connect()
        try:
            bad.disconnect()
        except Exception:
            pass
        c = Client(url, timeout=5)
        c.set_user("pruefer")
        c.set_password("geheim")
        c.connect()
        try:
            ns = c.get_namespace_index(us.NS_URI)
            t = c.get_node(f"ns={ns};s=Temperatur").read_value()
            assert isinstance(t, float)
            assert isinstance(c.get_node(f"ns={ns};s=Pumpe").read_value(), bool)
            m = c.get_node(f"ns={ns};s=Mittel").read_value()           # berechnete Variable
            assert isinstance(m, float)
            folders = [n.read_browse_name().Name
                       for n in c.get_node(f"ns={ns};s=PLC Datenlogger").get_children()]
            assert folders[:2] == ["Linie:1", "Berechnet"] and "Status" in folders
            assert c.get_node(f"ns={ns};s=Program:My_Test.root").read_browse_name().Name == "Program:My_Test.root"
            assert c.get_node(f"ns={ns};s=Status:0").read_value() is True
        finally:
            c.disconnect()
    finally:
        rec.stop()
    assert rec.opcua is None


# ---- Prozessbild im Browser -------------------------------------------------------------------------------------
def test_process_view_api(tmp_path):
    import types

    import plc_web
    import plc_web_prozess as wp
    from plc_recorder import demo_config
    from plc_webauth import hash_password
    _charts, variables = demo_config()
    cfg = str(tmp_path / "anlage.json")
    rec = types.SimpleNamespace(config_path=cfg, conn={"projekt": "X"}, vars=variables, charts=[],
                                last_row=lambda: (None, None), status_list=lambda: [], count=lambda: 0,
                                running=True)
    app = plc_web.create_app(lambda: rec, token="abc", users={"chef": hash_password("pw", 1000)})
    c = app.test_client()
    j = c.get("/api/prozess?token=abc").get_json()
    assert not j["saved"] and not j["edit"]                           # nur Zugriffscode: ansehen
    assert {t["var"] for t in j["layout"]["seiten"][0]["kacheln"]} >= {"Pumpe", "Mittel"}
    assert next(t for t in j["layout"]["seiten"][0]["kacheln"] if t["var"] == "Pumpe")["typ"] == "status"
    lay = {"seiten": [{"name": "A", "kacheln": [
        {"typ": "zeiger", "var": "Druck", "x": 11, "y": 0, "w": 5, "h": 2, "min": "0", "max": 10, "og_alarm": "x",
         "farbe": "red", "titel": "<b>" * 50, "boese": 1}]}]}
    assert c.post("/api/prozess?token=abc", json=lay).status_code == 403
    c.post("/login", data={"benutzer": "chef", "passwort": "pw"})
    assert c.post("/api/prozess", data="x").status_code == 415
    r = c.post("/api/prozess", json=lay).get_json()
    t = r["layout"]["seiten"][0]["kacheln"][0]
    assert t["w"] == 1 and t["min"] == 0.0 and "og_alarm" not in t and "farbe" not in t and "boese" not in t
    assert len(t["titel"]) == 80
    assert wp.load_layout(cfg) == r["layout"]
    assert c.get("/api/prozess").get_json()["saved"]
    assert c.post("/api/prozess", json={"seiten": "x"}).status_code == 400
    page = c.get("/prozess").get_data(as_text=True)
    assert "Prozessbild" in page and "Diagramme" in page


def test_qt_platform_setup_wayland(monkeypatch):
    """Linux mit Wayland und XWayland: Qt über xcb; eigene Einstellung und PLC_WAYLAND=1 haben Vorrang."""
    import plc_common
    monkeypatch.setattr(plc_common.sys, "platform", "linux")
    for k in ("QT_QPA_PLATFORM", "PLC_WAYLAND", "XDG_SESSION_TYPE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("DISPLAY", ":0")
    plc_common.qt_platform_setup()
    assert os.environ["QT_QPA_PLATFORM"] == "xcb"
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland")
    plc_common.qt_platform_setup()
    assert os.environ["QT_QPA_PLATFORM"] == "wayland"
    monkeypatch.delenv("QT_QPA_PLATFORM")
    monkeypatch.setenv("PLC_WAYLAND", "1")
    plc_common.qt_platform_setup()
    assert "QT_QPA_PLATFORM" not in os.environ
    monkeypatch.delenv("PLC_WAYLAND")
    monkeypatch.delenv("DISPLAY")                       # kein XWayland: bei Wayland bleiben
    plc_common.qt_platform_setup()
    assert "QT_QPA_PLATFORM" not in os.environ


def test_manual_no_figures_in_tables():
    """Keine Abbildungen in Tabellenzellen: rinohtype (PDF) kann Tabellenzeilen nicht umbrechen und bricht ab, wenn eine
    Zeile mit Bild höher als eine Seite wird (AssertionError in flow_inner)."""
    for name in ("bedienungsanleitung", "user_manual"):
        lines = open(os.path.join(ROOT, "doc", f"{name}.rst"), encoding="utf-8").read().splitlines()
        in_table = False
        for no, line in enumerate(lines, 1):
            if line.startswith(".. list-table::"):
                in_table = True
            elif line and not line[0].isspace():
                in_table = False
            elif in_table and re.match(r"\s+\.\. (figure|image)::", line):
                raise AssertionError(f"{name}.rst Zeile {no}: Abbildung in einer Tabellenzelle")


def test_headless_status_and_stop_request(tmp_path, demo_config, monkeypatch):
    """Headless-Logger: Statusdatei beim Start, Beenden über eine Beenden-Datei (wie im Konfigurationsprogramm),
    danach abgemeldet; Statusdateien ohne Lebenszeichen werden aufgeräumt."""
    import threading
    import time
    import plc_headless as hl
    run_dir = str(tmp_path / "laufend")
    monkeypatch.setattr(hl, "RUN_DIR", run_dir)
    hl.write_status({"pid": 99999, "projekt": "alt", "start": 0}, run_dir)
    assert [i["pid"] for i in hl.running_loggers(run_dir)] == [99999]
    assert hl.running_loggers(run_dir, now=time.time() + hl.STALE_S + 1) == []      # abgestürzt: aufgeräumt
    assert not os.listdir(run_dir)
    result = {}
    th = threading.Thread(target=lambda: result.setdefault("rc", hl.run(demo_config, demo=True)), daemon=True)
    th.start()
    deadline = time.time() + 20
    while time.time() < deadline and not hl.running_loggers(run_dir):
        time.sleep(0.1)
    found = hl.running_loggers(run_dir)
    assert len(found) == 1 and found[0]["pid"] == os.getpid() and not found[0]["stop"]
    assert found[0]["config"] == os.path.abspath(demo_config)
    hl.request_stop(found[0]["pid"], run_dir)
    assert hl.running_loggers(run_dir)[0]["stop"]
    th.join(20)
    assert not th.is_alive() and result.get("rc") == 0
    assert hl.running_loggers(run_dir) == [] and not os.listdir(run_dir)


def test_program_icons_present():
    """Je Programm ein Icon (ICO mit 16 bis 256 Pixeln, PNG); Build-Skripte und Installer verwenden sie."""
    import struct
    for name in ("logger", "konfiguration", "iocheck", "ereignisse", "headless"):
        data = open(os.path.join(ROOT, "icons", name + ".ico"), "rb").read()
        count = struct.unpack("<HHH", data[:6])[2]
        sizes = {data[6 + 16 * i] or 256 for i in range(count)}
        assert {16, 24, 32, 48, 256} <= sizes, (name, sizes)
        assert open(os.path.join(ROOT, "icons", name + ".png"), "rb").read(8) == b"\x89PNG\r\n\x1a\n"
    bat = open(os.path.join(ROOT, "build.bat"), encoding="utf-8").read()
    assert "--icon icons\\konfiguration.ico" in bat and "--icon icons\\iocheck.ico" in bat
    iss = open(os.path.join(ROOT, "installer.iss"), encoding="utf-8").read()
    assert "icons\\ereignisse.ico" in iss and "icons\\headless.ico" in iss
    for script in ("build_appimage.sh", "build_macos.sh"):
        assert "icons:icons" in open(os.path.join(ROOT, script), encoding="utf-8").read(), script


def test_logo_default_is_manufacturer_logo():
    """Leeres Logo-Feld: Herstellerlogo logo.png; „-“: kein Logo; eingetragene Datei bleibt."""
    from plc_common import logo_file, logo_paths
    assert os.path.basename(logo_file({"logo": ""})) == "logo.png" and os.path.isfile(logo_file({}))
    assert logo_file({"logo": "-"}) == "" and logo_paths({"logo": "-"}) == []
    assert [os.path.basename(p) for p in logo_paths({"kundenlogo": "kunde.png"})] == ["kunde.png", "logo.png"]
    assert logo_file({"logo": "firma.svg"}) == "firma.svg"


def test_self_signed_cert_long_hostname(tmp_path, monkeypatch):
    """Selbstsigniertes Zertifikat auch bei Rechnernamen über 64 Zeichen (Common Name ist darauf begrenzt)."""
    pytest.importorskip("cryptography")
    import socket
    import plc_web
    long_name = "rechner-" + "x" * 70 + ".local"
    monkeypatch.setattr(socket, "gethostname", lambda: long_name)
    cert, key = plc_web.ensure_self_signed(str(tmp_path / "c.pem"), str(tmp_path / "k.pem"))
    from cryptography import x509
    c = x509.load_pem_x509_certificate(open(cert, "rb").read())
    assert long_name in c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
        x509.DNSName)


def test_db_storage_info_sqlite_and_metrics(tmp_path):
    """Speicherplatz: SQLite (Datei, Tabelle, Anzahl Werte), Kennzahlen aus /metrics, Größenangaben."""
    import datetime as dt
    import plc_db
    conn = {"db_typ": "sqlite", "db_datei": str(tmp_path / "w.db"), "db_tabelle": "werte", "projekt": "A"}
    b = plc_db.SqliteBackend(plc_db.db_settings(conn))
    b.connect()
    z = dt.datetime(2026, 10, 30, tzinfo=dt.timezone.utc)
    b.insert([(z + dt.timedelta(seconds=k), "A", "Druck", float(k)) for k in range(1234)])
    st = b.storage()
    b.close()
    assert st.zeilen == 1234 and st.gesamt > 0 and (st.tabelle is None or 0 < st.tabelle <= st.gesamt)
    text = plc_db.storage_info(conn)
    assert "Werte: 1.234" in text and "Datenbank gesamt:" in text
    assert plc_db.storage_info({"db_typ": ""}) == "Keine Datenbank gewählt."
    metrics = ('# HELP x\nvm_data_size_bytes{type="indexdb/file"} 1000\nvm_data_size_bytes{type="storage/small"} 2.5e3\n'
               'other_metric 7\nprometheus_tsdb_wal_storage_size_bytes 300\n')
    assert plc_db._metric_sum(metrics, {"vm_data_size_bytes"}) == 3500
    assert plc_db._metric_sum(metrics, {"fehlt"}) is None
    assert plc_db.fmt_bytes(512) == "512 B" and plc_db.fmt_bytes(3_400_000) == "3,4 MB"
    assert plc_db.fmt_bytes(None) == "–"


def test_victoriametrics_storage_helpers():
    """VictoriaMetrics: Aufbewahrung als Zeitraum, Tage, gespeicherte Werte aus /metrics."""
    import plc_db
    assert plc_db._vm_range("") == "31d" and plc_db._vm_range("3") == "93d" and plc_db._vm_range("90d") == "90d"
    assert plc_db._range_days("90d") == 90 and plc_db._range_days("1y") == 365 and plc_db._range_days("x") == 0
    text = 'vm_rows{type="storage/small"} 100\nvm_rows{type="storage/big"} 50\nvm_rows{type="indexdb/file"} 9\n'
    assert plc_db._vm_rows(text) == 150 and plc_db._vm_rows("") is None


@pytest.mark.skipif(not os.environ.get("PLC_TEST_VICTORIAMETRICS"), reason="kein VictoriaMetrics-Server")
def test_victoriametrics_real_server_storage():
    """Echter VictoriaMetrics-Server (Workflow „Tests“ unter Linux): schreiben, Speicherplatz je Projekt abfragen."""
    import time
    import urllib.parse
    import urllib.request
    import plc_db
    url = urllib.parse.urlparse(os.environ["PLC_TEST_VICTORIAMETRICS"])
    table = f"plc_test_{os.getpid()}"
    now = time.time()
    for proj, n in (("Kunde A", 120), ("Kunde B", 60)):
        conn = {"db_typ": "victoriametrics", "db_host": url.hostname, "db_port": url.port or 8428,
                "db_tabelle": table, "projekt": proj}
        w = plc_db.DbWriter(conn, ["Druck", "Temp"], interval_s=0.1)
        w.start()
        for k in range(n):
            w.put(now - 300 + k, [float(k), 20.0])
        time.sleep(1.0)
        w.stop()
        assert w.written == 2 * n, w.status()
    urllib.request.urlopen(os.environ["PLC_TEST_VICTORIAMETRICS"] + "/internal/force_flush").read()
    text = plc_db.storage_info(conn)
    assert "Aufbewahrung: 90d" in text and "Datenbank gesamt:" in text
    assert "Kunde A: 240 Werte, 2 Variablen" in text and "Kunde B: 120 Werte, 2 Variablen" in text, text


def test_grafana_dashboard_layout():
    """Grafana-Dashboard: Anordnung wie im Logger (Seiten -> Zeilen, Raster), Achsen, Farben, Abfragen je Datenbank."""
    import plc_grafana
    from plc_common import Axis, Chart, Variable
    charts = [Chart("A", [Axis("Druck bar"), Axis("Temp", auto=False, y_min=0, y_max=200)], page="Seite 1"),
              Chart("B", page="Seite 1"), Chart("C", page="Seite 1"), Chart("D", page="Seite 2"), Chart("leer")]
    variables = [Variable("Druck", color="#ff0000", chart=0), Variable("Temp", chart=0, axis=1),
                 Variable("Ein", dtype="BOOL", chart=1), Variable("Ven'til[0]", chart=2), Variable("X", chart=3)]
    conn = {"db_typ": "victoriametrics", "db_tabelle": "anlage", "projekt": "Kunde A", "anordnung": "tabs",
            "seite_anordnung": "raster", "raster_spalten": 2, "fenster_s": 60}
    d = plc_grafana.dashboard(conn, charts, variables)
    rows = [p for p in d["panels"] if p["type"] == "row"]
    assert [r["title"] for r in rows] == ["Seite 1", "Seite 2"] and rows[1]["collapsed"]   # Tabs: nur die erste offen
    top = [p for p in d["panels"] if p["type"] == "timeseries"]
    assert [(p["title"], p["gridPos"]["x"], p["gridPos"]["w"]) for p in top] == [("A", 0, 12), ("B", 12, 12),
                                                                                  ("C", 0, 24)]
    assert [p["title"] for p in rows[1]["panels"]] == ["D"]                   # Diagramm ohne Variablen fehlt
    a = top[0]
    assert a["targets"][0]["expr"] == 'anlage_wert{projekt="$projekt",variable="Druck"}'
    ov = {o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]} for o in a["fieldConfig"]["overrides"]}
    assert ov["Druck"]["color"]["fixedColor"] == "#ff0000" and ov["Druck"]["custom.axisPlacement"] == "left"
    assert ov["Temp"]["custom.axisPlacement"] == "right" and ov["Temp"]["max"] == 200 and "unit" in ov["Temp"]
    assert d["time"]["from"] == "now-60s" and d["templating"]["list"][0]["current"]["value"] == "Kunde A"
    ids = [p["id"] for p in d["panels"]] + [q["id"] for r in rows for q in r["panels"]]
    assert len(ids) == len(set(ids))
    sql = plc_grafana.dashboard(dict(conn, db_typ="timescale"), charts, variables)
    q = [p for p in sql["panels"] if p["type"] == "timeseries"][2]["targets"][0]["rawSql"]
    assert "variable = 'Ven''til[0]'" in q and "$__timeFilter(zeit)" in q
    assert 'FROM "anlage"' in q and "projekt = ${projekt:sqlstring}" in q       # Groß/klein bleibt; ' maskiert Grafana
    pv = sql["templating"]["list"][0]
    assert "$__timeFilter(zeit)" in pv["query"] and pv["refresh"] == 2           # kein DISTINCT über die ganze Tabelle
    quest = plc_grafana.dashboard(dict(conn, db_typ="questdb", db_tabelle="Anlage"), charts, variables)
    q = [p for p in quest["panels"] if p["type"] == "timeseries"][0]["targets"][0]["rawSql"]
    assert "coalesce(projekt, '') = ${projekt:sqlstring}" in q and "FROM Anlage " in q   # leeres Projekt = NULL
    maria = plc_grafana.dashboard(dict(conn, db_typ="mariadb", db_tabelle="Anlage"), charts, variables)
    assert "FROM `Anlage` " in [p for p in maria["panels"] if p["type"] == "timeseries"][0]["targets"][0]["rawSql"]
    # Ereignisse als Markierungen (Annotationen), abschaltbar mit db_ereignisse = 0
    an = d["annotations"]["list"][0]
    assert an["target"]["expr"] == 'anlage_ereignisse_aktiv{projekt="$projekt"} > 0' and an["tagKeys"] == "prioritaet"
    assert 'FROM "anlage_ereignisse"' in sql["annotations"]["list"][0]["target"]["rawSql"]
    for typ in ("mariadb", "questdb", "influxdb3"):
        t = plc_grafana.dashboard(dict(conn, db_typ=typ), charts, variables)["annotations"]["list"][0]["target"]
        assert "anlage_ereignisse" in t["rawSql"] and "${projekt:sqlstring}" in t["rawSql"]
    assert plc_grafana.dashboard(dict(conn, db_ereignisse=0), charts, variables)["annotations"]["list"] == []
    with pytest.raises(ValueError):
        plc_grafana.dashboard(dict(conn, db_typ="sqlite"), charts, variables)


@pytest.mark.skipif(not (os.environ.get("PLC_TEST_GRAFANA") and os.environ.get("PLC_TEST_VICTORIAMETRICS")),
                    reason="kein Grafana/VictoriaMetrics (PLC_TEST_GRAFANA, PLC_TEST_VICTORIAMETRICS)")
def test_grafana_dashboard_import_real(tmp_path):
    """Echtes Grafana (Workflow „Tests“ unter Linux): Dashboard importieren, Datenquelle zuordnen, Abfragen ausführen."""
    import base64
    import json
    import time
    import urllib.parse
    import urllib.request
    import plc_db
    import plc_grafana
    from plc_recorder import demo_config
    g = urllib.parse.urlparse(os.environ["PLC_TEST_GRAFANA"])
    base = f"{g.scheme}://{g.hostname}:{g.port}"
    auth = "Basic " + base64.b64encode(f"{g.username}:{g.password}".encode()).decode()

    def api(path, body=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": auth, "Content-Type": "application/json"},
                                     method="POST" if body is not None else "GET")
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    vm = urllib.parse.urlparse(os.environ["PLC_TEST_VICTORIAMETRICS"])
    table = f"grafana_{os.getpid()}"
    charts, variables = demo_config()
    conn = {"db_typ": "victoriametrics", "db_host": vm.hostname, "db_port": vm.port, "db_tabelle": table,
            "projekt": "Kunde A", "seite_anordnung": "raster"}
    log = _event_log_with_history(tmp_path / "ev.csv")
    w = plc_db.DbWriter(conn, [v.name for v in variables], interval_s=0.1, events=log)
    w.start()
    now = time.time()
    for k in range(120):
        w.put(now - 200 + k, [float(k % 2) if v.dtype == "BOOL" else 10.0 + k for v in variables])
    time.sleep(1.0)
    w.stop()
    urllib.request.urlopen(os.environ["PLC_TEST_VICTORIAMETRICS"] + "/internal/force_flush").read()
    ds = api("/api/datasources", {"name": f"VM {table}", "type": "prometheus", "access": "proxy",
                                   "url": os.environ["PLC_TEST_VICTORIAMETRICS"]})["datasource"]
    path = tmp_path / "dashboard.json"
    plc_grafana.export(str(path), conn, charts, variables)
    d = json.loads(path.read_text(encoding="utf-8"))
    res = api("/api/dashboards/import", {"dashboard": d, "overwrite": True, "inputs": [
        {"name": "DS_PLC", "type": "datasource", "pluginId": "prometheus", "value": ds["uid"]}]})
    got = api(f"/api/dashboards/uid/{res.get('uid') or d['uid']}")["dashboard"]
    panels = [p for p in got["panels"] if p["type"] == "timeseries"]
    assert len(panels) == len(charts) and all(p["datasource"]["uid"] == ds["uid"] for p in panels)
    found = set()
    for p in panels:
        queries = [{"refId": t["refId"], "datasource": {"uid": ds["uid"]}, "expr": t["expr"].replace("$projekt", "Kunde A"),
                    "range": True} for t in p["targets"]]
        r = api("/api/ds/query", {"queries": queries, "from": str(int((now - 600) * 1000)), "to": str(int(now * 1000))})
        for ref in r["results"].values():
            for frame in ref.get("frames", []):
                for f in frame["schema"]["fields"]:
                    if f.get("labels", {}).get("variable"):
                        found.add(f["labels"]["variable"])
    assert found == {v.name for v in variables}, found
    # Annotation (Ereignisse): Abfrage liefert die Trigger
    an = got["annotations"]["list"][0]
    deadline = time.time() + 45                    # neue Serien erscheinen bei VictoriaMetrics mit Verzögerung
    while True:
        r = api("/api/ds/query", {"queries": [{"refId": "Anno", "datasource": {"uid": ds["uid"]}, "range": True,
                                               "expr": an["expr"].replace("$projekt", "Kunde A"), "interval": "60s"}],
                                  "from": str(int((now - 600) * 1000)), "to": str(int(time.time() * 1000))})
        trig = {f.get("labels", {}).get("trigger_name") for ref in r["results"].values()
                for frame in ref.get("frames", []) for f in frame["schema"]["fields"]}
        if {"Übertemperatur", "Druck", "Notiz"} <= trig or time.time() > deadline:
            break
        time.sleep(3)
    assert {"Übertemperatur", "Druck", "Notiz"} <= trig, r
    values = api(f"/api/datasources/uid/{ds['uid']}/resources/api/v1/label/projekt/values")
    assert "Kunde A" in values.get("data", []), values


class _FakeNm:
    """Ersatz für nmcli: feste Antworten, Befehle werden mitgeschrieben."""

    def __init__(self):
        self.calls = []

    def __call__(self, args, timeout=30):
        self.calls.append(args)
        a = " ".join(args)
        if a == "nmcli -t -f RUNNING general":
            return "running\n"
        if a == "nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device":
            return "eth0:ethernet:connected:Wired connection 1\nwlan0:wifi:connected:Büro\nlo:loopback:unmanaged:--\n"
        if a.startswith("nmcli -t -f IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show eth0"):
            return "IP4.ADDRESS[1]:192.168.0.50/24\nIP4.GATEWAY:192.168.0.1\nIP4.DNS[1]:192.168.0.1\n"
        if a.startswith("nmcli -t -f IP4.ADDRESS,IP4.GATEWAY,IP4.DNS device show wlan0"):
            return "IP4.ADDRESS[1]:10.0.0.23/24\nIP4.GATEWAY:10.0.0.1\n"
        if a.startswith("nmcli -g ipv4.method connection show"):
            return "manual\n" if "Wired" in a else "auto\n"
        if a.startswith("nmcli -t -f ACTIVE,SSID,SIGNAL,SECURITY device wifi list"):
            return "yes:Büro:70:WPA2\nno:Gast:40:\nno:Büro:30:WPA2\nno:Mit\\:Doppelpunkt:55:WPA2\nno::20:\n"
        if a == "nmcli -t radio wifi":
            return "enabled\n"
        if a.startswith("timedatectl show"):
            return "Timezone=Europe/Berlin\nNTP=yes\nNTPSynchronized=no\n"
        if a == "timedatectl list-timezones":
            return "Europe/Berlin\nEurope/Vienna\nUTC\n"
        return ""


def test_netz_nmcli_read_and_set():
    """Netzwerk über nmcli: Schnittstellen, WLAN-Liste, feste Adresse/DHCP setzen, Eingaben prüfen."""
    import plc_netz
    fake = _FakeNm()
    n = plc_netz.Netz(run=fake)
    devs = n.devices()
    assert [(d.name, d.typ, d.ipv4, d.dhcp) for d in devs] == [
        ("eth0", "ethernet", ["192.168.0.50/24"], False), ("wlan0", "wifi", ["10.0.0.23/24"], True)]
    assert devs[0].gateway == "192.168.0.1" and devs[0].dns == ["192.168.0.1"]
    wl = n.wifi_list()
    assert [w.ssid for w in wl] == ["Büro", "Mit:Doppelpunkt", "Gast"] and wl[0].active and wl[0].signal == 70
    fake.calls.clear()
    n.set_ipv4("eth0", dhcp=False, address="192.168.0.60/255.255.255.0", gateway="192.168.0.1",
               dns="192.168.0.1, 8.8.8.8")
    mod = next(c for c in fake.calls if c[:3] == ["nmcli", "connection", "modify"])
    assert mod[3] == "Wired connection 1" and "192.168.0.60/24" in mod and "192.168.0.1 8.8.8.8" in mod
    assert ["nmcli", "connection", "up", "Wired connection 1"] in fake.calls
    fake.calls.clear()
    n.set_ipv4("eth0", dhcp=True)
    mod = next(c for c in fake.calls if c[:3] == ["nmcli", "connection", "modify"])
    assert mod[mod.index("ipv4.method") + 1] == "auto"
    n.wifi_connect("Gast", "", "wlan0")
    assert fake.calls[-1] == ["nmcli", "device", "wifi", "connect", "Gast", "ifname", "wlan0"]
    # Suchen verweigert (Panel ohne root): zuletzt bekannte Liste, Meldung in scan_denied

    def denied(args, timeout=30):
        if "--rescan" in args and args[args.index("--rescan") + 1] == "yes":
            raise RuntimeError("Error: System policy prevents Wi-Fi scans.")
        return fake(args)
    n2 = plc_netz.Netz(run=denied)
    assert len(n2.wifi_list()) == 3 and "policy" in n2.scan_denied
    assert plc_netz.is_policy_error("Error: Insufficient privileges.") and not plc_netz.is_policy_error("timeout")
    n.power("poweroff")
    assert fake.calls[-1] == ["systemctl", "poweroff"]
    with pytest.raises(ValueError):
        n.power("rm -rf")
    assert plc_netz.check_ipv4("192.168.0.50/24", "192.168.0.1", "1.1.1.1") == ""
    assert plc_netz.check_ipv4("192.168.0.50") and plc_netz.check_ipv4("192.168.0.0/24")
    assert plc_netz.check_ipv4("192.168.0.50/24", "10.0.0.1") and plc_netz.check_ipv4("1.2.3.4/8", "", "x")
    with pytest.raises(ValueError):
        n.set_ipv4("eth0", dhcp=False, address="300.1.1.1/24")


def test_netz_without_networkmanager():
    """Ohne NetworkManager: Adressen aus ``ip -j addr`` (nur Anzeige)."""
    import json
    import plc_netz

    def run(args, timeout=30):
        if args[0] == "nmcli":
            raise RuntimeError("nicht installiert")
        return json.dumps([{"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}]},
                           {"ifname": "eth0", "addr_info": [{"family": "inet", "local": "192.168.1.9", "prefixlen": 24}]},
                           {"ifname": "docker0", "addr_info": []}, {"ifname": "wlan0", "addr_info": []}])
    devs = plc_netz.Netz(run=run).devices()
    assert [(d.name, d.typ, d.ipv4, d.state) for d in devs] == [("eth0", "ethernet", ["192.168.1.9/24"], "connected"),
                                                               ("wlan0", "wifi", [], "disconnected")]


# ---- Aufzeichnen / Anzeigen ---------------------------------------------------------------------------------------
def test_record_display_config_roundtrip(tmp_path):
    """Variablen und Block-Elemente: aufzeichnen/anzeigen speichern und laden; nicht aufgezeichnete Variablen fehlen
    beim Lesen der Konfiguration (außer alle=True), Block-Elemente bleiben (der Block wird ganz gelesen)."""
    from plc_common import Axis, Block, Chart, Plc, Variable, load_blocks, load_config, save_config
    path = str(tmp_path / "flags.json")
    variables = [Variable("A", "DB1.DBD0"), Variable("B", "DB1.DBD4", record=False),
                 Variable("C", "DB1.DBD8", display=False)]
    blk = Block(name="Blk", address="DB2.DBD0", count=4, driver="s7", no_record={1}, no_display={1, 2})
    save_config({"projekt": "x"}, [Chart(axes=[Axis()])], variables, path, blocks=[blk], plcs=[Plc(driver="s7")])
    b2 = load_blocks(path)[0]
    assert b2.no_record == {1} and b2.no_display == {2}            # „anzeigen“ setzt „aufzeichnen“ voraus
    _c, _ch, vs = load_config(path)
    assert [v.name for v in vs] == ["A", "C", "Blk[0]", "Blk[1]", "Blk[2]", "Blk[3]"]
    assert [(v.record, v.display, v.shown) for v in vs[1:]] == [
        (True, False, False), (True, True, True), (False, False, False), (True, False, False), (True, True, True)]
    _c, _ch, alle = load_config(path, alle=True)
    assert [v.name for v in alle][:3] == ["A", "B", "C"] and not alle[1].record


def test_record_flags_recorder_csv(tmp_path):
    """Recorder: nicht aufgezeichnete Block-Elemente werden gelesen (Formeln), aber nicht in die CSV geschrieben."""
    import time

    from plc_common import Axis, Block, Chart, Plc, Variable
    from plc_recorder import Recorder
    blk = Block(name="Blk", address="DB2.DBD0", count=3, driver="s7", no_record={1})
    variables = blk.variables() + [Variable("Summe", formula="{Blk[0]} + {Blk[1]}")]
    conn = {"csv_ordner": str(tmp_path), "csv_name": "flags", "csv_aktiv": 1}
    rec = Recorder(conn, [Plc(name="SPS", driver="s7", intervall_ms=50)], [Chart(axes=[Axis()])], variables,
                   demo=True)
    assert rec.store_names == ["Blk[0]", "Blk[2]", "Summe"]
    rec.start()
    time.sleep(0.6)
    rec.stop()
    with open(rec.csv_path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert lines[0].split(";") == ["Zeit", "Epoch", "Blk[0]", "Blk[2]", "Summe"]
    assert len(lines) > 2 and all(len(x.split(";")) == 5 for x in lines[1:])
    # Formel mit dem nicht aufgezeichneten Element ist gerechnet worden (Puffer enthält alle Variablen).
    assert not np.all(np.isnan(rec.ybuf[3, :rec.n]))


def test_recorder_survives_write_and_processing_errors(tmp_path):
    """Schreibfehler der CSV-Datei und Fehler beim Verarbeiten (hier MQTT) beenden den Sammler nicht: Meldung, die
    Anzeige läuft weiter, nach der Wartezeit wird eine neue CSV-Datei angelegt."""
    import time

    from plc_common import Plc
    from plc_recorder import Recorder, demo_config
    charts, variables = demo_config()
    conn = {"csv_ordner": str(tmp_path), "csv_name": "fehler", "csv_aktiv": 1}
    rec = Recorder(conn, [Plc(name="SPS", intervall_ms=20)], charts, variables, demo=True)
    rec.start()
    try:
        time.sleep(0.3)
        first = rec.csv_path

        class Bad:
            def writerow(self, row):
                raise OSError("Datenträger voll")

        class Boom:
            def update(self, ts, row):
                raise RuntimeError("Broker kaputt")

            def stop(self):
                pass
        rec.csv_w, rec.mqtt = Bad(), Boom()
        time.sleep(0.3)
        msgs = " ".join(rec.drain_messages())
        assert "Datenträger voll" in msgs and "Broker kaputt" in msgs
        n = rec.count()
        time.sleep(0.3)
        assert rec.count() > n and rec.collector.is_alive()
        rec._csv_retry = 0.0
        time.sleep(0.3)
        assert "wieder beschreibbar" in " ".join(rec.drain_messages()) and rec.csv_path != first
    finally:
        rec.stop()
    with open(rec.csv_path, encoding="utf-8") as f:
        assert len(f.read().splitlines()) > 2


def test_param_convert_and_read_once_close_error():
    """Param.convert: unendlich/NaN -> Vorgabe, Grenzen, Auswahl auch als Text; read_once: Fehler in close() verdeckt
    weder das Ergebnis noch den eigentlichen Fehler."""
    from plc_treiber.base import Driver, Param, Reader
    p = Param("t", "Zeitlimit", "int", 2000, minimum=100, maximum=60000)
    assert p.convert("inf") == 2000 and p.convert("1e999") == 2000 and p.convert("nan") == 2000
    assert p.convert("50") == 100 and p.convert(70000) == 60000 and p.convert("2500.7") == 2500
    f = Param("f", "Zeit", "float", 4.0, minimum=0.5, maximum=120)
    assert f.convert(float("nan")) == 4.0 and f.convert("0.1") == 0.5 and f.convert("abc") == 4.0
    c = Param("m", "Modus", "choice", "0", choices=[("0", "aus"), ("1", "ein")])
    assert c.convert(1) == "1" and c.convert("1") == "1" and c.convert(7) == "0"

    class R(Reader):
        fail = False

        def connect(self):
            return 1

        def read(self):
            if R.fail:
                raise ConnectionError("Zugriff verweigert")
            return [1.0]

        def close(self):
            raise OSError("Socket schon zu")

    class D(Driver):
        def create_reader(self, plc, variables):
            return R(self, plc, variables)
    assert D().read_once(None, []) == ([1.0], {})
    R.fail = True
    with pytest.raises(ConnectionError, match="Zugriff verweigert"):
        D().read_once(None, [])


def test_plugin_drivers_load(tmp_path, monkeypatch):
    """Eigene Treiber aus PLC_TREIBER: Dataclass mit ``from __future__ import annotations`` lädt, ein Treiber mit
    sys.exit() beendet das Programm nicht, der Ordner verdeckt keine Systemmodule; Laden aus mehreren Threads sieht
    immer alle Treiber."""
    import sys
    import threading

    import plc_treiber
    (tmp_path / "mein.py").write_text(
        "from __future__ import annotations\n"
        "from dataclasses import dataclass\n"
        "from plc_treiber.base import Driver\n"
        "@dataclass\n"
        "class Opt:\n"
        "    a: int = 1\n"
        "class Mein(Driver):\n"
        "    id = 'mein_test'\n"
        "DRIVER = Mein()\n", encoding="utf-8")
    (tmp_path / "ende.py").write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    monkeypatch.setenv("PLC_TREIBER", str(tmp_path))
    try:
        found = plc_treiber.load_all(reload=True)
        assert "mein_test" in found and "s7" in found
        errs = dict(plc_treiber.load_errors())
        assert str(tmp_path / "ende.py") in errs and "mein.py" not in " ".join(errs)
        assert sys.path[-1] == str(tmp_path)              # hinten angehängt: verdeckt keine Systemmodule
        seen = []

        def look():
            seen.append(plc_treiber.get_driver("s7").id)
        ts = [threading.Thread(target=look) for _ in range(8)]
        plc_treiber.load_all(reload=True)
        for t in ts:
            t.start()
        plc_treiber.load_all(reload=True)
        for t in ts:
            t.join()
        assert seen == ["s7"] * 8
    finally:
        monkeypatch.delenv("PLC_TREIBER")
        plc_treiber.load_all(reload=True)
        sys.path.remove(str(tmp_path))


def test_sampler_survives_failing_close(tmp_path):
    """Wirft der Treiber beim Schließen nach einem Lesefehler, verbindet der Lese-Thread trotzdem neu."""
    import time

    from plc_common import Plc, Variable
    from plc_recorder import Recorder
    calls = {"connect": 0}

    class Reader:
        errors = {}

        def __init__(self, plc, variables):
            pass

        def connect(self):
            calls["connect"] += 1
            return 1

        def read(self):
            raise OSError("Verbindung weg")

        def close(self):
            raise OSError("Socket schon zu")
    conn = {"csv_ordner": str(tmp_path), "csv_name": "close", "csv_aktiv": 0}
    rec = Recorder(conn, [Plc(name="SPS", driver="s7", intervall_ms=50)], [], [Variable("a", address="MW0")])
    rec.reader_factory = Reader
    rec.start()
    try:
        time.sleep(1.4)
        assert calls["connect"] >= 2 and rec.samplers[0].is_alive()
    finally:
        rec.stop()
    assert not rec.samplers[0].is_alive()


def test_zip_and_remove_failure_leaves_no_archive(tmp_path, monkeypatch):
    """Archivieren misslingt (Prüfung fehlgeschlagen): CSV-Datei bleibt, kein unvollständiges ZIP im Archiv."""
    import zipfile

    from plc_recorder import zip_and_remove
    src = tmp_path / "a.csv"
    src.write_text("Zeit;Epoch\n", encoding="utf-8")
    monkeypatch.setattr(zipfile.ZipFile, "testzip", lambda self: "a.csv")
    msgs = []
    assert not zip_and_remove(str(src), str(tmp_path / "archiv"), msgs.append)
    assert src.exists() and not list((tmp_path / "archiv").glob("*.zip")) and "fehlgeschlagen" in msgs[0]


def test_netz_time():
    """Datum und Uhrzeit über timedatectl: Zustand lesen, Uhr stellen (schaltet NTP ab), Zeitzone, NTP."""
    import datetime

    import plc_netz
    fake = _FakeNm()
    n = plc_netz.Netz(run=fake)
    info = n.time_info()
    assert info.available and info.timezone == "Europe/Berlin" and info.ntp and not info.synced
    assert n.timezones() == ["Europe/Berlin", "Europe/Vienna", "UTC"]
    fake.calls.clear()
    n.set_time(datetime.datetime(2026, 11, 1, 9, 30, 5, 700000))
    assert fake.calls == [["timedatectl", "set-ntp", "false"], ["timedatectl", "set-time", "2026-11-01 09:30:05"]]
    utc = datetime.datetime(2026, 11, 1, 8, 30, tzinfo=datetime.timezone.utc)
    assert plc_netz.local_naive(utc) == utc.astimezone().replace(tzinfo=None)
    n.set_timezone("UTC")
    n.set_ntp(True)
    assert fake.calls[-2:] == [["timedatectl", "set-timezone", "UTC"], ["timedatectl", "set-ntp", "true"]]


def test_driver_clock_support():
    """Uhrzeit der Steuerung: s7, clx und opcua können sie lesen, andere melden es verständlich."""
    from plc_common import Plc
    from plc_treiber import get_driver
    assert all(get_driver(d).clock_support for d in ("s7", "clx", "opcua"))
    d = get_driver("modbus")
    assert not d.clock_support
    with pytest.raises(NotImplementedError):
        d.read_clock(Plc(driver="modbus"))


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="nur Unix")
def test_netpanel_sudo_xauthority(tmp_path, monkeypatch):
    """Netzwerk-Panel mit sudo im Desktop: XAUTHORITY des aufrufenden Benutzers übernehmen."""
    import pwd
    pytest.importorskip("PySide6")
    from plc_netpanel import _sudo_xauthority
    (tmp_path / ".Xauthority").write_text("x")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(pwd, "getpwnam", lambda name: type("P", (), {"pw_dir": str(tmp_path)})())
    env = {"SUDO_USER": "benutzer", "DISPLAY": ":10.0"}
    assert _sudo_xauthority(env) == str(tmp_path / ".Xauthority") and env["XAUTHORITY"].endswith(".Xauthority")
    assert _sudo_xauthority({"SUDO_USER": "benutzer"}) == ""                     # ohne Desktop (eglfs)
    assert _sudo_xauthority({"DISPLAY": ":0"}) == ""                             # ohne sudo


def test_netpanel_display_platform():
    """Netzwerk-Panel: ohne --fenster immer auf das Display (eglfs bzw. ohne Grafiktreiber linuxfb)."""
    pytest.importorskip("PySide6")
    from plc_netpanel import display_platform
    assert display_platform(False, {"DISPLAY": ":10.0"}, "linux", dri=True, kms=True) == "eglfs"   # aus dem Remotedesktop
    assert display_platform(False, {}, "linux", dri=True, kms=False) == "linuxfb"   # libgbm/libdrm fehlen
    assert display_platform(False, {}, "linux", dri=False) == "linuxfb"
    assert display_platform(True, {"DISPLAY": ":10.0"}, "linux", dri=True) == ""            # --fenster
    assert display_platform(False, {"QT_QPA_PLATFORM": "linuxfb"}, "linux", dri=True) == ""
    assert display_platform(False, {}, "win32", dri=True) == ""


def test_logger_no_display():
    """Logger ohne grafische Sitzung (Dienst, SSH) startet headless."""
    from plc_logger import no_display
    assert no_display({}, "linux") and not no_display({"DISPLAY": ":0"}, "linux")
    assert not no_display({"QT_QPA_PLATFORM": "offscreen"}, "linux") and not no_display({}, "win32")


def test_netpanel_logger_state(tmp_path):
    """Netzwerk-Panel: Logger läuft als Dienst oder von Hand headless (Statusdateien), sonst gestoppt."""
    import time
    pytest.importorskip("PySide6")
    import plc_headless
    from plc_netpanel import logger_state
    run = str(tmp_path / "laufend")
    assert logger_state("", "plc-datenlogger", [run], lambda n: "active")[0] == "active"
    assert logger_state("", "plc-datenlogger", [run], lambda n: "inactive") == ("inactive", "gestoppt")
    assert logger_state("", "plc-datenlogger", [run], lambda n: "") == ("", "")
    plc_headless.write_status({"pid": 4711, "projekt": "Kessel", "start": time.time()}, run)
    state, text = logger_state("", "plc-datenlogger", [run], lambda n: "inactive")
    assert state == "active" and "headless" in text and "Kessel" in text


def test_web_client_history_export_events_rights(tmp_path):
    """Web-Client: Verlauf vor dem Speicher aus der Datenbank (mit Lücke), Export CSV/Excel, PDF-Bericht, Ereignisse
    quittieren und Notiz nur mit Schreibrecht, Rechte je Benutzer."""
    pytest.importorskip("flask")
    import time

    import plc_web
    from plc_common import Plc, default_connection
    from plc_events import Trigger
    from plc_recorder import Recorder, demo_config
    from plc_webauth import hash_password, parse_rights
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from demo_db import fill
    assert parse_rights('{"gast": "lesen"}', ["chef", "gast"]) == {"chef": "schreiben", "gast": "lesen"}
    conn = default_connection()
    conn.update(csv_ordner=str(tmp_path), csv_aktiv=0, projekt="Test", db_typ="sqlite",
                db_datei=str(tmp_path / "t.db"))
    fill(conn, seconds=600, step=2.0, end=time.time() - 300)                 # ältere Werte nur in der Datenbank
    charts, variables = demo_config()
    rec = Recorder(conn, [Plc(name="SPS 1")], charts, variables, demo=True)
    rec.start()
    try:
        time.sleep(1.5)
        rec.events.come(Trigger(name="Übertemperatur", prio="Alarm"), "zu heiß", time.time() - 400)
        users = {"chef": hash_password("pw", 1000), "gast": hash_password("pw", 1000)}
        app = plc_web.create_app(lambda: rec, token="abc", users=users, rights={"gast": "lesen"})
        c = app.test_client()
        c.post("/login", data={"benutzer": "chef", "passwort": "pw"})
        cfg = c.get("/api/config").get_json()
        assert cfg["write"] and cfg["db"] and cfg["user"] == "chef" and len(cfg["vars"]) == len(variables)
        # Verlauf: Fenster überwiegend vor dem Speicher -> Datenbank + Speicher, Lücke als null
        d = c.get(f"/api/data?window=900&end={time.time():.3f}&max=400").get_json()
        assert d["source"] == "datenbank+speicher" and not d["db_error"], d["source"]
        assert None in d["series"]["0"]["y"]                                  # Lücke zwischen DB und Speicher
        assert any(m["trigger"] == "Übertemperatur" for m in d["marks"])
        d2 = c.get(f"/api/data?window=120&end={time.time() - 350:.3f}").get_json()
        assert d2["source"] == "datenbank" and len(d2["series"]["0"]["x"]) > 10
        # Export und Bericht
        t1 = time.time()
        r = c.get(f"/api/export?t0={t1 - 700:.3f}&t1={t1:.3f}&format=csv&vars=0,1")
        assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
        lines = r.get_data(as_text=True).splitlines()
        assert lines[0].split(";")[2:] == ["Sinus", "Druck"] and len(lines) > 100
        r = c.get(f"/api/export?t0={t1 - 700:.3f}&t1={t1:.3f}&format=xlsx")
        assert r.status_code == 200 and r.data[:2] == b"PK"
        r = c.get(f"/api/bericht?t0={t1 - 700:.3f}&t1={t1:.3f}")
        assert r.status_code == 200 and r.data[:4] == b"%PDF"
        assert c.get("/api/export?t0=5&t1=1").status_code == 400
        assert c.get("/api/export?t0=1&t1=100").status_code == 404          # keine Werte
        # Ereignisse: Liste, quittieren, Notiz
        ev = c.get("/api/ereignisse?tage=1").get_json()
        assert ev["write"] and ev["open"] >= 1
        eid = next(e["id"] for e in ev["events"] if e["trigger"] == "Übertemperatur")
        assert c.post("/api/ereignisse", data="x").status_code == 415
        assert c.post("/api/ereignisse", json={"aktion": "quittieren", "ids": [eid]}).get_json()["count"] == 1
        e = next(e for e in c.get("/api/ereignisse?tage=1").get_json()["events"] if e["id"] == eid)
        assert not e["offen"] and e["benutzer"] == "chef"
        assert c.post("/api/ereignisse", json={"aktion": "notiz", "text": "Filter", "ts": time.time() - 10}) \
            .get_json()["ok"]
        assert c.post("/api/ereignisse", json={"aktion": "notiz", "text": " "}).status_code == 400
        # Gast: nur lesen; Zugriffscode ohne Anmeldung ebenfalls nur lesen
        g = app.test_client()
        g.post("/login", data={"benutzer": "gast", "passwort": "pw"})
        assert not g.get("/api/config").get_json()["write"]
        assert g.post("/api/ereignisse", json={"aktion": "quittieren", "ids": "alle"}).status_code == 403
        assert g.get(f"/api/export?t0={t1 - 60:.3f}&t1={t1:.3f}").status_code == 200
        assert app.test_client().post("/api/ereignisse?token=abc", json={"aktion": "notiz", "text": "x"}) \
            .status_code == 403
    finally:
        rec.stop()


def test_web_port_in_use_raises_oserror():
    """Belegter Port: Werkzeug ruft sys.exit auf – der Webserver meldet stattdessen OSError (früher beendete sich der
    IO-Check bei „Mobil …“ ohne Meldung, der Logger beim Start des Webservers)."""
    import socket
    import plc_common
    import plc_web
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    port = blocker.getsockname()[1]
    conn = plc_common.default_connection()
    conn.update(web_host="127.0.0.1", web_port=port, web_https=0)
    srv = plc_web.WebServer.from_conn(lambda: None, conn)
    srv.host, srv.port = "127.0.0.1", port
    try:
        with pytest.raises(OSError, match=str(port)):
            srv.start()
        assert srv not in plc_web.RUNNING
    finally:
        blocker.close()


def test_web_break_gaps():
    import numpy as np

    import plc_web
    t = np.array([0.0, 1, 2, 3, 30, 31, 32])
    y = np.vstack([t, t])
    t2, y2 = plc_web.break_gaps(t, y)
    assert len(t2) == 8 and np.isnan(y2[0, 4]) and t2[4] == 16.5
    assert len(plc_web.break_gaps(np.array([0.0, 1, 2]), np.zeros((1, 3)))[0]) == 3


def test_client_remote_recorder(tmp_path, monkeypatch):
    """Logger als Client: anmelden, Konfiguration vom Server, Zeilen nachladen, Ereignisse quittieren; HTTPS mit
    selbstsigniertem Zertifikat erst nach Bestätigen des Fingerabdrucks; falsches Passwort; Neustart am Server."""
    pytest.importorskip("flask")
    pytest.importorskip("cryptography")
    import socket
    import time

    import plc_client as pc
    import plc_web
    from plc_common import Plc, default_connection
    from plc_events import Trigger
    from plc_recorder import Recorder, demo_config
    from plc_webauth import hash_password
    monkeypatch.setattr(plc_web, "tls_dir", lambda: str(tmp_path / "tls"))
    conn = default_connection()
    conn.update(csv_ordner=str(tmp_path), csv_aktiv=0, projekt="Kessel", anordnung="tabs")
    charts, variables = demo_config()
    rec = Recorder(conn, [Plc(name="SPS 1")], charts, variables, demo=True)
    rec.start()
    holder = {"rec": rec}
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    users = {"chef": hash_password("pw", 1000), "gast": hash_password("pw", 1000)}
    srv = plc_web.WebServer(lambda: holder["rec"], "127.0.0.1", port, https=True, users=users,
                            rights={"gast": "lesen"})
    srv.start()
    try:
        time.sleep(1.2)
        url = f"https://127.0.0.1:{port}"
        with pytest.raises(pc.UntrustedCertificate) as ex:
            pc.Connection(url, "chef", "pw").connect()
        fp = ex.value.fingerprint
        assert fp == srv.fingerprint()
        bad = pc.Connection(url, "chef", "falsch", pins={f"127.0.0.1:{port}": fp})
        with pytest.raises(pc.LoginRequired):
            bad.connect()
        con = pc.Connection(url, "chef", "pw")
        con.trust(fp)
        k = con.connect()
        assert k["project"] == "Kessel" and k["write"] and len(k["vars"]) == len(variables)
        assert "db_passwort" not in k["conn"] and "web_benutzer" not in str(k)
        r = pc.RemoteRecorder(con)
        assert [v.name for v in r.vars] == [v.name for v in variables] and r.conn["anordnung"] == "tabs"
        assert r.conn["web_aktiv"] == 0 and [p.name for p in r.plcs] == ["SPS 1"]
        r.start()
        time.sleep(2.5)
        n1 = r.count()
        assert n1 > 5 and r.link_state()[0] == "ok", (n1, r.link_state(), list(r.messages))
        t, y = r.snapshot()
        t_srv, y_srv = rec.snapshot()
        assert np.allclose(y[0][:5], y_srv[0][np.searchsorted(t_srv, t[0] - 0.002):][:5], equal_nan=True)
        assert r.status_list()[0][0] == "SPS 1"
        time.sleep(1.5)
        assert r.count() > n1                                   # neue Zeilen kommen nach
        # Ereignisse über den Server
        rec.events.come(Trigger(name="Test", prio="Alarm"), "zu heiß")
        time.sleep(1.5)
        assert r.events.open_count() >= 1
        for _ in range(50):                                     # Ereignisse lädt der Abfrage-Thread nach
            evs = r.events.events()
            if any(e.trigger == "Test" for e in evs):
                break
            time.sleep(0.1)
        eid = next(e.id for e in evs if e.trigger == "Test")
        assert r.events.acknowledge([eid]) == 1
        e = next(e for e in rec.events.events() if e.id == eid)
        assert not e.offen and e.benutzer == "chef"
        r.events.note("vom Client", time.time())
        assert any(e.text == "vom Client" and e.notiz for e in rec.events.events())
        # Zeitraum laden (Speicher des Servers)
        th, yh, src, err = r.load_range(float(t_srv[0]), float(t_srv[-1]))
        assert len(th) >= len(t_srv) - 1 and yh.shape == (len(variables), len(th)) and src == "speicher" and not err
        # Nur Leserecht: Quittieren wird abgelehnt (ClientError ist ein OSError, wie Dateifehler im Viewer)
        g = pc.Connection(url, "gast", "pw", pins=con.pins)
        assert g.connect()["write"] is False
        with pytest.raises(OSError):
            pc.RemoteEventLog(g).acknowledge(None)
        # Neustart der Aufzeichnung am Server: Client merkt es
        rec.stop()
        holder["rec"] = rec2 = Recorder(conn, [Plc(name="SPS 1")], charts, variables, demo=True)
        rec2.start()
        time.sleep(2.5)
        assert r.reconfigure and not r.running
        rec2.stop()
    finally:
        srv.stop()
        rec.stop()
    assert pc.normalize_url("logger:8080") == "http://logger:8080/"
    assert pc.normalize_url("https://chef:geheim@pi:8443/x") == "https://pi:8443/x/"   # ohne Benutzer:Passwort
    assert pc.normalize_url("http://[fe80::1]:8080") == "http://[fe80::1]:8080/"
    assert pc.is_insecure("logger:8080", "chef") and not pc.is_insecure("https://pi/", "chef")
    assert not pc.is_insecure("http://pi/") and pc.is_insecure("http://pi/?token=x")
    m = pc._matrix({"y": [[1, None], [3, 4]]}, 2, 2)
    assert m.shape == (2, 2) and np.isnan(m[0, 1]) and pc._matrix({}, 3, 0).shape == (3, 0)
    assert pc.Connection("http://pi:8080/?token=abc").token == "abc"
    assert pc.Connection("http://pi:8080/?token=abc").url == "http://pi:8080/"
    with pytest.raises(pc.ClientError):
        pc.normalize_url("")


def test_logger_args_client():
    """Befehlszeile: --client mit und ohne Adresse, --benutzer."""
    from plc_logger import parse_args
    a = parse_args(["--client", "https://pi:8080/", "--benutzer", "chef"])
    assert a.client == "https://pi:8080/" and a.benutzer == "chef"
    assert parse_args(["--client"]).client == ""
    assert parse_args([]).client is None


def _event_log_with_history(path):
    """Ereignisprotokoll mit einem quittierten, einem offenen Ereignis und einer Notiz."""
    import time
    from plc_events import EventLog, Trigger
    log = EventLog(str(path))
    t = time.time()
    trig = Trigger(name="Übertemperatur", prio="Alarm")
    e1 = log.come(trig, 'Temperatur "hoch": 81,3 °C', t - 300)
    log.go(e1, trig, t - 200)
    log.acknowledge([e1], user="chef")
    log.come(Trigger(name="Druck", prio="Warnung"), "Druck niedrig", t - 100)
    log.note("Filter gewechselt", t - 50, user="mm")
    return log


def test_db_events_sqlite(tmp_path):
    """Ereignisse in der Datenbank (SQLite): alle Ereignisse beim Start, danach Gehen/Quittieren als Aktualisierung,
    nach einem Neustart keine doppelten Zeilen; abschaltbar."""
    import time
    import sqlite3

    import plc_db
    from plc_events import Trigger
    log = _event_log_with_history(tmp_path / "ev.csv")
    conn = {"db_typ": "sqlite", "db_datei": str(tmp_path / "w.db"), "db_tabelle": "anlage", "projekt": "Kessel"}
    w = plc_db.DbWriter(conn, ["A"], events=log, interval_s=0.05)
    w.start()
    w.put(time.time(), [1.0])
    q = "SELECT id, trigger_name, prioritaet, meldung, gegangen IS NOT NULL, quittiert IS NOT NULL, benutzer, notiz, " \
        "projekt FROM anlage_ereignisse ORDER BY zeit"

    def rows_when(cond, timeout=15):
        """Zeilen der Ereignistabelle, sobald ``cond(rows)`` gilt (Schreib-Thread; Windows ist langsamer)."""
        end = time.time() + timeout
        while True:
            try:
                with sqlite3.connect(conn["db_datei"]) as c:
                    rows = c.execute(q).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if cond(rows) or time.time() > end:
                return rows
            time.sleep(0.1)
    rows = rows_when(lambda r: len(r) == 3)
    assert [(r[1], r[4], r[5], r[6], r[7], r[8]) for r in rows] == [
        ("Übertemperatur", 1, 1, "chef", 0, "Kessel"), ("Druck", 0, 0, "", 0, "Kessel"),
        ("Notiz", 0, 0, "mm", 1, "Kessel")]
    assert rows[0][3] == 'Temperatur "hoch": 81,3 °C'
    eid = rows[1][0]
    log.go(eid, Trigger(name="Druck", prio="Warnung"))
    log.acknowledge([eid], user="gast")
    rows = rows_when(lambda r: len(r) == 3 and r[1][4] == 1 and r[1][6] == "gast")
    w.stop()
    assert w.events_written >= 4 and "Ereignisse" in w.status()[1]
    assert len(rows) == 3 and rows[1][4] == 1 and rows[1][6] == "gast"
    # Neustart: wieder alle abgeglichen, keine Dubletten
    w2 = plc_db.DbWriter(conn, ["A"], events=plc_db_reload(log), interval_s=0.05)
    w2.start()
    time.sleep(0.4)
    w2.stop()
    with sqlite3.connect(conn["db_datei"]) as c:
        assert c.execute("SELECT COUNT(*) FROM anlage_ereignisse").fetchone()[0] == 3
    # ohne Ereignisprotokoll (db_ereignisse = 0): nichts
    import plc_recorder
    from plc_common import Plc, default_connection
    cfg = default_connection()
    cfg.update(csv_ordner=str(tmp_path), csv_aktiv=0, db_typ="sqlite", db_datei=str(tmp_path / "x.db"), db_ereignisse=0)
    charts, variables = plc_recorder.demo_config()
    rec = plc_recorder.Recorder(cfg, [Plc(name="S")], charts, variables, demo=True)
    rec.start()
    assert rec.db.events is None
    rec.stop()


def plc_db_reload(log):
    """Neues EventLog derselben Datei (wie nach einem Neustart des Loggers)."""
    from plc_events import EventLog
    return EventLog(log.path)


class _FakeHttp:
    """Ersatz für die HTTP-Verbindung der Datenbanken: geschriebene Zeilen/Serien und SQL-Befehle merken."""

    def __init__(self):
        self.lines, self.series, self.sql = [], [], []

    def write(self, text):
        self.lines.extend(text.splitlines())

    def write_series(self, series):
        self.series.extend(series)

    def exec(self, sql):
        self.sql.append(sql)
        return {}


def test_db_events_line_protocols(tmp_path):
    """Ereignisse für QuestDB, InfluxDB 3 (ganzer Datensatz, Text maskiert), VictoriaMetrics und Prometheus (nur neue
    Übergänge als Metrik aktiv/quittiert)."""
    import plc_db
    log = _event_log_with_history(tmp_path / "ev.csv")
    recs = plc_db.event_records(log.events(), "Kessel A")
    items = [(r, None) for r in sorted(recs.values(), key=lambda r: r["zeit"])]
    base = {"typ": "", "tabelle": "anlage", "host": "x", "port": 1, "user": "", "passwort": "", "name": "db",
            "projekt": "Kessel A"}
    q = plc_db.QuestDbBackend(dict(base, typ="questdb"))
    q.con = _FakeHttp()
    q.insert_events(items)
    assert "DEDUP UPSERT KEYS(zeit, projekt, id)" in q.con.sql[0] and "anlage_ereignisse" in q.con.sql[0]
    first = q.con.lines[0]
    assert first.startswith("anlage_ereignisse,projekt=Kessel\\ A,trigger_name=Übertemperatur,prioritaet=Alarm ")
    assert 'meldung="Temperatur \\"hoch\\": 81,3 °C"' in first and "quittiert=" in first and " id=" in first
    i = plc_db.InfluxDb3Backend(dict(base, typ="influxdb3"))
    i.con = _FakeHttp()
    i.insert_events(items)
    assert len(i.con.lines) == 3 and ",id=" in i.con.lines[0] and "dauer_s=100.0" in i.con.lines[0]
    assert 'gegangen="20' in i.con.lines[0] and "notiz=true" in i.con.lines[2]
    v = plc_db.VictoriaMetricsBackend(dict(base, typ="victoriametrics"))
    v.con = _FakeHttp()
    v.insert_events(items)
    assert not v.events_idempotent
    # quittiertes Ereignis: kommt (1), geht (0), quittiert; offenes: kommt; Notiz: 1
    assert [re.split(r"(?<!\\) ", ln)[1] for ln in v.con.lines] == ["aktiv=1.0", "aktiv=0.0", "quittiert=1.0", "aktiv=1.0",
                                                       "aktiv=1.0"]
    assert ",benutzer=chef" in v.con.lines[2]
    v.con.lines.clear()
    v.insert_events([(items[1][0], items[1][0])])                    # unverändert: nichts Neues
    assert v.con.lines == []
    p = plc_db.PrometheusBackend(dict(base, typ="prometheus"))
    p.con = _FakeHttp()
    p.insert_events(items)
    names = sorted({dict(lb)["__name__"] for lb, _s in p.con.series})
    assert names == ["anlage_ereignisse_aktiv", "anlage_ereignisse_quittiert"]
    assert sum(len(s) for _lb, s in p.con.series) == 5
    assert plc_db.event_table("x" * 70) == "x" * 52 + "_ereignisse"


@pytest.mark.parametrize("typ,env", [("mariadb", "PLC_TEST_MARIADB"), ("timescale", "PLC_TEST_POSTGRES"),
                                     ("questdb", "PLC_TEST_QUESTDB"), ("influxdb3", "PLC_TEST_INFLUXDB3"),
                                     ("victoriametrics", "PLC_TEST_VICTORIAMETRICS"),
                                     ("prometheus", "PLC_TEST_PROMETHEUS")])
def test_db_events_real_servers(tmp_path, typ, env):
    """Echte Datenbankserver (Workflow „Tests“ unter Linux): Ereignisse schreiben, ändern und wieder lesen."""
    import time
    url = os.environ.get(env)
    if not url:
        pytest.skip(f"kein Server ({env})")
    import urllib.parse

    import plc_db
    from plc_events import Trigger
    u = urllib.parse.urlparse(url)
    table = "ev_" + typ
    conn = {"db_typ": typ, "db_host": u.hostname, "db_port": u.port, "db_user": urllib.parse.unquote(u.username or ""),
            "db_passwort": urllib.parse.unquote(u.password or ""), "db_name": (u.path or "/").strip("/") or "datenlogger",
            "db_tabelle": table, "projekt": "Test " + typ}
    log = _event_log_with_history(tmp_path / "ev.csv")
    w = plc_db.DbWriter(conn, ["A"], events=log, interval_s=0.1)
    w.start()
    w.put(time.time(), [1.0])
    time.sleep(1.5)
    eid = next(e.id for e in log.events() if e.trigger == "Druck")
    log.go(eid, Trigger(name="Druck", prio="Warnung"))
    log.acknowledge([eid], user="gast")
    time.sleep(1.5)
    w.stop()
    assert w.state[0] != plc_db.ST_ERROR, w.state
    assert w.events_written >= 4, (w.events_written, w.state)
    s = plc_db.db_settings(conn)
    b = plc_db.BACKENDS[typ](s)
    b.connect()
    try:
        te = plc_db.event_table(table)
        if typ in ("mariadb", "timescale"):
            q = (f"SELECT trigger_name, benutzer, gegangen IS NOT NULL FROM {te} WHERE projekt = %s ORDER BY zeit")
            with b.con.cursor() as cur:
                cur.execute(q if typ == "timescale" else q.replace(te, f"`{te}`"), (conn["projekt"],))
                rows = [tuple(r) for r in cur.fetchall()]
            assert rows == [("Übertemperatur", "chef", True), ("Druck", "gast", True), ("Notiz", "mm", False)] or \
                [(a, b_, bool(c)) for a, b_, c in rows] == [("Übertemperatur", "chef", True), ("Druck", "gast", True),
                                                            ("Notiz", "mm", False)], rows
        elif typ in ("questdb", "influxdb3"):
            deadline = time.time() + 20
            while True:
                cur = b.con.cursor()
                try:
                    tcol = "time" if typ == "influxdb3" else "zeit"
                    cur.execute(f"SELECT trigger_name, benutzer FROM {te} WHERE projekt = ? ORDER BY {tcol}",
                                (conn["projekt"],))
                    rows = [tuple(r) for r in cur.fetchall()]
                except Exception as e:
                    rows = [("Fehler", str(e))]
                finally:
                    cur.close()
                if rows == [("Übertemperatur", "chef"), ("Druck", "gast"), ("Notiz", "mm")] or time.time() > deadline:
                    break
                time.sleep(1)
            assert rows == [("Übertemperatur", "chef"), ("Druck", "gast"), ("Notiz", "mm")], rows
        else:
            if typ == "victoriametrics":
                import urllib.request
                urllib.request.urlopen(url.rstrip("/") + "/internal/force_flush").read()
            metric = f"{te}_quittiert"
            deadline = time.time() + 60          # VictoriaMetrics zeigt die letzten 30 s noch nicht an
            while True:
                d = b.con.get_json("/api/v1/query", {"query": f'last_over_time({metric}{{projekt="{conn["projekt"]}"}}[1h])'})
                users = sorted(r["metric"].get("benutzer") for r in d["data"]["result"])
                if users == ["chef", "gast"] or time.time() > deadline:
                    break
                time.sleep(1)
            assert users == ["chef", "gast"], d          # beide Quittierungen jünger als 10 min: mitgeschrieben
    finally:
        b.close()


def test_netz_hides_virtual_interfaces():
    """Docker-Netze (veth…, docker0, br-…) meldet nmcli als „ethernet“ – das Panel zeigt sie nicht."""
    import plc_netz

    def run(args, timeout=30):
        if args[:2] == ["nmcli", "--version"] or args[-1] == "--version":
            return "nmcli tool, version 1.46"
        if args[-1] == "device" and "DEVICE,TYPE,STATE,CONNECTION" in args:
            return ("eth0:ethernet:connected:LAN\nveth78c6166:ethernet:connected:veth78c6166\n"
                    "docker0:bridge:connected:docker0\nwlan0:wifi:connected:Werkstatt\nlo:loopback:unmanaged:\n")
        return ""
    n = plc_netz.Netz(run=run)
    n.has_nm = lambda: True
    assert [d.name for d in n.devices()] == ["eth0", "wlan0"]


def test_ads_local_router_registration():
    """ADS mit TwinCAT auf demselben Rechner: Anmeldung beim lokalen AMS-Router (0x1000), zugeteilte AMS-Net-ID/Port
    als Absender, Router-Meldungen zwischen den Antworten werden übersprungen, Abmeldung beim Schließen."""
    import socket
    import struct
    import threading

    from plc_treiber.ads import AdsClient
    seen = {"src": None, "close": False}
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def router():
        c, _ = srv.accept()

        def recv(n):
            b = b""
            while len(b) < n:
                ch = c.recv(n - len(b))
                if not ch:
                    raise ConnectionError
                b += ch
            return b
        try:
            while True:
                cmd, length = struct.unpack("<HI", recv(6))
                body = recv(length)
                if cmd == 0x1000:                                   # Port anmelden -> Net-ID 10.0.0.5.1.1, Port 30001
                    c.sendall(struct.pack("<HI", 0x1000, 8) + bytes([10, 0, 0, 5, 1, 1]) + struct.pack("<H", 30001))
                elif cmd == 0x0001:
                    seen["close"] = True
                    return
                else:                                                # ADS ReadState
                    seen["src"] = (body[8:14], struct.unpack_from("<H", body, 14)[0])
                    inv = struct.unpack_from("<I", body, 28)[0]
                    hdr = body[8:16] + body[0:8] + struct.pack("<HHIII", 4, 0x0005, 8, 0, inv)
                    c.sendall(struct.pack("<HI", 0x1001, 4) + b"\x00\x00\x00\x00")   # Router-Meldung
                    c.sendall(struct.pack("<HI", 0, len(hdr) + 8) + hdr + struct.pack("<IHH", 0, 5, 0))
        except ConnectionError:
            pass
        finally:
            c.close()
    t = threading.Thread(target=router, daemon=True)
    t.start()
    cl = AdsClient({"ip": "127.0.0.1", "tcp_port": port, "ams_netid": "172.22.15.10.1.1", "ams_port": 851})
    cl.connect()
    assert cl.local_router and cl.source == bytes([10, 0, 0, 5, 1, 1]) and cl.source_port == 30001
    assert cl.read_state() == (5, 0)
    assert seen["src"] == (bytes([10, 0, 0, 5, 1, 1]), 30001)
    cl.close()
    t.join(2)
    srv.close()
    assert seen["close"]
    # entfernte Steuerung mit eigener AMS-Net-ID: keine Anmeldung
    srv2 = socket.socket()
    srv2.bind(("127.0.0.1", 0))
    srv2.listen(1)
    cl2 = AdsClient({"ip": "127.0.0.1", "tcp_port": srv2.getsockname()[1], "eigene_netid": "192.168.0.5.1.1"})
    cl2.connect()
    assert not cl2.local_router and cl2.source == bytes([192, 168, 0, 5, 1, 1])
    cl2.close()
    srv2.close()


def test_ads_symbol_version_and_size_check():
    """ADS: geänderte Symbolversion (Download/Online-Change) -> ConnectionError, beim Neuverbinden neu aufgelöst;
    Typ mit anderer Größe als in der Steuerung wird gemeldet statt teilweise gelesen."""
    import struct

    from plc_common import Plc, Variable, get_driver
    from plc_treiber import ads
    state = {"version": 3, "offset": 100, "resolved": 0}

    class Client:
        def __init__(self, params):
            pass

        def connect(self):
            pass

        def close(self):
            pass

        def read_state(self):
            return (5, 0)

        def read(self, group, offset, length):
            assert group == ads.IG_SYM_VERSION
            return bytes([state["version"]])

        def symbol_info(self, name):
            state["resolved"] += 1
            if name == "MAIN.fWert":
                return 0x4040, state["offset"], 4, "REAL"
            return 0x4040, 200, 8, "LREAL"                  # MAIN.fDoppelt

        def sum_read(self, items):
            out = []
            for g, o, n in items:
                if g == ads.IG_SYM_VERSION:
                    out.append((0, bytes([state["version"]])))
                else:
                    out.append((0, struct.pack("<f", 1.5 if o == state["offset"] else -9.0)))
            return out
    plc = Plc(name="TC", driver="ads", params=get_driver("ads").normalize_params({"ip": "10.0.0.9"}))
    r = ads.AdsReader(get_driver("ads"), plc, [Variable("w", "MAIN.fWert", "REAL"),
                                                Variable("d", "MAIN.fDoppelt", "REAL")])
    r.client_class = Client
    assert r.connect() == 1 and "LREAL" in r.errors["MAIN.fDoppelt"]
    assert r.read()[0] == 1.5
    state["version"], state["offset"] = 4, 120                # Download: Offset verschoben
    with pytest.raises(ConnectionError, match="neu geladen"):
        r.read()
    r.connect()
    assert r.read()[0] == 1.5 and r.sym_version == 4


def test_opcua_truncated_read_reports_missing_nodes(tmp_path, monkeypatch):
    """OPC UA: kürzt der Server die Antwort (weniger Ergebnisse als Knoten), werden die fehlenden Knoten gemeldet;
    das selbst erzeugte Client-Zertifikat hat einen nur für den Besitzer lesbaren Schlüssel."""
    from types import SimpleNamespace

    from plc_common import Plc, Variable, get_driver
    from plc_treiber import opcua
    good = SimpleNamespace(is_good=lambda: True)
    plc = Plc(name="UA", driver="opcua", params=get_driver("opcua").normalize_params({}))
    r = opcua.OpcUaReader(get_driver("opcua"), plc, [Variable(f"v{k}", f"ns=2;i={k}", "REAL") for k in range(3)])
    r.client = object()
    for k in range(3):
        q = opcua._Request()
        q.nodeid, q.index_range, q.items, q.lo, q.n = k, None, [(k, None, f"ns=2;i={k}")], 0, 1
        r.requests.append(q)
    r._read_chunk = lambda reqs: [SimpleNamespace(Value=SimpleNamespace(Value=float(q.nodeid)), StatusCode=good)
                                  for q in reqs[:2]]
    out = r._read_all()
    assert out[:2] == [0.0, 1.0] and np.isnan(out[2]) and "höchstens 2" in r.errors["ns=2;i=2"]
    if os.name == "posix":
        pytest.importorskip("asyncua")
        pytest.importorskip("cryptography")
        import plc_common
        monkeypatch.setattr(plc_common, "BASE_DIR", str(tmp_path))
        _cert, key = opcua.client_certificate({})
        assert os.stat(key).st_mode & 0o077 == 0


def test_modbus_gap_short_answer_and_range():
    """Modbus: Lücke in der Registerbelegung -> Variablen einzeln gelesen (nur die fehlende meldet Fehler); zu kurze
    Antwort ist ein Fehler der Anfrage statt einer Neuverbindung; Adressen über 65535 werden abgewiesen."""
    from plc_common import Plc, Variable, get_driver
    from plc_treiber.modbus import ModbusError, ModbusReader
    regs = {0: 11, 1: 12, 4: 15, 5: 16, 20: 0x4120, 21: 0x0000}       # 40003/40004 fehlen; 40021 = REAL 10.0
    calls = []

    class Client:
        cap = None

        def connect(self):
            pass

        def close(self):
            pass

        def request(self, fc, start, count):
            calls.append((start, count))
            if any(a not in regs for a in range(start, start + count)):
                raise ModbusError("Modbus-Ausnahme 2 (ungültige Adresse)")
            n = min(count, Client.cap or count)
            return b"".join(regs[a].to_bytes(2, "big") for a in range(start, start + n))

    class R(ModbusReader):
        def make_client(self):
            return Client()
    drv = get_driver("modbus")
    plc = Plc(name="Zähler", driver="modbus", params=drv.normalize_params({"ip": "10.0.0.7"}))
    vs = [Variable("a", "40001", "INT"), Variable("b", "40005", "INT"), Variable("c", "40003", "INT"),
          Variable("r", "40021", "REAL")]
    r = R(drv, plc, vs)
    assert r.connect() == 3
    out = r.read()
    assert out[:2] == [11.0, 15.0] and np.isnan(out[2]) and out[3] == 10.0
    assert list(r.errors) == ["40003"]
    calls.clear()
    r.read()
    assert (0, 6) not in calls and len(calls) == 4             # künftig einzeln
    Client.cap = 1                                              # Gerät liefert nur 1 Register
    out = r.read()
    assert np.isnan(out[3]) and "zu kurz" in r.errors["40021"] and out[0] == 11.0
    assert drv.check_address("HR70000", "INT") and drv.check_address("HR65534", "LREAL")
    assert not drv.check_address("HR65535", "INT")


def test_word_reader_gap_and_short_answer():
    """Wortorientierte Treiber (FINS, SLMP, TOYOPUC, KV): Fehlerantwort für eine zusammengefasste Anfrage -> Variablen
    einzeln gelesen (nur die fehlende meldet Fehler); zu kurze Antwort ist ein Gerätefehler, keine Neuverbindung."""
    from plc_common import Plc, Variable, get_driver
    from plc_treiber.word_common import DeviceError, WordReader, short_answer
    mem = {0: 1, 1: 2, 6: 7, 10: 0x0000, 11: 0x4120}            # D2 … D5 gibt es nicht; D10 = REAL 10.0
    calls = []

    class R(WordReader):
        cap = None

        def parse(self, address, dtype):
            return "D", int(address[1:]), None

        def open(self):
            pass

        def read_words(self, area, start, count):
            calls.append((start, count))
            if any(a not in mem for a in range(start, start + count)):
                raise DeviceError("Adresse außerhalb des Bereichs")
            n = min(count, R.cap or count)
            if n < count:
                raise short_answer(n, count)
            return [mem[a] for a in range(start, start + count)]
    plc = Plc(name="CP1E", driver="fins", params=get_driver("fins").normalize_params({"ip": "10.0.0.3"}))
    vs = [Variable("a", "D0", "INT"), Variable("b", "D6", "INT"), Variable("c", "D3", "INT"),
          Variable("r", "D10", "REAL")]
    r = R(get_driver("fins"), plc, vs)
    assert r.connect() == 3
    out = r.read()
    assert out[:2] == [1.0, 7.0] and np.isnan(out[2]) and out[3] == 10.0 and list(r.errors) == ["D3"]
    calls.clear()
    r.read()
    assert len(calls) == 4                                       # künftig einzeln
    R.cap = 1
    out = r.read()
    assert np.isnan(out[3]) and "zu kurz" in r.errors["D10"] and out[0] == 1.0


def test_slmp_address_and_module_limits():
    """SLMP: zu große Gerätenummern und Ziel-Module über FFFF werden bei der Prüfung abgewiesen (sonst OverflowError
    beim Senden in jedem Zyklus)."""
    from plc_common import get_driver
    d = get_driver("slmp")
    assert d.check_address("D99999999", "INT") and not d.check_address("ZR4000000", "INT")
    assert d.check_params({"ip": "10.0.0.1", "modul_io": "1FFFF"}) and d.check_params({"ip": "1.2.3.4", "modul_io": "x"})
    assert not d.check_params({"ip": "10.0.0.1", "modul_io": "03E0"})


def test_logo_split_range_and_vm_end():
    """LOGO!: lehnt das Gerät einen zusammengefassten Bereich ab, werden die Variablen einzeln gelesen; eine Variable,
    die über das Ende des Variablenspeichers reicht, wird bei der Prüfung abgewiesen."""
    import struct

    from plc_common import Plc, Variable, get_driver
    from plc_treiber.logo import LogoReader
    mem = bytearray(1470)
    struct.pack_into(">h", mem, 10, 123)
    struct.pack_into(">h", mem, 30, -5)

    class Client:
        def db_read(self, db, start, n):
            if start <= 20 < start + n:                         # V20 gesperrt
                raise RuntimeError("Adresse außerhalb des Bereichs")
            return bytearray(mem[start:start + n])

        def get_connected(self):
            return True
    drv = get_driver("logo")
    plc = Plc(name="LOGO", driver="logo", params=drv.normalize_params({"ip": "10.0.0.4"}))
    r = LogoReader(drv, plc, [Variable("a", "VW10", "INT"), Variable("b", "VW20", "INT"),
                              Variable("c", "VW30", "INT")])
    r.client = Client()
    out = r.read()
    assert out[0] == 123.0 and np.isnan(out[1]) and out[2] == -5.0 and list(r.errors) == ["VW20"]
    assert len(r.ranges) == 3
    assert drv.check_address("VD1468", "DINT") and not drv.check_address("VW1468", "INT")


def test_mqtt_reader_reports_denied_subscription(monkeypatch):
    """MQTT: lehnt der Broker ein Abonnement ab (SUBACK 0x80, z. B. ACL), meldet die Variable den Grund statt still
    ohne Wert zu bleiben; connect() schließt eine alte Verbindung selbst."""
    from types import SimpleNamespace

    import plc_mqtt
    from plc_common import Plc, Variable, get_driver
    from plc_treiber.mqtt import MqttReader
    made = []

    class Client:
        def __init__(self):
            self.stopped = False
            made.append(self)

        def connect(self, host, port, keepalive=30):
            pass

        def subscribe(self, subs):
            self.subs = subs

        def loop_start(self):
            self.on_connect(self, None, {}, 0)
            codes = [SimpleNamespace(value=0x87) if t == "geheim/wert" else 0 for t, _q in self.subs]
            self.on_subscribe(self, None, 1, codes, None)
            self.on_message(self, None, SimpleNamespace(topic="halle/temp", payload=b"21.5"))

        def disconnect(self):
            pass

        def loop_stop(self):
            self.stopped = True
    monkeypatch.setattr(plc_mqtt, "make_client", lambda *a, **k: Client())
    drv = get_driver("mqtt")
    plc = Plc(name="Broker", driver="mqtt", params=drv.normalize_params({"host": "broker"}))
    r = MqttReader(drv, plc, [Variable("t", "halle/temp", "REAL"), Variable("g", "geheim/wert", "REAL")])
    assert r.connect() == 1
    assert "verweigert" in r.errors["geheim/wert"] and "halle/temp" not in r.errors
    assert r.read()[0] == 21.5
    r.connect()                                                  # zweites connect: alte Verbindung beendet
    assert made[0].stopped and len(made) == 2
    r.close()


def test_pccc_group_split():
    """PCCC: Gruppe über das Dateiende hinaus abgelehnt -> Elemente einzeln gelesen, nur das fehlende meldet Fehler;
    Bits desselben Elements bleiben zusammen."""
    from types import SimpleNamespace

    from plc_common import Plc, Variable, get_driver
    from plc_treiber.pccc import PcccReader
    n7 = [10 * k for k in range(10)]                         # N7 hat 10 Elemente
    n7[3] = 0b1000
    calls = []

    class Conn:
        def read(self, address):
            calls.append(address)
            start, _sep, cnt = address[3:].partition("{")
            start, cnt = int(start), int(cnt.rstrip("}") or 1)
            if start + cnt > len(n7):
                return SimpleNamespace(value=None, error="Adresse außerhalb der Datei")
            vals = n7[start:start + cnt]
            return SimpleNamespace(value=vals if cnt > 1 else vals[0], error=None)
    drv = get_driver("pccc")
    plc = Plc(name="ML1400", driver="pccc", params=drv.normalize_params({"ip": "10.0.0.8"}))
    r = PcccReader(drv, plc, [Variable("a", "N7:1", "INT"), Variable("b", "N7:3/3", "BOOL"),
                              Variable("c", "N7:3/2", "BOOL"), Variable("x", "N7:12", "INT")])
    r.plc_conn = Conn()
    out = r.read()
    assert out[:3] == [10.0, 1.0, 0.0] and np.isnan(out[3]) and list(r.errors) == ["N7:12"]
    calls.clear()
    r.read()
    assert sorted(calls) == ["N7:1", "N7:12", "N7:3"]          # künftig je Element eine Anfrage


def test_s5_follows_moved_data_block(monkeypatch):
    """S5: verschiebt sich ein DB (Nachladen/Komprimieren), wird das bei der nächsten Prüfung erkannt, der Leseplan
    neu gebildet und ein Hinweis abgelegt; ein DB, der beim Verbinden fehlte, wird danach gefunden."""
    import struct

    import plc_treiber.s5as511 as s5
    from plc_common import Plc, Variable, get_driver
    mem = bytearray(0x10000)
    state = {"db10": 0x2000, "db11": None}

    class Fake:
        def db_address(self, db):
            addr = state["db10"] if db == 10 else state["db11"]
            if addr is None:
                raise s5.AS511Error(f"DB{db} nicht vorhanden")
            return addr, 20

        def read_memory(self, start, count):
            return bytes(mem[start:start + count])
    drv = get_driver("s5as511")
    plc = Plc(name="S5", driver="s5as511", params=drv.normalize_params({"schnittstelle": "COM1"}))
    r = s5.S5Reader(drv, plc, [Variable("a", "DB10.DW2", "INT"), Variable("b", "DB11.DW0", "INT")])
    r.as511, r.lock, r.bases = Fake(), s5._port_lock("test"), {}
    r.plan = r._requests()
    r._db_check_at = 1e18                                       # erst einmal keine Prüfung
    struct.pack_into(">h", mem, 0x2000 + 4, 111)
    assert r.read()[0] == 111.0 and "DB11.DW0" in r.errors
    state["db10"], state["db11"] = 0x3000, 0x4000               # nachgeladen bzw. neu übertragen
    struct.pack_into(">h", mem, 0x3000 + 4, 222)
    struct.pack_into(">h", mem, 0x4000, 7)
    assert r.read()[0] == 111.0                                 # alte Kopie, bis geprüft wird
    r._db_check_at = 0.0
    out = r.read()
    assert out == [222.0, 7.0] and not r.errors and "neu gebildet" in r.take_notes()[0]
    assert r.take_notes() == []


def test_remember_only_real_configs(tmp_path, monkeypatch):
    """Nur echte Konfigurationen werden gemerkt (Startbild, nächster Start); IO-Check-Projekte und fremde JSON-Dateien
    nicht. Eine unlesbare Datei nennt im Fehler ihren Namen."""
    import plc_common
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    monkeypatch.setattr(plc_common, "LAST_FILE", str(tmp_path / "zuletzt.txt"))
    good, other, io = tmp_path / "anlage.json", tmp_path / "grafana.json", tmp_path / "pruefung.iocheck.json"
    plc_common.save_config(plc_common.default_connection(), [plc_common.Chart()], [], str(good))
    other.write_text('{"dashboard": {}}', encoding="utf-8")
    io.write_text('{"signale": []}', encoding="utf-8")
    for p in (good, other, io):
        plc_common.remember_config_path(str(p))
    assert plc_common.recent_configs() == [str(good)] and plc_common.last_config_path() == str(good)
    with pytest.raises(plc_common.ConfigFormatError, match="grafana.json"):
        plc_common.read_config_store(str(other))


def test_import_picks_best_sheet(tmp_path):
    """Excel/ODS mit mehreren Blättern: die IO-Liste wird aus dem Blatt mit Adresse/Symbol/Kommentar gelesen, nicht
    stur aus dem ersten (dort z. B. eine breite Rohdaten-Abfrage)."""
    openpyxl = pytest.importorskip("openpyxl")
    import plc_iocheck
    import plc_export
    wb = openpyxl.Workbook()
    q = wb.active
    q.title = "Query"
    q.append(["Funktion Beschreibung", "Symb. Adresse", "Adresse", "Signalart", "SPS", "Bemerkung", "Unit"]
             + ["cnt_%d" % i for i in range(20)])
    q.append(["x", "y", "E1.0", "DI", "CPU1", "", ""])
    wb.create_sheet("Tabelle1").append(["31079-S11.H11", "A10.0", "BOOL", "Nip"])
    b = wb.create_sheet("bearbeitet")
    b.append(["Symbol", "Adresse", "Typ", "Kommentar", "Bemerkung"])
    b.append(["31079-H13.H13", "A10.2", "BOOL", "Störung Kalander Anzeige", None])
    wb.save(tmp_path / "s.xlsx")
    header, rows, notes = plc_iocheck.read_list_ex(tmp_path / "s.xlsx")
    assert header[:4] == ["Symbol", "Adresse", "Typ", "Kommentar"] and rows[0][0] == "31079-H13.H13"
    assert any("bearbeitet" in n for n in notes)
    assert plc_export.read_table(tmp_path / "s.xlsx")[0][0] == "Funktion Beschreibung"   # ohne Bewertung: erstes Blatt
    info = {}
    plc_export.read_table(tmp_path / "s.xlsx", score=lambda h: "Name" in h, info=info)    # Gleichstand: vorderes
    assert info == {"sheet": "Query", "sheets": 3}


def test_iocheck_in_config(tmp_path):
    """Prüfstand in der Konfigurationsdatei: Speichern ersetzt nur den Block „iocheck“, die Konfiguration bewahrt ihn
    beim eigenen Speichern (auch „Speichern unter“), eine neue Konfiguration übernimmt keinen; ältere Dateien
    *.iocheck.json werden weiter gelesen."""
    import json
    import plc_common
    import plc_iocheck as io
    cfg = str(tmp_path / "anlage.json")
    plc_common.save_config(plc_common.default_connection(), [plc_common.Chart()], [], cfg)
    empty = io.IoProject.load(cfg)
    assert empty.path == empty.config == cfg and not empty.signals and not io.has_project(cfg)
    s = io.IoSignal("E0.0", symbol="B1")
    s.status = "ok"
    io.IoProject(signals=[s], scans=[io.ScanRange("E1.0", 8)], options={"tolerance": 2.0}).save(cfg)
    assert io.has_project(cfg) and plc_common.is_config_file(cfg)
    doc = json.load(open(cfg, encoding="utf-8"))
    assert doc["format"] == plc_common.CONFIG_FORMAT and doc["iocheck"]["signals"][0]["address"] == "E0.0"
    assert "config" not in doc["iocheck"]
    # Konfiguration speichern (z. B. Konfigurationsprogramm): Prüfstand bleibt
    plc_common.save_config(plc_common.default_connection(), [plc_common.Chart(), plc_common.Chart()], [], cfg)
    q = io.IoProject.load(cfg)
    assert q.signals[0].status == "ok" and q.options["tolerance"] == 2.0 and len(plc_common.load_config(cfg)[1]) == 2
    __import__("plc_events").save_triggers(cfg, [])
    assert io.has_project(cfg)
    # „Speichern unter“ nimmt den Prüfstand mit, „Neue Konfiguration“ nicht
    copy = str(tmp_path / "kopie.json")
    plc_common.save_config(plc_common.default_connection(), [plc_common.Chart()], [], copy, source=cfg)
    assert io.IoProject.load(copy).signals[0].symbol == "B1"
    plc_common.save_config(plc_common.default_connection(), [plc_common.Chart()], [], cfg, fresh=True)
    assert not io.has_project(cfg)
    # ältere eigenständige Datei: wird gelesen, verweist auf die Konfiguration; nach Übernahme eine Datei
    old = str(tmp_path / "alt.iocheck.json")
    io.IoProject(signals=[s], config=copy).save(old)
    p = io.IoProject.load(old)
    assert p.config == copy and io.is_standalone(old) and io.has_project(old)
    with pytest.raises(ValueError):                                   # keine Konfiguration: kein Hineinschreiben
        other = tmp_path / "fremd.json"
        other.write_text('{"dashboard": {}}', encoding="utf-8")
        p.save(str(other))
    p.save(cfg)
    assert io.IoProject.load(cfg).signals[0].address == "E0.0" and p.path == p.config == cfg


def test_write_config_block(tmp_path):
    """write_config_block setzt nur den eigenen Block, schreibt nur bei Änderung und weist andere Dateien ab."""
    import json
    import plc_common
    cfg = str(tmp_path / "a.json")
    plc_common.save_config(plc_common.default_connection(), [plc_common.Chart()], [], cfg)
    before = json.load(open(cfg, encoding="utf-8"))
    assert plc_common.write_config_block(cfg, "fenster", {"demo": True}) is True
    assert plc_common.write_config_block(cfg, "fenster", {"demo": True}) is False          # unverändert
    after = json.load(open(cfg, encoding="utf-8"))
    assert after.pop("fenster") == {"demo": True} and after == before
    assert plc_common.write_config_block(cfg, "fenster", None) is True and "fenster" not in json.load(open(cfg, encoding="utf-8"))
    other = tmp_path / "x.json"
    other.write_text("[1]", encoding="utf-8")
    with pytest.raises(ValueError):
        plc_common.write_config_block(str(other), "fenster", {})


def test_pdf_embedded_font(tmp_path):
    """Eingebettete Schrift: Unicode-Zeichen als Glyphen der Teilmenge, ToUnicode für Kopieren/Suchen, kleine Datei;
    fehlende Zeichen über die Ersetzungstabelle; Titel als UTF-16."""
    import re
    import zlib
    import plc_report
    import plc_ttf
    fonts = plc_report._ttf()
    assert fonts, "Schriftdateien im Ordner fonts fehlen"
    f = fonts[0]
    text = "Prüfstand ✓ Ω Δ Łódź Žluťoučký ⚠ → ≤ 25 °C"
    assert all(f.glyph(c) for c in text)
    assert plc_report._glyphs(f, "\u4e2d") == [(f.glyph("?"), "?")]                   # nicht in der Schrift
    assert [c for _g, c in plc_report._glyphs(f, "＋")] == ["+"]                        # Ersatz statt „?“
    assert plc_report.text_width("WWW", 10, bold=True) > plc_report.text_width("WWW", 10) > 0
    w = plc_report.PdfWriter()
    w.new_page()
    w.text(50, 800, text, size=12)
    w.text(50, 780, "Fett ✓", size=12, bold=True, align="right")
    out = tmp_path / "t.pdf"
    w.save(str(out), title="Bericht ✓")
    data = out.read_bytes()
    assert len(data) < 60000                                          # Teilmenge statt ganzer Schrift (~680 KB)
    assert data.count(b"/Subtype /Type0") == 2 and b"/FontFile2" in data and b"<FEFF" in data
    streams = [zlib.decompress(m) for m in re.findall(rb"stream\n(.*?)\nendstream", data, re.S)]
    page = next(s_ for s_ in streams if b" Tj ET" in s_)
    assert ("<" + "".join("%04X" % f.glyph(c) for c in text) + "> Tj").encode() in page
    cmap = next(s_ for s_ in streams if b"beginbfchar" in s_)
    assert ("<%04X> <%s>" % (f.glyph("✓"), "✓".encode("utf-16-be").hex().upper())).encode() in cmap
    sub = next(s_ for s_ in streams if s_[:4] == b"\0\1\0\0")
    tmp = tmp_path / "sub.ttf"
    tmp.write_bytes(sub)
    assert plc_ttf.TrueTypeFont(str(tmp)).num_glyphs == f.num_glyphs      # Teilmenge wieder lesbar


def test_extra_charts_parse_and_roundtrip(tmp_path):
    """Weitere Diagramme einer Variable: Text der Datei <-> [(Diagramm, Achse)], ungültige/doppelte/eigene entfallen;
    Speichern und Laden behalten sie, ohne Eintrag fehlt der Schlüssel."""
    import json
    import plc_common as pc
    charts = [pc.Chart(name="A"), pc.Chart(name="B", axes=[pc.Axis(), pc.Axis(name="2")])]
    assert pc.parse_extra_charts("2,1; 2,2;2,2; 9,1; x; 1,1", charts, own=(0, 0)) == [(1, 0), (1, 1)]
    assert pc.format_extra_charts([(1, 0), (1, 1)]) == "2,1; 2,2"
    vs = [pc.Variable(name="a", address="DB1.DBD0", extra=[(1, 1)]), pc.Variable(name="b", address="DB1.DBD4")]
    path = str(tmp_path / "k.json")
    pc.save_config(pc.default_connection(), charts, vs, path)
    doc = json.load(open(path, encoding="utf-8"))
    assert doc["variablen"][0]["weitere_diagramme"] == "2,2" and "weitere_diagramme" not in doc["variablen"][1]
    assert [v.extra for v in pc.load_config(path, alle=True)[2]] == [[(1, 1)], []]


def _hw_fake_client():
    """Ersatz für snap7.client.Client mit Systemzustandslisten einer S7-300 (siehe plc_hwinfo.demo_client)."""
    import plc_hwinfo
    return plc_hwinfo.demo_client()


def test_hwinfo_read_and_parse():
    """Hardware-Aufbau aus den SZL: Rack 0 mit Baugruppen und Adressen, PROFINET-Stationen (OK, ausgefallen,
    deaktiviert, falscher Typ), DP-Station mit Diagnose; Text-Ausgabe; INDEX-Kodierung."""
    import plc_hwinfo as h
    assert h.pn_index(100, 1) == 0x8001 and h.pn_index(115, 2047) == 0x8000 | 15 << 11 | 2047
    assert h.dp_index(1, 5) == 0x0105
    c = _hw_fake_client()
    progress = []
    hw = h.read_hw(c, progress.append)
    assert hw.cpu == {"module": "CPU 315-2 PN/DP", "station": "Anlage", "serial": "S C-123", "name": "CPU",
                      "order": "6ES7 315-2EH14-0AB0", "version": "V3.2.8"}
    rack = hw.racks[0]
    assert [r.number for r in hw.racks] == [0]
    assert [(m.slot, m.kind, m.address_text(), m.status_text()) for m in rack.modules] == [
        (1, "PS", "", "OK"), (2, "CPU", "", "OK"), (4, "", "E 0", "OK"), (5, "", "A 4", "gestört")]
    pn = next(s for s in hw.systems if s.sys_id == 100)
    assert pn.kind == "PROFINET" and [st.number for st in pn.stations] == [1, 2, 3]
    st1, st2, st3 = pn.stations
    assert [(m.slot, m.address_text(), m.status_text()) for m in st1.modules] == [(1, "E 256", "OK"),
                                                                                   (2, "A 260", "falscher Typ")]
    assert st1.status_text() == "gestört" and st2.status_text() == "ausgefallen" and st3.status_text() == "deaktiviert"
    dp = next(s for s in hw.systems if s.sys_id == 1)
    assert dp.kind == "PROFIBUS DP" and dp.stations[0].status_text() == "gestört"
    assert {(s.sys_id, st.number) for s, st in hw.failed()} == {(100, 1), (100, 2), (1, 5)}
    text = h.as_text(hw, [h.DcpDevice("et200-links", "192.168.0.11", "00:1b:1b:00:00:01", family="ET200SP")])
    assert "Steckplatz 5: A 4 – gestört" in text and "PROFINET-IO-System 100" in text
    assert "Station 2: ausgefallen" in text and "et200-links  192.168.0.11" in text
    assert progress and (0x0D91, 21) in c.calls                     # alle Racks abgefragt
    # S7-1500 o. ä.: keine Baugruppenliste -> Hinweis, keine Racks
    c2 = _hw_fake_client()
    c2.read_szl = lambda *a: (_ for _ in ()).throw(RuntimeError("nicht unterstützt"))
    hw2 = h.read_hw(c2)
    assert not hw2.racks and not hw2.systems and "S7-1200/1500" in hw2.notes[0]
    # Abbruch
    assert not h.read_hw(_hw_fake_client(), cancel=lambda: True).racks


def test_hwinfo_szl_payload_snap7():
    """szl_payload mit der S7SZL-Struktur von python-snap7 3.x (Daten ab LENTHDR)."""
    import struct
    snap7_type = pytest.importorskip("snap7.type")
    import plc_hwinfo as h
    data = struct.pack(">HH", 16, 2) + bytes(range(32))
    szl = snap7_type.S7SZL()
    szl.Header.LengthDR, szl.Header.NDR = len(data), 1
    for i, b in enumerate(data):
        szl.Data[i] = b
    if not h._legacy_snap7():
        assert h.szl_payload(szl) == (16, 2, bytes(range(32)))
    assert h.szl_payload(b"\x00") == (0, 0, b"")


def test_hwinfo_dcp_errors(monkeypatch):
    """DCP-Suche: fehlende Bibliothek und Rechte als verständliche Meldung; Geräte sortiert."""
    import sys
    import types
    import plc_hwinfo as h
    monkeypatch.setitem(sys.modules, "pnio_dcp", None)
    with pytest.raises(RuntimeError, match="pnio-dcp"):
        h.dcp_scan("192.168.0.2")
    mod = types.ModuleType("pnio_dcp")

    class DCP:
        def __init__(self, ip):
            if ip == "x":
                raise PermissionError("Operation not permitted")

        def identify_all(self, timeout=1):
            dev = types.SimpleNamespace
            return [dev(name_of_station="b", IP="192.168.0.20", MAC="m2"),
                    dev(name_of_station="a", IP="192.168.0.3", MAC="m1", family="S7-300")]
    mod.DCP = DCP
    monkeypatch.setitem(sys.modules, "pnio_dcp", mod)
    with pytest.raises(RuntimeError, match="Linux"):
        h.dcp_scan("x")
    assert [d.name for d in h.dcp_scan("192.168.0.2")] == ["a", "b"]


def test_hwinfo_places_and_monitor():
    """Adressbereiche der Baugruppen (bis zur nächsten Anfangsadresse), Störung je Signal, Überwachung nur mit dem
    bekannten Aufbau; Steuerungen ohne Listen werden nicht weiter gefragt."""
    import time
    import plc_hwinfo as h
    hw = h.read_hw(_hw_fake_client())
    pl = h.places(hw)
    assert h.locate(pl, "E", 1).where == "Baugruppenträger 0, Steckplatz 4" and not h.locate(pl, "E", 1).fault
    assert h.locate(pl, "A", 4).fault == "Steckplatz 5: gestört"
    assert h.locate(pl, "E", 256).end == 270 and not h.locate(pl, "E", 256).fault
    assert h.locate(pl, "A", 260).fault == "Station 1 (PN 100), Steckplatz 2: falscher Typ"
    assert h.locate(pl, "E", 300).fault == "Station 2 (PN 100) ausgefallen"
    assert h.locate(pl, "E", 512).where == "DP 1, Station 5, Steckplatz 4" and h.locate(pl, "E", 600) is None
    c = _hw_fake_client()
    c.calls.clear()
    again = h.read_hw(c, layout=hw)
    assert {i for i in c.calls if i[0] == 0x0094} == {(0x0094, 100), (0x0094, 1)} and (0x0D91, 21) not in c.calls
    assert [s.sys_id for s in again.systems] == [1, 100]
    calls = []

    def reader(ip, rack, slot, layout):
        calls.append((ip, layout is not None))
        return hw if ip == "300" else h.HwInfo(cpu={"module": "CPU 1516"}, notes=["keine Listen"])
    mon = h.HwMonitor({0: ("300", 0, 2), 1: ("1500", 0, 1)}, interval_s=0.05, reader=reader).start()
    for _ in range(100):
        if mon.version >= 2:
            break
        time.sleep(0.02)
    mon.stop()
    assert mon.results[0] is hw and 1 not in mon.targets and 1 not in mon.results
    assert ("300", False) in calls and ("300", True) in calls and calls.count(("1500", False)) == 1


def test_override_layout_and_source():
    """Override-DB: Aufbau wie ein nicht optimierter DB, Quellen für TIA/Step 7, Schreibschritte."""
    import plc_iocheck as io
    import plc_override as ov
    sigs = [io.new_signal(a) for a in ("A4.0", "A4.1", "PAW256", "%QD300", "E0.0", "A5.7", "AB10", "A4.0")]
    adr = ov.outputs(sigs)
    assert adr == ["A4.0", "A4.1", "A5.7", "AB10", "AW256", "AD300"]
    es = ov.layout(adr, {"A4.0": "Motor ein"})
    assert [(e.name, e.en, e.val) for e in es] == [
        ("Q4_0", (0, 0), (0, 1)), ("Q4_1", (0, 2), (0, 3)), ("Q5_7", (0, 4), (0, 5)), ("QB10", (0, 6), (2, 0)),
        ("QW256", (0, 7), (4, 0)), ("QD300", (1, 0), (6, 0))]
    assert ov.db_size(es) == 10
    assert ov.find(es, "Q4.1").en_address(7) == "DB7.DBX0.2" and ov.find(es, "E0.0") is None
    assert ov.override_steps(sigs[2], 6912, es, 100) == [("DB100.DBW4", "INT", 6912), ("DB100.DBX0.7", "BOOL", 1)]
    assert ov.override_steps(sigs[4], 1, es, 100) is None
    assert ov.release_steps(sigs[0], es, 100) == [("DB100.DBX0.0", "BOOL", 0)]
    assert ov.direct_steps(sigs[2], 5) == [("AW256", "INT", 5)]
    assert ov.german(["A4.0"]) and not ov.german(["%QW2"])
    tia = ov.source(es, "tia_scl", 100, de=False, stamp="x")
    assert "{ S7_Optimized_Access := 'FALSE' }" in tia and "QW256_VAL : Word;" in tia and "QD300_VAL : DWord;" in tia
    assert '%QW256 := "IO_Override_DB".QW256_VAL;' in tia and "Q4_0_EN : Bool;   // A4.0 Motor ein" in tia
    scl = ov.source(es, "s7_scl", 12, 34, de=True, stamp="x")
    assert "DATA_BLOCK DB12" in scl and "FUNCTION FC34 : VOID" in scl and "A4.0 := DB12.Q4_0_VAL;" in scl
    assert "   END_STRUCT\n" in scl
    awl = ov.source(es, "s7_awl", 12, 34, de=True, stamp="x")
    assert "FUNCTION FC 34 : VOID" in awl and "      SPBN  X001;" in awl and "      T     AW 256;" in awl
    assert "      U     DB12.DBX 0.1;\n      =     A 4.0;" in awl
    eng = ov.source(es, "s7_awl", 12, 34, de=False, stamp="x")
    assert "      JCN   X001;" in eng and "      =     Q 4.0;" in eng
    assert "DUMMY" in ov.source([], "s7_scl", stamp="x")
    # Treiber tia: symbolisch in den (optimierten) DB, direkt über QArea.<Symbol>
    assert ov.override_steps(sigs[2], 6912, es, 100, "IO_Override_DB") == [
        ("IO_Override_DB.QW256_VAL", "INT", 6912), ("IO_Override_DB.QW256_EN", "BOOL", 1)]
    assert ov.release_steps(sigs[0], es, 100, "IO_Override_DB") == [("IO_Override_DB.Q4_0_EN", "BOOL", 0)]
    sigs[0].symbol = "Motor"
    assert ov.direct_steps(sigs[0], 1, "tia") == [("QArea.Motor", "BOOL", 1)]
    assert ov.direct_steps(sigs[1], 1, "tia") == [("A4.1", "BOOL", 1)]
    sym = ov.source(es, "tia_scl", 100, symbolic=True, stamp="x")
    assert "{ S7_Optimized_Access := 'TRUE' }\nVERSION : 0.1\nNON_RETAIN" in sym and "darf optimiert sein" in sym


def test_make_metainfo():
    """AppStream-Metadaten: gültiges XML, Hauptfenster als erstes Bild (Datei vorhanden), aktuelle Version."""
    import importlib.util
    import xml.etree.ElementTree as ET
    from plc_common import APP_VERSION
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "make_metainfo.py")
    spec = importlib.util.spec_from_file_location("make_metainfo", path)
    mm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mm)
    root = ET.fromstring(mm.metainfo("plc-datenlogger.desktop", "v9.9.9").encode("utf-8"))
    assert root.findtext("id") == mm.APP_ID and root.findtext("launchable") == "plc-datenlogger.desktop"
    shots = root.findall("screenshots/screenshot")
    assert len(shots) == len(mm.SCREENSHOTS) and shots[0].get("type") == "default"
    img = shots[0].find("image")
    assert img.text.endswith("/v9.9.9/doc/images/en/logger_hauptfenster.png") and int(img.get("width")) > 0
    assert root.find("releases/release").get("version") == APP_VERSION


def test_override_logix():
    """Override für Logix (clx): Tags/Bits je Ausgang, Schreibschritte, ST-Routine und L5X (gültiges XML)."""
    import xml.etree.ElementTree as ET
    import plc_iocheck as io
    import plc_override as ov
    do = io.new_signal("Local:2:O.Data.3", symbol="Motor")
    do.kind, do.dtype = "DO", "BOOL"
    ao = io.new_signal("Local:3:O.Ch0Data", symbol="Ventil")
    ao.kind, ao.dtype = "AO", "REAL"
    di = io.new_signal("Local:1:I.Data.0")
    di.kind = "DI"
    many = [io.new_signal(f"Local:4:O.Data.{k}") for k in range(32)]
    for s in many:
        s.kind, s.dtype = "DO", "BOOL"
    adr = ov.logix_outputs([do, ao, di, do] + many)
    assert adr[:2] == ["Local:2:O.Data.3", "Local:3:O.Ch0Data"] and len(adr) == 34
    assert ov.logix_steps(do, 1, adr) == [("IO_Override_DO[0].0", "BOOL", 1), ("IO_Override_EN[0].0", "BOOL", 1)]
    assert ov.logix_steps(ao, 6912, adr) == [("IO_Override_AV[1]", "REAL", 6912.0), ("IO_Override_EN[0].1", "BOOL", 1)]
    assert ov.logix_release_steps(many[-1], adr) == [("IO_Override_EN[1].1", "BOOL", 0)]
    assert ov.logix_steps(di, 1, adr) is None
    st = ov.logix_source([do, ao], adr, "logix_st")
    assert "IF IO_Override_EN[0].0 THEN Local:2:O.Data.3 := IO_Override_DO[0].0; END_IF;   // Motor" in st
    assert "IF IO_Override_EN[0].1 THEN Local:3:O.Ch0Data := IO_Override_AV[1]; END_IF;" in st
    assert "IO_Override_EN  :  DINT[2]" in st and "IO_Override_AV  :  REAL[34]" in st
    root = ET.fromstring(ov.logix_source([do, ao], adr, "logix_l5x", stamp="x").encode("utf-8"))
    assert root.get("TargetType") == "Routine" and root.get("TargetSubType") == "ST"
    assert [(t.get("Name"), t.get("Dimensions")) for t in root.iter("Tag")] == [
        ("IO_Override_EN", "2"), ("IO_Override_DO", "2"), ("IO_Override_AV", "34")]
    lines = [ln.text for ln in root.iter("Line")]
    assert lines[3].startswith("IF IO_Override_EN[0].0 THEN Local:2:O.Data.3")


def test_io_web_bridge_outputs():
    """Webseite: Ausgang setzen nur mit Freigabe am PC, nur DO/AO, Analogwert im Messbereich; Momentaufnahme mit
    Freigabe, Weg und Kennzeichnung."""
    import plc_iocheck as io
    do = io.new_signal("A4.0", symbol="Motor")
    ao = io.new_signal("AW256", symbol="Ventil", range_text="0..100 bar")
    di = io.new_signal("E0.0")
    b = io.IoWebBridge()
    b.publish([do, ao, di], None, "Test", [])
    assert b.command(b.version, "out", 0, {"v": 1}, "anna") == "outputs"
    b.set_outputs(True, "override")
    snap = b.snapshot()
    assert snap["outw"] and snap["way"] == "override" and snap["dyn"][0][11] == ""
    assert b.command(b.version, "out", 2, {"v": 1}, "anna") == "kind"
    assert b.command(b.version, "out", 0, {"v": 5}, "anna") == "value"
    assert b.command(b.version, "out", 1, {"eng": 120}, "anna") == "range"
    assert b.command(b.version, "out", 1, {"eng": "x"}, "anna") == "value"
    assert b.command(b.version, "out", 0, {"v": 1}, "anna") == ""
    assert b.command(b.version, "out", 1, {"eng": 25}, "anna") == ""
    assert b.command(b.version, "out_rel", 0, {}, "anna") == ""
    got = [b.commands.get_nowait() for _ in range(3)]
    assert got == [("out", do, {"v": 1}, "anna"), ("out", ao, {"eng": 25.0}, "anna"), ("out_rel", do, None, "anna")]


def test_override_twincat():
    """Override für TwinCAT (ads): GVL/Programm (TcGVL/TcPOU als gültiges XML, Text), Wandlung der Analogwerte,
    Schreibschritte über GVL_IoOverride."""
    import xml.etree.ElementTree as ET
    import plc_iocheck as io
    import plc_override as ov
    do = io.new_signal("GVL_IO.bMotor", symbol="Motor")
    do.kind, do.dtype = "DO", "BOOL"
    ao = io.new_signal("%QW4", symbol="Ventil")
    ao.kind, ao.dtype = "AO", "INT"
    ar = io.new_signal("MAIN.fStell")
    ar.kind, ar.dtype = "AO", "REAL"
    adr = ov.logix_outputs([do, ao, ar])
    assert ov.tc_steps(do, 1, adr) == [("GVL_IoOverride.aDO[0]", "BOOL", 1), ("GVL_IoOverride.aEn[0]", "BOOL", 1)]
    assert ov.tc_steps(ar, 2.5, adr) == [("GVL_IoOverride.aAV[2]", "LREAL", 2.5), ("GVL_IoOverride.aEn[2]", "BOOL", 1)]
    assert ov.tc_release_steps(ao, adr) == [("GVL_IoOverride.aEn[1]", "BOOL", 0)]
    files = ov.tc_source([do, ao, ar], adr, guid=lambda: "{0}")
    pou = ET.fromstring(files["P_IoOverride.TcPOU"].encode())
    body = pou.find("POU/Implementation/ST").text
    assert "IF GVL_IoOverride.aEn[0] THEN GVL_IO.bMotor := GVL_IoOverride.aDO[0]; END_IF   // Motor" in body
    assert "%QW4 := LREAL_TO_INT(GVL_IoOverride.aAV[1]);" in body and "MAIN.fStell := LREAL_TO_REAL(" in body
    gvl = ET.fromstring(files["GVL_IoOverride.TcGVL"].encode()).find("GVL/Declaration").text
    assert "{attribute 'qualified_only'}" in gvl and "aAV : ARRAY[0..2] OF LREAL;" in gvl
    st = ov.tc_source([do], ["GVL_IO.bMotor"], "tc_st")["P_IoOverride.st"]
    assert "VAR_GLOBAL" in st and "PROGRAM P_IoOverride" in st


def test_scaling_for_writing():
    """Messbereich der Steuertabelle und Umkehrung der Skalierung für Analogausgänge."""
    import plc_iocheck as io
    assert io.parse_scaling("0..100 bar") == (0.0, 100.0, "bar", 0.0, 27648.0)
    assert io.parse_scaling("4-20 mA = 0..16384") == (4.0, 20.0, "mA", 0.0, 16384.0)
    assert io.parse_scaling("") is None and io.parse_scaling("viel") is None
    assert io.unscale_range(42.5, 0, 27648, 0, 100) == 11750
    s = io.IoSignal("AW256", kind="AO", dtype="INT", eng_min=-50, eng_max=150, unit="°C")
    assert io.unscale(s, 50) == 13824 and io.scale(s, io.unscale(s, 50)) == pytest.approx(50)
    with pytest.raises(ValueError):
        io.unscale_range(1, 0, 27648, 5, 5)


def test_doc_symbols_in_pdf():
    """Jedes Zeichen der Anleitungen, das die PDF-Schrift (DejaVu Sans) nicht hat, hat ein Ersatzbild (doc/conf.py
    PDF_GLYPHS, erzeugt mit tools/make_doc_symbols.py) – sonst erscheint im PDF ein Fragezeichen."""
    import ast
    from plc_ttf import TrueTypeFont
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cmap = TrueTypeFont(os.path.join(root, "fonts", "DejaVuSansCondensed.ttf")).cmap
    conf = open(os.path.join(root, "doc", "conf.py"), encoding="utf-8").read()
    line = next(x for x in conf.splitlines() if x.startswith("PDF_GLYPHS"))
    glyphs = ast.literal_eval(line.split(' for ch in ', 1)[1].rsplit('}', 1)[0])
    for name in ("bedienungsanleitung.rst", "user_manual.rst"):
        text = open(os.path.join(root, "doc", name), encoding="utf-8").read()
        missing = sorted({c for c in text if ord(c) > 0x2000 and ord(c) not in cmap and c not in glyphs})
        assert not missing, f"{name}: Zeichen ohne Glyphe und ohne Ersatzbild: {missing}"
    for c in glyphs:
        assert os.path.exists(os.path.join(root, "doc", "images", "sym", f"u{ord(c):04x}.png")), c


def test_ads_write():
    """ADS Write (Befehl 3) über TCP gegen einen kleinen ADS-Server: symbolisch (Auflösung per 0xF009), %QX-Bit über die
    Bit-Indexgruppe, %MW über die Byte-Gruppe; falscher Typ, unbekanntes Symbol und Bereichsfehler werden gemeldet."""
    import socket
    import struct
    import threading
    from plc_common import Plc, get_driver
    from plc_treiber.ads import AdsReader
    syms = {"GVL_IO.bMotor": (0x4040, 10, 1, "BOOL"), "MAIN.fSoll": (0x4040, 16, 8, "LREAL"),
            "GVL_IoOverride.aAV[2]": (0x4040, 40, 8, "LREAL")}
    writes = []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def server():
        c, _ = srv.accept()

        def recv(n):
            b = b""
            while len(b) < n:
                ch = c.recv(n - len(b))
                if not ch:
                    raise ConnectionError
                b += ch
            return b
        try:
            while True:
                _cmd, length = struct.unpack("<HI", recv(6))
                body = recv(length)
                acmd = struct.unpack_from("<H", body, 16)[0]
                inv = struct.unpack_from("<I", body, 28)[0]
                data = body[32:]
                if acmd == 4:                                           # ReadState
                    out = struct.pack("<IHH", 0, 5, 0)
                elif acmd == 2:                                         # Read (Symbolversion)
                    out = struct.pack("<II", 0, 1) + b"\x07"
                elif acmd == 9:                                         # ReadWrite: Symbolinfo nach Name
                    name = data[16:].split(b"\x00")[0].decode()
                    if name not in syms:
                        out = struct.pack("<II", 0x710, 0)
                    else:
                        g, o, sz, t = syms[name]
                        nb, tb = name.encode(), t.encode()
                        info = struct.pack("<IIIIIIHHH", 30 + len(nb) + len(tb) + 3, g, o, sz, 0, 0, len(nb),
                                           len(tb), 0) + nb + b"\0" + tb + b"\0\0"
                        out = struct.pack("<II", 0, len(info)) + info
                elif acmd == 3:                                         # Write
                    g, o, n = struct.unpack_from("<III", data, 0)
                    writes.append((g, o, bytes(data[12:12 + n])))
                    out = struct.pack("<I", 0x706 if g == 0x9999 else 0)
                else:
                    out = struct.pack("<I", 0x701)
                hdr = body[8:16] + body[0:8] + struct.pack("<HHIII", acmd, 0x0005, len(out), 0, inv)
                c.sendall(struct.pack("<HI", 0, len(hdr) + len(out)) + hdr + out)
        except ConnectionError:
            pass
        finally:
            c.close()
    t = threading.Thread(target=server, daemon=True)
    t.start()
    drv = get_driver("ads")
    assert drv.can_write
    plc = Plc(name="CX", driver="ads", params=drv.normalize_params(
        {"ip": "127.0.0.1", "tcp_port": port, "ams_netid": "5.1.2.3.1.1", "eigene_netid": "10.0.0.9.1.1"}))
    r = AdsReader(drv, plc, [])
    r.client = r.client_class(plc.params)
    r.client.connect()
    r.write("GVL_IO.bMotor", "BOOL", 1)
    r.write("MAIN.fSoll", "LREAL", 21.5)
    r.write("GVL_IoOverride.aAV[2]", "LREAL", 6912)
    r.write("%QX0.3", "BOOL", 0)
    r.write("%MW10", "INT", -2)
    assert writes == [(0x4040, 10, b"\x01"), (0x4040, 16, struct.pack("<d", 21.5)),
                      (0x4040, 40, struct.pack("<d", 6912.0)), (0xF031, 3, b"\x00"), (0x4020, 10, b"\xfe\xff")]
    with pytest.raises(ValueError, match="Typ passt nicht"):
        r.write("MAIN.fSoll", "REAL", 1.0)
    with pytest.raises(RuntimeError, match="0x710"):
        r.write("MAIN.gibtsNicht", "INT", 1)
    with pytest.raises(RuntimeError, match="0x706"):
        r.write("0x9999:0", "INT", 1)
    with pytest.raises(ValueError):
        r.write("%MW10", "INT", 70000)
    r.close()
    t.join(2)
    srv.close()
