# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Tests mit echter Qt-Oberfläche (PySide6, ohne Bildschirm: QT_QPA_PLATFORM=offscreen).

Die Fenster werden geöffnet, im Demo-Modus betrieben und ihre Dialoge aufgerufen; modale Dialoge kehren sofort zurück
(siehe conftest.qt_log). Ziel: Abstürze, fehlende Methoden und falsche Qt-Aufrufe finden, bevor ein Release entsteht."""
import json
import os
import sys
import time

import pytest

from conftest import wait

pytestmark = pytest.mark.gui


def _close(win):
    """Fenster schließen und Qt kurz Zeit zum Aufräumen geben."""
    win.close()
    wait(50)


def test_logger_demo_recording(qt_log, demo_config, tmp_path):
    """Logger im Demo-Modus: aufzeichnen, Analyse, Bericht, Ereignisse, Webadresse, Prozessbild, IO-Check,
    Offline-Ansicht mit Export, Sprung zu einem Ereignis und erneutes Laden der CSV-Datei – ohne kritische Meldung.
    """
    import plc_gui
    w = plc_gui.MainWindow(demo_config, demo=True)
    w.show()
    w.act_run.setChecked(True)
    wait(2500)
    assert w.rec is not None and w.rec.count() > 5, "Demo-Aufzeichnung liefert keine Werte"
    # Analyse-Fenster, Bericht, Notiz, Ereignisse, Web-Adresse
    w.open_analysis("xy")
    w.open_analysis("fft")
    qt_log.file = str(tmp_path / "bericht.pdf")
    w.make_report()
    assert os.path.exists(qt_log.file), qt_log.messages
    w.show_events()
    w.show_web_url()
    w.open_process_view()
    w.open_iocheck()
    wait(200)
    w._iocheck.close()
    # Offline: Lineale, Export
    w.act_online.setChecked(False)
    wait(300)
    qt_log.file = str(tmp_path / "export.csv")
    w.export_values()
    # Vom Ereignis zur Stelle im Diagramm (Daten im Speicher)
    t_mid = float(w.t[len(w.t) // 2])
    w.goto_time(t_mid, t_mid + 0.5, "Test")
    assert not w.online and abs(w.ruler_t[0] - t_mid) < 1e-6
    w.show_events()
    w.event_viewer.goto_selected()                           # ohne Auswahl: nichts
    w.act_run.setChecked(False)
    wait(300)
    # CSV wieder laden
    import glob
    files = [f for f in glob.glob(os.path.join(str(tmp_path), "*.csv")) if "ereignis" not in f and "export" not in f]
    assert files, "keine CSV-Datei geschrieben"
    qt_log.files = files[:1]
    w.load_csv()
    wait(200)
    assert w.source == "csv"
    # Ereignis außerhalb der geladenen Daten: passende CSV-Datei wird gesucht
    w.goto_time(float(w.t[0]) + 0.2)
    assert abs(w.ruler_t[0] - (float(w.t[0]) + 0.2)) < 1e-6
    # Menüleiste im Fenster (nicht im globalen Menü der Arbeitsoberfläche); Konfig-Editor unter Linux im selben Prozess
    assert not w.menuBar().isNativeMenuBar()
    if sys.platform != "win32":
        w.open_config()
        assert w._config_win.isVisible() and not w._config_win.menuBar().isNativeMenuBar()
        _close(w._config_win)
    # Ereignis von vorgestern: Werte kommen aus der Datenbank der Konfiguration (vor den CSV-Dateien)
    import datetime as dt
    import plc_db
    from plc_common import load_config, load_plcs, save_config
    conn, charts, cvars = load_config(demo_config)
    conn.update(db_typ="sqlite", db_datei=str(tmp_path / "werte.db"))
    save_config(conn, charts, cvars, demo_config, plcs=load_plcs(demo_config))
    b = plc_db.SqliteBackend(plc_db.db_settings(conn))
    b.connect()
    t_ev = time.time() - 2 * 86400
    z0 = dt.datetime.fromtimestamp(t_ev - 60, dt.timezone.utc)
    b.insert([(z0 + dt.timedelta(seconds=k), conn.get("projekt") or "", v.name, float(k)) for k in range(120)
              for v in cvars if not v.formula])
    b.close()
    w.goto_time(t_ev, t_ev + 5, "aus DB")
    assert w.source == "db" and abs(w.ruler_t[0] - t_ev) < 1e-6, qt_log.messages
    for kind, _title, text in qt_log.messages:
        assert kind != "critical", text
    _close(w)


def test_logger_window_block(qt_log, demo_config):
    """Fensteranordnung und Demo-Schalter stehen nach dem Schließen in der Konfiguration (Block „fenster“), das nächste
    Fenster übernimmt sie; die Konfiguration selbst bleibt lesbar und bewahrt den Block beim Speichern."""
    import json
    import plc_common
    import plc_gui
    w = plc_gui.MainWindow(demo_config)
    w.show()
    assert not w.act_demo.isChecked()
    w.act_demo.setChecked(True)
    w.resize(900, 600)
    wait(100)
    _close(w)
    win = json.load(open(demo_config, encoding="utf-8"))["fenster"]
    assert win["demo"] is True and win["geometrie"] and win["docks"][0]["seiten"][0] == w.layout_mode
    conn, charts, variables = plc_common.load_config(demo_config)
    plc_common.save_config(conn, charts, variables, demo_config, plcs=plc_common.load_plcs(demo_config))
    assert plc_common.config_blocks(demo_config)["fenster"] == win          # Konfigurationsprogramm bewahrt ihn
    w2 = plc_gui.MainWindow(demo_config)
    assert w2.act_demo.isChecked() and tuple(win["docks"][0]["seiten"]) in w2._states
    mtime = os.path.getmtime(demo_config)
    w2.dirty = False
    _close(w2)
    assert plc_common.config_blocks(demo_config)["fenster"]["demo"] is True
    assert os.path.getmtime(demo_config) >= mtime


def test_logger_move_chart_between_pages(qt_log, demo_config):
    """Diagramm per Drag & Drop (Titel auf Titel einer anderen Seite) auf eine andere Seite verschieben: Position vor
    dem Ziel, leere Seite ausgeblendet, Titel sichtbar, Seitenangabe bleibt bei einem Neuaufbau."""
    import plc_gui
    w = plc_gui.MainWindow(demo_config, demo=True)
    w.show()
    assert len(w.charts) >= 2
    for ci, c in enumerate(w.charts):
        c.page = "A" if ci == 0 else "B"
    w._rebuild()
    wait(100)
    dock_a, dock_b = w.dock_of_chart[0], w.dock_of_chart[1]
    page_a, page_b = dock_a.widget(), dock_b.widget()
    assert all(p.title.isVisibleTo(w) for p in w.panels)                   # mehrere Seiten: Titel zum Ziehen
    moved = [p.ci for p in page_b.panels]
    for ci in moved:                                                        # Titel von B auf Titel von A ziehen
        page_a.on_dropped(ci, 0)
    wait(100)
    assert [p.ci for p in page_a.panels] == moved + [0] and not page_b.panels and not dock_b.isVisible()
    assert all(w.dock_of_chart[ci] is dock_a and w.charts[ci].page == "A" for ci in moved)
    w._rebuild()                                                            # Neuaufbau: alles auf Seite A
    assert len(w.page_docks) == 1 and w.page_docks[0].windowTitle() == "A"
    w.dirty = False
    _close(w)


def test_logger_variable_in_several_charts(qt_log, demo_config):
    """Variable zusätzlich in anderen Diagrammen: aus der Konfiguration (feste Achse) und per Drag & Drop aus der
    Werteanzeige/Legende (eigene Achse wie in der Herkunft); entfernen, gemerkt im Abschnitt „fenster“."""
    import plc_common
    import plc_gui
    conn, charts, variables = plc_common.load_config(demo_config, alle=True)
    plcs = plc_common.load_plcs(demo_config)
    assert len(charts) >= 2
    v0 = next(i for i, v in enumerate(variables) if v.chart == 0 and v.dtype != "BOOL" and not v.formula)
    variables[v0].extra = [(1, 0)]
    plc_common.save_config(conn, charts, variables, demo_config, plcs=plcs)
    assert plc_common.load_config(demo_config, alle=True)[2][v0].extra == [(1, 0)]
    w = plc_gui.MainWindow(demo_config, demo=True)
    w.show()
    w.act_run.setChecked(True)
    wait(1500)
    p1 = w.panels[1]
    assert v0 in p1.curves and p1.var_axis[v0] == 0 and (v0, p1) in w.copies
    n_axes = len(p1.axis_vbs)
    # Drag & Drop: Variable aus Diagramm 1 auf Diagramm 2 (eigene Achse mit Name der Herkunft)
    v1 = next(i for i, v in enumerate(w.vars) if v.chart == 0 and i != v0 and v.dtype != "BOOL")
    w.panels[1].var_dropped.emit(v1, 1)
    wait(300)
    p1 = w.panels[1]
    assert v1 in p1.curves and len(p1.axis_vbs) == n_axes + 1
    assert p1.cfg.axes[-1].name == w.charts[0].axes[w.vars[v1].axis].name
    xs = p1.curves[v1].getData()[0]
    assert xs is not None and len(xs) > 0                               # Daten sofort da
    w.panels[1].var_dropped.emit(v1, 1)                                 # doppelt: nichts
    assert sum(1 for vi, _p in w.copies if vi == v1) == 1
    w.panels[0].var_dropped.emit(v1, 0)                                 # eigenes Diagramm: nichts
    assert all(p.ci != 0 for vi, p in w.copies if vi == v1)
    assert w.window_block()["zusatzkurven"] == [{"variable": w.vars[v1].name, "diagramm": w.charts[1].name}]
    w.panels[1].extra_removed.emit(v0, 1)                               # aus der Konfiguration: bleibt
    w.panels[1].extra_removed.emit(v1, 1)
    assert v1 not in w.panels[1].curves and v0 in w.panels[1].curves and not w.extra
    w.act_run.setChecked(False)
    w.dirty = False
    _close(w)


def test_logger_separate_time_axes_and_zoom(qt_log, demo_config):
    """Mausrad/Zoom wirken nur auf ein Diagramm (eigene Zeitachse), „Zeitachsen angleichen“ setzt alle gleich,
    Zoom-Rechteck vergrößert Zeit und Y-Achsen, „Zoom zurücksetzen“ stellt die Skalierung wieder her."""
    import plc_gui
    from PySide6.QtCore import QRectF
    w = plc_gui.MainWindow(demo_config, demo=True)
    w.show()
    assert len(w.panels) >= 2, "Demo-Konfiguration braucht mindestens zwei Diagramme"
    w.act_run.setChecked(True)
    wait(2500)
    a, b = w.panels[0], w.panels[1]
    rng = lambda p: tuple(p.plot.getViewBox().viewRange()[0])
    # online: Mausrad über Diagramm b (Bereich ändern + Signal wie bei pyqtgraph) -> nur b bekommt eine eigene Breite
    t1 = rng(b)[1]
    b.plot.getViewBox().setXRange(t1 - 3, t1, padding=0)
    b.plot.getViewBox().sigRangeChangedManually.emit([True, False])
    w.dirty = True
    wait(400)
    assert not w.synced and w.active is b and abs(b.win - 3) < 0.01
    assert abs((rng(b)[1] - rng(b)[0]) - 3) < 0.05 and abs((rng(a)[1] - rng(a)[0]) - 3) > 0.5
    w.sync_axes()
    wait(400)
    assert w.synced and all(p.win is None for p in w.panels) and w.win_spin.value() == 3
    # offline: Zoom-Rechteck in a -> Zeit und Y nur in a; Scrollleiste verschiebt beide, Angleichen setzt gleich
    w.act_online.setChecked(False)
    wait(300)
    w.act_zoomrect.setChecked(True)
    assert all(p.plot.getViewBox().rect_zoom for p in w.panels)
    x0, x1 = rng(a)
    y0, y1 = a.axis_vbs[0].viewRange()[1]
    rect = QRectF(x0 + (x1 - x0) * 0.25, y0 + (y1 - y0) * 0.25, (x1 - x0) * 0.5, (y1 - y0) * 0.5)
    w.on_zoom_rect(a, rect)
    assert a.y_zoomed and abs(rng(a)[0] - rect.left()) < 1e-6 and abs(rng(a)[1] - rect.right()) < 1e-6
    assert abs(a.axis_vbs[0].viewRange()[1][0] - rect.top()) < 1e-6
    assert rng(b) == (x0, x1) and not b.y_zoomed
    width_a, width_b = rng(a)[1] - rng(a)[0], rng(b)[1] - rng(b)[0]
    w.scroll.setValue(max(0, w.scroll.value() - 100))
    assert abs((rng(a)[1] - rng(a)[0]) - width_a) < 1e-6 and abs((rng(b)[1] - rng(b)[0]) - width_b) < 1e-6
    w.on_zoom_rect(a, QRectF(rect.left(), rect.top(), 1e-9, 1e-9))     # Klick statt Rechteck: nichts
    w.reset_zoom()
    assert w.synced and rng(a) == rng(b) and not a.y_zoomed
    w.act_zoomrect.setChecked(False)
    w.act_run.setChecked(False)
    wait(300)
    for kind, _title, text in qt_log.messages:
        assert kind != "critical", text
    _close(w)


def test_config_export_grafana(qt_log, demo_config, tmp_path):
    """Konfigurationsprogramm: Grafana-Dashboard exportieren (VictoriaMetrics), ohne passende Datenbank ein Hinweis."""
    import json
    import plc_config
    from plc_common import load_config, load_plcs, save_config
    w = plc_config.ConfigWindow(demo_config)
    qt_log.file = str(tmp_path / "dash.json")
    w.export_grafana()                                           # Demo-Konfiguration ohne Datenbank
    assert not os.path.exists(qt_log.file) and "Datenbank" in qt_log.last()[2]
    _close(w)
    conn, charts, cvars = load_config(demo_config)
    conn.update(db_typ="victoriametrics", db_tabelle="anlage")
    save_config(conn, charts, cvars, demo_config, plcs=load_plcs(demo_config))
    w = plc_config.ConfigWindow(demo_config)
    w.export_grafana()
    d = json.load(open(qt_log.file, encoding="utf-8"))
    assert d["__inputs"][0]["pluginId"] == "prometheus" and any(p["type"] == "timeseries" for p in d["panels"])
    _close(w)


def test_config_variable_extra_charts(qt_log, demo_config, tmp_path):
    """Konfigurationsprogramm: Variable zusätzlich in weiteren Diagrammen (Strg-Ziehen, Kontextmenü), Anzeige im Baum,
    Entfernen eines Diagramms passt die Ziele an, Export/Import und Speichern behalten sie."""
    import plc_config
    from plc_common import load_config
    w = plc_config.ConfigWindow(demo_config)
    assert len(w.charts) >= 2
    uid = w.table.item(0, plc_config.C_NAME).data(plc_config.ROLE_UID)
    own = w.assign_of_row(0)
    target = next(k for k in w.flat() if k[0] != own[0])
    w.on_copied([uid], *target)                                            # Strg-Ziehen im Baum
    w.refresh_tree()
    extras = []
    stack = [w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())]
    while stack:
        it = stack.pop()
        if it.data(0, plc_config.ROLE_KIND) == "extra":
            extras.append((it.data(0, plc_config.ROLE_CI), it.data(0, plc_config.ROLE_AI)))
        stack += [it.child(k) for k in range(it.childCount())]
    assert extras == [target] and w.collect()[0].extra == [target]
    w.set_extra(0, own, True)                                              # eigene Zuordnung: nicht zusätzlich
    assert w.collect()[0].extra == [target]
    qt_log.file = str(tmp_path / "vars.csv")
    w.export_variables()
    assert "Weitere Diagramme" in open(qt_log.file, encoding="utf-8-sig").readline()
    w.save()
    assert load_config(demo_config, alle=True)[2][0].extra == [target]
    # Diagramm vor dem Ziel entfernen: Ziel rückt auf; Zieldiagramm entfernen: Eintrag entfällt
    w.add_chart()
    last = len(w.charts) - 1
    w.set_extra(0, (last, 0), True)
    w.refresh_tree()
    w.tree.clearSelection()
    w.tree.topLevelItem(target[0]).setSelected(True)
    w.remove_selected()
    assert w.collect()[0].extra == [(last - 1, 0)]
    _close(w)


def test_hwinfo_dialog(qt_log, tmp_path):
    """Dialog „Hardware und Busteilnehmer“: Baum mit Rack, PROFINET- und DP-Stationen (Zustand), DCP-Liste,
    Doppelklick übernimmt die Adresse, Text speichern; Fehler beim Lesen als Meldung."""
    import plc_hwinfo
    import plc_hwinfo_dialog
    from test_logic import _hw_fake_client
    seen = []

    def reader(ip, rack, slot, progress, cancel):
        seen.append((ip, rack, slot))
        return plc_hwinfo.read_hw(_hw_fake_client(), progress, cancel)

    devs = [plc_hwinfo.DcpDevice("cpu315", "192.168.0.1", "00:1b:1b:00:00:01", family="S7-300"),
            plc_hwinfo.DcpDevice("et200-links", "192.168.0.11", "00:1b:1b:00:00:02", family="ET200SP")]
    w = plc_hwinfo_dialog.HwInfoDialog(None, "192.168.0.1", 0, 2, reader=reader, dcp=lambda ip, t: devs)
    w.show()
    w.read_or_stop()
    for _ in range(100):
        if w.hw is not None:
            break
        wait(30)
    assert seen == [("192.168.0.1", 0, 2)]
    root = w.tree.topLevelItem(0)
    assert root.text(0).startswith("CPU 315-2 PN/DP")
    labels = [root.child(k).text(0) for k in range(root.childCount())]
    assert labels[0] == "Baugruppenträger 0" and "PROFINET-IO-System 100" in labels and "DP-Mastersystem 1" in labels
    pn = root.child(labels.index("PROFINET-IO-System 100"))
    assert [pn.child(k).text(2) for k in range(pn.childCount())] == ["gestört", "ausgefallen", "deaktiviert"]
    assert "gestört oder ausgefallen" in w.lbl_hw.text()
    w.tabs.setCurrentIndex(1)
    w.scan_dcp()
    for _ in range(100):
        if w.devices:
            break
        wait(30)
    assert w.table.rowCount() == 2 and w.table.item(1, 0).text() == "et200-links"
    w._take_ip(w.table.item(1, 1))
    assert w.ed_ip.text() == "192.168.0.11" and w.tabs.currentIndex() == 0
    qt_log.file = str(tmp_path / "hw.txt")
    w.save()
    text = open(qt_log.file, encoding="utf-8").read()
    assert "Station 2: ausgefallen" in text and "et200-links" in text
    w.reader = lambda *a: (_ for _ in ()).throw(RuntimeError("keine Verbindung"))
    w.read_or_stop()
    for _ in range(100):
        if not w._busy():
            break
        wait(30)
    wait(200)
    assert "keine Verbindung" in w.lbl_hw.text()
    w.reject()
    _close(w)


def test_iocheck_hardware_watch(qt_log):
    """IO-Check: „Hardware überwachen“ kennzeichnet Signale auf ausgefallenen Stationen bzw. gestörten Baugruppen mit ⛔
    und nennt den Ort im Tooltip; Stoppen hebt die Kennzeichnung auf."""
    import plc_hwinfo
    import plc_iocheck as io
    import plc_iocheck_dialog as d
    from PySide6.QtCore import Qt
    from plc_common import Plc
    from test_logic import _hw_fake_client
    hw = plc_hwinfo.read_hw(_hw_fake_client())
    plc = Plc(name="S7-300", driver="s7", params={"ip": "192.0.2.10", "rack": 0, "slot": 2})
    w = d.IoCheckWindow(plcs=[plc])
    w.hw_reader = lambda ip, rack, slot, layout: hw
    sigs = [io.IoSignal("E0.1"), io.IoSignal("A4.0", kind="DO"), io.IoSignal("E300.0"), io.IoSignal("E600.0")]
    w.project.signals = sigs
    w._rebuild()
    assert w.chk_hw.isChecked() and w._options()["hw_watch"]
    w.reader_signals = {0: sigs}
    w._start_hw_watch([plc], w.reader_signals, False)
    for _ in range(100):
        if sigs[2].hw:
            break
        wait(30)
    assert [s.hw for s in sigs] == ["", "Steckplatz 5: gestört", "Station 2 (PN 100) ausgefallen", ""]
    assert d.value_text(sigs[2]).startswith("⛔") and sigs[0].hw_where == "Baugruppenträger 0, Steckplatz 4"
    row = w.model.signals.index(sigs[2])
    tip = w.model.data(w.model.index(row, d.COL["address"]), Qt.ItemDataRole.ToolTipRole)
    assert "PN 100, Station 2" in tip and "ausgefallen" in tip
    w._stop_hw_watch()
    assert not any(s.hw or s.hw_where for s in sigs)
    w.dirty = False
    _close(w)


def test_control_table(qt_log, tmp_path, monkeypatch):
    """Steuertabelle gegen den snap7-Server: beobachten, Prozessgröße mit Messbereich, Schreiben nur nach Freigabe
    und Rückfrage, Eintrag im Ereignisprotokoll, Tabellen in der Konfigurationsdatei."""
    import socket
    import struct
    pytest.importorskip("snap7")
    try:
        from snap7.server import Server
        from snap7.type import SrvArea
    except Exception:
        pytest.skip("python-snap7 ohne Python-Server (Version < 3)")
    from snap7.client import Client
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    import plc_common
    import plc_steuertabelle as st
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    mk, db5 = bytearray(16), bytearray(16)
    struct.pack_into(">h", mk, 4, 13824)                                   # 50 % von 27648
    srv = Server()
    srv.register_area(SrvArea.MK, 0, mk)
    srv.register_area(SrvArea.DB, 5, db5)
    srv.start(tcp_port=port)
    orig = Client.connect
    monkeypatch.setattr(Client, "connect", lambda self, ip, rack, slot, tcp_port=102: orig(self, ip, rack, slot, port))
    answers = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: answers.append(self.text()) or QMessageBox.StandardButton.Yes)
    conn = plc_common.default_connection()
    conn["csv_ordner"] = str(tmp_path)
    plc = plc_common.Plc(name="S7", driver="s7", params={"ip": "127.0.0.1", "rack": 0, "slot": 2})
    cfg = str(tmp_path / "k.json")
    plc_common.save_config(conn, [plc_common.Chart()], [], cfg, plcs=[plc])
    w = st.ControlTable(None, cfg, [plc], conn)
    try:
        w.show()
        r0 = w.add_row({"adresse": "MW4", "typ": "INT", "messbereich": "0..100 bar", "steuerwert": "25 bar",
                        "steuern": True})
        r1 = w.add_row({"adresse": "DB5.DBX1.2", "typ": "BOOL", "steuerwert": "1", "steuern": True})
        w.add_row({"adresse": "DB5.DBD4", "typ": "REAL", "steuerwert": "3,5"})          # nicht angehakt
        w.btn_watch.setChecked(True)
        for _ in range(100):
            if "50 bar" in w.table.item(r0, st.C_VALUE).text():
                break
            wait(50)
        assert w.table.item(r0, st.C_VALUE).text() == "50 bar  (13824)"
        assert not w.btn_write.isEnabled()
        w.write_values()                                                     # ohne Freigabe: nichts
        assert not answers
        w.btn_enable.setChecked(True)
        w.write_values()
        assert "MW4 (INT): 50 bar  (13824) → 25 bar (SPS-Wert 6912)" in answers[0]
        for _ in range(100):
            if not w.pending:
                break
            wait(50)
        # Bit: der Server bis python-snap7 3.7 schreibt Bits als ganzes Byte (#1029) – dann 1 statt 0b100
        assert struct.unpack_from(">h", mk, 4)[0] == 6912 and db5[1] in (0b100, 1) and db5[4:8] == bytes(4)
        from plc_events import event_log_path
        log = open(event_log_path(conn), encoding="utf-8-sig").read()
        assert "Steuertabelle: S7 MW4 (INT) := 25 bar (SPS-Wert 6912)" in log
        w.table.item(r1, st.C_SET).setText("ja")                                # ungültig: Warnung, nichts geschrieben
        warned = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a[2]))
        w.write_values()
        assert warned and "BOOL" in warned[0]
        w.btn_watch.setChecked(False)
        w.close()
        saved = plc_common.config_blocks(cfg)["steuertabellen"][0]["zeilen"]
        assert [z["adresse"] for z in saved] == ["MW4", "DB5.DBX1.2", "DB5.DBD4"]
        assert saved[0]["messbereich"] == "0..100 bar" and saved[0]["steuern"] is True
        assert w.table.item(r0, st.C_ON).checkState() == Qt.CheckState.Checked
    finally:
        srv.stop()


def test_iocheck_set_outputs(qt_log, tmp_path, monkeypatch):
    """IO-Check „Ausgänge schreiben“ gegen den snap7-Server: Freigabe, Rückfrage, direkt ins Prozessabbild, Analogwert
    in Prozessgröße, Override-Baustein erzeugen und über den Override-DB schreiben, aufheben, Ereignisprotokoll."""
    import socket
    import struct
    pytest.importorskip("snap7")
    try:
        from snap7.server import Server
        from snap7.type import SrvArea
    except Exception:
        pytest.skip("python-snap7 ohne Python-Server (Version < 3)")
    from snap7.client import Client
    from PySide6.QtWidgets import QMessageBox
    import plc_common
    import plc_iocheck as io
    import plc_iocheck_dialog as d
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    pa, db100 = bytearray(300), bytearray(16)
    srv = Server()
    srv.register_area(SrvArea.PA, 0, pa)
    srv.register_area(SrvArea.DB, 100, db100)
    srv.start(tcp_port=port)
    orig = Client.connect
    monkeypatch.setattr(Client, "connect", lambda self, ip, rack, slot, tcp_port=102: orig(self, ip, rack, slot, port))
    answers = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: answers.append(self.text()) or QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: answers.append(a[2]))
    conn = plc_common.default_connection()
    conn["csv_ordner"] = str(tmp_path)
    plc = plc_common.Plc(name="S7", driver="s7", params={"ip": "127.0.0.1", "rack": 0, "slot": 2})
    cfg = str(tmp_path / "k.json")
    plc_common.save_config(conn, [plc_common.Chart()], [], cfg, plcs=[plc])
    w = d.IoCheckWindow(config_path=cfg)
    try:
        do = io.new_signal("A4.0", symbol="Motor")
        ao = io.new_signal("AW256", symbol="Ventil", range_text="0..100 bar")
        ao.raw_min, ao.raw_max = 0.0, 27648.0
        w.project.signals = [do, ao, io.new_signal("E0.0")]
        w._rebuild()
        w.view.selectAll()
        texts = [a.text() for a in w.table_menu().actions()]
        assert "✋ Ausgang setzen: 1 (1)" in texts
        assert not next(a for a in w.table_menu().actions() if a.text() == "✋ Ausgang setzen: 1 (1)").isEnabled()
        w.write_outputs([do], 1)                                      # ohne Freigabe: Hinweis, nichts geschrieben
        assert "Ausgänge schreiben" in answers.pop()
        w.chk_write.setChecked(True)
        w.write_outputs([do], 1)                                      # ohne Lesen: Hinweis
        assert "Lesen starten" in answers.pop()
        w.start_reading()

        def settle():
            for _ in range(100):
                wait(50)
                if not w.pending_writes:
                    break
            wait(100)
        w.write_outputs([do], 1)
        assert "A4.0  Motor  :=  1" in answers[-1] and "direkt" in answers[-1]
        settle()
        assert pa[4] & 1 and do.forced == "1" and d.value_text(do).startswith("✋")
        w.write_analog(ao, 25)
        assert "25 bar (SPS-Wert 6912)" in answers[-1]
        settle()
        assert struct.unpack_from(">h", pa, 256)[0] == 6912
        # vom Smartphone (Webseite): Rückfrage im Browser, Prüfer = Anmeldename
        b = w.bridge
        assert b.snapshot()["outw"] and b.snapshot()["dyn"][b.signals.index(do)][11] == "1"
        assert b.command(b.version, "out", b.signals.index(do), {"v": 0}, "anna") == ""
        assert b.command(b.version, "out", b.signals.index(ao), {"eng": 150}, "anna") == "range"
        wait(400)
        settle()
        assert pa[4] & 1 == 0 and do.forced == "0"
        # Override-Baustein erzeugen -> Weg „über Override-DB“, Aufbau im Prüfstand
        src = w.make_override_source(str(tmp_path / "ov.scl"), "tia_scl", 100, 100)
        text = open(src, encoding="utf-8").read()
        assert "%A4.0 := \"IO_Override_DB\".Q4_0_VAL;" in text and "Motor" in text
        assert w._out_way() == "override" and w._options()["ausgaenge"]["aufbau"]["S7"] == {
            "db": 100, "adressen": ["A4.0", "AW256"], "name": "IO_Override_DB"}
        w.write_analog(ao, 50)
        assert "über Override-DB" in answers[-1]
        settle()
        assert struct.unpack_from(">h", db100, 2)[0] == 13824 and db100[0] in (0b100, 1)    # Freigabe Bit 0.2
        w.release_outputs([ao])
        settle()
        assert not ao.forced and db100[0] & 0b100 == 0
        from plc_events import event_log_path
        log = open(event_log_path(conn), encoding="utf-8-sig").read()
        assert "IO-Check: Ausgang A4.0 Motor := 1 (direkt)" in log
        assert "IO-Check: Ausgang A4.0 Motor := 0 (direkt)" in log and "anna" in log
        assert "IO-Check: Ausgang AW256 Ventil := 50 bar (SPS-Wert 13824) (Override-DB)" in log
        assert "Override von AW256 Ventil aufgehoben" in log
        dlg = d.OverrideDialog(w, w.plcs, w.out_opts)
        assert dlg.sp_db.value() == 100 and dlg.cb_fmt.currentData() == "tia_scl"
        dlg.close()
        w.stop_reading()
        w.dirty = False
    finally:
        _close(w)
        srv.stop()


def test_iocheck_override_logix(qt_log, tmp_path):
    """IO-Check mit Logix-Steuerung (clx): Override-Dialog bietet L5X/ST, Erzeugen speichert die Routine und den
    Aufbau, Schreibschritte gehen auf die Override-Tags; anderer Treiber -> Hinweis."""
    import plc_common
    import plc_iocheck as io
    import plc_iocheck_dialog as d
    conn = plc_common.default_connection()
    conn["csv_ordner"] = str(tmp_path)
    plcs = [plc_common.Plc(name="L83", driver="clx", params={"ip": "10.0.0.2"}),
            plc_common.Plc(name="MB", driver="modbus", params={"ip": "10.0.0.3"}),
            plc_common.Plc(name="CX", driver="ads", params={"ip": "10.0.0.4"})]
    cfg = str(tmp_path / "k.json")
    plc_common.save_config(conn, [plc_common.Chart()], [], cfg, plcs=plcs)
    w = d.IoCheckWindow(config_path=cfg)
    try:
        do = io.new_signal("Local:2:O.Data.3", symbol="Motor")
        do.kind, do.dtype, do.plc = "DO", "BOOL", "L83"
        ao = io.new_signal("Local:3:O.Ch0Data", symbol="Ventil")
        ao.kind, ao.dtype, ao.plc = "AO", "REAL", "L83"
        mb = io.new_signal("00017", symbol="Lampe")
        mb.kind, mb.dtype, mb.plc = "DO", "BOOL", "MB"
        tc = io.new_signal("GVL_IO.nVentil", symbol="Ventil TwinCAT")
        tc.kind, tc.dtype, tc.plc = "AO", "INT", "CX"
        w.project.signals = [do, ao, mb, tc]
        w._rebuild()
        from PySide6.QtWidgets import QMenu
        menu = QMenu(w)                                   # Rechtsklick in der Matrix: Ausgang setzen
        w.matrix.extra_menu(menu, do)
        acts = {x.text(): x for x in menu.actions()}
        assert "✋ Ausgang setzen: 1 (1)" in acts and not acts["✋ Ausgang setzen: 1 (1)"].isEnabled()
        w.chk_write.setChecked(True)
        menu = QMenu(w)
        w.matrix.extra_menu(menu, do)
        assert {x.text(): x for x in menu.actions()}["✋ Ausgang setzen: 0 (1)"].isEnabled()
        w.chk_write.setChecked(False)
        dlg = d.OverrideDialog(w, w.plcs, w.out_opts)
        assert dlg.cb_fmt.itemData(0) == "logix_l5x" and not dlg.sp_db.isEnabled()
        dlg.cb_plc.setCurrentIndex(1)
        assert dlg.cb_fmt.itemData(0) == "tia_scl" and dlg.sp_db.isEnabled()
        dlg.cb_plc.setCurrentIndex(2)
        assert dlg.cb_fmt.itemData(0) == "tc3_files" and not dlg.sp_db.isEnabled()
        dlg.close()
        path = w.make_override_source(str(tmp_path / "ov.L5X"), "logix_l5x", plc_idx=0)
        text = open(path, encoding="utf-8").read()
        assert 'TargetType="Routine"' in text and "Local:2:O.Data.3 := IO_Override_DO[0].0;" in text
        assert w._options()["ausgaenge"]["aufbau"]["L83"] == {
            "art": "logix", "name": "IO_Override", "adressen": ["Local:2:O.Data.3", "Local:3:O.Ch0Data"]}
        assert w._steps(ao, 40.0) == [("IO_Override_AV[1]", "REAL", 40.0), ("IO_Override_EN[0].1", "BOOL", 1)]
        assert w._release_steps(do) == [("IO_Override_EN[0].0", "BOOL", 0)]
        assert "Override gibt es nur" in w._steps(mb, 1)
        # TwinCAT: TcPOU und TcGVL im gewählten Ordner, Schreiben über GVL_IoOverride
        w.make_override_source(str(tmp_path / "P_IoOverride.TcPOU"), "tc3_files", plc_idx=2)
        pou = open(tmp_path / "P_IoOverride.TcPOU", encoding="utf-8").read()
        assert "GVL_IO.nVentil := LREAL_TO_INT(GVL_IoOverride.aAV[0]);" in pou
        assert "aEn : ARRAY[0..0] OF BOOL;" in open(tmp_path / "GVL_IoOverride.TcGVL", encoding="utf-8").read()
        assert w._steps(tc, 6912) == [("GVL_IoOverride.aAV[0]", "LREAL", 6912.0), ("GVL_IoOverride.aEn[0]", "BOOL", 1)]
        assert w._release_steps(tc) == [("GVL_IoOverride.aEn[0]", "BOOL", 0)]
        w._set_out_opt(weg="direkt")
        assert w._steps(do, 1) == [("Local:2:O.Data.3", "BOOL", 1)]
        w.dirty = False
    finally:
        _close(w)


def test_netpanel_touch(qapp, demo_config):
    """Netzwerk-Panel: Übersicht mit IP und Webserver-QR, feste Adresse per Zifferntastatur, WLAN verbinden."""
    import plc_netpanel
    from test_logic import _FakeNm
    from plc_common import load_config, load_plcs, save_config
    conn, charts, cvars = load_config(demo_config)
    conn.update(web_aktiv=1, web_port=8081)
    save_config(conn, charts, cvars, demo_config, plcs=load_plcs(demo_config))
    fake = _FakeNm()
    w = plc_netpanel.NetPanel(plc_netz_fake(fake), config_path=demo_config, service="", background=False)
    w.resize(800, 480)
    w.show()
    assert "192.168.0.50/24" in w.lbl_info.text() and w.web_url() == "http://192.168.0.50:8081/"
    assert w.qr.matrix
    from plc_common import APP_VERSION
    assert APP_VERSION in w.lbl_version.text()
    w.show_power()                                               # Ausschalten: Seite ist die Rückfrage
    assert w.stack.currentWidget() is w.page_power
    w.power("reboot")
    assert ["systemctl", "reboot"] in fake.calls and not w.btn_poweroff.isEnabled()
    w.show_home()
    w.show_ip("ethernet")
    assert w.stack.currentWidget() is w.page_ip and w.btn_manual.isChecked() and w.ed_addr.text() == "192.168.0.50/24"
    w.ed_addr.clear()
    w.numpad.target = w.ed_addr
    for ch in "10.1.2.3/24":
        w.numpad.type(ch)
    w.ed_gw.setText("10.1.2.1")
    w.ed_dns.setText("")
    w.apply_ip()
    mod = next(c for c in fake.calls if c[:3] == ["nmcli", "connection", "modify"])
    assert "10.1.2.3/24" in mod and "10.1.2.1" in mod
    w.ed_gw.setText("192.168.9.1")                               # Gateway außerhalb des Netzes
    w.apply_ip()
    assert "Gateway" in w.lbl_ip_msg.text()
    w.show_wifi()
    assert w.list_wifi.count() == 3
    w.choose_wifi(w.list_wifi.item(2))
    assert w.chosen_wifi.ssid == "Gast"
    w.keyboard.target = w.ed_pw
    w.keyboard.toggle_shift()
    for ch in "Ab1":
        w.keyboard.type(ch)
    assert w.ed_pw.text() == "Ab1"
    w.connect_wifi()
    conn_call = next(c for c in fake.calls if c[:4] == ["nmcli", "device", "wifi", "connect"])
    assert conn_call[4:7] == ["Gast", "password", "Ab1"]
    assert w.stack.currentWidget() is w.page_home
    w.close()


def test_netpanel_time(qapp, demo_config, monkeypatch):
    """Netzwerk-Panel, Datum und Uhrzeit: von Hand stellen, Zeitzone, Uhrzeit der Steuerung lesen und übernehmen
    (Ortszeit bzw. UTC), automatischer Abgleich."""
    import datetime

    import plc_netpanel
    from test_logic import _FakeNm
    from plc_treiber.s7 import S7Driver
    monkeypatch.setattr(plc_netpanel, "save_settings", lambda data: None)
    plc_dt = datetime.datetime.now().replace(microsecond=0) - datetime.timedelta(hours=1, seconds=30)
    monkeypatch.setattr(S7Driver, "read_clock", lambda self, plc: plc_dt)
    fake = _FakeNm()
    w = plc_netpanel.NetPanel(plc_netz_fake(fake), config_path=demo_config, service="", background=False,
                              settings={})
    w.resize(800, 480)
    w.show()
    w.show_time()
    assert w.stack.currentWidget() is w.page_time and w.btn_ntp.isChecked() and not w.plc_row.isHidden()
    assert "Europe/Berlin" in w.lbl_time_info.text() and w.btn_plc.text() == "SPS 1"
    # von Hand: 29.02. gibt es 2027 nicht
    w.st_year.set_value(2028)
    w.st_month.set_value(2)
    w.st_day.set_value(29)
    w.st_year.step(-1)
    assert w.st_day.value == 28
    w.st_hour.set_value(23)
    w.st_hour.step(1)
    assert w.st_hour.value == 0
    w.st_min.set_value(5)
    fake.calls.clear()
    w.apply_time()
    assert ["timedatectl", "set-time", "2027-02-28 00:05:00"] in fake.calls, fake.calls
    assert not w.btn_ntp.isChecked() and "gestellt" in w.lbl_time_msg.text()
    # Zeitzone
    w.show_timezone()
    assert w.list_tz.count() == 3 and w.list_tz.currentItem().text() == "Europe/Berlin"
    w.list_tz.setCurrentRow(2)
    old_tz = os.environ.get("TZ")
    try:
        w.apply_timezone()
        assert ["timedatectl", "set-timezone", "UTC"] in fake.calls and w.stack.currentWidget() is w.page_time
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        if hasattr(time, "tzset"):                               # nicht unter Windows
            time.tzset()
    # Steuerung lesen und übernehmen
    w.read_plc_clock()
    assert w.plc_time and w.btn_take_plc.isEnabled() and "-363" in w.lbl_time_msg.text(), w.lbl_time_msg.text()
    fake.calls.clear()
    w.take_plc_clock()
    stamp = next(c for c in fake.calls if c[:2] == ["timedatectl", "set-time"])[2]
    assert abs((datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S") - plc_dt).total_seconds()) <= 2
    # Uhr der Steuerung in UTC: wird in Ortszeit umgerechnet
    w.btn_utc.setChecked(True)
    w.toggle_utc()
    assert not w.btn_take_plc.isEnabled()
    expect = plc_dt.replace(tzinfo=datetime.timezone.utc).astimezone().replace(tzinfo=None)
    assert w.plc_local_time(plc_dt) == expect
    # automatisch: NTP nicht synchronisiert -> stellen
    w.btn_auto.setChecked(True)
    w.toggle_auto()
    fake.calls.clear()
    w.auto_sync()
    assert any(c[:2] == ["timedatectl", "set-time"] for c in fake.calls) and "gestellt" in w.lbl_status.text()
    w.close()


def test_netpanel_display_dim(qapp, demo_config, tmp_path, monkeypatch):
    """Netzwerk-Panel: Display nach der eingestellten Zeit abdunkeln, die erste Berührung schaltet nur ein (löst keinen
    Knopf aus); ohne Hintergrundbeleuchtung schwarzes Bild."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    import plc_netpanel
    from test_logic import _FakeNm
    monkeypatch.setattr(plc_netpanel, "save_settings", lambda data: None)
    dev = tmp_path / "backlight" / "10-0045"
    dev.mkdir(parents=True)
    for name, val in (("max_brightness", "255"), ("brightness", "255"), ("bl_power", "0")):
        (dev / name).write_text(val)
    bl = plc_netpanel.Backlight(str(tmp_path / "backlight"))
    assert bl.available and bl.get() == 100
    settings = {"dunkel_min": 2, "hell_prozent": 80, "dunkel_prozent": 10}
    w = plc_netpanel.NetPanel(plc_netz_fake(_FakeNm()), config_path=demo_config, service="", background=False,
                              settings=settings, backlight=bl)
    w.resize(800, 480)
    w.show()
    wait(100)
    assert (dev / "brightness").read_text() == "204" and w.idle.isActive() and w.idle.interval() == 120_000
    w.dim()
    assert w.dimmed and (dev / "brightness").read_text() == "26"
    QTest.mouseClick(w.btn_time, Qt.MouseButton.LeftButton)          # erste Berührung: nur einschalten
    assert not w.dimmed and (dev / "brightness").read_text() == "204" and w.stack.currentWidget() is w.page_home
    QTest.mouseClick(w.btn_display, Qt.MouseButton.LeftButton)       # jetzt wirkt der Knopf
    assert w.stack.currentWidget() is w.page_display and "10-0045" in w.lbl_display_info.text()
    w.st_dim_level.step(-1)
    assert settings["dunkel_prozent"] == 5
    w.st_dim_min.set_value(0)
    assert not w.idle.isActive()                                     # 0 = nie abdunkeln
    w.dim()
    assert (dev / "brightness").read_text() == "13"
    w.st_dim_level.set_value(0)
    w.wake()
    w.dim()
    assert (dev / "bl_power").read_text() == "4"                     # 0 % = Beleuchtung aus
    w.wake()
    assert (dev / "bl_power").read_text() == "0" and w.stack.currentWidget() is w.page_home
    w.close()
    # ohne Hintergrundbeleuchtung: schwarzes Bild
    w2 = plc_netpanel.NetPanel(plc_netz_fake(_FakeNm()), config_path=demo_config, service="", background=False,
                               settings={}, backlight=plc_netpanel.Backlight(str(tmp_path / "keins")))
    w2.resize(800, 480)
    w2.show()
    w2.dim()
    assert w2.black.isVisible()
    QTest.mouseClick(w2.btn_time, Qt.MouseButton.LeftButton)
    assert not w2.black.isVisible() and w2.stack.currentWidget() is w2.page_home
    w2.close()


