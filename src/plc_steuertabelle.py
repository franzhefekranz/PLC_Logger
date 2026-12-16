# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Steuertabelle: Variablen beobachten und Werte in die Steuerung schreiben (wie die Beobachtungs- und Steuertabelle
im TIA Portal).

* Zeilen frei eintragen: Steuerung, Adresse (z. B. ``MW10``, ``DB5.DBX2.1``, ``A4.0``), Typ, Messbereich, Kommentar,
  Steuerwert und Haken *Steuern*. Mit Messbereich (``0..100 bar``, Rohwert 0…27648, oder ``0..100 bar = 0..16384``)
  werden Beobachtungs- und Steuerwert in der Prozessgröße angegeben; geschrieben wird der umgerechnete SPS-Wert. Mehrere benannte Tabellen; gespeichert in der Konfigurationsdatei (Abschnitt ``steuertabellen``).
* **Beobachten**: liest die Zeilen zyklisch (eigene Verbindung je Steuerung, alle Treiber).
* **Schreiben freigeben** (rot) und **Steuerwerte schreiben**: schreibt die angehakten Zeilen mit Steuerwert – nach
  einer Rückfrage mit der Liste „Adresse: bisher → neu“. Jeder Schreibvorgang steht im Ereignisprotokoll (Benutzer,
  Steuerung, Adresse, alter und neuer Wert). Schreiben können nur Treiber mit ``can_write`` (``s7``, ``tia``, ``clx`` und ``ads``).

Hinweis: Ausgänge (A/Q) und Eingänge im Prozessabbild überschreibt das SPS-Programm im nächsten Zyklus, sofern es sie
selbst beschreibt – wie beim „Steuern“ im TIA Portal; Forcen ist das nicht.
"""
import math
import queue
import threading

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QBrush, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from plc_common import Variable
from plc_i18n import tr

C_PLC, C_ADDR, C_TYPE, C_RANGE, C_COMMENT, C_VALUE, C_SET, C_ON = range(8)
HEADERS = [tr("Steuerung"), tr("Adresse"), tr("Typ"), tr("Messbereich"), tr("Kommentar"), tr("Beobachtungswert"),
           tr("Steuerwert"), tr("Steuern")]
WATCH_MS = 500
WRITE_ON_STYLE = "QPushButton:checked { background: #c62828; color: white; font-weight: bold; }"


class _Worker(threading.Thread):
    """Verbindung zu EINER Steuerung: beobachtet (``watch``) die Zeilen und führt Schreibaufträge aus.

    Meldungen an ``out``: ("values", Steuerung, {Zeilen-ID: (Wert, Fehler)}), ("written", Zeilen-ID, Fehler oder ""),
    ("state", Steuerung, Text)."""

    def __init__(self, plc, items, watch, out, interval_s=WATCH_MS / 1000):
        """``items``: [(Zeilen-ID, Adresse, Typ)]."""
        super().__init__(name="steuertabelle-" + plc.name, daemon=True)
        self.plc, self.items, self.watch, self.out = plc, list(items), watch, out
        self.interval_s = interval_s
        self.jobs = queue.Queue()
        self.stop_evt = threading.Event()

    def stop(self):
        self.stop_evt.set()
        self.jobs.put(None)

    def run(self):
        from plc_treiber import get_driver
        try:
            drv = get_driver(self.plc.driver)
            variables = [Variable(name=f"st{rid}", address=drv.normalize_address(a, t) if a else a, dtype=t)
                         for rid, a, t in self.items]
            reader = drv.create_reader(self.plc, variables)
        except Exception as e:
            self.out.put(("state", self.plc.name, tr("Treiber {0}: {1}").format(self.plc.driver, e)))
            self._fail_jobs(str(e))
            return
        connected = False
        try:
            while not self.stop_evt.is_set():
                if not connected:
                    try:
                        reader.connect()
                        connected = True
                        self.out.put(("state", self.plc.name, ""))
                    except Exception as e:
                        self.out.put(("state", self.plc.name, tr("Verbindung fehlgeschlagen: {0}").format(e)))
                        if not self.watch:
                            self._fail_jobs(str(e))
                            return
                        self.stop_evt.wait(2.0)
                        continue
                try:
                    self._do_jobs(reader)
                    if self.watch:
                        values = reader.read()
                        res = {}
                        for (rid, _a, _t), v, var in zip(self.items, values, variables):
                            res[rid] = (v, reader.errors.get(var.address, ""))
                        self.out.put(("values", self.plc.name, res))
                except ConnectionError as e:
                    connected = False
                    _close(reader)
                    self.out.put(("state", self.plc.name, tr("Verbindung unterbrochen: {0}").format(e)))
                    continue
                except Exception as e:
                    self.out.put(("state", self.plc.name, str(e)))
                if not self.watch and self.jobs.empty():
                    return
                try:                          # warten – ein neuer Schreibauftrag weckt sofort
                    job = self.jobs.get(timeout=self.interval_s)
                    if job is not None:
                        self.jobs.put(job)
                except queue.Empty:
                    pass
        finally:
            _close(reader)

    def _do_jobs(self, reader):
        """Wartende Schreibaufträge ausführen."""
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            if job is None:
                continue
            rid, address, dtype, value = job
            try:
                reader.write(address, dtype, value)
                self.out.put(("written", rid, ""))
            except ConnectionError:
                self.jobs.put(job)            # nach dem Neuverbinden erneut
                raise
            except Exception as e:
                self.out.put(("written", rid, str(e) or type(e).__name__))

    def _fail_jobs(self, text):
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            if job is not None:
                self.out.put(("written", job[0], text))


def _close(reader):
    try:
        reader.close()
    except Exception:
        pass


def value_text(v, dtype):
    """Beobachtungswert als Text (BOOL 0/1, ganze Zahlen ohne Nachkommastellen)."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "–"
    if dtype == "BOOL":
        return "1" if v else "0"
    if dtype in ("REAL", "LREAL"):
        return f"{v:.6g}"
    return str(int(v))


