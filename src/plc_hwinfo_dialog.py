# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Dialog „Hardware und Busteilnehmer“: Aufbau einer S7-300/400 aus der CPU und PROFINET-Geräte im Netz (DCP).

Reiter **Hardware (CPU)**: IP, Rack und Steckplatz der CPU, **Lesen** – ein Baum mit CPU, zentralen Baugruppenträgern,
DP-Mastersystemen und PROFINET-IO-Systemen, je Station Zustand (OK, gestört, ausgefallen, deaktiviert) und Baugruppen
mit Steckplatz und Adresse (``plc_hwinfo.read_hw``). Reiter **PROFINET-Teilnehmer (DCP)**: Gerätename, IP und MAC
aller PROFINET-Geräte im Segment (``plc_hwinfo.dcp_scan``). Beides läuft in einem eigenen Thread; das Ergebnis lässt
sich als Text kopieren oder speichern.
"""
import threading

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

import plc_filedlg
import plc_hwinfo
from plc_i18n import tr

OK_COLOR, BAD_COLOR, WARN_COLOR, OFF_COLOR = "#1b7f3b", "#c62828", "#b26a00", "#777777"
DCP_COLS = [tr("Gerätename"), tr("IP-Adresse"), tr("MAC-Adresse"), tr("Gerätefamilie"), tr("Subnetzmaske")]


class HwInfoDialog(QDialog):
    """Hardware-Aufbau einer S7-300/400 und PROFINET-Teilnehmer anzeigen."""

    def __init__(self, parent=None, ip="", rack=0, slot=2, reader=None, dcp=None):
        """``ip``/``rack``/``slot``: Vorgabe für die CPU; ``reader(ip, rack, slot, progress, cancel)`` und
        ``dcp(local_ip, timeout)`` ersetzen in Tests das Lesen."""
        super().__init__(parent)
        self.setWindowTitle(tr("Hardware und Busteilnehmer"))
        self.resize(900, 620)
        self.reader = reader or plc_hwinfo.read_hw_ip
        self.dcp = dcp or plc_hwinfo.dcp_scan
        self.hw = None
        self.devices = []
        self._thread = None
        self._state = {}
        self._cancel = False

        # ---- Reiter Hardware
        self.ed_ip = QLineEdit(ip)
        self.ed_ip.setPlaceholderText("192.168.0.1")
        self.sp_rack = QSpinBox()
        self.sp_rack.setRange(0, 7)
        self.sp_rack.setValue(int(rack))
        self.sp_slot = QSpinBox()
        self.sp_slot.setRange(0, 31)
        self.sp_slot.setValue(int(slot))
        self.sp_slot.setToolTip(tr("Steckplatz der CPU: S7-300 meist 2, S7-400 meist 3"))
        self.btn_read = QPushButton(tr("Lesen"))
        self.btn_read.clicked.connect(self.read_or_stop)
        top = QHBoxLayout()
        for w in (QLabel(tr("CPU-Adresse:")), self.ed_ip, QLabel(tr("Rack:")), self.sp_rack, QLabel(tr("Steckplatz:")),
                  self.sp_slot, self.btn_read):
            top.addWidget(w)
        top.setStretch(1, 1)
        info = QLabel(tr("Liest aus einer S7-300/400 die zentralen Baugruppenträger, die DP-Mastersysteme und "
                         "PROFINET-IO-Systeme mit dem Zustand jeder Station und ihren Baugruppen (Systemzustandslisten). "
                         "S7-1200/1500 liefern diese Listen nicht."))
        info.setWordWrap(True)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Aufbau"), tr("Adresse"), tr("Zustand")])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.lbl_hw = QLabel("")
        page_hw = QWidget()
        lay = QVBoxLayout(page_hw)
        lay.addWidget(info)
        lay.addLayout(top)
        lay.addWidget(self.tree, 1)
        lay.addWidget(self.lbl_hw)

        # ---- Reiter DCP
        import plc_netscan
        self.ed_local = QLineEdit(plc_netscan.local_ipv4())
        self.ed_local.setToolTip(tr("IP-Adresse der eigenen Netzwerkschnittstelle, über die gesucht wird"))
        self.sp_dcp = QSpinBox()
        self.sp_dcp.setRange(1, 30)
        self.sp_dcp.setValue(3)
        self.sp_dcp.setSuffix(" s")
        self.btn_dcp = QPushButton(tr("Suchen"))
        self.btn_dcp.clicked.connect(self.scan_dcp)
        row = QHBoxLayout()
        for w in (QLabel(tr("Eigene Schnittstelle:")), self.ed_local, QLabel(tr("Wartezeit:")), self.sp_dcp,
                  self.btn_dcp):
            row.addWidget(w)
        row.setStretch(1, 1)
        info2 = QLabel(tr("Sucht alle PROFINET-Geräte im eigenen Netzsegment (DCP) – auch solche, deren IP-Adresse "
                          "nicht ins eigene Netz passt. Windows braucht dafür Npcap, Linux Administratorrechte."))
        info2.setWordWrap(True)
        self.table = QTableWidget(0, len(DCP_COLS))
        self.table.setHorizontalHeaderLabels(DCP_COLS)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemDoubleClicked.connect(self._take_ip)
        self.table.setToolTip(tr("Doppelklick: Adresse für „Hardware (CPU)“ übernehmen"))
        self.lbl_dcp = QLabel("")
        page_dcp = QWidget()
        lay2 = QVBoxLayout(page_dcp)
        lay2.addWidget(info2)
        lay2.addLayout(row)
        lay2.addWidget(self.table, 1)
        lay2.addWidget(self.lbl_dcp)

        self.tabs = QTabWidget()
        self.tabs.addTab(page_hw, tr("Hardware (CPU)"))
        self.tabs.addTab(page_dcp, tr("PROFINET-Teilnehmer (DCP)"))
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.btn_copy = box.addButton(tr("Als Text kopieren"), QDialogButtonBox.ButtonRole.ActionRole)
        self.btn_save = box.addButton(tr("Speichern …"), QDialogButtonBox.ButtonRole.ActionRole)
        self.btn_copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.text()))
        self.btn_save.clicked.connect(self.save)
        box.rejected.connect(self.reject)
        main = QVBoxLayout(self)
        main.addWidget(self.tabs, 1)
        main.addWidget(box)
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._poll)
        self._update_buttons()

    # ---------------------------------------------------------------- Hintergrund
    def _busy(self):
        return self._thread is not None and self._thread.is_alive()

    def _run(self, kind, fn):
        """``fn()`` im Thread ausführen; Ergebnis bzw. Fehler in ``self._state``."""
        self._cancel = False
        self._state = {"kind": kind}

        def work():
            try:
                self._state["result"] = fn()
            except Exception as e:
                self._state["error"] = str(e) or type(e).__name__
        self._thread = threading.Thread(target=work, name="hw-" + kind, daemon=True)
        self._thread.start()
        self.timer.start()
        self._update_buttons()

    def read_or_stop(self):
        """Hardware lesen bzw. laufendes Lesen abbrechen."""
        if self._busy():
            self._cancel = True
            return
        ip = self.ed_ip.text().strip()
        if not ip:
            self.lbl_hw.setText(tr("Bitte die IP-Adresse der CPU angeben."))
            return
        rack, slot = self.sp_rack.value(), self.sp_slot.value()
        self.tree.clear()
        self.lbl_hw.setText(tr("Verbinde mit {0} …").format(ip))
        self._run("hw", lambda: self.reader(ip, rack, slot, lambda t: self._state.update(progress=t),
                                            lambda: self._cancel))

    def scan_dcp(self):
        """PROFINET-Geräte suchen."""
        if self._busy():
            return
        local, timeout = self.ed_local.text().strip(), float(self.sp_dcp.value())
        self.table.setRowCount(0)
        self.lbl_dcp.setText(tr("Suche PROFINET-Geräte …"))
        self._run("dcp", lambda: self.dcp(local, timeout))

    def _poll(self):
        """Fortschritt anzeigen; nach dem Ende das Ergebnis eintragen."""
        st = self._state
        if self._busy():
            if st.get("progress"):
                self.lbl_hw.setText(st["progress"])
            return
        self.timer.stop()
        self._update_buttons()
        lbl = self.lbl_hw if st.get("kind") == "hw" else self.lbl_dcp
        if "error" in st:
            lbl.setText(tr("Fehler: {0}").format(st["error"]))
            return
        if st.get("kind") == "hw":
            self.show_hw(st.get("result"), cancelled=self._cancel)
        else:
            self.show_dcp(st.get("result") or [])

    def _update_buttons(self):
        busy = self._busy()
        self.btn_read.setText(tr("Abbrechen") if busy and self._state.get("kind") == "hw" else tr("Lesen"))
        self.btn_dcp.setEnabled(not busy)
        self.btn_copy.setEnabled(bool(self.hw or self.devices))
        self.btn_save.setEnabled(bool(self.hw or self.devices))

    # ---------------------------------------------------------------- Anzeige
    @staticmethod
    def _color(item, text, ok, off=False, warn=False):
        """Zustandsspalte einfärben."""
        item.setText(2, text)
        item.setForeground(2, QBrush(QColor(OFF_COLOR if off else OK_COLOR if ok else WARN_COLOR if warn
                                            else BAD_COLOR)))

    def _modules(self, parent, modules):
        for m in modules:
            slot = f"{m.slot}.{m.subslot}" if m.subslot else str(m.slot)
            what = {"CPU": "CPU", "PS": tr("Stromversorgung")}.get(m.kind, tr("Baugruppe"))
            it = QTreeWidgetItem([tr("Steckplatz {0}: {1}").format(slot, what), m.address_text(), ""])
            self._color(it, m.status_text(), m.ok, off=m.deactivated)
            parent.addChild(it)

    def show_hw(self, hw, cancelled=False):
        """Ergebnis von ``read_hw`` als Baum anzeigen."""
        self.hw = hw
        self.tree.clear()
        if hw is None:
            return
        cpu = hw.cpu
        title = " ".join(x for x in (cpu.get("module") or cpu.get("name", "") or "CPU", cpu.get("order", ""),
                                     cpu.get("version", "")) if x)
        root = QTreeWidgetItem([title, "", cpu.get("station", "")])
        self.tree.addTopLevelItem(root)
        for r in hw.racks:
            it = QTreeWidgetItem([tr("Baugruppenträger {0}").format(r.number), "", ""])
            bad = sum(not m.ok and not m.deactivated for m in r.modules)
            self._color(it, tr("OK") if not bad else tr("{0} gestört").format(bad), not bad)
            root.addChild(it)
            self._modules(it, r.modules)
            it.setExpanded(True)
        for s in hw.systems:
            it = QTreeWidgetItem([s.title(), "", ""])
            bad = sum(not st.ok and not st.deactivated for st in s.stations)
            self._color(it, tr("{0} Stationen, alle OK").format(len(s.stations)) if not bad
                        else tr("{0} von {1} Stationen gestört/ausgefallen").format(bad, len(s.stations)), not bad)
            root.addChild(it)
            for st in s.stations:
                si = QTreeWidgetItem([tr("Station {0}").format(st.number), "", ""])
                self._color(si, st.status_text(), st.ok, off=st.deactivated,
                            warn=st.present and not st.ok and not st.deactivated)
                it.addChild(si)
                self._modules(si, st.modules)
                si.setExpanded(not st.ok and not st.deactivated)
            it.setExpanded(True)
        root.setExpanded(True)
        failed = hw.failed()
        text = tr("Abgebrochen.") if cancelled else (
            tr("{0} Station(en) gestört oder ausgefallen.").format(len(failed)) if failed else tr("Alles in Ordnung."))
        self.lbl_hw.setText(" ".join([text] + hw.notes))
        self._update_buttons()

    def show_dcp(self, devices):
        """DCP-Ergebnis in die Tabelle schreiben."""
        self.devices = list(devices)
        t = self.table
        t.setRowCount(len(self.devices))
        for r, d in enumerate(self.devices):
            for c, v in enumerate((d.name, d.ip, d.mac, d.family, d.netmask)):
                item = QTableWidgetItem(v)
                item.setData(Qt.ItemDataRole.UserRole, d.ip)
                t.setItem(r, c, item)
        t.resizeColumnsToContents()
        t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.lbl_dcp.setText(tr("{0} PROFINET-Gerät(e) gefunden.").format(len(self.devices)))
        self._update_buttons()

    def _take_ip(self, item):
        """Doppelklick in der DCP-Liste: Adresse in den Reiter „Hardware (CPU)“ übernehmen."""
        ip = item.data(Qt.ItemDataRole.UserRole)
        if ip:
            self.ed_ip.setText(ip)
            self.tabs.setCurrentIndex(0)

    # ---------------------------------------------------------------- Ausgabe
    def text(self):
        """Hardware-Aufbau und DCP-Liste als Text."""
        return plc_hwinfo.as_text(self.hw or plc_hwinfo.HwInfo(), self.devices)

    def save(self):
        """Als Textdatei speichern."""
        path, _f = plc_filedlg.save_name(self, tr("Speichern"), "hardware.txt", tr("Textdatei (*.txt)"))
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.text())
        except OSError as e:
            self.lbl_hw.setText(tr("Fehler: {0}").format(e))

    def reject(self):
        """Schließen: laufendes Lesen abbrechen."""
        self._cancel = True
        super().reject()