def test_netpanel_logger_start(qapp, demo_config, tmp_path, monkeypatch):
    """Netzwerk-Panel, Seite Logger: Konfigurationsdateien auflisten, über den Dienst starten (Ergänzung mit
    ExecStart) bzw. ohne Dienst direkt, stoppen."""
    import plc_headless
    import plc_netpanel
    from plc_common import Plc, load_config, save_config
    from test_logic import _FakeNm
    monkeypatch.setattr(plc_netpanel, "save_settings", lambda data: None)
    folder = tmp_path / "PLC Daten"
    folder.mkdir()
    conn, charts, cvars = load_config(demo_config)
    for name, project in (("kessel.json", "Kesselhaus"), ("linie2.json", "Linie 2")):
        conn["projekt"] = project
        save_config(conn, charts, cvars, str(folder / name), plcs=[Plc(name="SPS 1")])
    (folder / "anderes.json").write_text('{"kein": "logger"}')
    run_dir = str(tmp_path / "laufend")
    plc_headless.write_status({"pid": 999999, "projekt": "Alt", "start": 0}, run_dir)
    fake = _FakeNm()
    started = []
    ctl = plc_netpanel.LoggerControl(fake, "plc-datenlogger", dropin_dir=str(tmp_path / "dropin"),
                                     popen=lambda cmd, **kw: started.append(cmd),
                                     program=["/usr/bin/plc-datenlogger"], run_dirs=[run_dir])
    monkeypatch.setattr("time.sleep", lambda s: None)
    w = plc_netpanel.NetPanel(plc_netz_fake(fake), config_path=demo_config, service="", background=False,
                              settings={}, logger_ctl=ctl, config_dirs=[str(folder)])
    w.resize(800, 480)
    w.show()
    w.show_logger()
    names = [w.list_cfg.item(i).text() for i in range(w.list_cfg.count())]
    assert any("kessel.json" in n and "Kesselhaus" in n for n in names) and not any("anderes" in n for n in names)
    assert w.list_cfg.currentItem().toolTip() == demo_config                  # aktuelle Konfiguration markiert
    w.list_cfg.setCurrentRow(next(i for i, n in enumerate(names) if "linie2" in n))
    w.start_logger()
    conf = (tmp_path / "dropin" / "konfig.conf").read_text()
    expect = str(folder / "linie2.json").replace("\\", "\\\\")             # Windows-Testlauf: \ maskiert
    assert f'ExecStart=/usr/bin/plc-datenlogger --headless "{expect}"' in conf, conf
    # systemd: % (Platzhalter), $ (Variablen) und \ maskieren
    assert plc_netpanel._systemd_quote(["/a/Kessel 100% $x\\y.json"]) == '"/a/Kessel 100%% $$x\\\\y.json"'
    assert plc_netpanel._systemd_quote(["/a/b.json"]) == "/a/b.json"
    assert ["systemctl", "restart", "plc-datenlogger"] in fake.calls and ["systemctl", "enable", "plc-datenlogger"] \
        in fake.calls
    assert plc_headless.stop_requested(999999, run_dir)                       # laufender Logger wurde beendet
    assert w.config_path == str(folder / "linie2.json") and "Dienst" in w.lbl_logger_msg.text()
    w.stop_logger()
    assert ["systemctl", "disable", "plc-datenlogger"] in fake.calls
    # ohne Dienst: direkt starten
    monkeypatch.setattr(ctl, "has_service", lambda: False)
    w.list_cfg.setCurrentRow(0)
    w.start_logger()
    assert started and started[-1][-2:] == ["--headless", w.configs[0][0]], started
    assert "Neustart" in w.lbl_logger_msg.text()
    w.close()


