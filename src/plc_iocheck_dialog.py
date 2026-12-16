# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""IO-Check (Inbetriebnahme): Fenster mit Signalliste, Matrix (E/A als LEDs) und „Was hat sich bewegt?“.

Aufruf aus dem Logger (Analyse › IO-Check …) oder eigenständig:  plc_logger.py --iocheck [Konfiguration | *.iocheck.json]
Die Logik (Import, Prüfstatus, Auswertung, Lesen) steht in plc_iocheck.py.
"""
import math
import os
import queue
import time
from html import escape

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSize, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QFont, QKeySequence, QPainter, QPalette, QPen
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
                               QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
                               QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableView, QTableWidget,
                               QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidgetItem, QTabWidget,
                               QToolBar, QToolButton, QVBoxLayout, QWidget)

import plc_iocheck as io
from plc_common import Plc, load_plcs
from plc_i18n import N_, is_dark, tr
import plc_filedlg

# Farben: Zeilen/Zellen je Prüfstatus, LEDs
STATUS_BG = {"ok": "#c8e6c9", "fehler": "#ffcdd2", "uebersprungen": "#e0e0e0", "wiederholen": "#ffe0b2"}
STATUS_FG = {"ok": "#1b5e20", "fehler": "#b71c1c", "uebersprungen": "#616161", "offen": "#455a64",
             "wiederholen": "#e65100"}
STATUS_MARK = {"ok": "✓", "fehler": "✗", "uebersprungen": "–", "offen": "", "wiederholen": "↻"}
LED_ON_IN, LED_ON_OUT, LED_OFF, LED_NONE = "#2ecc71", "#f5a623", "#9aa3ad", "#e5484d"
FLASH_S = 1.5                     # so lange wird ein Wechsel hervorgehoben
EDITABLE = ("address", "symbol", "comment", "bmk", "group", "location", "remark")   # in der Tabelle änderbar (Doppelklick)

COLS = [("nr", N_("Nr.")), ("status", "Status"), ("value", "Wert"), ("address", "Adresse"), ("symbol", "Symbol"),
        ("comment", "Kommentar"), ("bmk", "BMK"), ("group", "Gruppe"), ("location", N_("Ort")), ("kind", "Typ"),
        ("plc", "Steuerung"),
        ("checked_at", "Geprüft am"), ("checker", "Prüfer"), ("photos", "Fotos"), ("remark", "Bemerkung")]
COL = {k: i for i, (k, _t) in enumerate(COLS)}


TONE_MODES = {"aus": N_("aus"), "wechsel": N_("bei richtigem Wechsel"),
              "dauer": N_("Dauerton bei 1 (wie Durchgangsprüfer)")}
_TONE_FILES = {}


def _tone_player():
    """Abspielprogramm für WAV-Dateien (Linux: paplay/pw-play/aplay, macOS: afplay) oder None."""
    import shutil
    import sys
    return next((p for p in (["afplay"] if sys.platform == "darwin" else ["paplay", "pw-play", "aplay"])
                 if shutil.which(p)), None)


def _tone_file(kind):
    """WAV-Datei des Tons erzeugen (einmal je Programmlauf): „ok“ = Zweiklang 880/1320 Hz, ausklingend;
    „dauer“ = 1600 Hz, 10 s (wird beim Wechsel auf 0 abgebrochen bzw. bei Windows endlos wiederholt)."""
    if kind in _TONE_FILES:
        return _TONE_FILES[kind]
    import struct
    import tempfile
    import wave
    rate, data = 22050, bytearray()
    if kind == "ok":
        for f in (880, 1320):                       # zwei Töne à 110 ms, ausklingend
            n = int(rate * 0.11)
            for i in range(n):
                data += struct.pack("<h", int(9000 * (1 - i / n) * math.sin(2 * math.pi * f * i / rate)))
    else:
        f, n = 1600, rate * 10                      # ganze Schwingungen je Sekunde: nahtlos wiederholbar
        for i in range(n):
            data += struct.pack("<h", int(7000 * math.sin(2 * math.pi * f * i / rate)))
    path = os.path.join(tempfile.gettempdir(), f"plc_iocheck_ton_{kind}.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(data))
    _TONE_FILES[kind] = path
    return path


def play_ok_tone():
    """Kurzer Zweiklang (Signal richtig geschaltet): Windows über winsound, Linux/macOS als WAV-Datei über
    paplay/pw-play/aplay bzw. afplay; ohne Abspielprogramm der Systemton. Blockiert nicht."""
    import subprocess
    import sys
    import threading
    if sys.platform == "win32":
        import winsound

        def _play():
            """Zweiklang über den Lautsprecher (blockiert, daher im Hintergrund)."""
            try:
                for f in (880, 1320):
                    winsound.Beep(f, 110)
            except RuntimeError:                    # kein Lautsprecher/Soundtreiber
                pass
        threading.Thread(target=_play, daemon=True).start()
        return
    player = _tone_player()
    if player is None:
        QApplication.beep()
        return
    args = [player] + (["-q"] if player == "aplay" else []) + [_tone_file("ok")]
    try:
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        QApplication.beep()


class ContinuousTone:
    """Dauerton wie ein Durchgangsprüfer: ``set(True)`` startet ihn (läuft schon: nichts), ``set(False)`` beendet ihn.
    Windows: WAV in Schleife über winsound (asynchron); Linux/macOS: 10-s-WAV über das Abspielprogramm, wird bei
    Bedarf neu gestartet und beim Ausschalten abgebrochen. Ohne Abspielprogramm: kurze Systemtöne."""

    def __init__(self):
        """Ton aus."""
        self.on = False
        self.proc = None

    def set(self, on):
        """Ton ein- oder ausschalten (bei jedem Messzyklus aufgerufen)."""
        import subprocess
        import sys
        if not on:
            if self.on:
                self.stop()
            return
        if sys.platform == "win32":
            if not self.on:
                import winsound
                try:
                    winsound.PlaySound(_tone_file("dauer"), winsound.SND_FILENAME | winsound.SND_ASYNC
                                       | winsound.SND_LOOP | winsound.SND_NODEFAULT)
                except RuntimeError:
                    pass
            self.on = True
            return
        self.on = True
        if self.proc is not None and self.proc.poll() is None:
            return                                      # läuft noch
        player = _tone_player()
        if player is None:
            QApplication.beep()
            return
        try:
            self.proc = subprocess.Popen([player] + (["-q"] if player == "aplay" else []) + [_tone_file("dauer")],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.proc = None

    def stop(self):
        """Ton sofort beenden."""
        import sys
        self.on = False
        if sys.platform == "win32":
            try:
                import winsound
                winsound.PlaySound(None, 0)
            except Exception:
                pass
        if self.proc is not None:
            try:
                self.proc.terminate()
            except OSError:
                pass
            self.proc = None


def hidden_columns():
    """In der Signalliste ausgeblendete Spalten (persönliche Einstellung ``iocheck_spalten_aus``)."""
    try:
        from plc_common import load_settings
        return {str(k) for k in load_settings().get("iocheck_spalten_aus", []) if str(k) in COL}
    except Exception:
        return set()


def status_fg(status):
    """Schriftfarbe der Statusspalte; „offen“ (ohne Hintergrundfarbe) im dunklen Farbschema hell."""
    if status == "offen" and is_dark():
        return "#b0bec5"
    return STATUS_FG[status]


class SelectionDelegate(QStyledItemDelegate):
    """Markierte Zeile deutlich erkennbar, auch ohne Fokus: Viele Stile (z. B. Windows 11) zeichnen die Markierung nur
    blass und nicht über eine eigene Hintergrundfarbe. Deshalb zeichnet der Delegate sie selbst – offene Zeilen voll in
    der Markierungsfarbe mit Markierungs-Schriftfarbe, farbige Status-Zeilen mit kräftiger Überlagerung; dazu oben und
    unten eine Linie."""

    def paint(self, painter, option, index):
        """Unmarkierte Zellen wie üblich; markierte selbst zeichnen (Füllung, Linien), dann den Inhalt ohne die
        Stil-Markierung."""
        if not option.state & QStyle.StateFlag.State_Selected:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        pal = option.palette
        hl = QColor(pal.color(QPalette.ColorGroup.Active, QPalette.ColorRole.Highlight))
        r = option.rect
        has_bg = index.data(Qt.ItemDataRole.BackgroundRole) is not None
        painter.save()
        if has_bg:                                        # Statusfarbe sichtbar lassen, Markierung darüber
            painter.fillRect(r, opt.backgroundBrush)
            fill = QColor(hl)
            fill.setAlpha(130)
            painter.fillRect(r, fill)
        else:
            painter.fillRect(r, hl)
            text = pal.color(QPalette.ColorGroup.Active, QPalette.ColorRole.HighlightedText)
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                opt.palette.setColor(group, QPalette.ColorRole.Text, text)
        painter.setPen(QPen(hl.darker(140), 2))
        painter.drawLine(r.left(), r.top() + 1, r.right(), r.top() + 1)
        painter.drawLine(r.left(), r.bottom(), r.right(), r.bottom())
        painter.restore()
        opt.state &= ~QStyle.StateFlag.State_Selected     # Stil zeichnet keine eigene (blasse) Markierung
        opt.state &= ~QStyle.StateFlag.State_HasFocus
        opt.backgroundBrush = QBrush()
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)


RAW_MODE = ["dez"]         # Anzeige des Rohwerts in der Signalliste: dez, hex oder bin (Einstellung iocheck_roh)


def value_text(sig) -> str:
    """Wert eines Signals für Tabelle und Tooltip: digital 0/1, analog skaliert mit Einheit und Rohwert (dezimal, hex
    oder binär, siehe RAW_MODE); Lesefehler mit ⚠.
    """
    if getattr(sig, "hw", ""):
        return "⛔ " + sig.hw
    if sig.error and math.isnan(sig.value):
        return "⚠ " + sig.error
    mark = "✋ " if getattr(sig, "forced", "") else ""     # vom IO-Check gesetzter Ausgang
    if math.isnan(sig.value):
        return mark + "–"
    if sig.binary:
        return mark + ("1" if sig.value else "0")
    eng = io.scale(sig, sig.value)
    unit = f" {sig.unit}" if sig.unit else ""
    return f"{mark}{eng:.4g}{unit}  ({io.raw_text(sig, sig.value, RAW_MODE[0])})"


# ---------------------------------------------------------------------------------------------------------------------
# Tabelle der Signale
# ---------------------------------------------------------------------------------------------------------------------
class SignalModel(QAbstractTableModel):
    """Tabellenmodell der Signalliste (Qt Model/View): eine Zeile je Signal, Spalten nach COLS; nur „Bemerkung“ ist
    editierbar.

    Das Modell hält nur die Signal-Objekte; Farben, Symbole und Tooltips berechnet ``data`` bei jeder Anzeige aus deren
    aktuellem Zustand. Neue Werte melden ``refresh_values``/``refresh_rows`` (dataChanged), statt die Tabelle neu
    aufzubauen.
    """
    edited = Signal(object)
    address_request = Signal(object, str)     # Adresse geändert: das Fenster prüft und übernimmt sie

    def __init__(self, parent=None):
        """Leeres Modell."""
        super().__init__(parent)
        self.signals = []

    def set_signals(self, signals):
        """Neue Signalliste übernehmen (Ansicht wird komplett neu aufgebaut)."""
        self.beginResetModel()
        self.signals = list(signals)
        for i, s in enumerate(self.signals, 1):        # Zeilennummer = Reihenfolge der IO-Liste
            s.nr = i
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        """Anzahl Zeilen = Anzahl Signale (flache Tabelle, keine Unterebenen)."""
        return 0 if parent.isValid() else len(self.signals)

    def columnCount(self, parent=QModelIndex()):
        """Anzahl Spalten (COLS)."""
        return len(COLS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        """Spaltenüberschriften (übersetzt)."""
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(COLS[section][1])
        return None

    def cell_text(self, sig, key):
        """Text einer Zelle wie angezeigt (für die Spaltenfilter)."""
        if key == "status":
            return tr(io.STATUS.get(sig.status, sig.status))
        if key == "value":
            return value_text(sig)
        if key == "photos":
            return str(len(sig.photos)) if sig.photos else ""
        if key == "nr":
            return str(sig.nr)
        return str(getattr(sig, key, "") or "")

    def flags(self, index):
        """Zellen wählbar; Adresse, Symbol, Kommentar, BMK, Gruppe und Bemerkung zusätzlich editierbar (Doppelklick,
        F2)."""
        f = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if COLS[index.column()][0] in EDITABLE:
            f |= Qt.ItemFlag.ItemIsEditable
        return f

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        """Inhalt einer Zelle je Rolle: Text, Hintergrund (Status, gelb nach einem Wechsel), Schriftfarbe, LED-Farbe in
        der Wertspalte, Tooltip mit Details und Fett für geprüfte Status.
        """
        if not index.isValid():
            return None
        s = self.signals[index.row()]
        key = COLS[index.column()][0]
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if key == "status":
                return f"{STATUS_MARK[s.status]} {tr(io.STATUS[s.status])}".strip()
            if key == "value":
                return value_text(s)
            if key == "photos":
                return str(len(s.photos)) if s.photos else ""
            if key == "nr":
                return s.nr
            return getattr(s, key)
        if role == Qt.ItemDataRole.BackgroundRole:
            if key == "value" and time.time() - s.changed < FLASH_S:
                return QBrush(QColor("#fff176"))
            bg = STATUS_BG.get(s.status)
            return QBrush(QColor(bg)) if bg else None
        if role == Qt.ItemDataRole.ForegroundRole:
            if s.status in STATUS_BG or (key == "value" and time.time() - s.changed < FLASH_S):
                return QBrush(QColor("#000000" if key != "status" else STATUS_FG[s.status]))
            if key == "status":
                return QBrush(QColor(status_fg(s.status)))
            return None
        if role == Qt.ItemDataRole.DecorationRole and key == "value" and s.binary:
            if math.isnan(s.value) or s.hw:
                return QColor(LED_NONE) if s.error else None
            return QColor((LED_ON_IN if s.is_input else LED_ON_OUT) if s.value else LED_OFF)
        if role == Qt.ItemDataRole.ToolTipRole:
            # Texte aus der IO-Liste maskieren (Rich Text): „Druck < 5 bar“, „M1 & M2“ blieben sonst nicht ganz stehen
            tip = [f"<b>{escape(s.address)}</b> {escape(s.symbol)}", escape(s.comment),
                   s.bmk and f"BMK: {escape(s.bmk)}", s.location and f"{tr('Ort')}: {escape(s.location)}",
                   tr(io.KIND_TEXT.get(s.kind, s.kind))]
            if not s.binary:
                tip.append(escape(tr("Messbereich {0} … {1} {2} (Rohwert {3} … {4})").format(
                    f"{s.eng_min:g}", f"{s.eng_max:g}", s.unit, f"{s.raw_min:g}", f"{s.raw_max:g}")))
                fault = io.analog_fault(s, s.value)
                if fault:
                    tip.append(f"<span style='color:#c62828'>⚠ {escape(fault)}</span>")
            if s.error:
                tip.append(f"<span style='color:#c62828'>⚠ {escape(s.error)}</span>")
            if s.hw_where:
                tip.append(escape(tr("Hardware: {0}").format(s.hw_where)))
            if s.hw:
                tip.append(f"<span style='color:#c62828'>⛔ {escape(s.hw)}</span>")
            if s.forced:
                tip.append(f"<span style='color:#c62828'>✋ {escape(tr('Vom IO-Check gesetzt: {0}').format(s.forced))}"
                           "</span>")
            return "<br>".join(t for t in tip if t)
        if role == Qt.ItemDataRole.TextAlignmentRole and key == "nr":
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole and key == "nr" and s.status not in STATUS_BG:
            return QBrush(QColor(status_fg("offen")))
        if role == Qt.ItemDataRole.FontRole and key == "status" and s.status != "offen":
            f = QFont()
            f.setBold(True)
            return f
        return None

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        """Text eines editierbaren Felds übernehmen und ``edited`` senden (das Fenster speichert dann)."""
        key = COLS[index.column()][0]
        if role == Qt.ItemDataRole.EditRole and key in EDITABLE:
            sig = self.signals[index.row()]
            text = str(value) if key == "remark" else str(value).strip()
            if getattr(sig, key) == text:
                return False
            if key == "address":                  # ändert Schlüssel und Lesen: das Fenster entscheidet
                self.address_request.emit(sig, text)
                return False
            setattr(sig, key, text)
            self.dataChanged.emit(index, index)
            self.edited.emit(sig)
            return True
        return False

    def refresh_values(self):
        """Nur die Wertspalte neu zeichnen lassen (nach neuen Messwerten)."""
        if self.signals:
            self.dataChanged.emit(self.index(0, COL["value"]), self.index(len(self.signals) - 1, COL["value"]))

    def refresh_rows(self, sigs=None):
        """Ganze Zeilen der Signale ``sigs`` neu zeichnen lassen (alle, wenn None)."""
        if not self.signals:
            return
        if sigs is None:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.signals) - 1, len(COLS) - 1))
            return
        rows = {id(s) for s in sigs}
        for r, s in enumerate(self.signals):
            if id(s) in rows:
                self.dataChanged.emit(self.index(r, 0), self.index(r, len(COLS) - 1))


class SignalFilter(QSortFilterProxyModel):
    """Filter der Signalliste: Suchtext (alle Wörter in Adresse, Symbol, Kommentar, BMK oder Bemerkung), Gruppe, Typ,
    Status und Spaltenfilter (Rechtsklick auf die Überschrift: Text enthält … und/oder Auswahl von Werten). Sortiert
    wird natürlich (E0.2 vor E0.10), Status in Prüfreihenfolge, Werte als Zahl (siehe plc_iocheck.sort_key).
    """
    def __init__(self, parent=None):
        """Ohne Filter (alles sichtbar)."""
        super().__init__(parent)
        self.text, self.group, self.kind, self.status = "", "", "", ""
        self.columns = {}                 # Spalte -> (Text enthält, erlaubte Werte oder None)

    def _refilter(self, change):
        """Filterwerte ändern (``change()``) und neu filtern. Ab Qt 6.10 mit beginFilterChange/endFilterChange
        (invalidateFilter ist dort veraltet), davor mit invalidateFilter."""
        if hasattr(self, "endFilterChange"):
            self.beginFilterChange()
            change()
            self.endFilterChange()
        else:
            change()
            self.invalidateFilter()

    def set_filter(self, text, group, kind, status):
        """Neue Filterwerte setzen und die Liste neu filtern."""
        def change():
            self.text, self.group, self.kind, self.status = text.lower(), group, kind, status
        self._refilter(change)

    def set_column_filter(self, key, text="", values=None):
        """Spaltenfilter setzen (leerer Text und ``values`` None = Filter der Spalte aufheben)."""
        text = (text or "").strip().lower()

        def change():
            if text or values is not None:
                self.columns[key] = (text, None if values is None else set(values))
            else:
                self.columns.pop(key, None)
        self._refilter(change)
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(COLS) - 1)

    def clear_column_filters(self):
        """Alle Spaltenfilter aufheben."""
        self._refilter(self.columns.clear)
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(COLS) - 1)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        """Überschrift; gefilterte Spalten mit „▾“ und fett."""
        key = COLS[section][0] if orientation == Qt.Orientation.Horizontal and 0 <= section < len(COLS) else None
        if key in self.columns:
            if role == Qt.ItemDataRole.DisplayRole:
                return tr(COLS[section][1]) + " ▾"
            if role == Qt.ItemDataRole.FontRole:
                f = QFont()
                f.setBold(True)
                return f
            if role == Qt.ItemDataRole.ToolTipRole:
                return tr("Gefiltert – Rechtsklick ändert den Filter")
        elif key and role == Qt.ItemDataRole.ToolTipRole:
            return tr("Klick sortiert, Rechtsklick filtert")
        return super().headerData(section, orientation, role)

    def lessThan(self, left, right):
        """Sortierreihenfolge zweier Zeilen (natürlich, Status in Prüfreihenfolge, Werte als Zahl)."""
        sigs = self.sourceModel().signals
        key = COLS[left.column()][0]
        return io.sort_key(sigs[left.row()], key) < io.sort_key(sigs[right.row()], key)

    def filterAcceptsRow(self, row, parent):
        """Zeile anzeigen? (von Qt für jede Zeile des Quellmodells aufgerufen)"""
        model = self.sourceModel()
        s = model.signals[row]
        for key, (text, values) in self.columns.items():
            cell = model.cell_text(s, key)
            if values is not None and cell not in values:
                return False
            if text and text not in cell.lower():
                return False
        if self.group and s.group != self.group:
            return False
        if self.kind and s.kind != self.kind:
            return False
        if self.status and s.status != self.status:
            return False
        if self.text:
            hay = " ".join((s.address, s.symbol, s.comment, s.bmk, s.location, s.remark)).lower()
            return all(w in hay for w in self.text.split())
        return True


# ---------------------------------------------------------------------------------------------------------------------
# Matrix: Binärsignale als LEDs (Byte × Bit), geprüfte abgehakt/farbig
# ---------------------------------------------------------------------------------------------------------------------
class MatrixWidget(QWidget):
    """Binärsignale als Raster von LEDs (Zeile = Byte, Spalte = Bit), mit Prüfstatus und Hervorhebung frischer Wechsel.

    Klick wählt ein Signal (``selected``), Doppelklick schaltet OK an/aus, Rechtsklick öffnet das Statusmenü
    (``status_request``); ``extra_menu(menu, signal)`` ergänzt es (Ausgänge setzen).
    """
    selected = Signal(object)               # Signal angeklickt
    status_request = Signal(object, str)    # (Signal, Status) über Doppelklick/Kontextmenü

    CELL, GAP, LABEL_W, HEAD_H, SECTION_H = 34, 4, 92, 18, 26

    def __init__(self, parent=None):
        """Leere Matrix; ``layout_items`` merkt sich die Rechtecke der Zellen für Zeichnen und Mausklicks."""
        super().__init__(parent)
        self.rows = []
        self.sections = []                  # [(y, Abschnitt oder None, Bitanzahl bzw. Zeilenbeschriftung)]
        self._height = 100
        self.layout_items = []              # [(QRectF, Signal)]
        self.current = None
        self.extra_menu = None              # fn(QMenu, Signal): weitere Einträge im Rechtsklickmenü
        self.setMouseTracking(True)

    def set_rows(self, rows):
        """Neue Zeilen (siehe ``plc_iocheck.matrix_rows``) übernehmen, Anordnung berechnen, Größe anpassen."""
        self.rows = rows
        self._layout()
        self.resize(self.sizeHint())
        self.updateGeometry()
        self.update()

    def _layout(self):
        """Position jeder Zelle, der Abschnittsüberschriften und der Bitnummern berechnen."""
        self.layout_items, self.sections = [], []
        y, last = 6, None
        for section, label, cells in self.rows:
            if section != last:
                if last is not None:
                    y += 8
                self.sections.append((y, section, len(cells)))
                y += self.SECTION_H + self.HEAD_H
                last = section
            row = []
            for k, sig in enumerate(cells):
                r = QRectF(self.LABEL_W + k * (self.CELL + self.GAP), y, self.CELL, self.CELL)
                row.append((r, sig))
                if sig is not None:
                    self.layout_items.append((r, sig))
            self.sections.append((y, None, label))
            y += self.CELL + self.GAP
        self._height = y + 6

    def sizeHint(self):
        """Benötigte Größe (die Matrix steht in einer Scrollfläche)."""
        n = max((len(c) for _s, _l, c in self.rows), default=8)
        return QSize(self.LABEL_W + n * (self.CELL + self.GAP) + 10, self._height)

    def minimumSizeHint(self):
        """Nicht kleiner als nötig (sonst würde die Scrollfläche abschneiden)."""
        return self.sizeHint()

    def paintEvent(self, _ev):
        """Abschnittsüberschriften, Bitnummern, Zeilenbeschriftungen und alle Zellen zeichnen."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        text = pal.color(pal.ColorRole.WindowText)
        muted = pal.color(pal.ColorRole.PlaceholderText)
        now = time.time()
        bold = QFont(self.font())
        bold.setBold(True)
        small = QFont(self.font())
        small.setPointSizeF(max(6.5, self.font().pointSizeF() * 0.8))
        for y, section, info in self.sections:
            if section is not None:
                p.setFont(bold)
                p.setPen(text)
                p.drawText(QRectF(4, y, 600, self.SECTION_H), Qt.AlignmentFlag.AlignVCenter, section)
                p.setFont(small)
                p.setPen(muted)
                for k in range(info):
                    r = QRectF(self.LABEL_W + k * (self.CELL + self.GAP), y + self.SECTION_H, self.CELL, self.HEAD_H)
                    p.drawText(r, Qt.AlignmentFlag.AlignCenter, str(k))
            else:
                p.setFont(self.font())
                p.setPen(text)
                p.drawText(QRectF(4, y, self.LABEL_W - 10, self.CELL),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, info)
        for r, sig in self.layout_items:
            self._paint_cell(p, r, sig, now, small)
        p.end()

    def _paint_cell(self, p, r, sig, now, small):
        """Eine Zelle: Hintergrund nach Status, LED (Eingang grün, Ausgang orange, 0 grau, Fehler rot), gelber Ring nach
        einem Wechsel, Haken/Kreuz bzw. blauer Punkt (0→1 gesehen), Rahmen um das gewählte Signal.
        """
        bg = STATUS_BG.get(sig.status)
        p.setPen(QPen(QColor("#b0bec5"), 1))
        p.setBrush(QColor(bg) if bg else self.palette().color(self.palette().ColorRole.Base))
        p.drawRoundedRect(r, 5, 5)
        # LED
        led = r.adjusted(8, 6, -8, -10)
        if math.isnan(sig.value):
            color = QColor(LED_NONE) if sig.error else QColor("#eceff1")
        else:
            color = QColor((LED_ON_IN if sig.is_input else LED_ON_OUT) if sig.value else LED_OFF)
        p.setPen(QPen(color.darker(150), 1))
        p.setBrush(color)
        p.drawEllipse(led)
        # Wechsel eben gesehen: gelber Ring
        if now - sig.changed < FLASH_S:
            p.setPen(QPen(QColor("#fbc02d"), 3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 5, 5)
        # Prüfstatus: Haken/Kreuz unten rechts; nur 0→1 gesehen: kleiner Punkt oben rechts
        mark = STATUS_MARK.get(sig.status, "")
        if mark:
            p.setFont(small)
            p.setPen(QColor(STATUS_FG[sig.status]))
            p.drawText(r.adjusted(0, 0, -2, 1), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, mark)
        elif sig.seen & io.SEEN_RISE:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#1e88e5"))
            p.drawEllipse(QRectF(r.right() - 9, r.top() + 3, 6, 6))
        if getattr(sig, "forced", ""):              # vom IO-Check gesetzter Ausgang: rote Hand oben links
            p.setFont(small)
            p.setPen(QColor("#c62828"))
            p.drawText(r.adjusted(2, 0, 0, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, "✋")
        if sig is self.current:
            p.setPen(QPen(QColor("#1565c0"), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(-2, -2, 2, 2), 6, 6)

    def _at(self, pos):
        """Signal unter der Mausposition oder None."""
        for r, sig in self.layout_items:
            if r.contains(pos):
                return sig
        return None

    def mouseMoveEvent(self, ev):
        """Tooltip mit Adresse, Kommentar, Wert, Status und Prüfer des Signals unter der Maus."""
        sig = self._at(ev.position())
        if sig is None:
            self.setToolTip("")
            return
        lines = [f"<b>{escape(sig.address)}</b> {escape(sig.symbol)}", escape(sig.comment),
                 sig.bmk and f"BMK: {escape(sig.bmk)}", sig.location and f"{tr('Ort')}: {escape(sig.location)}",
                 escape(tr("Wert: {0}").format(value_text(sig))), tr("Status: {0}").format(tr(io.STATUS[sig.status]))]
        if sig.checked_at:
            lines.append(escape(f"{sig.checked_at} {sig.checker}"))
        if sig.remark:
            lines.append(escape(sig.remark))
        if getattr(sig, "forced", ""):
            lines.append(f"<span style='color:#c62828'>✋ {escape(tr('Vom IO-Check gesetzt: {0}').format(sig.forced))}"
                         "</span>")
        self.setToolTip("<br>".join(x for x in lines if x))

    def mousePressEvent(self, ev):
        """Signal wählen; mit der rechten Maustaste zusätzlich das Statusmenü."""
        sig = self._at(ev.position())
        if sig is None:
            return
        self.current = sig
        self.selected.emit(sig)
        self.update()
        if ev.button() == Qt.MouseButton.RightButton:
            menu = QMenu(self)
            for st in ("ok", "fehler", "uebersprungen", "wiederholen", "offen"):
                a = menu.addAction(f"{STATUS_MARK[st] or '○'}  " + (tr("Zurücksetzen") if st == "offen"
                                                                    else tr(io.STATUS[st])))
                a.triggered.connect(lambda _=False, s=st: self.status_request.emit(sig, s))
            if self.extra_menu is not None:
                self.extra_menu(menu, sig)
            menu.setToolTipsVisible(True)
            menu.exec(ev.globalPosition().toPoint())

    def mouseDoubleClickEvent(self, ev):
        """Doppelklick: OK setzen bzw. zurücknehmen."""
        sig = self._at(ev.position())
        if sig is not None:
            self.status_request.emit(sig, "offen" if sig.status == "ok" else "ok")


# ---------------------------------------------------------------------------------------------------------------------
# Dialog: Bereiche scannen
# ---------------------------------------------------------------------------------------------------------------------
class AddSignalDialog(QDialog):
    """Dialog „Signal hinzufügen“: Adresse, Texte, Signalart (automatisch aus der Adresse), Messbereich, Steuerung.
    Ergebnis in ``signal`` (plc_iocheck.IoSignal)."""

    def __init__(self, parent, plcs, groups=(), group=""):
        """Felder anlegen; ``plcs``: Steuerungen der Konfiguration, ``groups``: vorhandene Gruppen zur Auswahl."""
        super().__init__(parent)
        self.setWindowTitle(tr("Signal hinzufügen"))
        self.signal = None
        f = QFormLayout(self)
        self.ed_addr = QLineEdit()
        self.ed_addr.setPlaceholderText(tr("z. B. E12.3, EW256, A4.0, DB10.DBX2.1"))
        f.addRow(tr("Adresse:"), self.ed_addr)
        self.ed_sym = QLineEdit()
        f.addRow(tr("Symbol:"), self.ed_sym)
        self.ed_com = QLineEdit()
        f.addRow(tr("Kommentar:"), self.ed_com)
        self.ed_bmk = QLineEdit()
        f.addRow(tr("BMK:"), self.ed_bmk)
        self.ed_loc = QLineEdit()
        self.ed_loc.setPlaceholderText(tr("z. B. Halle 2, +S1, Kesselhaus"))
        f.addRow(tr("Ort:"), self.ed_loc)
        self.cb_group = QComboBox()
        self.cb_group.setEditable(True)
        self.cb_group.addItems([""] + [g for g in groups if g])
        self.cb_group.setCurrentText(group)
        f.addRow(tr("Gruppe:"), self.cb_group)
        self.cb_kind = QComboBox()
        self.cb_kind.addItem(tr("automatisch (aus der Adresse)"), "")
        for k in io.KINDS:
            self.cb_kind.addItem(f"{k} – {tr(io.KIND_TEXT[k])}", k)
        f.addRow(tr("Typ:"), self.cb_kind)
        self.ed_range = QLineEdit()
        self.ed_range.setPlaceholderText(tr("nur Analog, z. B. 0..10 bar"))
        f.addRow(tr("Messbereich:"), self.ed_range)
        self.cb_plc = QComboBox()
        for p in plcs:
            self.cb_plc.addItem(p.name, p.name)
        self.cb_plc.setVisible(len(plcs) > 1)
        if len(plcs) > 1:
            f.addRow(tr("Steuerung:"), self.cb_plc)
        self.lbl = QLabel()
        self.lbl.setObjectName("muted")
        f.addRow("", self.lbl)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.ed_addr.textChanged.connect(self._guess)
        self.cb_kind.currentIndexChanged.connect(self._guess)

    def _guess(self, *_):
        """Erkannte Signalart und Datentyp unter den Feldern anzeigen."""
        addr = self.ed_addr.text().strip()
        if not addr:
            self.lbl.setText("")
            return
        kind, dtype = io.guess_kind_dtype(addr, self.cb_kind.currentData() or "")
        self.lbl.setText(f"{kind} – {tr(io.KIND_TEXT[kind])}, {dtype}")

    def _ok(self):
        """Signal anlegen; ohne Adresse Hinweis und Dialog offen lassen."""
        try:
            self.signal = io.new_signal(self.ed_addr.text(), self.ed_sym.text(), self.ed_com.text(),
                                        self.ed_bmk.text(), self.cb_group.currentText(),
                                        self.cb_kind.currentData() or "",
                                        self.cb_plc.currentData() if self.cb_plc.count() > 1 else "",
                                        self.ed_range.text(), self.ed_loc.text())
        except ValueError as e:
            QMessageBox.warning(self, self.windowTitle(), str(e))
            return
        self.accept()


class ScanDialog(QDialog):
    """Dialog „Bereiche scannen“: Liste der Scan-Bereiche (Steuerung, Startadresse, Anzahl Bits); Ergebnis in ``scans``.
    """
    def __init__(self, parent, scans, plcs):
        """Tabelle mit den vorhandenen Bereichen und Knöpfen Hinzufügen/Entfernen."""
        super().__init__(parent)
        self.setWindowTitle(tr("Bereiche scannen"))
        self.plcs = plcs
        lay = QVBoxLayout(self)
        hint = QLabel(tr("Zusammenhängende Bits ohne IO-Liste lesen und in der Matrix anzeigen, z. B. Startadresse "
                         "E0.0 und 256 Bits (= E0.0 … E31.7). Adressen in der Schreibweise des Treibers; Signale, "
                         "die schon in der IO-Liste stehen, werden übernommen."))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([tr("Steuerung"), tr("Startadresse"), tr("Anzahl Bits")])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.table)
        for s in scans:
            self._add(s)
        row = QHBoxLayout()
        b_add = QPushButton(tr("Hinzufügen"))
        b_add.clicked.connect(lambda: self._add(io.ScanRange()))
        b_del = QPushButton(tr("Entfernen"))
        b_del.clicked.connect(lambda: self.table.removeRow(self.table.currentRow()))
        row.addWidget(b_add)
        row.addWidget(b_del)
        row.addStretch(1)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(560, 320)
        self.scans = list(scans)

    def _add(self, s):
        """Zeile für einen Bereich anhängen (Auswahl der Steuerung, Startadresse, Anzahl)."""
        r = self.table.rowCount()
        self.table.insertRow(r)
        cb = QComboBox()
        for p in self.plcs:
            cb.addItem(p.name, p.name)
        i = cb.findData(s.plc)
        cb.setCurrentIndex(max(0, i))
        self.table.setCellWidget(r, 0, cb)
        self.table.setItem(r, 1, QTableWidgetItem(s.start))
        sp = QSpinBox()
        sp.setRange(1, 8192)
        sp.setValue(int(s.count))
        self.table.setCellWidget(r, 2, sp)

    def _ok(self):
        """Zeilen mit Startadresse übernehmen; die erste Steuerung wird als "" gespeichert (Standard)."""
        out = []
        first = self.plcs[0].name if self.plcs else ""
        for r in range(self.table.rowCount()):
            start = (self.table.item(r, 1).text() if self.table.item(r, 1) else "").strip()
            if not start:
                continue
            name = self.table.cellWidget(r, 0).currentData() or ""
            out.append(io.ScanRange(start=start, count=self.table.cellWidget(r, 2).value(),
                                    plc="" if name == first else name))
        self.scans = out
        self.accept()


class ColumnsDialog(QDialog):
    """Dialog „Spalten der IO-Liste“: je Feld die Spaltenüberschriften, unter denen es in der Excel-/CSV-Liste steht.

    Mehrere Überschriften durch Komma oder Semikolon trennen; Groß-/Kleinschreibung, Leer- und Sonderzeichen zählen
    nicht. Ein leeres Feld wird nicht eingelesen und seine Spalte in der Signalliste nicht angezeigt (die Adresse ist
    Pflicht). Gespeichert wird in den persönlichen Einstellungen; Ergebnis nach OK in ``aliases``."""

    def __init__(self, parent, aliases):
        """Tabelle Feld | Überschriften, vorbelegt mit den gültigen Namen (eigene oder Vorgabe)."""
        super().__init__(parent)
        self.setWindowTitle(tr("Spalten der IO-Liste"))
        lay = QVBoxLayout(self)
        hint = QLabel(tr("Unter welchen Spaltenüberschriften stehen die Angaben in der IO-Liste (Excel/ODS/CSV)? Mehrere "
                         "Namen durch Komma trennen; Groß-/Kleinschreibung und Leerzeichen zählen nicht. "
                         "Leer = Spalte nicht einlesen und in der Signalliste nicht anzeigen."))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.fields = list(io.FIELD_TEXT)
        self.table = QTableWidget(len(self.fields), 2)
        self.table.setHorizontalHeaderLabels([tr("Feld"), tr("Spaltenüberschriften in der IO-Liste")])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._fill(aliases)
        lay.addWidget(self.table)
        row = QHBoxLayout()
        b_def = QPushButton(tr("Vorgabe"))
        b_def.setToolTip(tr("Alle Felder auf die eingebauten Spaltennamen zurücksetzen"))
        b_def.clicked.connect(lambda: self._fill({}))
        row.addWidget(b_def)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self.resize(760, 560)
        self.aliases = dict(aliases)

    def _fill(self, aliases):
        """Tabelle mit den Namen aus ``aliases`` (fehlende Felder: Vorgabe) füllen."""
        for r, fld in enumerate(self.fields):
            it = QTableWidgetItem(tr(io.FIELD_TEXT[fld]))
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.table.setItem(r, 0, it)
            self.table.setItem(r, 1, QTableWidgetItem(", ".join(io.column_names(fld, aliases))))
        self.table.resizeColumnToContents(0)

    def names(self, fld):
        """Eingetragene Überschriften eines Feldes als Liste."""
        it = self.table.item(self.fields.index(fld), 1)
        text = it.text() if it else ""
        return [x.strip() for x in text.replace(";", ",").split(",") if x.strip()]

    def _ok(self):
        """Prüfen (Adresse darf nicht leer sein) und übernehmen."""
        if not self.names("address"):
            QMessageBox.warning(self, self.windowTitle(), tr("Für die Adresse ist mindestens eine Überschrift nötig."))
            return
        self.aliases = {fld: self.names(fld) for fld in self.fields}
        self.accept()


# ---------------------------------------------------------------------------------------------------------------------
# Analogwert des gewählten Signals
# ---------------------------------------------------------------------------------------------------------------------
class AnalogPanel(QGroupBox):
    """Feld unter der Signalliste für das gewählte Analogsignal: großer Wert, Rohwert (dezimal, hex, binär), Fehlerwerte,
    Drahtbruchprüfung, Skalierung und die Prüfpunkte 0/50/100 %.
    """
    changed = Signal(object)
    raw_mode_changed = Signal()

    def __init__(self, tracker, parent=None):
        """Felder anlegen; ``tracker`` liefert die Toleranz und übernimmt Prüfpunkte."""
        super().__init__(tr("Analogwert"), parent)
        self.tracker, self.sig = tracker, None
        grid = QGridLayout(self)
        self.lbl_value = QLabel()
        f = self.lbl_value.font()
        f.setPointSizeF(f.pointSizeF() * 1.6)
        f.setBold(True)
        self.lbl_value.setFont(f)
        self.lbl_raw = QLabel()
        self.lbl_raw.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.lbl_raw.setToolTip(tr("Rohwert dezimal, hexadezimal und binär – z. B. für Diagnosebits im Analogwert"))
        self.lbl_fault = QLabel()
        self.lbl_fault.setStyleSheet("color:#c62828;font-weight:bold")
        grid.addWidget(self.lbl_value, 0, 0, 1, 2)
        grid.addWidget(self.lbl_raw, 1, 0, 1, 2)
        grid.addWidget(self.lbl_fault, 2, 0, 1, 2)
        self.lbl_break = QLabel()
        self.lbl_break.setWordWrap(True)
        self.lbl_break.setToolTip(tr("Drahtbruchprüfung: Verdrahtung öffnen (Klemme lösen) – die Baugruppe meldet "
                                     "einen Fehlerwert – und wieder schließen. Bei 0 … 10 V und 0 … 20 mA ist eine "
                                     "Unterbrechung nicht erkennbar: dann die Prüfpunkte verwenden oder von Hand "
                                     "abhaken."))
        grid.addWidget(self.lbl_break, 3, 0, 1, 2)
        form = QFormLayout()
        self.ed = {}
        for key, text in (("raw_min", "Rohwert bei 0 %"), ("raw_max", "Rohwert bei 100 %"),
                          ("eng_min", "Messbereich von"), ("eng_max", "Messbereich bis")):
            sp = QDoubleSpinBox()
            sp.setRange(-1e9, 1e9)
            sp.setDecimals(3)
            sp.editingFinished.connect(self._edited)
            self.ed[key] = sp
            form.addRow(tr(text), sp)
        self.cb_raw = QComboBox()
        for k, label in io.RAW_MODES.items():
            self.cb_raw.addItem(tr(label), k)
        try:
            from plc_common import load_settings
            RAW_MODE[0] = load_settings().get("iocheck_roh", "dez")
        except Exception:
            pass
        self.cb_raw.setCurrentIndex(max(0, self.cb_raw.findData(RAW_MODE[0])))
        self.cb_raw.setToolTip(tr("Darstellung des Rohwerts in der Spalte „Wert“ der Signalliste"))
        self.cb_raw.currentIndexChanged.connect(self._raw_mode)
        form.addRow(tr("Rohwert in der Liste"), self.cb_raw)
        self.ed_unit = QLineEdit()
        self.ed_unit.setMaximumWidth(90)
        self.ed_unit.editingFinished.connect(self._edited)
        form.addRow(tr("Einheit"), self.ed_unit)
        grid.addLayout(form, 0, 2, 4, 1)
        pts = QGridLayout()
        self.lbl_pts_title = QLabel(f"<b>{tr('Prüfpunkte (optional, z. B. mit Kalibrator)')}</b>")
        grid.addWidget(self.lbl_pts_title, 0, 3)
        pts.addWidget(QLabel(f"<b>{tr('Prüfpunkt')}</b>"), 0, 0)
        pts.addWidget(QLabel(f"<b>{tr('Soll')}</b>"), 0, 1)
        pts.addWidget(QLabel(f"<b>{tr('Gemessen')}</b>"), 0, 2)
        self.pt_widgets = {}
        for k, pct in enumerate(io.POINTS, start=1):
            lbl_t, lbl_m, lbl_s = QLabel(), QLabel(), QLabel()
            btn = QPushButton(tr("Übernehmen"))
            btn.setToolTip(tr("Aktuellen Wert als Messpunkt übernehmen"))
            btn.clicked.connect(lambda _=False, p=pct: self._take(p))
            pts.addWidget(QLabel(f"{pct} %"), k, 0)
            pts.addWidget(lbl_t, k, 1)
            pts.addWidget(lbl_m, k, 2)
            pts.addWidget(lbl_s, k, 3)
            pts.addWidget(btn, k, 4)
            self.pt_widgets[pct] = (lbl_t, lbl_m, lbl_s)
        b_clear = QPushButton(tr("Messpunkte löschen"))
        b_clear.clicked.connect(self._clear)
        pts.addWidget(b_clear, len(io.POINTS) + 1, 0, 1, 2)
        self.lbl_auto = QLabel(tr("Wert 1 s lang in Toleranz um 0/50/100 % → Messpunkt wird automatisch übernommen."))
        self.lbl_auto.setWordWrap(True)
        self.lbl_auto.setObjectName("muted")
        pts.addWidget(self.lbl_auto, len(io.POINTS) + 2, 0, 1, 5)
        grid.addLayout(pts, 1, 3, 3, 1)
        grid.setColumnStretch(3, 1)

    def set_signal(self, sig):
        """Anzuzeigendes Signal wählen (bei Digitalsignalen wird das Feld ausgeblendet)."""
        self.sig = sig
        self.setVisible(sig is not None and not sig.binary)
        if self.isVisible():
            for key, sp in self.ed.items():
                sp.blockSignals(True)
                sp.setValue(getattr(sig, key))
                sp.blockSignals(False)
            self.ed_unit.setText(sig.unit)
            self.setTitle(tr("Analogwert: {0}").format(sig.label))
            self.refresh()

    def _edited(self):
        """Skalierung oder Einheit geändert: ins Signal übernehmen und melden (``changed``)."""
        if self.sig is None:
            return
        for key, sp in self.ed.items():
            setattr(self.sig, key, sp.value())
        self.sig.unit = self.ed_unit.text().strip()
        self.refresh()
        self.changed.emit(self.sig)

    def _take(self, pct):
        """Prüfpunkt ``pct`` mit dem aktuellen Wert übernehmen."""
        if self.sig is not None and not math.isnan(self.sig.value):
            self.tracker.take_point(self.sig, pct)
            self.refresh()
            self.changed.emit(self.sig)

    def _clear(self):
        """Alle Messpunkte des Signals löschen."""
        if self.sig is not None:
            self.sig.points = {}
            self.refresh()
            self.changed.emit(self.sig)

    def _raw_mode(self, *_):
        """Darstellung des Rohwerts in der Liste umschalten und als persönliche Einstellung merken."""
        RAW_MODE[0] = self.cb_raw.currentData() or "dez"
        try:
            from plc_common import save_settings
            save_settings(iocheck_roh=RAW_MODE[0])
        except Exception:
            pass
        self.raw_mode_changed.emit()

    def refresh(self):
        """Anzeige mit dem aktuellen Wert aktualisieren: skalierter Wert, Fehler, Fortschritt der Drahtbruchprüfung,
        Soll/Ist der Prüfpunkte.
        """
        s = self.sig
        if s is None or not self.isVisible():
            return
        eng = io.scale(s, s.value)
        unit = f" {s.unit}" if s.unit else ""
        self.lbl_value.setText("–" if math.isnan(eng) else f"{eng:.4g}{unit}")
        if math.isnan(s.value):
            raw = "–"
        elif s.dtype in io.RAW_BITS or s.value == int(s.value):    # ganzzahlig: auch hex und binär (Diagnosebits)
            raw = "  ·  ".join(io.raw_text(s, s.value, m) for m in io.RAW_MODES)
        else:
            raw = f"{s.value:g}"
        self.lbl_raw.setText(tr("Rohwert: {0}").format(raw))
        self.lbl_fault.setText(io.analog_fault(s, s.value) or s.error)
        if s.is_input:
            ok1, ok2 = bool(s.seen & io.SEEN_BREAK), bool(s.seen & io.SEEN_BACK)
            mark = lambda done: f"<span style='color:{STATUS_FG['ok']};font-weight:bold'>✓</span>" if done else "○"  # noqa: E731
            self.lbl_break.setText(f"<b>{tr('Drahtbruchprüfung')}</b><br>{mark(ok1)} "
                                   f"{tr('1. Verdrahtung öffnen → Fehlerwert erkannt')}<br>{mark(ok2)} "
                                   f"{tr('2. Wieder schließen → Wert gültig')}")
        else:
            self.lbl_break.setText("")
        for pct, (lbl_t, lbl_m, lbl_s) in self.pt_widgets.items():
            lbl_t.setText(f"{io.point_target(s, pct):.4g}{unit}")
            got = s.points.get(str(pct))
            if got is None:
                near = io.point_ok(s, pct, eng, self.tracker.tolerance)
                lbl_m.setText(tr("(jetzt in Toleranz)") if near else "")
                lbl_s.setText("")
            else:
                ok = io.point_ok(s, pct, got, self.tracker.tolerance)
                lbl_m.setText(f"{got:.4g}{unit}")
                lbl_s.setText(f"<span style='color:{STATUS_FG['ok' if ok else 'fehler']};font-weight:bold'>"
                              f"{'✓' if ok else '✗'}</span>")


# ---------------------------------------------------------------------------------------------------------------------
# Hauptfenster
# ---------------------------------------------------------------------------------------------------------------------
class PhotoDialog(QDialog):
    """Fotos eines Signals: Vorschaubilder, hinzufügen (Datei; große Bilder werden verkleinert), öffnen, entfernen."""

    THUMB = 160
    MAX_SIDE = 1920                       # größere Bilder vom PC werden auf diese Kantenlänge verkleinert

    def __init__(self, parent, sig, folder):
        """Dialog für die Fotos eines Signals; ``folder``: Fotoordner des Prüfstands."""
        super().__init__(parent)
        self.sig, self.folder, self.changed = sig, folder, False
        self.setWindowTitle(tr("Fotos – {0}").format(f"{sig.address} {sig.symbol}".strip()))
        self.resize(720, 460)
        v = QVBoxLayout(self)
        from PySide6.QtWidgets import QListWidget
        self.list = QListWidget()
        self.list.setViewMode(QListWidget.ViewMode.IconMode)
        self.list.setIconSize(QSize(self.THUMB, self.THUMB))
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setSpacing(6)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.itemDoubleClicked.connect(lambda _it: self.open_selected())
        v.addWidget(self.list, 1)
        self.lbl = QLabel()
        self.lbl.setStyleSheet("color:#5b6878")
        v.addWidget(self.lbl)
        row = QHBoxLayout()
        for text, slot in ((tr("Hinzufügen …"), self.add), (tr("Öffnen"), self.open_selected),
                           (tr("Entfernen"), self.remove_selected)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        v.addLayout(row)
        self.fill()

    def fill(self):
        """Vorschaubilder neu aufbauen."""
        from PySide6.QtGui import QIcon, QPixmap
        from PySide6.QtWidgets import QListWidgetItem
        self.list.clear()
        for name in self.sig.photos:
            pm = QPixmap(os.path.join(self.folder, name))
            it = QListWidgetItem(name)
            if not pm.isNull():
                it.setIcon(QIcon(pm.scaled(self.THUMB, self.THUMB, Qt.AspectRatioMode.KeepAspectRatio,
                                           Qt.TransformationMode.SmoothTransformation)))
            else:
                it.setText(tr("{0} (fehlt)").format(name))
            it.setData(Qt.ItemDataRole.UserRole, name)
            self.list.addItem(it)
        self.lbl.setText(tr("{0} Fotos · Ordner: {1}").format(len(self.sig.photos), self.folder))

    def _names(self):
        """Dateinamen der markierten Fotos."""
        return [it.data(Qt.ItemDataRole.UserRole) for it in self.list.selectedItems()]

    @classmethod
    def image_bytes(cls, path):
        """Bilddatei als JPEG/PNG-Daten; andere Formate und große Bilder über QImage als JPEG (verkleinert)."""
        with open(path, "rb") as f:
            data = f.read()
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage, QImageReader
        reader = QImageReader(path)
        reader.setAutoTransform(True)                     # Ausrichtung aus den EXIF-Daten
        size = reader.size()
        if io.photo_type(data) and size.isValid() and max(size.width(), size.height()) <= cls.MAX_SIDE:
            return data
        img = reader.read()
        if img.isNull():
            img = QImage(path)
        if img.isNull():
            raise ValueError(tr("Bild nicht lesbar: {0}").format(os.path.basename(path)))
        if max(img.width(), img.height()) > cls.MAX_SIDE:
            img = img.scaled(cls.MAX_SIDE, cls.MAX_SIDE, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        buf = QByteArray()
        dev = QBuffer(buf)
        dev.open(QIODevice.OpenModeFlag.WriteOnly)
        img.convertToFormat(QImage.Format.Format_RGB32).save(dev, "JPG", 85)
        return bytes(buf.data())

    def add(self):
        """Bilddateien hinzufügen."""
        paths, _f = plc_filedlg.open_names(self, tr("Fotos hinzufügen"), "",
                                           tr("Bilder (*.jpg *.jpeg *.png *.bmp *.webp *.heic);;Alle Dateien (*)"))
        errors = []
        for path in paths:
            try:
                io.add_photo(self.sig, self.folder, self.image_bytes(path))
                self.changed = True
            except (OSError, ValueError) as e:
                errors.append(f"{os.path.basename(path)}: {e}")
        self.fill()
        if errors:
            QMessageBox.warning(self, tr("Fotos"), "\n".join(errors))

    def open_selected(self):
        """Markierte Fotos mit dem Standardprogramm öffnen."""
        from PySide6.QtCore import QUrl
        from plc_branding import open_url
        for name in self._names():
            open_url(QUrl.fromLocalFile(os.path.join(self.folder, name)))

    def remove_selected(self):
        """Markierte Fotos entfernen (die Dateien werden gelöscht)."""
        names = self._names()
        if not names:
            return
        if QMessageBox.question(self, tr("Fotos"), tr("{0} Foto(s) entfernen? Die Dateien werden gelöscht.")
                                .format(len(names))) != QMessageBox.StandardButton.Yes:
            return
        for name in names:
            self.changed |= io.remove_photo(self.sig, self.folder, name)
        self.fill()


LOGIX_HINT = N_("Logix: Tags IO_Override_EN/_DO/_AV und Routine IO_Override in Structured Text. Routine in das "
                "Programm der Haupt-Task importieren (Rechtsklick auf das Programm › Import Routine …) und als letzte "
                "mit JSR aufrufen.")
TWINCAT_HINT = N_("TwinCAT: globale Variablenliste GVL_IoOverride (aEn/aDO/aAV) und Programm P_IoOverride. In TwinCAT 3 "
                  "beide Dateien mit Hinzufügen › Vorhandenes Element … aufnehmen; P_IoOverride in derselben Task "
                  "NACH MAIN aufrufen.")


class OverrideDialog(QDialog):
    """Override-Baustein erzeugen: Steuerung, Quellformat, DB- und Bausteinnummer, Datei."""

    def __init__(self, parent, plcs, opts):
        super().__init__(parent)
        self.setWindowTitle(tr("Override-Baustein erzeugen"))
        self.fmt, self.db, self.fc, self.plc_idx, self.path = "", 0, 0, 0, ""
        f = QFormLayout(self)
        info = QLabel(tr("Erzeugt aus den Ausgängen der IO-Liste einen Datenbaustein (je Ausgang Freigabe und Wert) und "
                         "einen Baustein, der die freigegebenen Ausgänge überschreibt. Den Baustein am Ende von OB1 "
                         "aufrufen, beides in die Steuerung laden. Danach schreibt der IO-Check bei „Über Override-DB“ "
                         "in diesen DB. Nach Änderungen der IO-Liste neu erzeugen."))
        info.setWordWrap(True)
        f.addRow(info)
        self.plcs, self.opts = plcs, opts
        self.cb_plc = QComboBox()
        for p in plcs:
            self.cb_plc.addItem(p.name)
        f.addRow(tr("Steuerung:"), self.cb_plc)
        self.cb_fmt = QComboBox()
        f.addRow(tr("Quelle:"), self.cb_fmt)
        self.sp_db = QSpinBox()
        self.sp_db.setRange(1, 65535)
        self.sp_db.setValue(int(opts.get("db", 100)))
        f.addRow(tr("DB-Nummer:"), self.sp_db)
        self.sp_fc = QSpinBox()
        self.sp_fc.setRange(1, 65535)
        self.sp_fc.setValue(int(opts.get("fc", 100)))
        self.sp_fc.setToolTip(tr("Step 7: Nummer der FC; im TIA Portal wird die Nummer automatisch vergeben"))
        f.addRow(tr("FC-Nummer (Step 7):"), self.sp_fc)
        self.lbl_logix = QLabel(tr(LOGIX_HINT))
        self.lbl_logix.setWordWrap(True)
        f.addRow(self.lbl_logix)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._ok)
        bb.rejected.connect(self.reject)
        f.addRow(bb)
        self.cb_plc.currentIndexChanged.connect(self._plc_changed)
        self._plc_changed()

    def _plc_changed(self, *_a):
        """Formate passend zum Treiber der Steuerung: Logix (clx) L5X/ST, TwinCAT (ads) TcPOU/ST, sonst SCL/AWL;
        DB/FC nur für Siemens."""
        import plc_override as ov
        idx = self.cb_plc.currentIndex()
        drv = self.plcs[idx].driver if 0 <= idx < len(self.plcs) else ""
        logix = drv in ("clx", "ads")
        formats = {"clx": ov.LOGIX_FORMATS, "ads": ov.TC_FORMATS}.get(drv, ov.FORMATS)
        self.lbl_logix.setText(tr(LOGIX_HINT if drv == "clx" else TWINCAT_HINT))
        self.cb_fmt.clear()
        for key, text in formats.items():
            self.cb_fmt.addItem(tr(text), key)
        self.cb_fmt.setCurrentIndex(max(0, self.cb_fmt.findData(self.opts.get("format", ""))))
        self.sp_db.setEnabled(not logix)
        self.sp_fc.setEnabled(not logix)
        self.lbl_logix.setVisible(logix)

    def _ok(self):
        """Werte übernehmen und den Dateinamen erfragen."""
        import plc_override as ov
        self.fmt = self.cb_fmt.currentData()
        self.db, self.fc, self.plc_idx = self.sp_db.value(), self.sp_fc.value(), self.cb_plc.currentIndex()
        ext = {**ov.EXTENSIONS, **ov.LOGIX_EXTENSIONS, **ov.TC_EXTENSIONS}[self.fmt]
        default = f"{ov.TC_PRG}{ext}" if self.fmt in ov.TC_FORMATS else f"IO_Override{ext}"
        path, _f = plc_filedlg.save_name(self, tr("Override-Baustein speichern"), default,
                                         tr("Quelle (*{0})").format(ext))
        if path:
            if not path.lower().endswith(ext.lower()):
                path += ext
            self.path = path
            self.accept()


class IoCheckWindow(QMainWindow):
    """Hauptfenster des IO-Checks: Werkzeugleiste, Reiter Signalliste und Matrix, rechts „Was hat sich bewegt?“.

    Das Lesen läuft in je einem ``IoReader``-Thread pro Steuerung; ein Timer (150 ms) holt die Werte aus der
    Warteschlange, gibt sie an den ``IoTracker`` und aktualisiert die Anzeige. Die ``IoWebBridge`` stellt alles der
    Webseite /io bereit; deren Befehle werden ebenfalls im Timer übernommen.
    """
    def __init__(self, config_path="", plcs=None, demo=False, project_path="", parent=None):
        """Fenster aufbauen; ``config_path``: Konfiguration mit den Steuerungen, ``project_path``: Prüfstand zum Öffnen,
        ``demo``: simulierte Werte.
        """
        super().__init__(parent)
        self.setWindowTitle(tr("IO-Check"))
        self.resize(1280, 800)
        self.project = io.IoProject(config=config_path or "")
        self.plcs = list(plcs) if plcs is not None else self._load_plcs(config_path)
        self.tracker = io.IoTracker()
        self.queue = queue.Queue()
        self.readers, self.reader_signals, self.plc_state = [], {}, {}
        self.all_signals = []
        self.out_opts = {}                        # Ausgänge setzen: Weg, DB, Baustein, Format, Aufbau je Steuerung
        self.pending_writes = {}                  # laufende Schreibaufträge: Nummer -> (Signal, Text, Wert-Text)
        self._write_no = 0
        self.dirty = False
        self._hist_seen = None
        self._swap_until, self._swap_text = 0.0, ""
        self.bridge = io.IoWebBridge()            # Webseite /io (Smartphone/Tablet)
        self.web = None                           # eigener Webserver (wenn keiner läuft)
        try:
            import plc_web
            plc_web.set_io_bridge(self.bridge)
        except Exception:                         # ohne Flask: keine Webseite
            pass

        self._restart_timer = QTimer(self)             # Lesen nach Filteränderung neu starten (verzögert)
        self._restart_timer.setSingleShot(True)
        self._restart_timer.timeout.connect(self._restart_reading)
        self._build_toolbar(demo)
        self._build_central()
        self.statusBar().addPermanentWidget(self.lbl_plc)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(150)
        # ohne eigene Prüfstand-Datei: den Prüfstand aus der Konfiguration (dort wird er auch gespeichert)
        if not project_path and config_path and os.path.isfile(config_path) and not io.is_standalone(config_path):
            project_path = config_path
        if not project_path or not self.open_project(project_path):
            self._rebuild()

    # ------------------------------------------------------------------ Aufbau
    def _build_toolbar(self, demo):
        """Werkzeugleiste: Datei-Aktionen, Protokoll, Mobil, Lesen starten/stoppen, Demo, automatisch abhaken, Toleranz.
        """
        tb = QToolBar(tr("IO-Check"))
        tb.setMovable(False)
        self.addToolBar(tb)

        def act(text, slot, tip="", key=None):
            """Aktion mit Text, Tooltip und Tastenkürzel anlegen und in die Leiste stellen."""
            a = QAction(text, self)
            a.triggered.connect(slot)
            if tip:
                a.setToolTip(tip)
            if key:
                a.setShortcut(QKeySequence(key))
            tb.addAction(a)
            return a

        act(tr("IO-Liste importieren …"), self.import_list,
            tr("Signalliste aus CSV, Excel oder ODS übernehmen (EPLAN, TIA-Portal-Variablentabelle, eigene Liste)"))
        a_cols = act(tr("Spalten …"), self.edit_columns,
                     tr("Spaltenüberschriften der IO-Liste festlegen; leere Felder werden nicht eingelesen und nicht "
                        "angezeigt. Pfeil: Spalten der Signalliste ein- und ausblenden"))
        cols_menu = QMenu(self)
        cols_menu.aboutToShow.connect(lambda: self.fill_columns_menu(cols_menu))
        a_cols.setMenu(cols_menu)
        btn = tb.widgetForAction(a_cols)
        if isinstance(btn, QToolButton):
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        act(tr("Öffnen …"), lambda: self.open_project(),
            tr("Prüfstand öffnen: Konfiguration (mit Prüfstand) oder ältere IO-Check-Datei (*.iocheck.json)"), "Ctrl+O")
        self.act_save = act(tr("Speichern"), lambda: self.save_project(),
                            tr("Prüfstand in der Konfigurationsdatei speichern; Pfeil: automatisch speichern ein/aus"),
                            "Ctrl+S")
        # Automatisch speichern (persönliche Einstellung, Standard: an) – Menü am Pfeil des Knopfs
        save_menu = QMenu(self)
        self.act_autosave = save_menu.addAction(tr("Automatisch speichern"))
        self.act_autosave.setCheckable(True)
        self.act_autosave.setChecked(io.autosave_enabled())
        self.act_autosave.setToolTip(tr("Jede Änderung sofort in die Konfigurationsdatei schreiben (sobald der "
                                        "Prüfstand einen Dateinamen hat)"))
        self.act_autosave.toggled.connect(self._autosave_toggled)
        self.act_save.setMenu(save_menu)
        btn = tb.widgetForAction(self.act_save)
        if isinstance(btn, QToolButton):
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        act(tr("Speichern unter …"), lambda: self.save_project(as_new=True))
        act(tr("Ergebnis exportieren …"), self.export_result, tr("Prüfergebnis als CSV oder Excel speichern"))
        self.act_protocol = act(tr("Protokoll (PDF) …"), self.make_protocol,
                                tr("Abnahmeprotokoll mit Zusammenfassung, Fehlerliste, allen Signalen und "
                                   "Unterschriftsfeldern; Pfeil: Hoch- oder Querformat, Fotos anhängen"))
        # Seitenformat des Protokolls (persönliche Einstellung, Standard: hoch) – Menü am Pfeil des Knopfs
        menu = QMenu(self)
        self.act_landscape = menu.addAction(tr("Querformat"))
        self.act_landscape.setCheckable(True)
        self.act_landscape.setChecked(io.protocol_landscape())
        self.act_landscape.toggled.connect(lambda on: self._save_setting(iocheck_querformat=bool(on)))
        self.act_photos_pdf = menu.addAction(tr("Fotos anhängen"))
        self.act_photos_pdf.setCheckable(True)
        self.act_photos_pdf.setChecked(io.protocol_photos())
        self.act_photos_pdf.toggled.connect(lambda on: self._save_setting(iocheck_protokoll_fotos=bool(on)))
        menu.addSeparator()
        menu.addAction(tr("Kurzbericht (PDF) …"), self.make_summary).setToolTip(
            tr("Nur die Zusammenfassung: Fortschrittsbalken gesamt, je Signalart, Gruppe und Ort"))
        menu.setToolTipsVisible(True)
        self.act_protocol.setMenu(menu)
        btn = tb.widgetForAction(self.act_protocol)
        if isinstance(btn, QToolButton):
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.act_photos = act(tr("Fotos …"), self.edit_photos,
                              tr("Fotos zum markierten Signal ansehen, hinzufügen oder entfernen (auch per Doppelklick "
                                 "in die Spalte „Fotos“; am Smartphone mit der Kamera)"))
        act(tr("📱 Mobil …"), self.show_mobile,
            tr("IO-Check auf Smartphone/Tablet: Adresse der Webseite anzeigen (startet bei Bedarf den Webserver)"))
        self.act_checker = act("", self.edit_checker,
                               tr("Name oder Kürzel, der beim Abhaken am PC als Prüfer eingetragen wird (Vorgabe: "
                                  "angemeldeter Benutzer des Rechners); am Smartphone gilt der Anmeldename"))
        self._show_checker()
        tb.addSeparator()
        self.act_run = act(tr("▶ Lesen starten"), self.toggle_reading, tr("Signale zyklisch aus den Steuerungen lesen"),
                           "F5")
        self.chk_demo = QCheckBox(tr("Demo"))
        self.chk_demo.setToolTip(tr("Simulierte Werte statt Verbindung zur Steuerung"))
        self.chk_demo.setChecked(bool(demo))
        tb.addWidget(self.chk_demo)
        self.chk_visible = QCheckBox(tr("Nur angezeigte lesen"))
        self.chk_visible.setToolTip(tr("Nur die Signale lesen, die Suchfeld, Auswahllisten und Spaltenfilter gerade "
                                       "anzeigen (weniger Last für Steuerung und Netz); ändert sich der Filter, wird "
                                       "neu gestartet"))
        self.chk_visible.toggled.connect(self._reading_filter_changed)
        tb.addWidget(self.chk_visible)
        self.chk_hw = QCheckBox(tr("Hardware überwachen"))
        self.chk_hw.setChecked(True)
        self.chk_hw.setToolTip(tr("S7-300/400: beim Lesen alle 15 s den Zustand der Baugruppen und der Stationen am "
                                  "PROFIBUS/PROFINET abfragen; Signale auf ausgefallenen Stationen oder gestörten "
                                  "Baugruppen werden mit ⛔ gekennzeichnet (eigene Verbindung zur CPU)"))
        self.chk_hw.toggled.connect(self._hw_watch_toggled)
        tb.addWidget(self.chk_hw)
        act(tr("Hardware …"), self.show_hardware,
            tr("Hardware-Aufbau der S7-300/400 (Baugruppen, Stationen am PROFIBUS/PROFINET mit Zustand) und "
               "PROFINET-Teilnehmer im Netz"))
        tb.addSeparator()
        # Ausgänge setzen (S7): Freigabe (nie gespeichert, beim Start aus) und Menü mit Weg und Override-Baustein
        self.chk_write = QCheckBox(tr("Ausgänge schreiben"))
        self.chk_write.setToolTip(tr("Freigabe: Digital- und Analogausgänge über das Kontextmenü der Signalliste "
                                     "setzen (jeder Schreibvorgang wird bestätigt und im Ereignisprotokoll "
                                     "festgehalten). Treiber s7 (snap7), tia (S7-1200/1500), clx (Logix) und ads (TwinCAT)."))
        self.chk_write.toggled.connect(self._write_toggled)
        tb.addWidget(self.chk_write)
        self.act_outputs = act(tr("Ausgänge …"), lambda: None,
                               tr("Weg zum Setzen der Ausgänge (direkt ins Prozessabbild oder über einen "
                                  "Override-DB) und Override-Baustein für die Steuerung erzeugen"))
        self.outputs_menu = QMenu(self)
        self.outputs_menu.aboutToShow.connect(self._fill_outputs_menu)
        self.act_outputs.setMenu(self.outputs_menu)
        btn = tb.widgetForAction(self.act_outputs)
        if isinstance(btn, QToolButton):
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tb.addSeparator()
        # Seitenleiste „Was hat sich bewegt?“ ein-/ausblenden (persönliche Einstellung, Standard: sichtbar)
        self.act_moved = QAction(tr("Was hat sich bewegt?"), self)
        self.act_moved.setCheckable(True)
        self.act_moved.setToolTip(tr("Seitenleiste mit den zuletzt gewechselten Signalen ein- oder ausblenden"))
        try:
            from plc_common import load_settings
            self.act_moved.setChecked(bool(load_settings().get("iocheck_bewegt", True)))
        except Exception:
            self.act_moved.setChecked(True)
        self.act_moved.toggled.connect(self._toggle_moved)
        tb.addAction(self.act_moved)
        self.chk_auto = QCheckBox(tr("Signale automatisch abhaken"))
        self.chk_auto.setToolTip(tr("Optional: Ein Signal mit Status „offen“ wird OK, sobald ein Digitalsignal 0→1→0 "
                                    "gewechselt hat (Sensor betätigt und losgelassen) bzw. ein Analogeingang einen "
                                    "Drahtbruch gemeldet hat und wieder gültig ist (Verdrahtung geöffnet und "
                                    "geschlossen). Geprüft werden nur Signale aus der Liste bzw. den Scan-Bereichen."))
        self.chk_auto.toggled.connect(self._options_changed)
        tb.addWidget(self.chk_auto)
        tb.addWidget(QLabel("  " + tr("Toleranz Analog:")))
        self.sp_tol = QDoubleSpinBox()
        self.sp_tol.setRange(0.1, 20.0)
        self.sp_tol.setDecimals(1)
        self.sp_tol.setSuffix(" %")
        self.sp_tol.setValue(1.0)
        self.sp_tol.setToolTip(tr("Zulässige Abweichung der Analog-Prüfpunkte in % des Messbereichs"))
        self.sp_tol.valueChanged.connect(self._options_changed)
        tb.addWidget(self.sp_tol)
        self.lbl_plc = QLabel()

    def _build_central(self):
        """Mittelteil: Reiter Signalliste (Filter, Fortschritt, Tabelle, Statusknöpfe, Analogfeld) und Matrix; rechts
        die Liste der Wechsel.
        """
        split = QSplitter(Qt.Orientation.Horizontal)
        self.tabs = QTabWidget()
        split.addWidget(self.tabs)

        # --- Signalliste
        page = QWidget()
        v = QVBoxLayout(page)
        frow = QHBoxLayout()
        self.ed_filter = QLineEdit()
        self.ed_filter.setPlaceholderText(tr("Suchen (Adresse, Symbol, Kommentar, BMK) …"))
        self.ed_filter.setClearButtonEnabled(True)
        self.cb_group = QComboBox()
        self.cb_kind = QComboBox()
        self.cb_kind.addItem(tr("Alle Typen"), "")
        for k in io.KINDS:
            self.cb_kind.addItem(f"{k} – {tr(io.KIND_TEXT[k])}", k)
        self.cb_status = QComboBox()
        self.cb_status.addItem(tr("Alle Status"), "")
        for k, t in io.STATUS.items():
            self.cb_status.addItem(tr(t), k)
        for w in (self.ed_filter, self.cb_group, self.cb_kind, self.cb_status):
            (w.textChanged if w is self.ed_filter else w.currentIndexChanged).connect(self._apply_filter)
        frow.addWidget(self.ed_filter, 3)
        frow.addWidget(self.cb_group, 1)
        frow.addWidget(self.cb_kind, 1)
        frow.addWidget(self.cb_status, 1)
        v.addLayout(frow)
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        v.addWidget(self.progress)
        self.model = SignalModel(self)
        self.model.edited.connect(self._text_edited)
        self.model.address_request.connect(self._change_address, Qt.ConnectionType.QueuedConnection)
        self.proxy = SignalFilter(self)
        self.proxy.setSourceModel(self.model)
        self.view = QTableView()
        self.view.setModel(self.proxy)
        self.view.setItemDelegate(SelectionDelegate(self.view))
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.setSortingEnabled(True)
        self.view.sortByColumn(COL["nr"], Qt.SortOrder.AscendingOrder)     # Reihenfolge der IO-Liste
        hh = self.view.horizontalHeader()
        hh.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hh.customContextMenuRequested.connect(self._header_menu)          # Spaltenfilter
        self.view.verticalHeader().setVisible(False)
        self.view.verticalHeader().setDefaultSectionSize(22)
        self.view.horizontalHeader().setStretchLastSection(True)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                  | QAbstractItemView.EditTrigger.EditKeyPressed)
        for key, w in (("nr", 42), ("status", 110), ("value", 150), ("address", 90), ("symbol", 150), ("comment", 200),
                       ("bmk", 90), ("group", 80), ("location", 80), ("kind", 40), ("plc", 70), ("checked_at", 130), ("checker", 80),
                       ("photos", 45)):
            self.view.setColumnWidth(COL[key], w)
        self.view.selectionModel().currentRowChanged.connect(self._row_changed)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._table_menu)
        self.view.doubleClicked.connect(
            lambda ix: self.edit_photos() if COLS[ix.column()][0] == "photos" else None)
        v.addWidget(self.view, 1)
        brow = QHBoxLayout()
        for st, text, key in (("ok", tr("✓ OK"), "Ctrl+1"), ("fehler", tr("✗ Fehler …"), "Ctrl+2"),
                              ("uebersprungen", tr("– Übersprungen"), "Ctrl+3"),
                              ("wiederholen", tr("↻ Wiederholen"), "Ctrl+4"), ("offen", tr("Zurücksetzen"), "Ctrl+0")):
            b = QPushButton(text)
            b.setToolTip(f"{text} ({key})")
            b.clicked.connect(lambda _=False, s=st: self.set_selected_status(s))
            a = QAction(self)
            a.setShortcut(QKeySequence(key))
            a.triggered.connect(lambda _=False, s=st: self.set_selected_status(s))
            self.addAction(a)
            brow.addWidget(b)
        brow.addStretch(1)
        b_add = QPushButton(tr("＋ Signal …"))
        b_add.setToolTip(tr("Signal von Hand zur IO-Liste hinzufügen (Rechtsklick in die Liste: weitere Befehle)"))
        b_add.clicked.connect(self.add_signal)
        brow.addWidget(b_add)
        v.addLayout(brow)
        self.analog = AnalogPanel(self.tracker)
        self.analog.changed.connect(self._signal_edited)
        self.analog.raw_mode_changed.connect(self.model.refresh_values)
        self.analog.setVisible(False)
        v.addWidget(self.analog)
        self.tabs.addTab(page, tr("Signalliste"))

        # --- Matrix
        mpage = QWidget()
        mv = QVBoxLayout(mpage)
        mrow = QHBoxLayout()
        b_scan = QPushButton(tr("Bereiche scannen …"))
        b_scan.setToolTip(tr("Zusammenhängende Ein-/Ausgänge ohne IO-Liste lesen, z. B. E0.0 … E31.7"))
        b_scan.clicked.connect(self.edit_scans)
        mrow.addWidget(b_scan)
        legend = QLabel(
            f"<span style='color:{LED_ON_IN}'>●</span> {tr('Eingang 1')} &nbsp; "
            f"<span style='color:{LED_ON_OUT}'>●</span> {tr('Ausgang 1')} &nbsp; "
            f"<span style='color:{LED_OFF}'>●</span> 0 &nbsp; "
            f"<span style='background:{STATUS_BG['ok']}'>&nbsp;✓&nbsp;</span> {tr('geprüft')} &nbsp; "
            f"<span style='background:{STATUS_BG['fehler']}'>&nbsp;✗&nbsp;</span> {tr('Fehler')} &nbsp; "
            f"<span style='background:{STATUS_BG['wiederholen']}'>&nbsp;↻&nbsp;</span> {tr('wiederholen')} &nbsp; "
            f"<span style='color:#1e88e5'>●</span> {tr('0→1 gesehen')} &nbsp; "
            f"<span style='color:#fbc02d'>▢</span> {tr('eben gewechselt')}")
        mrow.addWidget(legend)
        mrow.addStretch(1)
        mv.addLayout(mrow)
        hint = QLabel(tr("Klick: Signal wählen · Doppelklick: OK an/aus · Rechtsklick: Status, Ausgang setzen"))
        hint.setObjectName("muted")
        mv.addWidget(hint)
        self.matrix = MatrixWidget()
        self.matrix.selected.connect(self._matrix_selected)
        self.matrix.status_request.connect(lambda s, st: self.set_status([s], st))
        self.matrix.extra_menu = lambda menu, sig: self._outputs_table_menu(menu, [sig])
        sa = QScrollArea()
        sa.setWidget(self.matrix)
        sa.setWidgetResizable(False)
        mv.addWidget(sa, 1)
        self.tabs.addTab(mpage, tr("Matrix"))

        # --- Was hat sich bewegt?
        side = QWidget()
        sv = QVBoxLayout(side)
        sv.setContentsMargins(4, 0, 0, 0)
        title = QLabel(f"<b>{tr('Was hat sich bewegt?')}</b>")
        sv.addWidget(title)
        self.chk_only_open = QCheckBox(tr("Nur offene Signale"))
        self.chk_only_open.setChecked(True)
        self.tracker.only_open = True
        self.chk_only_open.setToolTip(tr("Wechsel von Signalen mit Status OK, Fehler oder übersprungen nicht melden "
                                         "(z. B. ein ständig springender Analogwert). Das gewählte Signal wird immer "
                                         "gemeldet; zum erneuten Prüfen den Status auf „offen“ zurücksetzen."))
        self.chk_only_open.toggled.connect(self._options_changed)
        sv.addWidget(self.chk_only_open)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Signalton:")))
        self.cb_tone = QComboBox()
        for k, label in TONE_MODES.items():
            self.cb_tone.addItem(tr(label), k)
        self.cb_tone.setToolTip(tr("Für das gewählte Digitalsignal – man muss nicht auf den Bildschirm sehen:\n"
                                   "bei richtigem Wechsel: kurzer Ton nach 0→1→0 bzw. 1→0→1 (Sensor betätigt und "
                                   "losgelassen)\nDauerton: Ton, solange das Signal 1 ist (wie ein Durchgangsprüfer)"))
        try:
            from plc_common import load_settings
            mode = load_settings().get("iocheck_ton", "aus")
            mode = {True: "wechsel", False: "aus"}.get(mode, mode)          # früher: an/aus
            self.cb_tone.setCurrentIndex(max(0, self.cb_tone.findData(mode)))
        except Exception:
            pass
        self.cb_tone.currentIndexChanged.connect(
            lambda *_: self._save_setting(iocheck_ton=self.cb_tone.currentData()))
        row.addWidget(self.cb_tone, 1)
        sv.addLayout(row)
        self.tone = ContinuousTone()
        self.lbl_expected = QLabel()
        self.lbl_expected.setWordWrap(True)
        sv.addWidget(self.lbl_expected)
        self.lbl_swap = QLabel()
        self.lbl_swap.setTextFormat(Qt.TextFormat.PlainText)    # Hinweis enthält Texte aus der IO-Liste
        self.lbl_swap.setWordWrap(True)
        self.lbl_swap.setStyleSheet("QLabel{background:#c62828;color:white;font-weight:bold;padding:6px;"
                                    "border-radius:4px}")
        self.lbl_swap.setVisible(False)
        sv.addWidget(self.lbl_swap)
        self.last_big = QLabel()
        self.last_big.setTextFormat(Qt.TextFormat.RichText)     # immer Rich Text: Texte darin sind maskiert
        f = self.last_big.font()
        f.setPointSizeF(f.pointSizeF() * 1.5)
        f.setBold(True)
        self.last_big.setFont(f)
        self.last_big.setWordWrap(True)
        sv.addWidget(self.last_big)
        self.changes = QTableWidget(0, 3)
        self.changes.setHorizontalHeaderLabels([tr("Zeit"), tr("Signal"), tr("Wechsel")])
        self.changes.verticalHeader().setVisible(False)
        self.changes.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.changes.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.changes.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.changes.cellDoubleClicked.connect(self._change_clicked)
        sv.addWidget(self.changes, 1)
        split.addWidget(side)
        self.side = side
        self.side.setVisible(self.act_moved.isChecked())
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([900, 360])
        self.setCentralWidget(split)

    # ------------------------------------------------------------------ Daten
    @staticmethod
    def _load_plcs(path):
        """Steuerungen aus der Konfiguration (Fehler: keine)."""
        try:
            return load_plcs(path) if path else []
        except Exception:
            return []

    def _rebuild(self):
        """Signale (IO-Liste + Scan-Bereiche) neu zusammenstellen, Tabelle und Matrix füllen."""
        was_running = bool(self.readers)
        if was_running:
            self.stop_reading()
        sigs = list(self.project.signals)
        existing = {s.key: s for s in self.project.scanned}
        existing.update({s.key: s for s in sigs})
        known = {s.key for s in sigs}
        for rng in self.project.scans:
            drv = self._plc_for(rng.plc)
            if drv is None:
                continue
            try:
                for s in io.scan_signals(rng, drv.driver, existing):
                    if s.key not in known:
                        known.add(s.key)
                        existing[s.key] = s
                        sigs.append(s)
            except Exception as e:
                self.statusBar().showMessage(tr("Bereich {0}: {1}").format(rng.start, e), 8000)
        self.all_signals = sigs
        self.model.set_signals(sigs)
        self._apply_columns()
        self._fill_groups()
        self._apply_filter()
        rows = io.matrix_rows(sigs)
        self.matrix.set_rows(rows)
        self.bridge.publish(sigs, self.tracker, self._project_title(), rows)
        self.bridge.source, self.bridge.plcs = self.project.path, list(self.plcs)
        self.bridge.photo_dir = io.photo_dir(self.project.path)
        from plc_common import logo_paths
        self.bridge.logos = logo_paths(self._conn())
        self._update_progress()
        self._update_title()
        if was_running:
            self.start_reading()

    @staticmethod
    def _save_setting(**changes):
        """Persönliche Einstellung speichern (Fehler beim Schreiben sind unkritisch)."""
        try:
            from plc_common import save_settings
            save_settings(**changes)
        except Exception:
            pass

    def _show_checker(self):
        """Aktuellen Prüfer im Knopf der Werkzeugleiste anzeigen."""
        self.act_checker.setText(tr("Prüfer: {0}").format(io.user_name() or "—"))

    def edit_checker(self):
        """Prüfer festlegen: Klartextname oder Kürzel; leer = angemeldeter Benutzer des Rechners."""
        from plc_common import load_settings
        current = str(load_settings().get("iocheck_pruefer") or "")
        name, ok = QInputDialog.getText(
            self, tr("Prüfer"),
            tr("Name oder Kürzel des Prüfers (für Liste und Protokoll).\nLeer lassen: angemeldeter Benutzer „{0}“.")
            .format(io.system_user() or "—"), QLineEdit.EchoMode.Normal, current)
        if ok:
            self._save_setting(iocheck_pruefer=name.strip())
            self._show_checker()

    def _toggle_moved(self, on):
        """Seitenleiste „Was hat sich bewegt?“ zeigen/verbergen und die Wahl merken."""
        self.side.setVisible(on)
        try:
            from plc_common import save_settings
            save_settings(iocheck_bewegt=bool(on))
        except Exception:
            pass

    def _apply_columns(self):
        """Spalten ausblenden: abgeschaltete Felder (leere Überschriften, siehe „Spalten …“) und die im Menü
        „Spalten anzeigen“ abgewählten."""
        off = io.disabled_fields() | hidden_columns()
        for key, _t in COLS:
            self.view.setColumnHidden(COL[key], key in off)

    def fill_columns_menu(self, menu):
        """Menü „Spalten anzeigen“: je Spalte ein Haken (persönliche Einstellung). Spalten abgeschalteter Felder sind
        gesperrt (Einstellung unter „Spalten …“)."""
        menu.clear()
        menu.setToolTipsVisible(True)
        off, hidden = io.disabled_fields(), hidden_columns()
        for key, title in COLS:
            a = menu.addAction(tr(title))
            a.setCheckable(True)
            a.setChecked(key not in off and key not in hidden)
            if key in off:
                a.setEnabled(False)
                a.setToolTip(tr("Feld unter „Spalten …“ abgeschaltet"))
            a.toggled.connect(lambda on, k=key: self.show_column(k, on))
        menu.addSeparator()
        menu.addAction(tr("Alle Spalten anzeigen"), lambda: self._set_hidden(set()))
        return menu

    def show_column(self, key, on):
        """Spalte der Signalliste ein- oder ausblenden (gemerkt)."""
        hidden = hidden_columns()
        if on:
            hidden.discard(key)
        else:
            hidden.add(key)
        self._set_hidden(hidden)

    def _set_hidden(self, hidden):
        """Ausgeblendete Spalten speichern und anwenden."""
        self._save_setting(iocheck_spalten_aus=sorted(hidden))
        self._apply_columns()

    def _header_menu(self, pos):
        """Rechtsklick auf eine Spaltenüberschrift: Spaltenfilter (Text enthält …, Auswahl der vorkommenden Werte)."""
        col = self.view.horizontalHeader().logicalIndexAt(pos)
        if col < 0:
            return
        menu = self.column_filter_menu(col)
        menu.exec(self.view.horizontalHeader().mapToGlobal(pos))

    def column_filter_menu(self, col):
        """Menü mit dem Filter der Spalte ``col`` bauen (eigene Methode für Tests)."""
        from PySide6.QtWidgets import QListWidget, QListWidgetItem, QWidgetAction
        key, title = COLS[col]
        text0, values0 = self.proxy.columns.get(key, ("", None))
        menu = QMenu(self)
        box = QWidget(menu)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.addWidget(QLabel(f"<b>{tr(title)}</b>"))
        ed = QLineEdit(text0)
        ed.setPlaceholderText(tr("enthält …"))
        ed.setClearButtonEnabled(True)
        lay.addWidget(ed)
        lst = None
        if key not in ("value", "nr"):        # Live-Werte und Nummern: nur Text
            empty = tr("(leer)")
            found = sorted({self.model.cell_text(s, key) for s in self.model.signals}, key=io.natural_key)
            if 0 < len(found) <= 500:
                lst = QListWidget()
                lst.setMinimumHeight(min(260, 22 * len(found) + 8))
                for val in found:
                    it = QListWidgetItem(val or empty)
                    it.setData(Qt.ItemDataRole.UserRole, val)
                    it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(Qt.CheckState.Checked if values0 is None or val in values0
                                     else Qt.CheckState.Unchecked)
                    lst.addItem(it)
                lst.itemClicked.connect(lambda it: it.setCheckState(
                    Qt.CheckState.Unchecked if it.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked))
                row = QHBoxLayout()
                for label, state in ((tr("Alle"), Qt.CheckState.Checked), (tr("Keine"), Qt.CheckState.Unchecked)):
                    b = QPushButton(label)
                    b.clicked.connect(lambda _c=False, st=state: [lst.item(i).setCheckState(st)
                                                                   for i in range(lst.count())])
                    row.addWidget(b)
                lay.addLayout(row)
                lay.addWidget(lst)

        def apply():
            """Filter übernehmen; alle Werte angehakt = keine Werteauswahl."""
            values = None
            if lst is not None:
                chosen = [lst.item(i).data(Qt.ItemDataRole.UserRole) for i in range(lst.count())
                          if lst.item(i).checkState() == Qt.CheckState.Checked]
                if len(chosen) < lst.count():
                    values = chosen
            self.proxy.set_column_filter(key, ed.text(), values)
            self._update_progress()
            self._reading_filter_changed()
            menu.close()

        def clear():
            """Filter dieser Spalte aufheben."""
            self.proxy.set_column_filter(key)
            self._update_progress()
            self._reading_filter_changed()
            menu.close()

        row = QHBoxLayout()
        b_ok = QPushButton(tr("Filtern"))
        b_ok.setDefault(True)
        b_ok.clicked.connect(apply)
        b_clear = QPushButton(tr("Aufheben"))
        b_clear.clicked.connect(clear)
        row.addWidget(b_ok)
        row.addWidget(b_clear)
        lay.addLayout(row)
        ed.returnPressed.connect(apply)
        wa = QWidgetAction(menu)
        wa.setDefaultWidget(box)
        menu.addAction(wa)
        menu.addSeparator()
        act_all = menu.addAction(tr("Alle Spaltenfilter aufheben"))
        act_all.setEnabled(bool(self.proxy.columns))
        sub = menu.addMenu(tr("Spalten anzeigen"))
        self.fill_columns_menu(sub)
        menu.addAction(tr("Spalte „{0}“ ausblenden").format(tr(title)), lambda: self.show_column(key, False))
        act_all.triggered.connect(lambda: (self.proxy.clear_column_filters(), self._update_progress(),
                                           self._reading_filter_changed()))
        menu.apply_filter, menu.clear_filter, menu.edit, menu.values = apply, clear, ed, lst   # für Tests
        return menu

    def _apply_filter(self, *_):
        """Suchfeld und Auswahl (Gruppe, Typ, Status) auf die Signalliste anwenden."""
        self.proxy.set_filter(self.ed_filter.text(), self.cb_group.currentData() or "",
                              self.cb_kind.currentData() or "", self.cb_status.currentData() or "")
        self._update_progress()
        self._reading_filter_changed()

    def _plc_for(self, name):
        """Steuerung zum Namen aus der IO-Liste (leer = erste); ohne Konfiguration im Demo-Modus eine Demo-Steuerung."""
        if not self.plcs:
            return Plc(name="Demo", driver="s7") if self.chk_demo.isChecked() else None
        for p in self.plcs:
            if p.name == name:
                return p
        return self.plcs[0] if not name else None

    def _update_title(self):
        """Fenstertitel mit Dateiname und * bei ungespeicherten Änderungen."""
        name = os.path.basename(self.project.path) if self.project.path else tr("(nicht gespeichert)")
        self.setWindowTitle(f"{tr('IO-Check')} – {name}{' *' if self.dirty else ''}")

    def _update_progress(self):
        """Fortschrittsbalken: geprüft von gesamt, mit OK/Fehler/übersprungen."""
        pr = io.progress(self.all_signals)
        done = pr["ok"] + pr["fehler"] + pr["uebersprungen"]
        self.progress.setMaximum(max(1, pr["gesamt"]))
        self.progress.setValue(done)
        text = tr("{0} von {1} geprüft – {2} OK, {3} Fehler, {4} übersprungen").format(
            done, pr["gesamt"], pr["ok"], pr["fehler"], pr["uebersprungen"])
        if pr["wiederholen"]:
            text += ", " + tr("{0} wiederholen").format(pr["wiederholen"])
        shown = self.proxy.rowCount()
        if shown < pr["gesamt"]:                       # Filter aktiv: Anzahl der sichtbaren Zeilen dazu
            text += " – " + tr("{0} angezeigt").format(shown)
        self.progress.setFormat(text)

    def _fill_groups(self):
        """Auswahl „Gruppe“ mit den Gruppen der Signale füllen (die gewählte bleibt, wenn es sie noch gibt)."""
        groups = sorted({s.group for s in self.all_signals if s.group})
        cur = self.cb_group.currentData()
        self.cb_group.blockSignals(True)
        self.cb_group.clear()
        self.cb_group.addItem(tr("Alle Gruppen"), "")
        for g in groups:
            self.cb_group.addItem(g, g)
        self.cb_group.setCurrentIndex(max(0, self.cb_group.findData(cur)))
        self.cb_group.blockSignals(False)

    def _table_menu(self, pos):
        """Rechtsklick in die Signalliste: Status, Signal hinzufügen, Scan-Signale übernehmen, Signale entfernen."""
        self.table_menu().exec(self.view.viewport().mapToGlobal(pos))

    def table_menu(self):
        """Kontextmenü der Signalliste für die markierten Signale bauen (eigene Methode für Tests)."""
        sigs = self.selected_signals()
        menu = QMenu(self)
        menu.addAction(tr("Alle markieren"), self.view.selectAll).setShortcut(QKeySequence.StandardKey.SelectAll)
        menu.addSeparator()
        for st in ("ok", "fehler", "uebersprungen", "wiederholen", "offen"):
            a = menu.addAction(f"{STATUS_MARK[st] or '○'}  " + (tr("Zurücksetzen") if st == "offen"
                                                                else tr(io.STATUS[st])))
            a.setEnabled(bool(sigs))
            a.triggered.connect(lambda _=False, s=st: self.set_status(self.selected_signals(), s))
        menu.addSeparator()
        menu.addAction(tr("Signal hinzufügen …"), self.add_signal)
        scanned = [s for s in sigs if s.scanned]
        a = menu.addAction(tr("In die IO-Liste übernehmen ({0})").format(len(scanned)),
                           lambda: self.adopt_signals(scanned))
        a.setEnabled(bool(scanned))
        a.setToolTip(tr("Signale aus Scan-Bereichen fest in die Liste übernehmen"))
        listed = [s for s in sigs if not s.scanned]
        a = menu.addAction(tr("Aus der IO-Liste entfernen ({0}) …").format(len(listed)),
                           lambda: self.remove_signals(listed))
        a.setEnabled(bool(listed))
        self._outputs_table_menu(menu, sigs)
        menu.setToolTipsVisible(True)
        return menu

    def add_signal(self):
        """Signal von Hand anlegen (Dialog) und in die IO-Liste aufnehmen; gibt es die Adresse schon, wird das Signal
        gewählt (aus einem Scan-Bereich: mit den eingegebenen Texten in die Liste übernommen)."""
        plcs = self.plcs or ([Plc(name="Demo", driver="s7")] if self.chk_demo.isChecked() else [])
        cur = self.selected_signals()
        dlg = AddSignalDialog(self, plcs, sorted({s.group for s in self.all_signals if s.group}),
                              cur[0].group if cur else "")
        if not dlg.exec() or dlg.signal is None:
            return
        self.insert_signal(dlg.signal)

    def insert_signal(self, sig):
        """Signal in die IO-Liste aufnehmen (siehe add_signal) und wählen. Rückgabe: das Signal in der Liste."""
        other = next((s for s in self.all_signals if s.key == sig.key), None)
        if other is not None and not other.scanned:
            QMessageBox.information(self, tr("Signal hinzufügen"), tr("Die Adresse {0} gibt es schon ({1}).").format(
                sig.address, other.label))
            self.select_signal(other)
            return other
        if other is not None:                          # aus einem Scan-Bereich: Texte übernehmen, Prüfstand bleibt
            for k in ("symbol", "comment", "bmk", "group", "location"):
                if getattr(sig, k):
                    setattr(other, k, getattr(sig, k))
            io.adopt_scanned(self.project, [other])
            sig = other
        else:
            self.project.signals.append(sig)
        self._rebuild()
        self._mark_dirty()
        self.select_signal(sig)
        return sig

    def adopt_signals(self, sigs):
        """Signale aus Scan-Bereichen fest in die IO-Liste übernehmen."""
        n = io.adopt_scanned(self.project, sigs)
        if n:
            self._rebuild()
            self._mark_dirty()
            self.statusBar().showMessage(tr("{0} Signale in die IO-Liste übernommen.").format(n), 6000)

    def remove_signals(self, sigs):
        """Signale aus der IO-Liste entfernen (mit Rückfrage; bei schon geprüften Signalen ausdrücklich)."""
        sigs = [s for s in sigs if not s.scanned]
        if not sigs:
            return
        done = sum(1 for s in sigs if s.status != "offen")
        text = tr("{0} Signale aus der IO-Liste entfernen?").format(len(sigs)) if len(sigs) > 1 else \
            tr("{0} aus der IO-Liste entfernen?").format(sigs[0].label)
        if done:
            text += "\n\n" + tr("Davon {0} mit Prüfeintrag – er geht verloren.").format(done)
        if QMessageBox.question(self, tr("Signale entfernen"), text) != QMessageBox.StandardButton.Yes:
            return
        gone = {id(s) for s in sigs}
        self.project.signals = [s for s in self.project.signals if id(s) not in gone]
        self._rebuild()
        self._mark_dirty()

    def select_signal(self, sig):
        """Zeile eines Signals in der Signalliste wählen und anzeigen (Filter verbergen es ggf.)."""
        try:
            row = self.model.signals.index(sig)
        except ValueError:
            return
        idx = self.proxy.mapFromSource(self.model.index(row, 0))
        if idx.isValid():
            self.view.selectRow(idx.row())
            self.view.scrollTo(idx)

    def _text_edited(self, sig):
        """Feld in der Tabelle geändert: Gruppenauswahl, Matrix und Analogfeld nachziehen, speichern."""
        self._fill_groups()
        self.matrix.update()
        if self.analog.sig is sig:
            self.analog.refresh()
        self._mark_dirty()

    def _change_address(self, sig, text):
        """Adresse in der Tabelle geändert: prüfen (nicht leer, nicht doppelt, nicht aus einem Scan-Bereich), bei einem
        schon geprüften Signal fragen, ob der Prüfeintrag zurückgesetzt wird; dann Liste neu aufbauen und speichern."""
        title = tr("Adresse ändern")
        if not text:
            return
        if sig.scanned or sig not in self.project.signals:
            QMessageBox.information(self, title, tr("Das Signal stammt aus einem Scan-Bereich; die Adressen ergeben "
                                                    "sich aus dem Bereich (Matrix › Bereiche scannen …)."))
            return
        key = (sig.plc, io.canon_address(text))
        other = next((s for s in self.all_signals if s is not sig and s.key == key), None)
        if other is not None:
            QMessageBox.warning(self, title, tr("Die Adresse {0} gibt es schon ({1}).").format(
                text, other.label))
            return
        if sig.status != "offen":
            ans = QMessageBox.question(
                self, title, tr("{0} ist bereits geprüft ({1}). Prüfeintrag zurücksetzen?\n\nJa: Status wieder "
                                "„offen“ (die neue Adresse muss neu geprüft werden). Nein: Prüfeintrag behalten (z. B. "
                                "nur Schreibfehler in der Liste).").format(sig.address, tr(io.STATUS[sig.status])),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes)
            if ans == QMessageBox.StandardButton.Yes:
                io.set_status(sig, "offen")
            elif ans != QMessageBox.StandardButton.No:
                return
        io.change_address(sig, text)
        self._rebuild()
        self._mark_dirty()

    def _sync_scanned(self):
        """Bearbeitete Signale aus Scan-Bereichen in den Prüfstand übernehmen (werden mit gespeichert)."""
        self.project.scanned = [s for s in self.all_signals if s.scanned and io.worth_saving(s)]

    def _autosave_toggled(self, on):
        """Automatisch speichern ein/aus (Wahl merken). Beim Einschalten gleich speichern; ohne Dateinamen fragen, ob
        der Prüfstand jetzt gespeichert werden soll (erst dann kann automatisch gespeichert werden)."""
        self._save_setting(iocheck_autosave=bool(on))
        if not on:
            self.statusBar().showMessage(tr("Automatisch speichern aus – Änderungen mit „Speichern“ sichern."), 8000)
            return
        if self.project.path:
            if self.dirty:
                self._mark_dirty()
            self.statusBar().showMessage(tr("Automatisch speichern an: jede Änderung wird sofort gesichert."), 8000)
        elif self.all_signals and QMessageBox.question(
                self, tr("Automatisch speichern"),
                tr("Der Prüfstand hat noch keinen Dateinamen. Jetzt speichern? Danach wird jede Änderung sofort "
                   "gesichert.")) == QMessageBox.StandardButton.Yes:
            self.save_project()

    def _mark_dirty(self):
        """Änderung vermerken; mit „Automatisch speichern“ und Dateinamen sofort speichern (nichts geht verloren)."""
        self.dirty = True
        self._update_progress()
        self._update_title()
        if self.project.path and self.act_autosave.isChecked():   # automatisch speichern (nichts geht verloren)
            try:
                self.project.options = self._options()
                self._sync_scanned()
                self.project.save()
                self.dirty = False
                self._update_title()
            except (OSError, ValueError) as e:
                self.statusBar().showMessage(tr("Speichern fehlgeschlagen: {0}").format(e), 8000)

    def _options(self):
        """Optionen für die Prüfstand-Datei."""
        return {"auto_ok": self.chk_auto.isChecked(), "tolerance": self.sp_tol.value(),
                "only_open": self.chk_only_open.isChecked(), "read_visible": self.chk_visible.isChecked(),
                "hw_watch": self.chk_hw.isChecked(), "ausgaenge": dict(self.out_opts)}

    def _options_changed(self, *_):
        """Optionen an den Tracker weitergeben."""
        self.tracker.auto_ok = self.chk_auto.isChecked()
        self.tracker.tolerance = self.sp_tol.value()
        self.tracker.only_open = self.chk_only_open.isChecked()
        self.analog.refresh()

    # ------------------------------------------------------------------ Datei
    def import_list(self):
        """IO-Liste importieren; bei vorhandener Liste fragen: aktualisieren (neue Liste, Prüfeinträge gleicher Adressen
        bleiben), ersetzen (alles neu) oder ergänzen (nur neue Adressen).
        """
        path, _f = plc_filedlg.open_name(self, tr("IO-Liste importieren"), "",
                                         tr("Tabellen (*.xlsx *.xlsm *.ods *.csv *.txt);;Alle Dateien (*)"))
        if not path:
            return
        try:
            header, rows, notes = io.read_list_ex(path)
            sigs, warnings = io.import_rows(header, rows)
            warnings = notes + warnings
        except Exception as e:
            QMessageBox.warning(self, tr("IO-Liste importieren"), str(e))
            return
        found = io.map_columns(header)
        cols_text = ", ".join(f"{tr(io.FIELD_TEXT[f])} = „{header[i]}“" for f, i in found.items())
        if not sigs:
            QMessageBox.information(self, tr("IO-Liste importieren"), tr("Keine Signale gefunden."))
            return
        mode = "ersetzen"
        if self.project.signals:
            box = QMessageBox(QMessageBox.Icon.Question, tr("IO-Liste importieren"),
                              tr("{0} Signale gelesen. Wie soll die vorhandene Liste geändert werden?").format(len(sigs)),
                              parent=self)
            box.setInformativeText(tr(
                "Liste aktualisieren: neue Liste übernehmen (geänderte Texte, BMK, Messbereiche, neue und entfallene "
                "Signale); Status, Prüfer und Bemerkungen gleicher Adressen bleiben erhalten.\n"
                "Ersetzen: neue Liste ohne die bisherigen Prüfeinträge.\n"
                "Ergänzen: nur Signale mit neuen Adressen hinzufügen."))
            b_upd = box.addButton(tr("Liste aktualisieren"), QMessageBox.ButtonRole.AcceptRole)
            b_rep = box.addButton(tr("Ersetzen"), QMessageBox.ButtonRole.AcceptRole)
            b_add = box.addButton(tr("Ergänzen"), QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel)
            box.setDefaultButton(b_upd)
            box.exec()
            clicked = box.clickedButton()
            if clicked not in (b_upd, b_rep, b_add):
                return
            mode = "aktualisieren" if clicked is b_upd else "ersetzen" if clicked is b_rep else "ergaenzen"
        extra = ""
        if mode == "aktualisieren":
            old = self.project.signals + [s for s in self.all_signals if s.scanned]
            sigs, kept, gone = io.update_list(old, sigs)
            self.project.signals = sigs
            keys = {s.key for s in sigs}
            self.project.scanned = [s for s in self.project.scanned if s.key not in keys]
            extra = tr("Prüfeinträge übernommen: {0}.").format(kept)
            if gone:
                done = sum(1 for s in gone if s.status != "offen")
                extra += "\n" + tr("Nicht mehr in der Liste und entfernt: {0} Signale (davon {1} bereits geprüft): "
                                    "{2}").format(len(gone), done, ", ".join(s.address for s in gone[:12])
                                                  + (" …" if len(gone) > 12 else ""))
        elif mode == "ersetzen":
            self.project.signals = sigs
        else:
            have = {s.key for s in self.project.signals}
            self.project.signals += [s for s in sigs if s.key not in have]
        counts = {k: sum(1 for s in sigs if s.kind == k) for k in io.KINDS}
        msg = tr("{0} Signale übernommen: {1} DI, {2} DO, {3} AI, {4} AO.").format(
            len(sigs), counts["DI"], counts["DO"], counts["AI"], counts["AO"])
        if extra:
            msg += "\n" + extra
        msg += "\n\n" + tr("Erkannte Spalten: {0}").format(cols_text)
        if warnings:
            msg += "\n\n" + "\n".join(warnings[:15]) + ("\n…" if len(warnings) > 15 else "")
        self._rebuild()
        self._mark_dirty()
        QMessageBox.information(self, tr("IO-Liste importieren"), msg)

    def edit_columns(self):
        """Dialog „Spalten der IO-Liste“; nach OK speichern und die Signalliste anpassen. Wirkt auf den nächsten Import
        (schon eingelesene Angaben bleiben erhalten, abgeschaltete Spalten werden nur ausgeblendet)."""
        dlg = ColumnsDialog(self, io.load_aliases())
        if dlg.exec():
            io.save_aliases(dlg.aliases)
            self._apply_columns()

    def open_project(self, path=None):
        """Prüfstand öffnen (fragt vorher nach dem Speichern): aus einer Konfiguration oder einer älteren Datei
        ``*.iocheck.json``; die Konfiguration liefert die Steuerungen, falls noch keine geladen sind. -> True bei Erfolg.
        """
        if not self._confirm_discard():
            return False
        if not path:
            path, _f = plc_filedlg.open_name(self, tr("IO-Check öffnen"), "",
                                             tr("Konfiguration oder IO-Check (*.json);;Alle Dateien (*)"))
            if not path:
                return False
        try:
            proj = io.IoProject.load(path)
        except Exception as e:
            QMessageBox.warning(self, tr("IO-Check öffnen"), str(e))
            return False
        if io.is_standalone(path):
            proj = self._adopt(proj)
            path = proj.path
        self.stop_reading()
        if proj.config and os.path.exists(proj.config) and (not self.plcs or not self.project.config):
            self.plcs = self._load_plcs(proj.config)
        proj.config = proj.config or self.project.config
        self.project = proj
        self.chk_auto.setChecked(bool(proj.options.get("auto_ok", False)))
        self.sp_tol.setValue(float(proj.options.get("tolerance", 1.0)))
        self.chk_only_open.setChecked(bool(proj.options.get("only_open", True)))
        self.chk_visible.setChecked(bool(proj.options.get("read_visible", False)))
        self.chk_hw.setChecked(bool(proj.options.get("hw_watch", True)))
        opts = proj.options.get("ausgaenge")
        self.out_opts = dict(opts) if isinstance(opts, dict) else {}
        self._publish_outputs()
        self.dirty = False
        self._rebuild()
        self._remember(path)
        return True

    def _adopt(self, proj):
        """Älteren eigenständigen Prüfstand (``*.iocheck.json``) auf Wunsch in seine Konfiguration übernehmen: danach
        eine Datei für Steuerungen und Prüfstand (Fotos werden in den Fotoordner der Konfiguration kopiert, die alte
        Datei bleibt unverändert). Ohne vorhandene Konfiguration oder bei „Nein“: weiter in der alten Datei. -> Prüfstand
        """
        cfg = proj.config
        if not cfg or not os.path.isfile(cfg):
            return proj
        try:
            there = io.IoProject.load(cfg)
        except Exception:                         # keine (lesbare) Konfiguration
            return proj
        text = tr("Der Prüfstand wird jetzt zusammen mit den Steuerungen in der Konfiguration gespeichert – eine Datei "
                  "statt zwei.\n\n„{0}“ in „{1}“ übernehmen? Die alte Datei bleibt unverändert.").format(
            os.path.basename(proj.path), os.path.basename(cfg))
        if there.signals or there.scans:
            text += "\n\n" + tr("Achtung: Die Konfiguration enthält bereits einen Prüfstand ({0} Signale); er wird "
                                  "ersetzt.").format(len(there.signals))
        if QMessageBox.question(self, tr("IO-Check öffnen"), text) != QMessageBox.StandardButton.Yes:
            return proj
        try:
            proj.save(cfg)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, tr("IO-Check öffnen"), tr("Übernehmen fehlgeschlagen: {0}").format(e))
        return proj

    @staticmethod
    def _remember(path):
        """Prüfstand für das Startbild des IO-Checks merken (Fehler sind unkritisch)."""
        try:
            from plc_common import remember_iocheck
            remember_iocheck(path)
        except Exception:
            pass

    def save_project(self, as_new=False):
        """Prüfstand speichern -> True bei Erfolg. Er steht in der Konfigurationsdatei (ältere Prüfstände in ihrer Datei
        ``*.iocheck.json``). ``as_new`` oder ohne Dateiname: Dateidialog; eine neue Datei wird eine Kopie der
        bisherigen Konfiguration (ohne eine: eine neue Konfiguration mit den aktuellen Steuerungen)."""
        path = self.project.path
        if as_new or not path:
            start = path or self.project.config or "anlage.json"
            path, _f = plc_filedlg.save_name(self, tr("IO-Check speichern"), start,
                                             tr("Konfiguration mit Prüfstand (*.json)"))
            if not path:
                return False
            if not path.lower().endswith(".json"):
                path += ".json"
        same = lambda a, b: bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(  # noqa: E731
            os.path.abspath(b))
        # „Speichern unter“ in eine andere, schon vorhandene Konfiguration: danach gelten deren Steuerungen
        other = (not io.is_standalone(path) and not same(path, self.project.config) and os.path.isfile(path)
                 and io.IoProject.load_ok(path))
        try:
            if not io.is_standalone(path) and not io.IoProject.load_ok(path):
                self._new_config(path)
            self.project.options = self._options()
            self._sync_scanned()
            self.project.save(path)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, tr("IO-Check speichern"), str(e))
            return False
        self.dirty = False
        if other:
            plcs = self._load_plcs(path)
            if plcs:
                self.plcs = plcs
                self._rebuild()                   # liest (falls aktiv) gleich mit den neuen Steuerungen weiter
        self._update_title()
        self.bridge.source = path
        self.bridge.photo_dir = io.photo_dir(path)
        self.bridge.set_title(self._project_title())
        self.statusBar().showMessage(tr("Gespeichert: {0}").format(path), 5000)
        self._remember(path)
        return True

    def export_result(self):
        """Ergebnis als Excel- oder CSV-Datei speichern."""
        path, _f = plc_filedlg.save_name(self, tr("Ergebnis exportieren"), "io-check-ergebnis.xlsx",
                                         tr("Excel (*.xlsx);;CSV (*.csv)"))
        if not path:
            return
        try:
            io.write_result(path, self.all_signals)
        except Exception as e:
            QMessageBox.warning(self, tr("Ergebnis exportieren"), str(e))
            return
        self.statusBar().showMessage(tr("Ergebnis gespeichert: {0}").format(path), 6000)

    def edit_scans(self):
        """Dialog „Bereiche scannen“; danach Liste und Matrix neu aufbauen und zur Matrix wechseln."""
        plcs = self.plcs or ([Plc(name="Demo", driver="s7")] if self.chk_demo.isChecked() else [])
        if not plcs:
            QMessageBox.information(self, tr("Bereiche scannen"), tr("In der Konfiguration ist keine Steuerung "
                                                                     "angelegt (oder „Demo“ einschalten)."))
            return
        dlg = ScanDialog(self, self.project.scans, plcs)
        if dlg.exec():
            self.project.scans = dlg.scans
            self._rebuild()
            self._mark_dirty()
            self.tabs.setCurrentIndex(1)

    def _confirm_discard(self):
        """Ungespeicherte Änderungen? Speichern, verwerfen oder abbrechen -> True = weitermachen."""
        if not self.dirty or not self.all_signals:
            return True
        r = QMessageBox.question(self, tr("IO-Check"), tr("Der Prüfstand ist nicht gespeichert. Jetzt speichern?"),
                                 QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                                 | QMessageBox.StandardButton.Cancel)
        if r == QMessageBox.StandardButton.Save:
            return self.save_project()
        return r == QMessageBox.StandardButton.Discard

    def closeEvent(self, ev):
        """Schließen: Lesen stoppen, von der Webseite abmelden, eigenen Webserver beenden."""
        if not self._confirm_discard():
            ev.ignore()
            return
        self._release_on_exit()
        self.stop_reading()
        try:
            import plc_web
            if plc_web.io_bridge() is self.bridge:
                plc_web.set_io_bridge(None)
        except Exception:
            pass
        if self.web is not None:
            self.web.stop()
            self.web = None
        ev.accept()

    # ------------------------------------------------------------------ Protokoll und Webseite
    def _conn(self):
        """Einstellungen der Konfiguration (für Projektname und Webserver)."""
        from plc_common import default_connection, load_config
        try:
            return load_config(self.project.config)[0] if self.project.config else default_connection()
        except Exception:
            return default_connection()

    def _new_config(self, path):
        """Konfigurationsdatei für den Prüfstand anlegen: Kopie der bisherigen Konfiguration (ohne deren Prüfstand –
        er wird gleich ersetzt) oder, ohne eine, eine neue mit den aktuellen Steuerungen."""
        from plc_common import Chart, default_connection, save_config
        src = self.project.config
        if src and os.path.isfile(src) and io.IoProject.load_ok(src):
            import shutil
            shutil.copyfile(src, path)
        else:
            if os.path.exists(path) and os.path.getsize(path):
                raise ValueError(tr("{0} ist keine Konfiguration des PLC Datenloggers.").format(os.path.basename(path)))
            save_config(default_connection(), [Chart()], [], path, plcs=list(self.plcs) or None, fresh=True)

    def show_hardware(self):
        """Hardware und Busteilnehmer (plc_hwinfo_dialog) für die erste S7-Steuerung des Prüfstands."""
        from plc_hwinfo_dialog import HwInfoDialog
        p = next((x for x in self.plcs if getattr(x, "driver", "") == "s7"), None)
        prm = p.params if p is not None else {}
        HwInfoDialog(self, str(prm.get("ip", "")), int(prm.get("rack", 0) or 0), int(prm.get("slot", 2) or 2)).exec()

    def _project_title(self):
        """Titel für Webseite und Protokoll: Projektname der Konfiguration, sonst Name der Datei."""
        name = self._conn().get("projekt", "") if self.project.config else ""
        if name or not self.project.path:
            return name
        base = os.path.basename(self.project.path)
        return base[:-len(io.EXTENSION)] if io.is_standalone(base) else os.path.splitext(base)[0]

    def make_protocol(self):
        """Abnahmeprotokoll (PDF) erzeugen und mit dem Standardprogramm öffnen."""
        if not self.all_signals:
            QMessageBox.information(self, tr("IO-Check"), tr("Zuerst eine IO-Liste importieren oder Bereiche scannen."))
            return
        base = os.path.splitext(self.project.path.replace(io.EXTENSION, ""))[0] if self.project.path else "io-check"
        path, _f = plc_filedlg.save_name(self, tr("Protokoll (PDF)"), base + "_protokoll.pdf", tr("PDF (*.pdf)"))
        if not path:
            return
        try:
            from plc_common import logo_paths
            io.write_protocol(path, self.all_signals, self._project_title(), self.project.path, self.plcs,
                              logo_paths(self._conn()), photos=self.act_photos_pdf.isChecked())
        except Exception as e:
            QMessageBox.warning(self, tr("Protokoll (PDF)"), str(e))
            return
        from PySide6.QtCore import QUrl
        from plc_branding import open_url
        open_url(QUrl.fromLocalFile(path))

    def make_summary(self, path=None):
        """Kurzbericht (PDF, nur Zusammenfassung mit Fortschrittsbalken) erzeugen und öffnen; ``path``: ohne Dialog
        (Tests)."""
        if not self.all_signals:
            QMessageBox.information(self, tr("IO-Check"), tr("Zuerst eine IO-Liste importieren oder Bereiche scannen."))
            return None
        if path is None:
            base = os.path.splitext(self.project.path.replace(io.EXTENSION, ""))[0] if self.project.path else "io-check"
            path, _f = plc_filedlg.save_name(self, tr("Kurzbericht (PDF)"), base + "_kurzbericht.pdf",
                                             tr("PDF (*.pdf)"))
            if not path:
                return None
            open_it = True
        else:
            open_it = False
        try:
            from plc_common import logo_paths
            io.write_summary(path, self.all_signals, self._project_title(), self.project.path, self.plcs,
                             logo_paths(self._conn()))
        except Exception as e:
            QMessageBox.warning(self, tr("Kurzbericht (PDF)"), str(e))
            return None
        if open_it:
            from PySide6.QtCore import QUrl
            from plc_branding import open_url
            open_url(QUrl.fromLocalFile(path))
        return path

    def show_mobile(self):
        """Adresse der Mobilseite mit QR-Code zeigen.

        Läuft im Programm schon ein Webserver (Logger), wird er verwendet; sonst startet der IO-Check einen eigenen mit
        den Einstellungen der Konfiguration (ist der Port belegt, einen der nächsten fünf).
        """
        try:
            import plc_web
        except Exception as e:
            QMessageBox.warning(self, tr("Mobil"), tr("Webserver nicht verfügbar: {0}").format(e))
            return
        srv = plc_web.RUNNING[0] if plc_web.RUNNING else None
        conn = self._conn()
        if srv is None:
            srv = plc_web.WebServer.from_conn(lambda: None, conn)
            port, err = srv.port, None
            for p in range(port, port + 6):             # Port belegt (z. B. Logger in einem anderen Programm)?
                srv.port = p
                try:
                    srv.start()
                    err = None
                    break
                except OSError as e:
                    err = e
                except Exception as e:                  # HTTPS: Zertifikat/Bibliothek
                    err = e
                    break
            if err is not None:
                QMessageBox.warning(self, tr("Mobil"), tr("Der Webserver konnte nicht gestartet werden: {0}").format(err))
                return
            self.web = srv
        url = srv.url() + "io"
        if srv.token and not srv.users:
            url += "?token=" + srv.token
        QApplication.clipboard().setText(url)
        lines = [tr("Im Browser des Smartphones oder Tablets öffnen (gleiches Netz):"), f"<p style='font-size:15pt'>"
                 f"<b>{url}</b></p>", tr("Die Adresse wurde in die Zwischenablage kopiert.")]
        if srv.users:
            lines.append(tr("Anmeldung mit den Benutzern des Webservers; der Anmeldename wird als Prüfer eingetragen."))
        else:
            lines.append("<span style='color:#c62828'>" + tr(
                "Ohne Benutzer kann jeder im Netz den Prüfstatus ändern. Benutzer im Konfigurationsprogramm (Reiter "
                "Webserver) anlegen – der Anmeldename wird dann als Prüfer eingetragen.") + "</span>")
        if srv.https:
            lines.append(tr("HTTPS-Fingerabdruck (SHA-256): {0}").format(srv.fingerprint()))
        lines.insert(1, tr("Oder den QR-Code mit der Kamera des Smartphones scannen."))
        self.mobile_dialog = qr_dialog(self, tr("IO-Check auf Smartphone/Tablet"), url, "<br>".join(lines))
        self.mobile_dialog.exec()

    # ------------------------------------------------------------------ Status
    def edit_photos(self):
        """Fotos des markierten Signals (bzw. des gerade geprüften) ansehen, hinzufügen, entfernen."""
        sigs = self.selected_signals()
        sig = sigs[0] if sigs else self.tracker.expected
        if sig is None:
            QMessageBox.information(self, tr("Fotos"), tr("Zuerst ein Signal in der Liste markieren."))
            return
        if not self.project.path:
            if QMessageBox.question(self, tr("Fotos"), tr("Die Fotos liegen in einem Ordner neben der Konfigurationsdatei. "
                                                          "Prüfstand jetzt speichern?")) \
                    != QMessageBox.StandardButton.Yes or not self.save_project():
                return
        dlg = PhotoDialog(self, sig, io.photo_dir(self.project.path))
        dlg.exec()
        if dlg.changed:
            self.model.refresh_rows([sig])
            self._mark_dirty()

    def selected_signals(self):
        """In der Tabelle markierte Signale (über den Filter auf die Zeilen des Modells umgerechnet)."""
        rows = sorted({self.proxy.mapToSource(i).row() for i in self.view.selectionModel().selectedRows()})
        return [self.model.signals[r] for r in rows]

    def set_selected_status(self, status):
        """Status der markierten Signale setzen (ohne Markierung: das gerade geprüfte Signal)."""
        sigs = self.selected_signals()
        if not sigs and self.tracker.expected is not None:
            sigs = [self.tracker.expected]
        self.set_status(sigs, status)

    def set_status(self, sigs, status):
        """Status setzen; bei „Fehler“ wird eine Bemerkung abgefragt."""
        if not sigs:
            return
        remark = None
        if status == "offen" and len(sigs) > 1:          # z. B. alle markiert (Strg+A) für eine neue Prüfrunde
            n = sum(1 for s in sigs if s.status != "offen" or s.remark)
            if n and QMessageBox.question(
                    self, tr("Zurücksetzen"),
                    tr("{0} Signale zurücksetzen?\n\nStatus, Prüfzeit, Prüfer und Bemerkung von {1} Signalen werden "
                       "gelöscht (Fotos bleiben).").format(len(sigs), n)) != QMessageBox.StandardButton.Yes:
                return
        if status == "fehler":
            text, ok = QInputDialog.getText(self, tr("Fehler"), tr("Bemerkung (z. B. Verdrahtung, Sensor defekt):"),
                                            text=sigs[0].remark)
            if not ok:
                return
            remark = text
        for s in sigs:
            io.set_status(s, status, remark=remark)
        self.model.refresh_rows(sigs)
        self.matrix.update()
        self._mark_dirty()

    def _signal_edited(self, sig):
        """Signal im Analogfeld geändert: Zeile neu zeichnen und speichern."""
        self.model.refresh_rows([sig])
        self._mark_dirty()

    # ------------------------------------------------------------------ Auswahl = erwartetes Signal
    def _row_changed(self, cur, _prev):
        """Andere Zeile gewählt: dieses Signal wird das erwartete (für Vertauschungen und Analogfeld)."""
        if not cur.isValid():
            return
        sig = self.model.signals[self.proxy.mapToSource(cur).row()]
        self._set_expected(sig)

    def _matrix_selected(self, sig):
        """In der Matrix gewählt: erwartetes Signal setzen und in der Tabelle markieren."""
        self._set_expected(sig)
        self._select_in_view(sig)

    def _select_in_view(self, sig):
        """Signal in der Tabelle markieren und hinscrollen, ohne die Auswahl-Signale auszulösen."""
        try:
            row = next(r for r, s in enumerate(self.model.signals) if s is sig)
        except StopIteration:
            return
        idx = self.proxy.mapFromSource(self.model.index(row, 0))
        if idx.isValid():
            self.view.selectionModel().blockSignals(True)
            self.view.selectRow(idx.row())
            self.view.selectionModel().blockSignals(False)
            self.view.scrollTo(idx)

    def _set_expected(self, sig):
        """Erwartetes (gerade geprüftes) Signal setzen: Tracker, Matrix, Analogfeld und Anzeige „Erwartet“."""
        if self.tracker.expected is not sig:
            sig.half = 0                                # Impuls für den Signalton neu beginnen
        self.tracker.expected = sig
        self.matrix.current = sig
        self.matrix.update()
        self.analog.set_signal(sig)
        txt = f"{sig.address} {sig.symbol}".strip()
        if sig.comment:
            txt += f" – {sig.comment}"
        self.lbl_expected.setText(tr("Erwartet: {0}").format(txt))

    def _change_clicked(self, row, _col):
        """Doppelklick auf einen Wechsel: dieses Signal wählen."""
        if 0 <= row < len(self.tracker.history):
            sig = self.tracker.history[row].sig
            self._set_expected(sig)
            self._select_in_view(sig)

    # ------------------------------------------------------------------ Lesen
    # ------------------------------------------------------------------ Hardware überwachen (S7-300/400)
    HW_INTERVAL_S = 15.0

    def _start_hw_watch(self, plcs, groups, demo):
        """Beim Lesen den Hardware-Zustand der S7-Steuerungen im Hintergrund abfragen (plc_hwinfo.HwMonitor)."""
        self._stop_hw_watch()
        if demo or not self.chk_hw.isChecked():
            return
        import plc_hwinfo
        targets = {}
        for idx in groups:
            p = plcs[idx]
            ip = str(p.params.get("ip", "") or "")
            if p.driver == "s7" and ip:
                targets[idx] = (ip, int(p.params.get("rack", 0) or 0), int(p.params.get("slot", 2) or 2))
        if targets:
            self.hw_monitor = plc_hwinfo.HwMonitor(targets, self.HW_INTERVAL_S,
                                                   reader=getattr(self, "hw_reader", None)).start()
            self._hw_version = 0

    def _stop_hw_watch(self):
        """Überwachung beenden und die Kennzeichnung der Signale aufheben."""
        mon = getattr(self, "hw_monitor", None)
        if mon is not None:
            mon.stop()
        self.hw_monitor = None
        changed = [s for s in self.all_signals if s.hw or s.hw_where]
        for s in changed:
            s.hw = s.hw_where = ""
        if changed:
            self.model.refresh_values()

    def _hw_watch_toggled(self, on):
        """„Hardware überwachen“ während des Lesens umgeschaltet."""
        if not self.readers:
            return
        if on:
            self._start_hw_watch(self.plcs, self.reader_signals, self.chk_demo.isChecked())
        else:
            self._stop_hw_watch()

    def _apply_hw(self):
        """Neuen Hardware-Zustand auf die Signale übertragen (Ort der Baugruppe, Störung) und melden."""
        import plc_hwinfo
        mon = self.hw_monitor
        self._hw_version = mon.version
        hit = set()
        for idx, sigs in self.reader_signals.items():
            hw = mon.results.get(idx)
            if hw is None:
                continue
            pl = plc_hwinfo.places(hw)
            for s in sigs:
                parts = io.s7_parts(s.address)
                p = plc_hwinfo.locate(pl, parts[0], parts[2]) if parts and parts[0] in ("E", "A") else None
                s.hw_where = p.where if p else ""
                s.hw = p.fault if p else ""
                if s.hw:
                    hit.add(id(s))
        self.model.refresh_values()
        if hit:
            self.statusBar().showMessage(tr("Hardware: {0} Signal(e) auf ausgefallenen Stationen oder gestörten "
                                            "Baugruppen (⛔)").format(len(hit)), 15000)

    def toggle_reading(self):
        """Lesen starten bzw. stoppen (Knopf und F5)."""
        if self.readers:
            self.stop_reading()
        else:
            self.start_reading()

    def start_reading(self):
        """Signale den Steuerungen zuordnen und je Steuerung einen Lese-Thread starten (Takt höchstens 200 ms)."""
        if not self.all_signals:
            QMessageBox.information(self, tr("IO-Check"), tr("Zuerst eine IO-Liste importieren oder Bereiche scannen."))
            return
        demo = self.chk_demo.isChecked()
        plcs = self.plcs or ([Plc(name="Demo", driver="s7")] if demo else [])
        if not plcs:
            QMessageBox.information(self, tr("IO-Check"), tr("In der Konfiguration ist keine Steuerung angelegt."))
            return
        sigs = self._signals_to_read()
        if not sigs:
            self.statusBar().showMessage(tr("Keine Signale angezeigt – nichts zu lesen."), 8000)
            return
        chosen = {id(s) for s in sigs}
        for s in self.all_signals:                     # nicht gelesene Signale ohne (veralteten) Wert
            if id(s) not in chosen:
                s.value, s.error = math.nan, ""
        self.model.refresh_values()
        groups, unknown = io.assign_plcs(sigs, plcs)
        if unknown:
            self.statusBar().showMessage(tr("Unbekannte Steuerung in der IO-Liste: {0}").format(", ".join(unknown)),
                                         10000)
        self.queue = queue.Queue()
        self.reader_signals = groups
        self.plc_state = {}
        for idx, sigs in groups.items():
            r = io.IoReader(idx, plcs[idx], sigs, self.queue, interval_ms=min(plcs[idx].intervall_ms, 200), demo=demo)
            r.start()
            self.readers.append(r)
        self._start_hw_watch(plcs, groups, demo)
        self.act_run.setText(tr("■ Lesen stoppen"))
        self.chk_demo.setEnabled(False)

    def _signals_to_read(self):
        """Zu lesende Signale: alle oder mit „Nur angezeigte lesen“ die Zeilen, die die Filter gerade zeigen."""
        if not self.chk_visible.isChecked():
            return list(self.all_signals)
        sigs = self.model.signals
        return [sigs[self.proxy.mapToSource(self.proxy.index(r, 0)).row()] for r in range(self.proxy.rowCount())]

    def _reading_filter_changed(self, *_):
        """Filter oder „Nur angezeigte lesen“ geändert: läuft das Lesen, kurz verzögert mit der neuen Auswahl neu
        starten (beim Tippen im Suchfeld nicht bei jedem Buchstaben)."""
        if self.readers and (self.chk_visible.isChecked() or self.sender() is self.chk_visible):
            self._restart_timer.start(600)

    def _restart_reading(self):
        """Lese-Threads mit der aktuellen Auswahl neu starten (die alten beenden sich im Hintergrund)."""
        if not self.readers:
            return
        for r in self.readers:
            r.stop()
        self.readers = []
        self.start_reading()
        if not self.readers:                           # nichts zu lesen: Anzeige wie gestoppt
            self.stop_reading()

    def stop_reading(self):
        """Alle Lese-Threads beenden und die Anzeige der Steuerungen zurücksetzen."""
        if hasattr(self, "tone"):
            self.tone.stop()
        for r in self.readers:
            r.stop()
        # insgesamt kurz warten (sauberes Trennen); hängt ein Thread im Verbindungsaufbau, endet er von selbst – seine
        # späten Werte gehen in die alte Warteschlange (start_reading legt eine neue an)
        deadline = time.monotonic() + 0.5
        for r in self.readers:
            r.join(max(0.0, deadline - time.monotonic()))
        self.readers = []
        self._stop_hw_watch()
        self.act_run.setText(tr("▶ Lesen starten"))
        self.chk_demo.setEnabled(True)
        self.plc_state = {}
        self.lbl_plc.setText("")
        self.bridge.set_plc_state([])

    # ------------------------------------------------------------------ Ausgänge setzen
    def _out_way(self):
        """Weg zum Setzen: "direkt" (Prozessabbild) oder "override" (über den Override-DB)."""
        return self.out_opts.get("weg", "direkt")

    def _set_out_opt(self, **changes):
        """Einstellung zum Setzen der Ausgänge ändern (wird im Prüfstand gespeichert)."""
        self.out_opts.update(changes)
        self._publish_outputs()
        self._mark_dirty()

    def _publish_outputs(self):
        """Freigabe und Weg an die Webseite (Smartphone) melden."""
        bridge = getattr(self, "bridge", None)
        if bridge is not None and hasattr(self, "chk_write"):
            bridge.set_outputs(self.chk_write.isChecked(), self._out_way())

    def _web_write(self, sig, value, user):
        """Ausgang von der Webseite setzen (die Rückfrage hat die Webseite gestellt): wie am PC, Prüfer = Anmeldename."""
        from plc_treiber.base import parse_write_value
        if not self.chk_write.isChecked() or not self.readers:
            self.statusBar().showMessage(tr("{0}: Ausgang {1} nicht geschrieben – am PC „Ausgänge schreiben“ "
                                            "einschalten und lesen").format(user, sig.address), 8000)
            return
        if "v" in value:
            raw, demo, shown = (1 if value["v"] else 0), float(bool(value["v"])), str(int(bool(value["v"])))
        else:
            eng = value["eng"]
            try:
                raw = parse_write_value(str(io.unscale(sig, eng)), sig.dtype if sig.dtype != "BOOL" else "INT")
            except ValueError as e:
                self.statusBar().showMessage(f"{user}: {sig.address}: {e}", 8000)
                return
            demo = float(raw)
            shown = tr("{0} {1} (SPS-Wert {2})").format(f"{eng:g}", sig.unit, raw).replace("  ", " ")
        steps = self._steps(sig, raw)
        if isinstance(steps, str):
            self.statusBar().showMessage(f"{user}: {steps}", 8000)
            return
        self._submit([(sig, steps, demo, f"{sig.address} {sig.symbol}".strip(), shown)], user=user)

    def _write_toggled(self, on):
        """Freigabe ein/aus; beim Ausschalten werden gesetzte Overrides aufgehoben."""
        self._publish_outputs()
        self.chk_write.setStyleSheet("QCheckBox { color: #c62828; font-weight: bold; }" if on else "")
        if not on and any(s.forced for s in self.all_signals) and self.readers:
            self.release_outputs()

    def _fill_outputs_menu(self):
        """Menü „Ausgänge …“: Weg wählen, Override-Baustein erzeugen, alle Overrides aufheben."""
        m = self.outputs_menu
        m.clear()
        way = self._out_way()
        for key, text, tip in (
                ("direkt", tr("Direkt ins Prozessabbild"),
                 tr("Ausgang direkt schreiben – hält nur, wenn das SPS-Programm den Ausgang nicht selbst schreibt "
                    "(z. B. CPU in STOP mit freigegebenen Ausgängen, leeres Programm)")),
                ("override", tr("Über Override-DB"),
                 tr("Wert und Freigabe in einen Datenbaustein schreiben; ein Baustein am Ende von OB1 überschreibt "
                    "die freigegebenen Ausgänge (wirkt auch bei laufendem Programm)"))):
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(way == key)
            a.setToolTip(tip)
            a.triggered.connect(lambda _=False, k=key: self._set_out_opt(weg=k))
        m.addSeparator()
        m.addAction(tr("Override-Baustein erzeugen …"), self.make_override_source)
        a = m.addAction(tr("Alle Overrides aufheben"), self.release_outputs)
        a.setEnabled(way == "override" and bool(self.out_opts.get("aufbau")))
        m.setToolTipsVisible(True)

    def _outputs_table_menu(self, menu, sigs):
        """Einträge „Ausgang setzen“ im Kontextmenü der Signalliste (nur mit Freigabe „Ausgänge schreiben“)."""
        outs = [s for s in sigs if s.kind in ("DO", "AO")]
        if not outs:
            return
        menu.addSeparator()
        on = self.chk_write.isChecked()
        digital = [s for s in outs if s.kind == "DO"]
        analog = [s for s in outs if s.kind == "AO"]
        tip = "" if on else tr("Zuerst „Ausgänge schreiben“ in der Werkzeugleiste einschalten")
        for v in (1, 0):
            a = menu.addAction(tr("✋ Ausgang setzen: {0} ({1})").format(v, len(digital)),
                               lambda _=False, d=digital, x=v: self.write_outputs(d, x))
            a.setEnabled(on and bool(digital))
            a.setToolTip(tip)
        a = menu.addAction(tr("✋ Analogwert schreiben …"), lambda: self.write_analog(analog[0]))
        a.setEnabled(on and len(analog) == 1)
        a.setToolTip(tip or ("" if len(analog) == 1 else tr("Genau einen Analogausgang markieren")))
        if self._out_way() == "override":
            forced = [s for s in outs if s.forced]
            a = menu.addAction(tr("Override aufheben ({0})").format(len(forced)),
                               lambda: self.release_outputs(forced))
            a.setEnabled(bool(forced))

    def _plc_index(self, sig):
        """Index der Steuerung eines Signals (wie io.assign_plcs) oder None."""
        plcs = self.plcs or ([Plc(name="Demo", driver="s7")] if self.chk_demo.isChecked() else [])
        if not plcs:
            return None
        if not sig.plc:
            return 0
        return next((i for i, p in enumerate(plcs) if p.name == sig.plc), None)

    def _reader_for(self, idx):
        """Laufender Lese-Thread der Steuerung ``idx`` oder None."""
        return next((r for r in self.readers if r.idx == idx and r.is_alive()), None)

    def _driver_id(self, idx):
        """Treiber der Steuerung ``idx`` (Demo: s7)."""
        plcs = self.plcs or [Plc(name="Demo", driver="s7")]
        return plcs[idx].driver if idx is not None and idx < len(plcs) else "s7"

    # Override über Variablen statt DB: Logix (clx) und TwinCAT (ads) – Art des gespeicherten Aufbaus je Treiber
    TAG_OVERRIDE = {"clx": "logix", "ads": "twincat"}

    def _tag_layout(self, idx):
        """(Ausgangsadressen, Name) des gespeicherten Variablen-Overrides (Logix/TwinCAT) der Steuerung ``idx``."""
        plcs = self.plcs or [Plc(name="Demo", driver="s7")]
        name = plcs[idx].name if idx is not None and idx < len(plcs) else ""
        info = (self.out_opts.get("aufbau") or {}).get(name)
        if not isinstance(info, dict) or info.get("art") != self.TAG_OVERRIDE.get(self._driver_id(idx)):
            return [], ""
        return list(info.get("adressen") or []), info.get("name") or ""

    def _release_steps(self, sig):
        """Schreibschritt zum Aufheben des Overrides eines Signals (nach Treiber) oder None."""
        import plc_override as ov
        idx = self._plc_index(sig)
        drv = self._driver_id(idx)
        if drv in self.TAG_OVERRIDE:
            addresses, name = self._tag_layout(idx)
            if not addresses:
                return None
            return (ov.logix_release_steps(sig, addresses, name or ov.LOGIX_NAME) if drv == "clx"
                    else ov.tc_release_steps(sig, addresses, name or ov.TC_GVL))
        db, entries, dbname = self._layout_for(idx)
        return ov.release_steps(sig, entries, db, dbname) if db else None

    def _layout_for(self, idx):
        """(DB, Einträge, symbolischer DB-Name) des gespeicherten Override-Aufbaus der Steuerung ``idx`` oder
        (None, [], ""). Der Name gilt nur mit dem Treiber tia (dann wird symbolisch geschrieben)."""
        import plc_override as ov
        plcs = self.plcs or [Plc(name="Demo", driver="s7")]
        name = plcs[idx].name if idx is not None and idx < len(plcs) else ""
        info = (self.out_opts.get("aufbau") or {}).get(name)
        if not isinstance(info, dict):
            return None, [], ""
        dbname = info.get("name", "") if self._driver_id(idx) == "tia" else ""
        return int(info.get("db", 0)), ov.layout(info.get("adressen") or []), dbname

    def _steps(self, sig, raw):
        """Schreibschritte für ein Signal nach dem gewählten Weg; Fehlertext statt Liste, wenn nicht möglich."""
        import plc_override as ov
        if self._out_way() != "override":
            return ov.direct_steps(sig, raw, self._driver_id(self._plc_index(sig)))
        idx = self._plc_index(sig)
        drv = self._driver_id(idx)
        if drv not in ("s7", "tia", "clx", "ads"):
            return tr("{0}: Override gibt es nur für Siemens S7 (Treiber s7 und tia), Logix (clx) und TwinCAT (ads) – "
                      "unter „Ausgänge …“ „Direkt ins Prozessabbild“ wählen").format(sig.address)
        if drv in self.TAG_OVERRIDE:
            addresses, name = self._tag_layout(idx)
            if not addresses:
                steps = None
            elif drv == "clx":
                steps = ov.logix_steps(sig, raw, addresses, name or ov.LOGIX_NAME)
            else:
                steps = ov.tc_steps(sig, raw, addresses, name or ov.TC_GVL)
        else:
            db, entries, dbname = self._layout_for(idx)
            steps = ov.override_steps(sig, raw, entries, db, dbname) if db else None
        if steps is None:
            return tr("{0} ist nicht im Override-DB – Override-Baustein neu erzeugen und in die Steuerung laden").format(
                sig.address)
        return steps

    def _check_writable(self):
        """Freigabe und laufendes Lesen prüfen (Schreiben läuft über die Lese-Verbindung)."""
        if not self.chk_write.isChecked():
            QMessageBox.information(self, tr("Ausgänge schreiben"),
                                    tr("Zuerst „Ausgänge schreiben“ in der Werkzeugleiste einschalten."))
            return False
        if not self.readers:
            QMessageBox.information(self, tr("Ausgänge schreiben"),
                                    tr("Geschrieben wird über die Verbindung zum Lesen – zuerst „Lesen starten“."))
            return False
        return True

    def _confirm_write(self, lines):
        """Sicherheitsabfrage vor dem Schreiben (Vorgabe: Nein)."""
        way = (tr("über Override-DB") if self._out_way() == "override" else tr("direkt ins Prozessabbild"))
        shown = lines[:12] + ([tr("… und {0} weitere").format(len(lines) - 12)] if len(lines) > 12 else [])
        box = QMessageBox(QMessageBox.Icon.Warning, tr("Ausgänge schreiben"),
                          tr("Folgende Ausgänge setzen ({0})?").format(way) + "\n\n" + "\n".join(shown) + "\n\n" +
                          tr("Achtung: Antriebe und Ventile können sich bewegen!"),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _submit(self, jobs, user=None):
        """Schreibaufträge [(Signal, Schritte, Demo-Wert, Text, Wert-Text)] an die Lese-Threads geben; ``user``: Prüfer
        auf der Webseite (sonst der angemeldete Windows-/Linux-Benutzer)."""
        missing = []
        for sig, steps, demo_value, text, shown in jobs:
            r = self._reader_for(self._plc_index(sig))
            if r is None:                          # Steuerung wird nicht gelesen (z. B. nur angezeigte lesen)
                missing.append(sig.address)
                continue
            self._write_no += 1
            self.pending_writes[self._write_no] = (sig, text, shown, user)
            r.submit(self._write_no, sig, steps, demo_value)
        if missing:
            self.statusBar().showMessage(tr("Keine Verbindung zur Steuerung von {0} – zuerst „Lesen starten“.").format(
                ", ".join(missing)), 8000)

    def write_outputs(self, sigs, value):
        """Digitalausgänge auf 0/1 setzen (nach Bestätigung)."""
        if not sigs or not self._check_writable():
            return
        jobs, lines, errors = [], [], []
        for s in sigs:
            steps = self._steps(s, 1 if value else 0)
            if isinstance(steps, str):
                errors.append(steps)
                continue
            jobs.append((s, steps, 1.0 if value else 0.0, f"{s.address} {s.symbol}".strip(), str(int(bool(value)))))
            lines.append(f"{s.address}  {s.symbol}  :=  {int(bool(value))}".replace("    ", "  "))
        if errors:
            QMessageBox.warning(self, tr("Ausgänge schreiben"), "\n".join(errors))
        if jobs and self._confirm_write(lines):
            self._submit(jobs)

    def write_analog(self, sig, eng=None):
        """Analogausgang in technischer Einheit schreiben: Umrechnung auf den SPS-Wert über den Messbereich des Signals
        (z. B. 0 … 100 bar -> 0 … 27648)."""
        from plc_treiber.base import parse_write_value
        if not self._check_writable():
            return
        lo, hi = sorted((sig.eng_min, sig.eng_max))
        if eng is None:
            cur = io.scale(sig, sig.value) if not math.isnan(sig.value) else lo
            eng, ok = QInputDialog.getDouble(
                self, tr("Analogwert schreiben"),
                tr("{0} {1}\nWert in {2} ({3} … {4}):").format(sig.address, sig.symbol, sig.unit or tr("Einheit"),
                                                               f"{lo:g}", f"{hi:g}"),
                min(max(cur, lo), hi), lo, hi, 3)
            if not ok:
                return
        raw = io.unscale(sig, eng)
        try:
            raw = parse_write_value(str(raw), sig.dtype if sig.dtype != "BOOL" else "INT")
        except ValueError as e:
            QMessageBox.warning(self, tr("Analogwert schreiben"), str(e))
            return
        steps = self._steps(sig, raw)
        if isinstance(steps, str):
            QMessageBox.warning(self, tr("Analogwert schreiben"), steps)
            return
        shown = tr("{0} {1} (SPS-Wert {2})").format(f"{eng:g}", sig.unit, raw).replace("  ", " ")
        if self._confirm_write([f"{sig.address}  {sig.symbol}  :=  {shown}"]):
            self._submit([(sig, steps, float(raw), f"{sig.address} {sig.symbol}".strip(), shown)])

    def release_outputs(self, sigs=None, user=None):
        """Overrides aufheben (Freigabe 0): die übergebenen Signale oder alle Ausgänge im Override-DB."""
        if self._out_way() != "override":
            for s in (sigs if sigs is not None else self.all_signals):
                s.forced = ""
            self.model.refresh_values()
            return
        jobs, seen = [], set()
        # ohne Auswahl: alle Ausgänge im Override, auch solche, die gerade nicht angezeigt werden
        for s in (sigs if sigs is not None else [x for x in self.all_signals if x.kind in ("DO", "AO")]):
            steps = self._release_steps(s)
            key = (self._plc_index(s), steps[0][0]) if steps else None
            if steps and key not in seen:
                seen.add(key)
                jobs.append((s, steps, None, f"{s.address} {s.symbol}".strip(), ""))
        if jobs:
            self._submit(jobs, user=user)

    def _written(self, token, error):
        """Ergebnis eines Schreibauftrags: Signal kennzeichnen, Statusleiste, Ereignisprotokoll."""
        info = self.pending_writes.pop(token, None)
        if info is None:
            return
        sig, text, shown, user = info
        if error:
            self.statusBar().showMessage((f"{user}: " if user else "") + tr("{0}: nicht geschrieben – {1}").format(
                text, error), 10000)
            return
        way = "Override-DB" if self._out_way() == "override" else tr("direkt")
        if shown:
            sig.forced = shown
            msg = tr("IO-Check: Ausgang {0} := {1} ({2})").format(text, shown, way)
        else:
            sig.forced = ""
            msg = tr("IO-Check: Override von {0} aufgehoben").format(text)
        self.statusBar().showMessage(f"{user}: {msg}" if user else msg, 8000)
        self.model.refresh_rows([sig])
        self.matrix.update()
        try:
            from plc_events import EventLog, event_log_path
            EventLog(event_log_path(self._conn())).note(msg, user=user or io.user_name())
        except Exception as e:
            self.statusBar().showMessage(msg + "  " + tr("(Ereignisprotokoll: {0})").format(e), 8000)

    def _release_on_exit(self):
        """Beim Schließen: gesetzte Overrides aufheben und kurz auf die Antwort warten."""
        if self._out_way() != "override" or not self.readers or not any(s.forced for s in self.all_signals):
            return
        self.release_outputs()
        deadline = time.monotonic() + 3.0
        while self.pending_writes and time.monotonic() < deadline:
            QApplication.processEvents()
            self._tick()
            time.sleep(0.05)

    def make_override_source(self, path=None, fmt=None, db=None, fc=None, plc_idx=0):
        """Override-DB und -Baustein (SCL/AWL) aus den Ausgängen der IO-Liste erzeugen, speichern und den Aufbau im
        Prüfstand festhalten (der IO-Check schreibt dann genau dorthin)."""
        import plc_override as ov
        plcs = self.plcs or [Plc(name="Demo", driver="s7")]
        if path is None:
            dlg = OverrideDialog(self, plcs, self.out_opts)
            if not dlg.exec():
                return
            fmt, db, fc, plc_idx, path = dlg.fmt, dlg.db, dlg.fc, dlg.plc_idx, dlg.path
            if not path:
                return
        fmt = fmt or self.out_opts.get("format", "tia_scl")
        if fmt in ov.LOGIX_FORMATS:
            return self._make_logix_override(path, fmt, plc_idx)
        if fmt in ov.TC_FORMATS:
            return self._make_twincat_override(path, fmt, plc_idx)
        db = int(db or self.out_opts.get("db", 100))
        fc = int(fc or self.out_opts.get("fc", 100))
        sigs = [s for s in self.all_signals if self._plc_index(s) == plc_idx]
        addresses = ov.outputs(sigs)
        comments = {}
        for s in sigs:
            p = ov.output_parts(s.address)
            if p:
                comments.setdefault(ov.canon(*p), " ".join(x for x in (s.symbol, s.comment) if x))
        entries = ov.layout(addresses, comments)
        symbolic = fmt == "tia_scl" and plcs[plc_idx].driver == "tia"     # Treiber tia: DB symbolisch, optimiert
        text = ov.source(entries, fmt, db, fc, de=ov.german(s.address for s in sigs), symbolic=symbolic)
        try:
            with open(path, "w", encoding="utf-8" if fmt == "tia_scl" else "cp1252", errors="replace",
                      newline="\r\n") as f:
                f.write(text)
        except OSError as e:
            QMessageBox.warning(self, tr("Override-Baustein"), tr("Speichern fehlgeschlagen: {0}").format(e))
            return
        layouts = dict(self.out_opts.get("aufbau") or {})
        layouts[plcs[plc_idx].name] = {"db": db, "adressen": addresses}
        if fmt == "tia_scl":
            layouts[plcs[plc_idx].name]["name"] = "IO_Override_DB"
        self._set_out_opt(format=fmt, db=db, fc=fc, aufbau=layouts, weg="override")
        self.statusBar().showMessage(tr("Override-Baustein für {0} Ausgänge gespeichert: {1}").format(
            len(entries), path), 10000)
        return path

    def _make_logix_override(self, path, fmt, plc_idx):
        """Override für Logix (Treiber clx): L5X-Routine bzw. Structured Text speichern, Aufbau festhalten."""
        import plc_override as ov
        plcs = self.plcs or [Plc(name="Demo", driver="s7")]
        sigs = [s for s in self.all_signals if self._plc_index(s) == plc_idx]
        addresses = ov.logix_outputs(sigs)
        text = ov.logix_source(sigs, addresses, fmt)
        try:
            with open(path, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(text)
        except OSError as e:
            QMessageBox.warning(self, tr("Override-Baustein"), tr("Speichern fehlgeschlagen: {0}").format(e))
            return
        layouts = dict(self.out_opts.get("aufbau") or {})
        layouts[plcs[plc_idx].name] = {"art": "logix", "name": ov.LOGIX_NAME, "adressen": addresses}
        self._set_out_opt(format=fmt, aufbau=layouts, weg="override")
        self.statusBar().showMessage(tr("Override-Baustein für {0} Ausgänge gespeichert: {1}").format(
            len(addresses), path), 10000)
        return path

    def _make_twincat_override(self, path, fmt, plc_idx):
        """Override für TwinCAT (Treiber ads): P_IoOverride.TcPOU und GVL_IoOverride.TcGVL im Ordner von ``path``
        bzw. eine Textdatei mit beidem; Aufbau festhalten."""
        import plc_override as ov
        plcs = self.plcs or [Plc(name="Demo", driver="s7")]
        sigs = [s for s in self.all_signals if self._plc_index(s) == plc_idx]
        addresses = ov.logix_outputs(sigs)
        files = ov.tc_source(sigs, addresses, fmt)
        folder = os.path.dirname(os.path.abspath(path))
        written = []
        try:
            for name, text in files.items():
                target = path if fmt == "tc_st" else os.path.join(folder, name)
                with open(target, "w", encoding="utf-8", newline="\r\n") as f:
                    f.write(text)
                written.append(target)
        except OSError as e:
            QMessageBox.warning(self, tr("Override-Baustein"), tr("Speichern fehlgeschlagen: {0}").format(e))
            return
        layouts = dict(self.out_opts.get("aufbau") or {})
        layouts[plcs[plc_idx].name] = {"art": "twincat", "name": ov.TC_GVL, "adressen": addresses}
        self._set_out_opt(format=fmt, aufbau=layouts, weg="override")
        self.statusBar().showMessage(tr("Override-Baustein für {0} Ausgänge gespeichert: {1}").format(
            len(addresses), ", ".join(written)), 10000)
        return written[0]

    def _tick(self):
        """Timer (150 ms): Meldungen der Lese-Threads verarbeiten (Status, Werte -> Tracker), Webbefehle übernehmen,
        Anzeige aktualisieren.
        """
        mon = getattr(self, "hw_monitor", None)
        if mon is not None and mon.version != self._hw_version:
            self._apply_hw()
        got = False
        while True:
            try:
                msg = self.queue.get_nowait()
            except queue.Empty:
                break
            if msg[0] == "status":
                self.plc_state[msg[1]] = (msg[2], msg[3])
                self._show_plc_state()
            elif msg[0] == "written":
                self._written(msg[2], msg[3])
            elif msg[0] == "values":
                _k, idx, ts, values, errors = msg
                for k, (sig, v) in enumerate(zip(self.reader_signals.get(idx, []), values)):
                    self.tracker.feed(sig, v, ts, errors.get(k, ""))
                got = True
        tone = self.cb_tone.currentData()
        if self.tracker.pop_pulses() and tone == "wechsel":
            play_ok_tone()
        exp = self.tracker.expected                    # Dauerton, solange das gewählte Digitalsignal 1 ist
        self.tone.set(tone == "dauer" and bool(self.readers) and exp is not None and exp.binary and exp.value == 1)
        changed = self.tracker.pop_status_changes() + self._web_commands()
        self.tracker.watched = self.bridge.watched()
        if changed:
            self.model.refresh_rows(changed)
            self._mark_dirty()
        if got or self.readers:
            self.model.refresh_values()
            self.matrix.update()
            self.analog.refresh()
            self._refresh_changes()

    def _web_commands(self):
        """Befehle der Webseite (Smartphone/Tablet) übernehmen; Prüfer = Anmeldename. Rückgabe: geänderte Signale."""
        out = []
        while True:
            try:
                cmd, sig, value, user = self.bridge.commands.get_nowait()
            except queue.Empty:
                break
            if cmd == "status":
                status, remark = value
                io.set_status(sig, status, remark=remark, checker=user)
            elif cmd == "point":
                self.tracker.take_point(sig, value, checker=user)
            elif cmd == "remark":
                sig.remark = value
            elif cmd == "photo":
                try:
                    io.add_photo(sig, io.photo_dir(self.project.path), value)
                except (OSError, ValueError) as e:
                    self.statusBar().showMessage(tr("Foto von {0} nicht gespeichert: {1}").format(user, e), 8000)
                    continue
            elif cmd == "photo_del":
                io.remove_photo(sig, io.photo_dir(self.project.path), value)
            elif cmd == "out":
                self._web_write(sig, value, user)
                continue
            elif cmd == "out_rel":
                self.release_outputs([sig], user=user)
                continue
            out.append(sig)
            self.statusBar().showMessage(tr("{0}: {1} – {2}").format(user, sig.label, tr(io.STATUS[sig.status])), 5000)
        if out:
            self.matrix.update()
            if self.analog.sig in out:
                self.analog.refresh()
        return out

    def _show_plc_state(self):
        """Zustand der Steuerungen in der Statusleiste (farbige Punkte) und für die Webseite."""
        colors = {"ok": "#2e7d32", "verbinde": "#b8860b", "fehler": "#c62828", "aus": "#7d8590"}
        parts = []
        plcs = self.plcs or [Plc(name="Demo", driver="s7")]
        for idx, (state, text) in sorted(self.plc_state.items()):
            name = plcs[idx].name if idx < len(plcs) else "?"
            parts.append(f"<span style='color:{colors.get(state, '#000')}'>●</span> {escape(name)}")
            if state == "fehler":
                self.statusBar().showMessage(f"{name}: {text}", 6000)
        self.lbl_plc.setText(" &nbsp; ".join(parts))
        self.bridge.set_plc_state([(plcs[i].name if i < len(plcs) else "?", st, t)
                                   for i, (st, t) in sorted(self.plc_state.items())])
        self.lbl_plc.setToolTip("\n".join(f"{plcs[i].name if i < len(plcs) else '?'}: {t}"
                                          for i, (_s, t) in sorted(self.plc_state.items())))

    def _refresh_changes(self):
        """Liste der Wechsel und großes Feld „zuletzt bewegt“ aktualisieren; bei einer möglichen Vertauschung roter
        Hinweis (10 s) und Signalton.
        """
        hist = self.tracker.history
        head = hist[0] if hist else None
        if head is self._hist_seen:
            if self.lbl_swap.isVisible() and time.time() > self._swap_until:
                self.lbl_swap.setVisible(False)
            return
        # neue Wechsel seit dem letzten Aufruf
        new = []
        for ch in hist:
            if ch is self._hist_seen:
                break
            new.append(ch)
        self._hist_seen = head
        swap = next((c for c in new if c.expected is not None), None)
        if swap is not None:
            self._swap_until = time.time() + 10.0
            self.lbl_swap.setText("⚠ " + swap.note)
            self.lbl_swap.setVisible(True)
            if not self.side.isVisible():             # Seitenleiste ausgeblendet: Hinweis in der Statuszeile
                self.statusBar().showMessage("⚠ " + swap.note, 10000)
            QApplication.beep()
        elif time.time() > self._swap_until:
            self.lbl_swap.setVisible(False)
        if head is not None:
            self.last_big.setText(f"{escape(head.sig.label)}: {escape(self._change_text(head))}"
                                  + (f"<br><span style='font-size:9pt;font-weight:normal'>{escape(head.sig.comment)}"
                                     "</span>"
                                     if head.sig.comment else ""))
        self.changes.setRowCount(len(hist))
        for r, ch in enumerate(hist):
            t = time.strftime("%H:%M:%S", time.localtime(ch.ts)) + f".{int(ch.ts * 10) % 10}"
            label = f"{ch.sig.address} {ch.sig.symbol}".strip()
            items = (QTableWidgetItem(t), QTableWidgetItem(label), QTableWidgetItem(self._change_text(ch)))
            tip = ch.sig.comment + (f"\n{ch.note}" if ch.note else "")
            for c, it in enumerate(items):
                it.setToolTip(tip)
                if ch.expected is not None:
                    it.setBackground(QColor("#ffcdd2"))
                    it.setForeground(QColor("#000000"))
                self.changes.setItem(r, c, it)

    @staticmethod
    def _change_text(ch):
        """Wechsel als Text: digital „0 → 1“, analog skaliert mit Einheit."""
        s = ch.sig
        if s.binary:
            return f"{int(ch.old)} → {int(ch.new)}"
        unit = f" {s.unit}" if s.unit else ""
        return f"{io.scale(s, ch.old):.4g} → {io.scale(s, ch.new):.4g}{unit}"


def qr_pixmap(text, size=260):
    """QR-Code als Bild (QPixmap), dunkle Module schwarz auf weiß mit Ruhezone."""
    from PySide6.QtGui import QImage, QPixmap
    import plc_qr
    m = plc_qr.encode(text)
    n, border = len(m), 4
    scale = max(2, size // (n + 2 * border))
    img = QImage((n + 2 * border) * scale, (n + 2 * border) * scale, QImage.Format.Format_RGB32)
    img.fill(QColor("#ffffff"))
    p = QPainter(img)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#000000"))
    for y, row in enumerate(m):
        for x, dark in enumerate(row):
            if dark:
                p.drawRect((x + border) * scale, (y + border) * scale, scale, scale)
    p.end()
    return QPixmap.fromImage(img)


def qr_dialog(parent, title, url, html):
    """Dialog mit QR-Code, Adresse (zum Kopieren) und Hinweisen."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    lay = QHBoxLayout(dlg)
    qr = QLabel()
    try:
        qr.setPixmap(qr_pixmap(url))
    except ValueError:
        qr.setText(tr("(Adresse zu lang für einen QR-Code)"))
    qr.setToolTip(url)
    lay.addWidget(qr, 0, Qt.AlignmentFlag.AlignTop)
    right = QVBoxLayout()
    info = QLabel(html)
    info.setTextFormat(Qt.TextFormat.RichText)
    info.setWordWrap(True)
    info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    info.setMinimumWidth(360)
    right.addWidget(info, 1)
    bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    b_copy = bb.addButton(tr("Adresse kopieren"), QDialogButtonBox.ButtonRole.ActionRole)
    b_copy.clicked.connect(lambda: QApplication.clipboard().setText(url))
    bb.rejected.connect(dlg.reject)
    right.addWidget(bb)
    lay.addLayout(right, 1)
    return dlg


def run_iocheck(arg=None, demo=False):
    """Eigenständiger Aufruf (PLCIOCheck.exe bzw. plc_logger.py --iocheck [Konfiguration | *.iocheck.json]).

    Ohne Datei erscheint das Startbild mit den zuletzt benutzten Prüfständen und Konfigurationen (eine Konfiguration
    beginnt einen neuen Prüfstand mit deren Steuerungen)."""
    import sys
    from plc_about import install_help
    from plc_branding import app_icon, set_windows_app_id
    from plc_common import last_config_path
    from plc_i18n import install_qt
    set_windows_app_id("PLCDatenlogger.IOCheck")
    from plc_common import qt_platform_setup
    qt_platform_setup()                      # Linux/Wayland: über XWayland (siehe dort)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    install_qt(app)
    app.setWindowIcon(app_icon(program="iocheck"))
    if not arg:
        from plc_splash import choose
        start, res = choose("iocheck", last_config_path())
        start.close()
        if res is None:
            return 0
        arg, demo = res["path"], demo or res["demo"]
    project = arg if arg and arg.endswith(".json") and _is_project(arg) else ""
    config = arg if arg and not project else last_config_path()
    win = IoCheckWindow(config_path=config, demo=demo, project_path=project)
    win.show()
    install_help(app)
    return app.exec()


def _is_project(path):
    """True, wenn die JSON-Datei ein Prüfstand ist (Kennung im Dateianfang) – sonst gilt sie als Konfiguration."""
    try:
        with open(path, encoding="utf-8") as f:
            return f'"format": "{io.FORMAT}"' in f.read(400)
    except OSError:
        return False