class ControlTable(QWidget):
    """Fenster „Steuertabelle“."""

    def __init__(self, parent=None, config_path="", plcs=(), conn=None):
        """``plcs``: Steuerungen der Konfiguration; ``conn``: Einstellungen (Pfad des Ereignisprotokolls)."""
        super().__init__(parent, Qt.WindowType.Window)
        self.setWindowTitle(tr("Steuertabelle"))
        self.resize(980, 520)
        self.config_path = config_path or ""
        self.plcs = [p for p in plcs if getattr(p, "active", True)] or list(plcs)
        self.conn = conn or {}
        self.out = queue.Queue()
        self.workers = {}             # Steuerung -> _Worker (Beobachten)
        self.pending = {}             # Zeilen-ID -> (Steuerung, Adresse, Typ, alter Wert, neuer Wert)
        self._rid = 0
        self.tables = self._load_tables()
        self.current = 0

        self.cb_table = QComboBox()
        self.cb_table.setToolTip(tr("Steuertabelle wählen"))
        self.btn_new = QPushButton(tr("+ Tabelle"))
        self.btn_new.clicked.connect(self.new_table)
        self.btn_del_table = QPushButton(tr("Tabelle löschen"))
        self.btn_del_table.clicked.connect(self.delete_table)
        self.btn_add = QPushButton(tr("+ Zeile"))
        self.btn_add.clicked.connect(lambda: self.add_row())
        self.btn_rm = QPushButton(tr("Zeile entfernen"))
        self.btn_rm.clicked.connect(self.remove_rows)
        self.btn_watch = QPushButton(tr("Beobachten"))
        self.btn_watch.setCheckable(True)
        self.btn_watch.setToolTip(tr("Alle Zeilen zyklisch lesen (eigene Verbindung je Steuerung)"))
        self.btn_watch.toggled.connect(self.set_watch)
        self.btn_enable = QPushButton(tr("Schreiben freigeben"))
        self.btn_enable.setCheckable(True)
        self.btn_enable.setStyleSheet(WRITE_ON_STYLE)
        self.btn_enable.setToolTip(tr("Erst nach der Freigabe lassen sich Werte in die Steuerung schreiben"))
        self.btn_enable.toggled.connect(self._enable_changed)
        self.btn_write = QPushButton(tr("Steuerwerte schreiben"))
        self.btn_write.setToolTip(tr("Angehakte Zeilen mit Steuerwert in die Steuerung schreiben (mit Rückfrage)"))
        self.btn_write.clicked.connect(self.write_values)
        top = QHBoxLayout()
        for w in (QLabel(tr("Tabelle:")), self.cb_table, self.btn_new, self.btn_del_table, self.btn_add, self.btn_rm):
            top.addWidget(w)
        top.addStretch(1)
        for w in (self.btn_watch, self.btn_enable, self.btn_write):
            top.addWidget(w)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(C_COMMENT, QHeaderView.ResizeMode.Stretch)
        for c, w in ((C_PLC, 130), (C_ADDR, 140), (C_TYPE, 90), (C_RANGE, 150), (C_VALUE, 160), (C_SET, 110),
                     (C_ON, 60)):
            self.table.setColumnWidth(c, w)
        self.table.itemChanged.connect(self._item_changed)
        QShortcut(QKeySequence.StandardKey.Delete, self.table, activated=self.remove_rows)
        self.lbl = QLabel("")
        self.lbl.setWordWrap(True)
        hint = QLabel(tr("Ausgänge und Eingänge im Prozessabbild überschreibt das SPS-Programm im nächsten Zyklus, "
                         "wenn es sie selbst beschreibt (Steuern, nicht Forcen)."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #777;")
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.lbl)
        lay.addWidget(hint)
        self.timer = QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._poll)
        self.timer.start()
        self._fill_table_combo()
        self.cb_table.currentIndexChanged.connect(self._switch_table)
        self._show_table()
        self._enable_changed(False)

    # ---------------------------------------------------------------- Tabellen
    def _load_tables(self):
        """Tabellen aus der Konfiguration (Abschnitt „steuertabellen“) -> [{"name", "zeilen"}]."""
        from plc_common import config_blocks
        raw = config_blocks(self.config_path).get("steuertabellen") if self.config_path else None
        out = [t for t in (raw or []) if isinstance(t, dict) and isinstance(t.get("zeilen", []), list)]
        return out or [{"name": tr("Steuertabelle 1"), "zeilen": []}]

    def save_tables(self):
        """Tabellen in die Konfigurationsdatei schreiben (nur bei einer Änderung; Fehler sind unkritisch)."""
        self._store_current()
        if not self.config_path:
            return False
        from plc_common import write_config_block
        try:
            return write_config_block(self.config_path, "steuertabellen", self.tables)
        except (OSError, ValueError) as e:
            self.lbl.setText(tr("Speichern fehlgeschlagen: {0}").format(e))
            return False

    def _fill_table_combo(self):
        self.cb_table.blockSignals(True)
        self.cb_table.clear()
        self.cb_table.addItems([str(t.get("name", "")) for t in self.tables])
        self.cb_table.setCurrentIndex(self.current)
        self.cb_table.blockSignals(False)
        self.btn_del_table.setEnabled(len(self.tables) > 1)

    def _switch_table(self, idx):
        if idx < 0 or idx == self.current:
            return
        self._store_current()
        self.current = idx
        self._show_table()
        self._restart_watch()

    def new_table(self):
        name, ok = QInputDialog.getText(self, tr("Steuertabelle"), tr("Name der neuen Tabelle:"),
                                        text=tr("Steuertabelle {0}").format(len(self.tables) + 1))
        if not ok or not name.strip():
            return
        self._store_current()
        self.tables.append({"name": name.strip(), "zeilen": []})
        self.current = len(self.tables) - 1
        self._fill_table_combo()
        self._show_table()
        self._restart_watch()

    def delete_table(self):
        if len(self.tables) <= 1:
            return
        if QMessageBox.question(self, tr("Steuertabelle"), tr("Tabelle „{0}“ löschen?").format(
                self.tables[self.current].get("name", ""))) != QMessageBox.StandardButton.Yes:
            return
        del self.tables[self.current]
        self.current = max(0, self.current - 1)
        self._fill_table_combo()
        self._show_table()
        self._restart_watch()

    def _store_current(self):
        """Zeilen der Anzeige in die aktuelle Tabelle übernehmen."""
        if 0 <= self.current < len(self.tables):
            self.tables[self.current]["zeilen"] = self.rows()

    def rows(self):
        """Zeilen der Anzeige -> [{"steuerung", "adresse", "typ", "kommentar", "steuerwert", "steuern"}]."""
        out = []
        for r in range(self.table.rowCount()):
            out.append({"steuerung": self._plc_name(r), "adresse": self._text(r, C_ADDR), "typ": self._dtype(r),
                        "messbereich": self._text(r, C_RANGE), "kommentar": self._text(r, C_COMMENT),
                        "steuerwert": self._text(r, C_SET),
                        "steuern": self.table.item(r, C_ON).checkState() == Qt.CheckState.Checked})
        return out

    def _show_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.blockSignals(False)
        for z in self.tables[self.current].get("zeilen", []):
            self.add_row(z)

    # ---------------------------------------------------------------- Zeilen
    def _text(self, r, c):
        it = self.table.item(r, c)
        return it.text().strip() if it is not None else ""

    def _plc_name(self, r):
        w = self.table.cellWidget(r, C_PLC)
        return w.currentText() if w is not None else ""

    def _dtype(self, r):
        w = self.table.cellWidget(r, C_TYPE)
        return w.currentText() if w is not None else ""

    def _plc(self, name):
        return next((p for p in self.plcs if p.name == name), self.plcs[0] if self.plcs else None)

    def _types(self, plc):
        from plc_treiber import get_driver
        try:
            return list(get_driver(plc.driver).types) if plc is not None else ["BOOL"]
        except Exception:
            return ["BOOL", "INT", "DINT", "REAL"]

    def add_row(self, z=None):
        """Zeile anfügen (``z``: gespeicherte Zeile; ohne: leer, Steuerung wie die letzte Zeile)."""
        z = z or {}
        t = self.table
        r = t.rowCount()
        self.table.blockSignals(True)
        t.insertRow(r)
        self._rid += 1
        cb = QComboBox()
        cb.addItems([p.name for p in self.plcs])
        name = z.get("steuerung") or (self._plc_name(r - 1) if r else "")
        if name in [p.name for p in self.plcs]:
            cb.setCurrentText(name)
        t.setCellWidget(r, C_PLC, cb)
        addr = QTableWidgetItem(str(z.get("adresse", "")))
        addr.setData(Qt.ItemDataRole.UserRole, self._rid)
        t.setItem(r, C_ADDR, addr)
        tcb = QComboBox()
        self._fill_types(tcb, self._plc(cb.currentText()), str(z.get("typ", "")))
        t.setCellWidget(r, C_TYPE, tcb)
        cb.currentTextChanged.connect(lambda name, w=tcb: (self._fill_types(w, self._plc(name), w.currentText()),
                                                           self._restart_watch()))
        tcb.currentTextChanged.connect(lambda _t: self._restart_watch())
        rng = QTableWidgetItem(str(z.get("messbereich", "")))
        rng.setToolTip(tr("Prozessgröße statt Rohwert: z. B. „0..100 bar“ (SPS-Wert 0…27648) oder „0..100 bar = "
                          "0..16384“; leer = Rohwert"))
        t.setItem(r, C_RANGE, rng)
        t.setItem(r, C_COMMENT, QTableWidgetItem(str(z.get("kommentar", ""))))
        val = QTableWidgetItem("–")
        val.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        t.setItem(r, C_VALUE, val)
        t.setItem(r, C_SET, QTableWidgetItem(str(z.get("steuerwert", ""))))
        on = QTableWidgetItem("")
        on.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
        on.setCheckState(Qt.CheckState.Checked if z.get("steuern") else Qt.CheckState.Unchecked)
        t.setItem(r, C_ON, on)
        self.table.blockSignals(False)
        return r

    def _fill_types(self, combo, plc, current):
        types = self._types(plc)
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(types)
        if not current:
            from plc_iocheck import guess_kind_dtype
            try:
                current = guess_kind_dtype(self._text(self._row_of(combo), C_ADDR))[1]
            except Exception:
                current = ""
        combo.setCurrentText(current if current in types else types[0])
        combo.blockSignals(False)

    def _row_of(self, widget):
        for r in range(self.table.rowCount()):
            if widget in (self.table.cellWidget(r, C_TYPE), self.table.cellWidget(r, C_PLC)):
                return r
        return -1

    def remove_rows(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)
        if rows:
            self._restart_watch()

    def _item_changed(self, item):
        """Adresse geändert: Typ aus der Schreibweise vorschlagen (MW -> WORD …), Beobachten neu starten."""
        if item.column() != C_ADDR:
            return
        r = item.row()
        combo = self.table.cellWidget(r, C_TYPE)
        if combo is not None:
            from plc_iocheck import guess_kind_dtype
            try:
                guess = guess_kind_dtype(item.text())[1]
            except Exception:
                guess = ""
            addr = item.text().strip().upper()
            explicit = any(addr.startswith(p) for p in ("MB", "MW", "MD", "EB", "EW", "ED", "AB", "AW", "AD")) \
                or ".DBB" in addr or ".DBW" in addr or ".DBD" in addr or ".DBX" in addr
            if guess and explicit and guess in [combo.itemText(k) for k in range(combo.count())]:
                combo.setCurrentText(guess)
        self._restart_watch()

    def _row_id(self, r):
        it = self.table.item(r, C_ADDR)
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _row_by_id(self, rid):
        for r in range(self.table.rowCount()):
            if self._row_id(r) == rid:
                return r
        return -1

    # ---------------------------------------------------------------- Beobachten
    def _items_by_plc(self):
        out = {}
        for r in range(self.table.rowCount()):
            addr = self._text(r, C_ADDR)
            if addr:
                out.setdefault(self._plc_name(r), []).append((self._row_id(r), addr, self._dtype(r)))
        return out

    def set_watch(self, on):
        self._stop_workers()
        if on:
            for name, items in self._items_by_plc().items():
                plc = self._plc(name)
                if plc is None:
                    continue
                w = _Worker(plc, items, True, self.out)
                self.workers[plc.name] = w
                w.start()
        else:
            for r in range(self.table.rowCount()):
                self.table.item(r, C_VALUE).setText("–")

    def _restart_watch(self):
        if self.btn_watch.isChecked():
            self.set_watch(True)

    def _stop_workers(self):
        for w in self.workers.values():
            w.stop()
        self.workers = {}

    def _poll(self):
        """Meldungen der Verbindungen übernehmen."""
        states = []
        while True:
            try:
                msg = self.out.get_nowait()
            except queue.Empty:
                break
            if msg[0] == "values":
                for rid, (v, err) in msg[2].items():
                    r = self._row_by_id(rid)
                    if r < 0:
                        continue
                    it = self.table.item(r, C_VALUE)
                    it.setText(("⚠ " + err) if err else self._display(r, v))
                    it.setForeground(QBrush(QColor("#c62828" if err else "#000000")))
                    it.setData(Qt.ItemDataRole.UserRole, None if err else v)
            elif msg[0] == "written":
                self._written(msg[1], msg[2])
            elif msg[0] == "state" and msg[2]:
                states.append(f"{msg[1]}: {msg[2]}")
        if states:
            self.lbl.setText("  ".join(states))

    # ---------------------------------------------------------------- Schreiben
    def _scaling(self, r, dtype):
        """Messbereich der Zeile (siehe plc_iocheck.parse_scaling) oder None; ungültig: ValueError."""
        from plc_iocheck import parse_scaling
        text = self._text(r, C_RANGE)
        if not text or dtype == "BOOL":
            return None
        sc = parse_scaling(text)
        if sc is None:
            raise ValueError(tr("Messbereich „{0}“ nicht verständlich (z. B. 0..100 bar)").format(text))
        return sc

    def _display(self, r, v):
        """Beobachtungswert: mit Messbereich als Prozessgröße und Rohwert in Klammern."""
        dtype = self._dtype(r)
        try:
            sc = self._scaling(r, dtype)
        except ValueError:
            sc = None
        if sc is None or v is None or (isinstance(v, float) and math.isnan(v)):
            return value_text(v, dtype)
        e_lo, e_hi, unit, r_lo, r_hi = sc
        eng = e_lo + (v - r_lo) * (e_hi - e_lo) / ((r_hi - r_lo) or 1)
        return f"{eng:.4g}{' ' + unit if unit else ''}  ({value_text(v, dtype)})"

    def _target(self, r, dtype):
        """Steuerwert der Zeile -> (SPS-Wert, Anzeige). Mit Messbereich ist die Eingabe die Prozessgröße (Einheit darf
        dabeistehen) und wird in den Rohwert umgerechnet."""
        from plc_iocheck import unscale_range
        from plc_treiber.base import parse_write_value
        text = self._text(r, C_SET)
        sc = self._scaling(r, dtype)
        if sc is None:
            value = parse_write_value(text, dtype)
            return value, value_text(value, dtype)
        e_lo, e_hi, unit, r_lo, r_hi = sc
        num = text[:-len(unit)].strip() if unit and text.endswith(unit) else text
        try:
            eng = float(num.replace(",", "."))
        except ValueError:
            raise ValueError(tr("„{0}“ ist keine Zahl.").format(text)) from None
        raw = unscale_range(eng, r_lo, r_hi, e_lo, e_hi)
        value = parse_write_value(str(raw), dtype)
        return value, f"{eng:g}{' ' + unit if unit else ''} ({tr('SPS-Wert')} {raw})"

    def _enable_changed(self, on):
        self.btn_write.setEnabled(on)
        self.table.setStyleSheet("QTableWidget { border: 2px solid #c62828; }" if on else "")

    def write_values(self):
        """Angehakte Zeilen mit Steuerwert schreiben: prüfen, Rückfrage mit „bisher → neu“, dann über die Verbindung
        der Steuerung (beobachtet: dieselbe, sonst eine kurze eigene)."""
        if not self.btn_enable.isChecked():
            return
        from plc_treiber import get_driver
        jobs, problems = [], []
        for r in range(self.table.rowCount()):
            if self.table.item(r, C_ON).checkState() != Qt.CheckState.Checked or not self._text(r, C_SET):
                continue
            addr, dtype, plc = self._text(r, C_ADDR), self._dtype(r), self._plc(self._plc_name(r))
            if plc is None or not addr:
                continue
            try:
                drv = get_driver(plc.driver)
                if not getattr(drv, "can_write", False):
                    raise ValueError(tr("Treiber {0} kann (noch) nicht schreiben").format(plc.driver))
                drv.check_address(drv.normalize_address(addr, dtype), dtype)
                value, shown = self._target(r, dtype)
            except Exception as e:
                problems.append(f"{addr}: {e}")
                continue
            old = self.table.item(r, C_VALUE).text()
            jobs.append((self._row_id(r), plc, drv.normalize_address(addr, dtype), dtype, old, value, shown))
        if problems:
            QMessageBox.warning(self, tr("Steuerwerte schreiben"), "\n".join(problems))
            return
        if not jobs:
            self.lbl.setText(tr("Keine angehakte Zeile mit Steuerwert."))
            return
        lines = [f"{plc.name}: {addr} ({dtype}): {old} → {shown}" for _rid, plc, addr, dtype, old, _v, shown in jobs]
        box = QMessageBox(QMessageBox.Icon.Warning, tr("Steuerwerte schreiben"),
                          tr("Diese Werte in die Steuerung schreiben?") + "\n\n" + "\n".join(lines),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        by_plc = {}
        for job in jobs:
            by_plc.setdefault(job[1].name, []).append(job)
        for name, items in by_plc.items():
            worker = self.workers.get(name)
            if worker is None or not worker.is_alive():
                worker = _Worker(items[0][1], [], False, self.out)
                for rid, _plc, addr, dtype, _old, value, _s in items:
                    worker.jobs.put((rid, addr, dtype, value))
                worker.start()
            else:
                for rid, _plc, addr, dtype, _old, value, _s in items:
                    worker.jobs.put((rid, addr, dtype, value))
            for rid, plc, addr, dtype, old, _value, shown in items:
                self.pending[rid] = (plc.name, addr, dtype, old, shown)
        self.lbl.setText(tr("Schreibe {0} Wert(e) …").format(len(jobs)))

    def _written(self, rid, error):
        """Ergebnis eines Schreibauftrags: anzeigen und im Ereignisprotokoll festhalten."""
        info = self.pending.pop(rid, None)
        if info is None:
            return
        plc, addr, dtype, old, shown = info
        if error:
            self.lbl.setText(tr("{0}: {1} nicht geschrieben – {2}").format(plc, addr, error))
            return
        self.lbl.setText(tr("{0}: {1} := {2} geschrieben").format(plc, addr, shown))
        self._log(tr("Steuertabelle: {0} {1} ({2}) := {3} (vorher {4})").format(plc, addr, dtype, shown, old))

    def _log(self, text):
        """Eintrag im Ereignisprotokoll (Benutzer: Prüfer bzw. angemeldeter Benutzer)."""
        try:
            from plc_events import EventLog, event_log_path
            from plc_iocheck import user_name
            EventLog(event_log_path(self.conn)).note(text, user=user_name())
        except Exception as e:
            self.lbl.setText(self.lbl.text() + "  " + tr("(Ereignisprotokoll: {0})").format(e))

    # ---------------------------------------------------------------- Schließen
    def closeEvent(self, event):
        self._stop_workers()
        self.save_tables()
        super().closeEvent(event)


def open_control_table(parent, config_path, plcs, conn=None):
    """Steuertabelle öffnen (ein Fenster je Elternfenster; ein offenes wird nach vorn geholt)."""
    win = getattr(parent, "_control_table", None)
    if win is None or not win.isVisible():
        win = ControlTable(parent, config_path, plcs, conn)
        if parent is not None:
            parent._control_table = win
    win.show()
    win.raise_()
    win.activateWindow()
    return win