def plc_netz_fake(fake):
    import plc_netz
    return plc_netz.Netz(run=fake)


def test_config_window_survives_unreadable_file(qt_log, tmp_path, monkeypatch):
    """Konfigurationsprogramm: ist die zuletzt benutzte Datei keine Konfiguration (z. B. „{}“), startet es leer mit
    Meldung statt abzustürzen; „Neu“ liest gar keine Datei (Forum, Version 3.23.0). Spalten der Variablentabelle
    lassen sich verbreitern, die Breiten werden gemerkt."""
    from PySide6.QtWidgets import QApplication

    import plc_common
    import plc_config
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    bad = tmp_path / "kaputt.json"
    bad.write_text("{}", encoding="utf-8")
    shown = []
    monkeypatch.setattr(plc_config.QMessageBox, "warning", lambda *a, **k: shown.append(a[2]))
    monkeypatch.setattr(plc_config, "last_config_path", lambda: str(bad))
    w = plc_config.ConfigWindow(str(bad))
    QApplication.processEvents()
    assert w.path == "" and shown and "kaputt.json" in shown[0]
    assert bad.read_text(encoding="utf-8") == "{}"           # Datei unverändert
    w.close()
    shown.clear()
    w = plc_config.ConfigWindow(None, new=True)               # „Neu“ im Startbild
    QApplication.processEvents()
    assert w.path == "" and not shown
    # Spalten der Variablentabelle: alle von Hand verbreiterbar, Breiten werden gemerkt
    from PySide6.QtWidgets import QHeaderView
    hh = w.table.horizontalHeader()
    assert all(hh.sectionResizeMode(c) == QHeaderView.ResizeMode.Interactive for c in range(w.table.columnCount()))
    w.table.setColumnWidth(plc_config.C_NAME, 333)
    w.close()
    assert plc_common.load_settings()["konfig_spalten"][plc_config.C_NAME] == 333
    w = plc_config.ConfigWindow(None, new=True)
    assert w.table.columnWidth(plc_config.C_NAME) == 333
    w.close()


def test_config_window(qt_log, demo_config):
    """Konfigurationsprogramm: Variablentabelle und Filter, alle Unterdialoge öffnen, Dialoge für OPC-UA-Server und
    Benachrichtigungen auswerten, Konfiguration speichern.
    """
    import plc_config
    w = plc_config.ConfigWindow(demo_config)
    w.show()
    wait(100)
    assert w.table.rowCount() > 3
    w.ed_filter.setText("Druck")
    wait(50)
    hidden = [w.table.isRowHidden(r) for r in range(w.table.rowCount())]
    assert any(hidden) and not all(hidden)
    w.ed_filter.setText("")
    # Dialoge öffnen (kehren sofort zurück)
    for name in ("show_drivers", "edit_triggers", "edit_web_users", "edit_rec_condition", "open_block_editor",
                 "add_computed", "edit_pid"):
        getattr(w, name)()
    w.edit_plc_params(0)
    w.edit_notify()
    w.edit_opcua_server()
    w.edit_mqtt()
    from plc_mqtt_dialog import MqttDialog
    md = MqttDialog(w, {"aktiv": True, "host": "broker", "ha": True}, "Testanlage")
    assert md.collect()["host"] == "broker" and md.collect()["ha"] and "plc-logger/Testanlage" in md.lbl_topics.text()
    md.ed_host.setText("")
    md.test_connection()                                     # Hinweis statt Absturz
    from plc_opcua_dialog import OpcUaServerDialog
    od = OpcUaServerDialog(w, {"aktiv": True, "port": 4841}, 2)
    assert od.collect()["port"] == 4841 and od.collect()["sicherheit"] == ["none"]
    assert not od.lbl_warn.isHidden()                         # Web-Benutzer, nur „Keine“: Klartext-Hinweis
    od.chk_sec["Basic256Sha256,SignAndEncrypt"].setChecked(True)
    assert od.lbl_warn.isHidden()
    from plc_notify_dialog import NotifyDialog
    nd = NotifyDialog(w, {"aktiv": True, "email": {"aktiv": True}}, "Testanlage")
    assert nd.collect()["email"]["aktiv"] and nd.collect()["aktiv"]
    shown = []
    nd._show_test = shown.append                             # Ergebnis kommt aus dem Hintergrund
    nd.send_test()                                           # Fehlermeldung (kein Server) statt Absturz
    for _ in range(200):
        if shown:
            break
        wait(30)
    assert shown and shown[0][0][0] == "email" and shown[0][0][1]                       # Fehler je Kanal gemeldet
    # Block mit Elementen in einem anderen Diagramm bei gewählter Achse (Fehler in 3.3.0: Auswahl überschrieben)
    from plc_common import Block
    w.blocks.append(Block(name="Ziele", address="DB9.DBD0", count=3, targets={1: (len(w.charts) - 1, 0)}))
    w.prop_key = ("axis", 0, 0)
    w.refresh_tree()
    w.blocks.pop()
    w.refresh_tree()
    w.sp_bar_w.setValue(8)
    w.ed_customer_logo.setText("kunde.png")
    w.web_users, w.web_rights = {"chef": "h1", "gast": "h2"}, {"chef": "schreiben", "gast": "lesen", "alt": "lesen"}
    w._update_web_users()
    assert "chef ✎" in w.lbl_web_users.text() and "gast ✎" not in w.lbl_web_users.text()
    assert w._write(demo_config), qt_log.messages
    doc = json.load(open(demo_config, encoding="utf-8"))
    assert doc["einstellungen"]["projekt"] == "Testanlage"
    assert doc["einstellungen"]["web_rechte"] == {"chef": "schreiben", "gast": "lesen"}
    assert int(doc["einstellungen"]["balken_breite"]) == 8 and doc["einstellungen"]["kundenlogo"] == "kunde.png"
    _close(w)


def test_iocheck_window(qt_log, demo_config, tmp_path, monkeypatch):
    """IO-Check: Liste importieren, Bereiche abtasten, filtern, Werte lesen (Demo), Status setzen, Matrix zeichnen,
    Projekt speichern, Ergebnis/Protokoll exportieren, mobile Ansicht starten und beim Schließen wieder beenden.
    """
    import plc_iocheck_dialog as d
    from PySide6.QtCore import Qt
    csv = tmp_path / "io.csv"
    csv.write_text("Adresse;Symbol;Kommentar;Schrank;Messbereich\nE0.0;B1;Endlage;+S1;\nE0.1;B2;Endlage 2;+S1;\n"
                   "A4.0;Y1;Ventil;+S2;\nEW256;PT1;Druck;+S2;0..10 bar\n", encoding="utf-8")
    w = d.IoCheckWindow(config_path=demo_config, demo=True)
    w.show()
    qt_log.file = str(csv)
    w.import_list()
    assert len(w.all_signals) == 4, qt_log.messages
    w.project.scans = [__import__("plc_iocheck").ScanRange("E0.0", 24)]
    w._rebuild()
    assert len(w.all_signals) == 26
    w.ed_filter.setText("Ventil")
    wait(50)
    assert w.proxy.rowCount() == 1
    w.ed_filter.setText("")
    # Sortieren natürlich (E0.2 vor E0.10) und Spaltenfilter (Rechtsklick auf die Überschrift)
    w.view.sortByColumn(d.COL["address"], Qt.SortOrder.AscendingOrder)
    addrs = [w.proxy.index(r, d.COL["address"]).data() for r in range(w.proxy.rowCount())]
    assert addrs == sorted(addrs, key=__import__("plc_iocheck").natural_key) and addrs[0] == "A4.0"
    menu = w.column_filter_menu(d.COL["comment"])
    menu.edit.setText("endlage")
    menu.apply_filter()
    assert w.proxy.rowCount() == 2 and "▾" in w.proxy.headerData(d.COL["comment"], Qt.Orientation.Horizontal)
    menu = w.column_filter_menu(d.COL["symbol"])
    lst = menu.values
    for i in range(lst.count()):
        lst.item(i).setCheckState(Qt.CheckState.Checked if lst.item(i).text() == "B2" else Qt.CheckState.Unchecked)
    menu.apply_filter()
    assert w.proxy.rowCount() == 1 and "angezeigt" in w.progress.format()
    w.column_filter_menu(d.COL["comment"]).clear_filter()
    assert w.proxy.rowCount() == 1                                   # Symbolfilter gilt noch
    w.proxy.clear_column_filters()
    assert w.proxy.rowCount() == 26
    # Nur angezeigte lesen: Filter auf ein Signal, Lesen läuft nur dafür, Filter weg -> neu gestartet mit allen
    w.chk_visible.setChecked(True)
    w.ed_filter.setText("Ventil")
    wait(50)
    w.start_reading()
    assert sum(len(v) for v in w.reader_signals.values()) == 1
    w.ed_filter.setText("")
    wait(900)
    assert w.readers and sum(len(v) for v in w.reader_signals.values()) == 26
    w.stop_reading()
    w.chk_visible.setChecked(False)
    # Signal von Hand anlegen, Scan-Signal übernehmen, Signal entfernen, Status „wiederholen“, Kontextmenü, Signalton
    io_m = __import__("plc_iocheck")
    new = w.insert_signal(io_m.new_signal("E5.0", "B50", "neu"))
    assert len(w.all_signals) == 27 and new in w.project.signals
    sc = next(s for s in w.all_signals if s.scanned)
    w.adopt_signals([sc])
    assert not sc.scanned and sc in w.project.signals and len(w.all_signals) == 27
    question = d.QMessageBox.question
    d.QMessageBox.question = staticmethod(lambda *a, **k: d.QMessageBox.StandardButton.Yes)
    try:
        w.remove_signals([new])
    finally:
        d.QMessageBox.question = question
    assert len(w.all_signals) == 26 and new not in w.project.signals
    w.set_status([sc], "wiederholen")
    assert sc.status == "wiederholen" and "wiederholen" in w.progress.format()
    w.select_signal(sc)
    assert len([a for a in w.table_menu().actions() if not a.isSeparator()]) == 9
    io_m.set_status(sc, "offen")
    # Zeilennummer: Reihenfolge der Liste, sortierbar; alle markieren und zurücksetzen (mit Rückfrage)
    w.view.sortByColumn(d.COL["nr"], Qt.SortOrder.DescendingOrder)
    assert int(w.proxy.index(0, d.COL["nr"]).data()) == len(w.all_signals)
    w.view.sortByColumn(d.COL["nr"], Qt.SortOrder.AscendingOrder)
    assert int(w.proxy.index(0, d.COL["nr"]).data()) == 1
    w.set_status(w.all_signals[:2], "ok")
    w.view.selectAll()
    assert len(w.selected_signals()) == len(w.all_signals)
    d.QMessageBox.question = staticmethod(lambda *a, **k: d.QMessageBox.StandardButton.No)
    try:
        w.set_selected_status("offen")                          # abgelehnt: nichts geändert
        assert any(s.status != "offen" for s in w.all_signals)
        d.QMessageBox.question = staticmethod(lambda *a, **k: d.QMessageBox.StandardButton.Yes)
        w.set_selected_status("offen")
        assert all(s.status == "offen" and not s.remark for s in w.all_signals)
    finally:
        d.QMessageBox.question = question
    d.play_ok_tone()
    assert w.tracker.only_open and w._options()["only_open"]
    w.chk_only_open.setChecked(False)
    assert not w.tracker.only_open
    w.chk_only_open.setChecked(True)
    w.chk_auto.setChecked(True)
    w.start_reading()
    wait(1500)
    assert any(s.value == s.value for s in w.all_signals), "keine Werte gelesen"
    w.view.selectRow(next(r for r in range(w.proxy.rowCount())    # Analogsignal wählen: Analog-Feld
                          if w.proxy.index(r, d.COL["address"]).data() == "EW256"))
    wait(300)
    assert w.analog.isVisible()
    w.set_status([w.all_signals[0]], "ok")
    w.tabs.setCurrentIndex(1)
    wait(100)
    assert not w.matrix.grab().isNull()                      # Matrix zeichnen
    import plc_common
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    w.act_moved.setChecked(False)                                    # „Was hat sich bewegt?“ ausblenden
    assert not w.side.isVisible() and plc_common.load_settings()["iocheck_bewegt"] is False
    w.act_moved.setChecked(True)
    ew = next(x for x in w.all_signals if x.address == "EW256")      # Rohwert hex in der Liste (Diagnosebits)
    w.analog.cb_raw.setCurrentIndex(w.analog.cb_raw.findData("hex"))
    assert plc_common.load_settings()["iocheck_roh"] == "hex"
    ew.value = 27648.0
    assert d.value_text(ew).endswith("(16#6C00)")
    w.analog.cb_raw.setCurrentIndex(w.analog.cb_raw.findData("dez"))
    w.cb_tone.setCurrentIndex(w.cb_tone.findData("dauer"))     # Dauerton wie ein Durchgangsprüfer
    assert plc_common.load_settings()["iocheck_ton"] == "dauer"
    w.tone.set(True)
    assert w.tone.on
    w.tone.set(False)
    assert not w.tone.on and w.tone.proc is None
    w.cb_tone.setCurrentIndex(w.cb_tone.findData("aus"))
    # Spalten ein-/ausblenden (Haken, gemerkt) und Kurzbericht
    w.show_column("bmk", False)
    assert w.view.isColumnHidden(d.COL["bmk"]) and "bmk" in plc_common.load_settings()["iocheck_spalten_aus"]
    menu = w.fill_columns_menu(d.QMenu(w))
    a = next(x for x in menu.actions() if x.text() == "Ort")
    assert a.isChecked()
    a.setChecked(False)
    assert w.view.isColumnHidden(d.COL["location"])
    w._set_hidden(set())
    assert not w.view.isColumnHidden(d.COL["location"]) and not w.view.isColumnHidden(d.COL["bmk"])
    assert open(w.make_summary(str(tmp_path / "kurz.pdf")), "rb").read(5) == b"%PDF-"
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    cd = d.ColumnsDialog(w, {})
    cd.table.item(cd.fields.index("bmk"), 1).setText("")             # BMK abschalten
    cd._ok()
    assert cd.aliases["bmk"] == [] and cd.aliases["address"]
    io_mod = __import__("plc_iocheck")
    io_mod.save_aliases(cd.aliases)
    w._apply_columns()
    assert w.view.isColumnHidden(d.COL["bmk"]) and not w.view.isColumnHidden(d.COL["symbol"])
    io_mod.save_aliases({})
    w._apply_columns()
    assert not w.view.isColumnHidden(d.COL["bmk"])
    w.edit_scans()
    qt_log.file = str(tmp_path / "pruef")
    assert w.save_project(as_new=True)
    assert os.path.exists(str(tmp_path / "pruef.json"))                  # Kopie der Konfiguration mit Prüfstand
    qt_log.file = str(tmp_path / "ergebnis.xlsx")
    w.export_result()
    assert os.path.exists(qt_log.file)
    qt_log.file = str(tmp_path / "protokoll.pdf")
    w.make_protocol()
    assert os.path.exists(qt_log.file)
    w.show_mobile()                                          # eigener Webserver
    assert w.web is not None
    w.stop_reading()
    w.dirty = False
    _close(w)
    import plc_web
    assert plc_web.io_bridge() is None and not plc_web.RUNNING


def test_about_help_and_dialogs(qt_log, demo_config, tmp_path, monkeypatch):
    """Info-Fenster, Anleitung öffnen, Ereignisanzeige und kleinere Dialoge ohne Absturz."""
    import plc_about
    from plc_events import EventLog
    from plc_event_viewer import EventViewer
    from plc_web_dialog import WebUsersDialog
    dlg = plc_about.AboutDialog()
    dlg.show()
    wait(50)
    dlg.close()
    plc_about.open_manual()
    plc_about.open_help("IO-Check (Inbetriebnahme)")
    log_path = os.path.join(os.path.dirname(demo_config), "ereignisse.csv")
    ev = EventViewer(EventLog(log_path))
    ev.show()
    wait(50)
    ev.close()
    WebUsersDialog(None, {}).show()
    # Schreibrecht je Benutzer: Häkchen in der Liste; ohne Eintrag schreiben, neue Benutzer nur lesen
    from PySide6.QtCore import Qt
    wd = WebUsersDialog(None, {"chef": "h1", "gast": "h2"}, {"gast": "lesen"})
    states = {wd.lst.item(i).text(): wd.lst.item(i).checkState() for i in range(wd.lst.count())}
    assert states == {"chef": Qt.CheckState.Checked, "gast": Qt.CheckState.Unchecked}
    next(wd.lst.item(i) for i in range(wd.lst.count()) if wd.lst.item(i).text() == "chef").setCheckState(
        Qt.CheckState.Unchecked)
    assert wd.rights == {"chef": "lesen", "gast": "lesen"}
    import plc_web_dialog
    monkeypatch.setattr(plc_web_dialog.QInputDialog, "getText", staticmethod(lambda *a, **k: ("neu", True)))
    monkeypatch.setattr(wd, "_set_password", lambda name: wd.users.__setitem__(name, "h3") or True)
    wd.add()
    assert wd.rights["neu"] == "lesen" and wd.lst.count() == 3
    wd.close()
    # Startbild des IO-Checks: Prüfstände und Konfigurationen, Demo-Knopf, kein „Neue Konfiguration“
    import plc_common
    from plc_splash import StartWindow
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    proj = tmp_path / "anlage.iocheck.json"
    __import__("plc_iocheck").IoProject(config=demo_config).save(str(proj))
    plc_common.remember_iocheck(str(proj))
    sw = StartWindow("iocheck", demo_config)
    texts = [sw.list.item(i).text() for i in range(sw.list.count())]
    assert texts[0].startswith("anlage.iocheck.json") and any("test.json" in t for t in texts), texts
    sw.open_selected()
    assert sw.result["path"] == str(proj)
    sw.close()
    # Netzpfad: wird ohne Zugriff aufgeführt (kein Warten auf einen nicht erreichbaren Server); Abbrechen meldet einmal
    net = "//nichtda/freigabe/anlage.json"
    sw = StartWindow("logger", net)
    texts = [sw.list.item(i).text() for i in range(sw.list.count())]
    assert texts[0].startswith("anlage.json") and "Netzlaufwerk" in texts[0], texts
    sw.show()
    got = []
    sw.chosen.connect(lambda: got.append(sw.result))
    sw.cancel()
    assert got == [None]


def test_language_english(qt_log, demo_config):
    """Oberfläche auf Englisch: Fenster bauen sich auf, Texte sind übersetzt."""
    import plc_i18n
    plc_i18n.load("en")
    try:
        import plc_iocheck_dialog as d
        w = d.IoCheckWindow(config_path=demo_config, demo=True)
        assert w.tabs.tabText(0) == "Signal list"
        w.dirty = False
        _close(w)
    finally:
        plc_i18n.load("de")


def test_block_editor_ring(qt_log, monkeypatch):
    """Blockeditor: Spalte Ringpuffer (Formate des Ringpuffers, gesperrt bei Treibern ohne Ringpuffer), Test eines
    Ringpuffers, SPS-Vorlagen öffnen, Übernahme mit OK."""
    from plc_block_dialog import BlockEditor, C_PLC, C_RING, C_START, C_TYPE
    from plc_common import Block, Plc
    from plc_treiber.s7 import S7Driver
    plcs = [Plc(name="S7", driver="s7"), Plc(name="Modbus", driver="modbus")]
    blk = Block(name="Puffer", address="DB100.DBX0.0", dtype="REAL", count=3, ring=100, driver="s7")
    dlg = BlockEditor(None, [blk], [(0, 0)], ["Diagramm 1 › Achse 1"], lambda i: plcs[i], set(),
                      plc_names=[p.name for p in plcs])
    t = dlg.table
    assert t.cellWidget(0, C_RING).value() == 100 and not t.cellWidget(0, C_START).isEnabled()
    types = [t.cellWidget(0, C_TYPE).itemText(i) for i in range(t.cellWidget(0, C_TYPE).count())]
    assert "BOOL" not in types and "REAL" in types
    assert dlg.block_of_row(0).ring == 100
    monkeypatch.setattr(S7Driver, "read_ring_once", lambda self, plc, v: (
        [([0, 1, 2], 100.0, [1.0, 2.0, 3.0]), ([0, 1, 2], 100.05, [1.5, 2.5, 3.5])], {}, {"Puffer": 2}))
    t.selectRow(0)
    dlg.test_block()                                         # liest im Hintergrund: auf die Meldung warten
    for _ in range(100):
        if qt_log.messages and "Zähler" in qt_log.last()[2]:
            break
        wait(30)
    assert "Zähler 2" in qt_log.last()[2] and "50.0 ms" in qt_log.last()[2], qt_log.messages
    dlg.open_templates()
    assert qt_log.opened and "vorlagen" in qt_log.opened[-1]
    dlg.accept_checked()
    assert dlg.result_blocks and dlg.result_blocks[0].ring == 100
    t.cellWidget(0, C_PLC).setCurrentIndex(1)                 # Modbus: keine Ringpuffer
    assert t.cellWidget(0, C_RING).value() == 0 and not t.cellWidget(0, C_RING).isEnabled()
    dlg.close()


def test_record_display_flags(qt_log, demo_config):
    """Aufzeichnen/Anzeigen: Blockeditor (je Element und für alle), Variablentabelle und Baum des
    Konfigurationsprogramms, Logger zeigt nur angezeigte Variablen und speichert nur aufgezeichnete."""
    from PySide6.QtCore import Qt
    from plc_block_dialog import T_DISP, T_REC, BlockEditor
    from plc_common import Block, Plc, load_blocks, load_config, save_config
    plcs = [Plc(name="S7", driver="s7")]
    blk = Block(name="Blk", address="DB2.DBD0", dtype="REAL", count=4, driver="s7", no_record={3})
    dlg = BlockEditor(None, [blk], [(0, 0)], ["Diagramm 1 › Achse 1"], lambda i: plcs[i], set(), plc_names=["S7"])
    dlg.table.selectRow(0)
    top = dlg.tree.topLevelItem(0)
    top.setExpanded(True)
    assert top.childCount() == 4 and top.child(3).checkState(T_REC) == Qt.CheckState.Unchecked
    top.child(1).setCheckState(T_DISP, Qt.CheckState.Unchecked)           # nur aufzeichnen
    top.child(3).setCheckState(T_DISP, Qt.CheckState.Checked)             # anzeigen schaltet aufzeichnen ein
    assert top.child(3).checkState(T_REC) == Qt.CheckState.Checked
    top.child(0).setCheckState(T_REC, Qt.CheckState.Unchecked)            # nicht aufzeichnen: auch nicht anzeigen
    assert top.child(0).checkState(T_DISP) == Qt.CheckState.Unchecked
    b = dlg.block_of_row(0)
    assert b.no_record == {0} and b.no_display == {1}
    dlg.cb_flags.setCurrentIndex(1)                                       # alle: nur aufzeichnen
    dlg.set_all_flags()
    assert dlg.block_of_row(0).no_record == set() and dlg.block_of_row(0).no_display == {0, 1, 2, 3}
    dlg.cb_flags.setCurrentIndex(0)
    dlg.set_all_flags()
    dlg.close()

    # Konfiguration: Block mit Elementen ohne Aufzeichnung/Anzeige, eine Variable ohne Aufzeichnung.
    conn, charts, variables = load_config(demo_config)
    variables[4].record = False                                           # Zähler (in keiner Formel)
    variables[1].display = False                                          # Druck
    names = (variables[4].name, variables[1].name)
    save_config(conn, charts, variables, demo_config, plcs=[Plc(name="SPS 1")],
                blocks=[Block(name="Blk", address="DB2.DBD0", count=3, driver="s7", no_record={1}, no_display={2})])
    import plc_config
    w = plc_config.ConfigWindow(demo_config)
    w.show()
    wait(100)
    assert w.table.item(4, plc_config.C_REC).checkState() == Qt.CheckState.Unchecked
    texts = []
    stack = [w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())]
    while stack:
        it = stack.pop()
        texts.append(it.text(0))
        stack += [it.child(i) for i in range(it.childCount())]
    assert any("nicht aufgezeichnet" in x and x.startswith(names[0]) for x in texts), texts
    assert any("1 nicht aufgezeichnet, 1 nicht angezeigt" in x for x in texts), texts
    w.cb_filter_kind.setCurrentIndex(w.cb_filter_kind.findData("norec"))
    wait(50)
    assert [r for r in range(w.table.rowCount()) if not w.table.isRowHidden(r)] == [4]
    w.cb_filter_kind.setCurrentIndex(0)
    w.table.item(4, plc_config.C_REC).setCheckState(Qt.CheckState.Checked)
    assert w.collect()[4].record and not w.collect()[1].display
    w.table.item(4, plc_config.C_REC).setCheckState(Qt.CheckState.Unchecked)
    assert w._write(demo_config), qt_log.messages
    assert load_blocks(demo_config)[0].no_record == {1}
    assert not load_config(demo_config, alle=True)[2][4].record
    _close(w)

    # Logger: nicht aufgezeichnete Variable fehlt, „nur aufzeichnen“ ohne Kurve, CSV ohne Blk[1].
    import plc_gui
    m = plc_gui.MainWindow(demo_config, demo=True)
    m.show()
    assert names[0] not in [v.name for v in m.vars]
    curves = {m.vars[i].name for i, c in enumerate(m.curves) if c is not None}
    assert names[1] not in curves and "Blk[0]" in curves and not {"Blk[1]", "Blk[2]"} & curves
    m.act_run.setChecked(True)
    wait(800)
    m.act_run.setChecked(False)
    wait(300)
    with open(m.rec.csv_path, encoding="utf-8") as f:
        header = f.readline().strip().split(";")
    assert names[1] in header and "Blk[2]" in header and "Blk[1]" not in header and names[0] not in header
    _close(m)


def test_program_icons(qapp):
    """Jedes Programm bekommt sein eigenes Icon; ein konfiguriertes Icon geht vor."""
    from plc_branding import PROGRAM_ICONS, app_icon
    keys = set()
    for name in PROGRAM_ICONS:
        icon = app_icon(program=name)
        assert not icon.isNull() and {s.width() for s in icon.availableSizes()} >= {16, 32, 256}, name
        keys.add(bytes(icon.pixmap(32, 32).toImage().constBits()))
    assert len(keys) == len(PROGRAM_ICONS)                      # alle verschieden
    import os
    from conftest import ROOT
    custom = app_icon(os.path.join(ROOT, "logo.png"), program="ereignisse")
    assert custom.pixmap(64, 64).toImage() != app_icon(program="ereignisse").pixmap(64, 64).toImage()


def test_headless_dialog(qt_log, demo_config, tmp_path, monkeypatch):
    """Laufende Headless-Logger: anzeigen, beenden anfordern, Meldung nach dem Abmelden; Aufruf im Konfig-Programm."""
    import plc_config
    import plc_headless as hl
    from plc_headless_dialog import C_STATE, HeadlessDialog
    run_dir = str(tmp_path / "laufend")
    monkeypatch.setattr(hl, "RUN_DIR", run_dir)
    hl.write_status({"pid": 4711, "projekt": "Anlage", "config": "/x/anlage.json", "start": 1.0e9,
                     "rechner": "pi", "web": "http://pi:8080/"}, run_dir)
    d = HeadlessDialog(None, run_dir=run_dir)
    assert d.table.rowCount() == 1 and d.selected()["pid"] == 4711 and d.btn_stop.isEnabled()
    assert d.stop_selected(confirm=False)
    assert hl.stop_requested(4711, run_dir)
    assert d.table.item(0, C_STATE).text() == "wird beendet …" and not d.btn_stop.isEnabled()
    hl.remove_status(4711, run_dir)                              # der Logger hat sich abgemeldet
    d.refresh()
    assert d.table.rowCount() == 0 and "wurde beendet" in d.lbl_status.text()
    d.close()
    w = plc_config.ConfigWindow(demo_config)
    w.show_headless()
    assert w.lbl_headless.text() == "keiner läuft"
    hl.write_status({"pid": 4712, "projekt": "B", "start": 1.0e9}, run_dir)
    w.update_headless_label()
    assert w.lbl_headless.text() == "1 laufen"
    w.close()


def test_netscan_dialog_and_take(qt_log, demo_config, monkeypatch):
    """Netzwerksuche: Ergebnisse anzeigen (bekannte Adressen nicht vorgewählt), übernehmen als neue Steuerungen."""
    import plc_config
    import plc_netscan as ns
    from plc_netscan_dialog import NetScanDialog
    found = [ns.suggest(ns.Found(ip="10.1.1.5", ports=[102]), s7={"device": "CPU 315-2 PN/DP", "slot": 2}),
             ns.suggest(ns.Found(ip="10.1.1.6", ports=[502])),
             ns.Found(ip="10.1.1.7", ports=[])]
    d = NetScanDialog(None, known_ips={"10.1.1.6"})
    d.show_results(found)
    assert [f.ip for f in d.checked()] == ["10.1.1.5"]          # 10.1.1.6 schon konfiguriert, 10.1.1.7 ohne Treiber
    d.close()
    w = plc_config.ConfigWindow(demo_config)
    n = w.plc_table.rowCount()

    def fake_exec(self):
        self.result = [found[0], found[1]]
        return 1
    monkeypatch.setattr(NetScanDialog, "exec", fake_exec)
    w.scan_network()
    plcs = w.collect_plcs()
    assert len(plcs) == n + 2
    assert plcs[-2].driver == "s7" and plcs[-2].params["slot"] == 2 and plcs[-2].name == "CPU 315-2 PN/DP"
    assert plcs[-1].driver == "modbus" and plcs[-1].params["ip"] == "10.1.1.6"
    w.close()


def test_logger_client_mode(qt_log, demo_config, tmp_path):
    """Betriebsart Client: Verbindungsdialog, Hauptfenster mit Konfiguration und Werten vom Server (Demo-Aufzeichnung
    hinter dem Webserver), Zeitraum vom Server laden, Ereignisse, Export und zurück zur eigenen Konfiguration."""
    pytest.importorskip("flask")
    import socket

    import plc_gui
    import plc_web
    from plc_client_dialog import ClientDialog
    from plc_common import Plc, default_connection
    from plc_recorder import Recorder
    from plc_recorder import demo_config as demo
    from plc_webauth import hash_password
    conn = default_connection()
    conn.update(csv_ordner=str(tmp_path / "server"), csv_aktiv=0, projekt="Kessel", anordnung="tabs")
    charts, variables = demo()
    rec = Recorder(conn, [Plc(name="SPS Kessel")], charts, variables, demo=True)
    rec.start()
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = plc_web.WebServer(lambda: rec, "127.0.0.1", port, users={"chef": hash_password("pw", 1000)})
    srv.start()
    try:
        wait(1200)
        dlg = ClientDialog(None, f"127.0.0.1:{port}", "chef")
        dlg.ed_pw.setText("falsch")
        dlg.try_connect()                                    # verbindet im Hintergrund: auf das Ergebnis warten
        for _ in range(200):
            if dlg.isEnabled() and dlg.lbl_err.text():
                break
            wait(30)
        assert dlg.connection is None and dlg.lbl_err.text()
        dlg.ed_pw.setText("pw")
        dlg.try_connect()
        for _ in range(200):
            if dlg.connection is not None:
                break
            wait(30)
        assert dlg.connection is not None, dlg.lbl_err.text()
        w = plc_gui.MainWindow(demo_config, client=dlg.connection)
        w.show()
        wait(2500)
        assert w.rec is not None and w.rec.count() > 5 and w.act_run.isChecked()
        assert "Client" in w.windowTitle() and "Kessel" in w.windowTitle()
        assert not w.act_cfg.isEnabled() and not w.act_demo.isEnabled() and w.act_leave.isEnabled()
        assert w.leds and w.leds[0].lbl.text() == "SPS Kessel"
        assert len(w.panels) == len(charts) and w.web is None
        w.show_events()
        assert w.event_log() is w.rec.events
        qt_log.file = str(tmp_path / "export.csv")
        w.export_values()
        # Zeitraum vom Server laden (offline), dann wieder live
        t, _y = rec.snapshot()
        assert w._client_load_range(float(t[0]), float(t[-1]))
        assert w.source == "client" and not w.online and len(w.t) > 5
        w.goto_time(float(t[len(t) // 2]))
        w.act_online.setChecked(True)
        wait(1200)
        assert w.source == "rec" and w.rec.running
        assert not w.connect_client()                         # Dialog (exec ersetzt) abgebrochen
        w.leave_client()
        assert w.client is None and w.source == "none" and w.act_cfg.isEnabled()
        for kind, _title, text in qt_log.messages:
            assert kind != "critical", text
        _close(w)
    finally:
        srv.stop()
        rec.stop()


def test_opcua_browser_dialog_take(qt_log, tmp_path):
    """Auswahldialog OPC UA gegen den eigenen OPC-UA-Server: Ordner aufklappen, Variablen anhaken, übernehmen
    (früher brach „Auswahl übernehmen“ mit einem AttributeError ab)."""
    pytest.importorskip("asyncua")
    import socket

    from PySide6.QtCore import Qt

    from plc_common import Plc, default_connection
    from plc_recorder import Recorder, demo_config
    from plc_treiber.opcua_browser import OpcUaBrowserDialog
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    charts, variables = demo_config()
    conn = default_connection()
    conn.update(csv_ordner=str(tmp_path), csv_aktiv=0,
                opcua_server={"aktiv": True, "host": "127.0.0.1", "port": port, "anonym": True})
    rec = Recorder(conn, [Plc(name="Linie1")], charts, variables, demo=True)
    rec.start()
    try:
        wait(1200)
        plc = Plc(name="Pi", driver="opcua")
        plc.params.update(endpoint=f"opc.tcp://127.0.0.1:{port}/plc-datenlogger/")
        d = OpcUaBrowserDialog(None, plc, {"ns=2;s=Pumpe"}, ["Diagramm 1"])
        root = d.tree.invisibleRootItem()
        top = next(root.child(i) for i in range(root.childCount()) if root.child(i).text(0) == "PLC Datenlogger")
        d.on_expand(top)
        line = next(top.child(i) for i in range(top.childCount()) if top.child(i).text(0) == "Linie1")
        d.on_expand(line)
        items = {line.child(i).text(0): line.child(i) for i in range(line.childCount())}
        assert items["Pumpe"].isDisabled()                      # schon in der Liste
        items["Druck"].setCheckState(0, Qt.CheckState.Checked)
        items["Istwert"].setCheckState(0, Qt.CheckState.Checked)
        d.take()
        assert sorted(a for _n, a, _t in d.result_vars) == ["ns=2;s=Druck", "ns=2;s=Istwert"]
        assert d.result_vars[0][0].startswith("PLC Datenlogger.Linie1.") and d.result_vars[0][2] == "LREAL"
    finally:
        rec.stop()


def test_color_scheme_and_iocheck_selection(qt_log, demo_config, tmp_path):
    """Farbschema hell/dunkel umschalten (Menü, gespeichert); IO-Check: markierte Zeile auf farbigem Status-Hintergrund
    sichtbar (Markierungsfarbe darübergelegt), Status „offen“ im dunklen Schema hell."""
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QApplication, QMenu

    import plc_i18n
    import plc_iocheck as io
    import plc_iocheck_dialog as d
    from plc_common import load_settings
    app = QApplication.instance()
    style, pal = app.style().name(), app.palette()
    try:
        menu = QMenu()
        sub = plc_i18n.fill_scheme_menu(menu)
        acts = {a.text(): a for a in sub.actions()}
        acts["Dunkel"].trigger()
        assert load_settings()["farbschema"] == "dunkel" and plc_i18n.is_dark()
        assert d.status_fg("offen") != d.STATUS_FG["offen"]
        w = d.IoCheckWindow(config_path=demo_config, demo=True)
        w.resize(900, 500)
        w.show()
        sigs = [io.IoSignal(f"E0.{k}", symbol=f"B{k}") for k in range(4)]
        io.set_status(sigs[1], "ok")
        w.all_signals = sigs
        w.model.set_signals(sigs)
        wait(100)
        row = w.proxy.mapFromSource(w.model.index(1, 0)).row()
        rect = w.view.visualRect(w.proxy.index(row, d.COL["symbol"]))
        before = w.view.viewport().grab().toImage().pixelColor(rect.center())
        w.view.selectRow(row)
        wait(100)
        after = w.view.viewport().grab().toImage().pixelColor(rect.center())
        assert before.name() != after.name(), (before.name(), after.name())     # Markierung erkennbar
        # offene Zeile (ohne Statusfarbe): voll in der Markierungsfarbe, auch wenn die Tabelle keinen Fokus hat
        row0 = w.proxy.mapFromSource(w.model.index(0, 0)).row()
        rect0 = w.view.visualRect(w.proxy.index(row0, d.COL["symbol"]))
        w.view.selectRow(row0)
        w.view.clearFocus()
        wait(100)
        got = w.view.viewport().grab().toImage().pixelColor(rect0.center())
        hl = w.view.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight)
        assert abs(got.red() - hl.red()) + abs(got.green() - hl.green()) + abs(got.blue() - hl.blue()) < 40, \
            (got.name(), hl.name())
        w.close()
        acts["Hell"].trigger()
        assert load_settings()["farbschema"] == "hell" and not plc_i18n.is_dark()
        assert app.palette().color(QPalette.ColorRole.Window).lightness() > 128
    finally:
        from plc_common import save_settings
        save_settings(farbschema="system")
        plc_i18n.apply_color_scheme(scheme="system")
        app.setStyle(style)
        app.setPalette(pal)


def test_iocheck_checker_and_protocol_format(qt_log, demo_config, tmp_path, monkeypatch):
    """IO-Check: Prüfer (Name/Kürzel) über den Knopf der Werkzeugleiste ändern und wieder auf den Anmeldenamen
    zurücksetzen; Querformat des Protokolls im Menü des Protokoll-Knopfs, gespeichert."""
    import plc_common
    import plc_iocheck as io
    import plc_iocheck_dialog as d
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    monkeypatch.setenv("USERNAME", "mtaxis")
    w = d.IoCheckWindow(config_path=demo_config, demo=True)
    assert w.act_checker.text().endswith("mtaxis") and not w.act_landscape.isChecked()
    monkeypatch.setattr(d.QInputDialog, "getText", staticmethod(lambda *a, **k: ("  Max Mustermann ", True)))
    w.act_checker.trigger()
    assert io.user_name() == "Max Mustermann" and w.act_checker.text().endswith("Max Mustermann")
    s = io.IoSignal("E0.0")
    io.set_status(s, "ok")
    assert s.checker == "Max Mustermann"
    monkeypatch.setattr(d.QInputDialog, "getText", staticmethod(lambda *a, **k: ("", True)))
    w.edit_checker()
    assert io.user_name() == "mtaxis"
    w.act_landscape.setChecked(True)
    assert plc_common.load_settings()["iocheck_querformat"] is True and io.protocol_landscape()
    assert w.act_protocol.menu() is not None
    w.close()


def test_file_dialogs_remember_folder(qt_log, tmp_path, monkeypatch):
    """Dateidialoge: Vorschlag ohne eigenen Ordner bzw. im Programm-/Datenordner -> zuletzt benutzter Ordner (je
    Dialogtitel, sonst allgemein); ein bewusst vorgegebener Ordner bleibt."""
    import plc_common
    import plc_filedlg as fd
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    a, b, own = tmp_path / "a", tmp_path / "b", tmp_path / "eigen"
    for d in (a, b, own):
        d.mkdir()
    assert fd.start_path("Export", "x.csv") == "x.csv"                       # noch nichts gemerkt
    qt_log.file = str(a / "x.csv")
    assert fd.save_name(None, "Export", "x.csv", "CSV (*.csv)")[0] == qt_log.file
    assert fd.start_path("Export", "y.csv") == os.path.join(str(a), "y.csv")
    assert fd.start_path("Export", os.path.join(plc_common.BASE_DIR, "y.csv")) == os.path.join(str(a), "y.csv")
    assert fd.start_path("Export", str(own / "y.csv")) == str(own / "y.csv")
    assert fd.start_path("Export", os.path.join(plc_common.BASE_DIR, "csv", "y.csv")) == os.path.join(str(a), "y.csv")
    assert fd.start_path("Anderer Dialog", "") == str(a)                       # allgemein zuletzt benutzt
    qt_log.file = str(b / "p.pdf")
    fd.open_name(None, "Öffnen", "", "")
    assert fd.start_path("Export", "z.csv") == os.path.join(str(a), "z.csv")  # je Dialog gemerkt
    assert fd.start_path("Neu", "z.csv") == os.path.join(str(b), "z.csv")
    qt_log.file = ""                                                            # abgebrochen: nichts merken
    fd.save_name(None, "Export", "x.csv")
    assert fd.start_path("Export", "") == str(a)
    qt_log.file = str(own)
    assert fd.directory(None, "Ordner", plc_common.BASE_DIR) == str(own)
    assert fd.start_path("Ordner", "") == str(own)
    fd.remember("Netz", "//server/freigabe/x.csv")       # gemerkt nach dem Dialog (ohne den Server zu prüfen)
    exists = os.path.exists
    monkeypatch.setattr(os.path, "isdir", lambda p: (_ for _ in ()).throw(AssertionError(f"isdir({p})"))
                        if str(p).startswith(("\\\\", "//")) else exists(p))
    assert fd.start_path("Export", "//server/freigabe/x.csv") == "//server/freigabe/x.csv"   # Netzpfad: nicht prüfen
    assert fd.start_path("Netz", "") == os.path.dirname(os.path.abspath("//server/freigabe/x.csv"))


def test_iocheck_edit_texts_and_update_list(qt_log, demo_config, tmp_path, monkeypatch):
    """IO-Check: BMK/Kommentar in der Tabelle ändern (gespeichert); geänderte IO-Liste „aktualisieren“ – Prüfeinträge
    gleicher Adressen bleiben, neue Texte werden übernommen."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox

    import plc_iocheck as io
    import plc_iocheck_dialog as d
    csv = tmp_path / "io.csv"
    csv.write_text("Adresse;Symbol;BMK\nE0.0;B1;-B1\nE0.1;B2;-B2\nE0.2;B3;-B3\n", encoding="utf-8")
    w = d.IoCheckWindow(config_path=demo_config, demo=True)
    qt_log.file = str(csv)
    w.import_list()
    assert [s.bmk for s in w.project.signals] == ["-B1", "-B2", "-B3"]
    qt_log.file = str(tmp_path / "pruef")
    assert w.save_project(as_new=True)
    w.set_status(w.project.signals[:2], "ok")
    sig = w.project.signals[1]
    idx = w.model.index(w.model.signals.index(sig), d.COL["bmk"])
    assert w.model.flags(idx) & Qt.ItemFlag.ItemIsEditable
    assert not w.model.flags(w.model.index(0, d.COL["kind"])) & Qt.ItemFlag.ItemIsEditable
    assert w.model.setData(idx, " -B2.1 ")
    assert io.IoProject.load(w.project.path).signals[1].bmk == "-B2.1"    # sofort gespeichert
    # geänderte Liste: E0.0 neues BMK, E0.2 entfällt, E0.3 neu
    csv.write_text("Adresse;Symbol;BMK\nE0.0;B1;-B10\nE0.1;B2;-B2\nE0.3;B4;-B4\n", encoding="utf-8")
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: next(b for b in self.buttons() if b.text() == d.tr("Liste aktualisieren")))
    qt_log.file = str(csv)
    w.import_list()
    by = {s.address: s for s in w.project.signals}
    assert sorted(by) == ["E0.0", "E0.1", "E0.3"]
    assert by["E0.0"].bmk == "-B10" and by["E0.0"].status == "ok" and by["E0.1"].status == "ok"
    assert by["E0.3"].status == "offen"
    assert any("E0.2" in m[2] for m in qt_log.messages if m[0] == "information")
    # Adresse ändern: offenes Signal E0.3 -> A4.0 (wird Digitalausgang); doppelte Adresse abgelehnt
    s3 = by["E0.3"]
    w.model.setData(w.model.index(w.model.signals.index(s3), d.COL["address"]), "A4.0")
    wait(50)
    assert s3.address == "A4.0" and s3.kind == "DO" and s3 in w.all_signals
    assert io.IoProject.load(w.project.path).signals[-1].address == "A4.0"
    w.model.setData(w.model.index(w.model.signals.index(s3), d.COL["address"]), "%I0.0")
    wait(50)
    assert s3.address == "A4.0" and any(m[0] == "warning" for m in qt_log.messages)
    w.dirty = False
    _close(w)


def test_iocheck_photos(qt_log, demo_config, tmp_path, monkeypatch):
    """IO-Check: Fotos am PC hinzufügen (großes Bild wird verkleinert), Spalte „Fotos“, Foto vom Smartphone über die
    Brücke, Entfernen; Protokoll-Menü „Fotos anhängen“."""
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QMessageBox

    import plc_common
    import plc_iocheck as io
    import plc_iocheck_dialog as d
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    logo = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logo.png")
    big = QImage(3000, 2000, QImage.Format.Format_RGB32)
    big.fill(QColor("#336699"))
    assert big.save(str(tmp_path / "gross.bmp"))
    w = d.IoCheckWindow(config_path=demo_config, demo=True)
    w.project.signals = [io.IoSignal("E0.0", symbol="B1"), io.IoSignal("E0.1")]
    w._rebuild()
    qt_log.file = str(tmp_path / "anlage")
    assert w.save_project(as_new=True)
    folder = io.photo_dir(w.project.path)
    assert w.bridge.photo_dir == folder
    sig = w.project.signals[0]
    dlg = d.PhotoDialog(w, sig, folder)
    qt_log.files = [str(tmp_path / "gross.bmp"), logo]
    dlg.add()
    assert len(sig.photos) == 2 and dlg.changed and dlg.list.count() == 2
    jpg = QImage(os.path.join(folder, sig.photos[0]))
    assert sig.photos[0].endswith(".jpg") and max(jpg.width(), jpg.height()) == d.PhotoDialog.MAX_SIDE
    assert sig.photos[1].endswith(".png")
    row = w.model.signals.index(sig)
    assert w.model.data(w.model.index(row, d.COL["photos"])) == "2"
    # vom Smartphone: Foto über die Brücke, das Fenster speichert es
    assert w.bridge.add_photo(w.bridge.version, row, open(logo, "rb").read(), "tablet1") == ""
    w._web_commands()
    assert len(sig.photos) == 3
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    dlg.fill()
    dlg.list.item(0).setSelected(True)
    first = sig.photos[0]
    dlg.remove_selected()
    assert first not in sig.photos and not os.path.exists(os.path.join(folder, first))
    w.act_photos_pdf.setChecked(False)
    assert plc_common.load_settings()["iocheck_protokoll_fotos"] is False and not io.protocol_photos()
    w.dirty = False
    _close(w)


def test_mqtt_browser_dialog(qt_log):
    """Treiber mqtt: Topics vom Broker mithören, JSON-Zahlen einzeln, abhaken und übernehmen."""
    pytest.importorskip("paho.mqtt.client")
    from PySide6.QtCore import Qt

    from mqtt_broker import Broker
    from plc_common import Plc
    from plc_treiber import get_driver
    from plc_treiber.mqtt_browser import MqttBrowserDialog
    b = Broker()
    try:
        b.publish("halle/temp", "21.5", retain=True)
        b.publish("tele/s1/SENSOR", json.dumps({"AM2301": {"Temperature": 19.5}}), retain=True)
        params = get_driver("mqtt").default_params()
        params.update(host="127.0.0.1", port=b.port)
        dlg = MqttBrowserDialog(None, Plc(name="B", driver="mqtt", params=params), {"halle/temp"}, ["Diagramm 1"])
        dlg.sp_secs.setValue(1)
        dlg.listen()
        for _i in range(60):
            wait(50)
            if len(dlg.items) == 2 and dlg.btn_listen.isEnabled():
                break
        assert set(dlg.items) == {"halle/temp", "tele/s1/SENSOR|AM2301.Temperature"}
        assert dlg.items["halle/temp"].isDisabled()                  # schon vorhanden
        dlg.items["tele/s1/SENSOR|AM2301.Temperature"].setCheckState(0, Qt.CheckState.Checked)
        dlg.take()
        assert dlg.result_vars == [("SENSOR_AM2301_Temperature", "tele/s1/SENSOR|AM2301.Temperature", "REAL")]
    finally:
        b.close()


def test_iocheck_autosave_switch(qt_log, demo_config, tmp_path, monkeypatch):
    """IO-Check: automatisch speichern ein/aus (Einstellung gemerkt); aus -> Datei bleibt bis „Speichern“ unverändert."""
    from PySide6.QtWidgets import QMessageBox

    import plc_common
    import plc_iocheck as io
    import plc_iocheck_dialog as d
    monkeypatch.setattr(plc_common, "SETTINGS_FILE", str(tmp_path / "einstellungen.json"))
    w = d.IoCheckWindow(config_path=demo_config, demo=True)
    assert w.act_autosave.isChecked() and w.act_save.menu() is not None
    w.project.signals = [io.IoSignal("E0.0"), io.IoSignal("E0.1")]
    w._rebuild()
    qt_log.file = str(tmp_path / "pruef")
    assert w.save_project(as_new=True)
    w.set_status(w.project.signals[:1], "ok")
    assert io.IoProject.load(w.project.path).signals[0].status == "ok" and not w.dirty     # an: sofort gesichert
    w.act_autosave.setChecked(False)
    assert plc_common.load_settings()["iocheck_autosave"] is False and not io.autosave_enabled()
    w.set_status(w.project.signals[1:], "ok")
    assert w.dirty and io.IoProject.load(w.project.path).signals[1].status == "offen"   # aus: noch nicht gesichert
    assert w.windowTitle().endswith(" *")
    w.act_autosave.setChecked(True)                                                    # einschalten: gleich sichern
    assert not w.dirty and io.IoProject.load(w.project.path).signals[1].status == "ok"
    w2 = d.IoCheckWindow(plcs=w.plcs, demo=True)                                      # neues Fenster ohne Datei
    assert not w2.project.path
    w2.project.signals = [io.IoSignal("E1.0")]
    w2._rebuild()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    qt_log.file = str(tmp_path / "neu")
    w2.act_autosave.setChecked(False)
    w2.act_autosave.setChecked(True)                                                   # fragt und speichert
    assert w2.project.path == str(tmp_path / "neu.json")                               # neue Konfiguration ...
    assert plc_common.load_plcs(w2.project.path)[0].name == w.plcs[0].name             # ... mit den Steuerungen
    assert io.IoProject.load(w2.project.path).signals[0].address == "E1.0"
    # Fenster mit Konfiguration öffnet deren Prüfstand und speichert hinein; ältere Datei wird übernommen
    w3 = d.IoCheckWindow(config_path=w.project.path, demo=True)
    assert w3.project.path == w.project.path and len(w3.project.signals) == 2
    old = tmp_path / "alt.iocheck.json"
    io.IoProject(signals=[io.IoSignal("A0.0")], config=demo_config).save(str(old))
    w3.open_project(str(old))                                                          # Frage mit „Ja“ beantwortet
    assert w3.project.path == demo_config and w3.project.signals[0].address == "A0.0"
    assert io.IoProject.load(demo_config).signals[0].address == "A0.0" and old.exists()
    # „Speichern unter“ in eine andere vorhandene Konfiguration: deren Steuerungen gelten danach
    other = str(tmp_path / "andere.json")
    plc_common.save_config(plc_common.default_connection(), [plc_common.Chart()], [], other,
                           plcs=[plc_common.Plc(name="Andere", driver="s7", params={"ip": "10.0.0.9"})])
    qt_log.file = other
    assert w3.save_project(as_new=True)
    assert w3.project.path == other and [p.name for p in w3.plcs] == ["Andere"]
    assert io.IoProject.load(other).signals[0].address == "A0.0"
    for win in (w, w2, w3):
        win.dirty = False
        _close(win)


def test_db_load_dialog(qt_log, tmp_path):
    """Lesemodus: mit einer SQLite-Datei verbinden, Variablen auflisten, Werte laden; Schließen während eines laufenden
    Auftrags ruft danach nichts mehr am Dialog auf und schließt die Verbindung."""
    import plc_db
    from plc_db_dialog import DbLoadDialog
    conn = {"db_typ": "sqlite", "db_datei": str(tmp_path / "w.db"), "db_tabelle": "werte", "projekt": "A"}
    w = plc_db.DbWriter(conn, ["Druck", "Temp"], interval_s=0.05)
    w.start()
    now = time.time()
    for k in range(50):
        w.put(now - 50 + k, [k, 2 * k])
    w.stop()

    def idle(dlg):
        for _ in range(300):
            if dlg._job is None:
                return
            wait(30)
        raise AssertionError("Auftrag endet nicht")

    dlg = DbLoadDialog(None, conn, ["Druck"], "A")
    idle(dlg)                                                # verbinden, Projekte
    idle(dlg)                                                # Variablenliste
    assert dlg.tree.topLevelItemCount() == 2 and [s[0] for s in dlg.selected()] == ["Druck"]
    dlg.check("all")
    dlg.quick_range("alles")
    dlg.start_load()
    idle(dlg)
    t, names, cols, label = dlg.result
    assert len(t) == 50 and names == ["Druck", "Temp"] and cols[1][-1] == 98

    dlg = DbLoadDialog(None, conn, ["Druck"], "A")           # sofort schließen, während verbunden wird
    reader = dlg._job["reader"]
    dlg.reject()
    for _ in range(300):
        if dlg._job is None:
            break
        wait(30)
    assert dlg.result is None and reader.con is None


def test_formula_editor(qt_log):
    """Formeleditor: gültige Formel mit Testwerten berechnen, HTML-Zeichen in Fehlern/Namen maskiert, Namen mit { }
    oder Selbstbezug abgelehnt, Übernahme mit OK."""
    from plc_formula_dialog import FormulaEditor
    dlg = FormulaEditor(None, ["Druck", "Temp"], name="Mittel", formula="({Druck} + {Temp}) / 2", taken={"Druck"})
    assert dlg.tbl.rowCount() == 2 and "<b>1</b>" in dlg.lbl_status.text()
    dlg.tbl.item(0, 1).setText("3,5")
    dlg.check()
    assert "<b>2.25</b>" in dlg.lbl_status.text()
    dlg.ed_formula.setPlainText("{a<b} + 1")
    dlg.check()
    assert "&lt;" in dlg.lbl_status.text() and "<b>" not in dlg.lbl_status.text().split("Unbekannte")[-1]
    dlg.ed_formula.setPlainText("{Druck} * 2")
    dlg.ed_name.setText("Wert{1}")
    dlg.accept_checked()
    assert not dlg.result_name and "{" in qt_log.last()[2]
    dlg.ed_name.setText("Doppelt")
    dlg.accept_checked()
    assert dlg.result_name == "Doppelt" and dlg.result_formula == "{Druck} * 2"
    dlg.timer.stop()                       # Prüf-Timer (nach Texteingabe gestartet) nicht über das Testende laufen lassen
    dlg.deleteLater()                      # ohne Elternfenster: jetzt löschen, nicht erst beim Beenden des Interpreters
    wait(50)


def test_log_files_for_names_like_recorder(tmp_path, monkeypatch):
    """„Im Diagramm zeigen“ sucht CSV-/ZIP-Dateien unter dem Namen, den der Recorder vergibt (Leerzeichen, Klammern,
    Zusatz _1 bei gleicher Sekunde) – im CSV-Ordner und im Archiv."""
    import types
    from datetime import datetime
    import plc_gui
    from plc_recorder import csv_base
    conn = {"csv_name": "Anlage 1 [Halle]", "archiv_ordner": str(tmp_path / "archiv")}
    base = csv_base(conn)
    csv_dir = tmp_path / "csv [x]"
    csv_dir.mkdir()
    (csv_dir / f"{base}_20261119_100000.csv").write_text("x")
    (csv_dir / f"{base}_20261119_100000_1.csv").write_text("x")
    arch = tmp_path / "archiv" / base / "2026" / "11" / "18"
    arch.mkdir(parents=True)
    (arch / f"{base}_20261118_080000.zip").write_bytes(b"")
    fake = types.SimpleNamespace(conn=conn, csv_dir=lambda: str(csv_dir))
    t = datetime(2026, 11, 19, 10, 30).timestamp()
    found = plc_gui.MainWindow._log_files_for(fake, t, t + 60)
    assert [os.path.basename(p) for p in found] == [f"{base}_20261119_100000_1.csv"]
    found = plc_gui.MainWindow._log_files_for(fake, datetime(2026, 11, 18, 9).timestamp(),
                                               datetime(2026, 11, 19, 10, 30).timestamp())
    assert len(found) == 3


def test_color_scheme_back_to_system(qapp):
    """„Dunkel“ (ggf. über Fusion mit eigener Palette) und zurück auf „Wie das System“: wieder der ursprüngliche Stil
    und nicht mehr dunkel."""
    import plc_i18n
    style, pal = qapp.style().name(), qapp.palette()
    dark_before = plc_i18n.is_dark()
    plc_i18n._orig_style = None
    try:
        plc_i18n.apply_color_scheme(qapp, "dunkel")
        assert plc_i18n.is_dark()
        plc_i18n.apply_color_scheme(qapp, "system")
        assert qapp.style().name().lower() == style.lower() and plc_i18n.is_dark() == dark_before
    finally:
        qapp.setStyle(style)
        qapp.setPalette(pal)


def test_iocheck_texts_escaped_in_rich_text(qapp):
    """IO-Check: Kommentare mit < und & (z. B. „Druck < 5 bar“) erscheinen im Tooltip vollständig (maskiert)."""
    from PySide6.QtCore import Qt
    import plc_iocheck as io
    from plc_iocheck_dialog import SignalModel
    m = SignalModel()
    m.set_signals([io.IoSignal("E0.0", symbol="<M1>", comment="Druck <a 5 bar & mehr")])
    tip = m.data(m.index(0, 3), Qt.ItemDataRole.ToolTipRole)
    assert "&lt;M1&gt;" in tip and "Druck &lt;a 5 bar &amp; mehr" in tip
