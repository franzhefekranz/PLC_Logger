# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""PLC Datenlogger – Oberfläche (PySide6 + pyqtgraph).

Die Oberfläche zeigt die Messwerte des Recorders (plc_recorder.py) als y-t-Diagramme an. Aufgezeichnet wird
im Recorder – in eigenen Threads, nicht in der Oberfläche; das Fenster bleibt dadurch flüssig.

Online : aktuelle Werte laufen fortlaufend durch das Zeitfenster, Logging in CSV.
Offline: Ansicht eingefroren; per Scrollbar/Maus in der Zeit zurückscrollen.
         Zwei Lineale (L1/L2) zeigen t- und y-Werte sowie das Delta.
Diagramme liegen auf Seiten (Dock-Fenster/Tabs); mehrere Diagramme je Seite (untereinander, nebeneinander
oder als Raster) mit Mindesthöhe und Scrollleiste. Seiten lassen sich per Drag & Drop neben-/untereinander,
als Tabs oder frei schwebend anordnen. Berechnete Variablen werten Formeln aus den Messwerten aus.
Mehrere Steuerungen werden gleichzeitig gelesen; je Steuerung zeigt eine Status-LED den Verbindungszustand.

Aufbau der Datei (von oben nach unten)
--------------------------------------
* CSV/ZIP lesen und aneinanderhängen: plc_csvjoin.
* BarStrip:          schmale Balken für Aktualwerte neben einem Diagramm.
* Legende:           CurveLegend (Klicks), CurveSample/BoolSample (Muster, BOOL als Zeitverlauf).
* ChartPanel:        ein Diagramm mit mehreren Y-Achsen, Kurven, Legende, Linealen, Balken; SVG-Export.
* ChartPage:         eine Seite (Dock/Tab) mit Diagrammen (untereinander / nebeneinander / Raster), Scrollleiste.
* PlcLed:            Status-LED mit Name einer Steuerung.
* MainWindow:        Werkzeugleiste, Seiten/Docks, Wertetabelle, Online-/Offline-Modus, Anbindung an den
                     Recorder, Lineale, Screenshots, Konfiguration laden, Webserver.
* run_gui:           Programmstart der Oberfläche (aufgerufen von plc_logger.py).

Datenfluss
----------
SPS -> PlcSampler (je Steuerung ein Thread) -> Sammler-Thread -> Puffer im Recorder (+ CSV-Datei)
     -> MainWindow.refresh (alle 100 ms) holt das Zeitfenster aus dem Recorder, setzt die Kurven und aktualisiert
        Legende, Tabelle, Balken und Status-LEDs.
Im Offline-Modus arbeitet die Oberfläche mit einer Kopie (Momentaufnahme) aller Daten: self.t (Zeiten) und
self.y[i] (Werte der Variable i) sind numpy-Felder.
"""
# Standardbibliothek: html, math, os, re, subprocess
# (Konfigurationsprogramm starten), sys, datetime.
import dataclasses
import html
import math
import os
import re
import sys
import threading
from datetime import datetime

# numpy: schnelles Rechnen mit den Messreihen (Ausschnitte, Treppenlinien, Abtastung der BOOL-Verläufe).
import numpy as np
# Qt-Klassen: Kerntypen (Qt, Signale, Timer), Zeichnen (QPainter ...) und Widgets/Fenster.
from PySide6.QtCore import QByteArray, QEventLoop, QMimeData, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QDrag, QGuiApplication, QImage,
                           QPainter, QPen)
from PySide6.QtWidgets import (
    QApplication, QGraphicsItem, QDockWidget, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QMainWindow, QMessageBox, QProgressDialog, QScrollArea, QScrollBar, QSizePolicy,
    QSpinBox, QTableWidget, QMenu, QTableWidgetItem, QToolBar, QToolButton,
    QVBoxLayout, QWidget,
)
# pyqtgraph muss nach PySide6 importiert werden, damit es dieselbe Qt-Bindung verwendet. Die Umgebungsvariable
# legt die Bindung zusätzlich fest (falls neben PySide6 noch PyQt installiert ist).
os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")
import pyqtgraph as pg  # nach PySide6 importieren
from shiboken6 import isValid
# ItemSample ist das Muster (Linienstück) vor dem Namen in der Legende; wir leiten eigene Muster davon ab.
from pyqtgraph.graphicsItems.LegendItem import ItemSample

# Eigene Module: Icon/Logo, Datenmodell, Aufzeichnungskern, Webserver, SVG-Export, Hilfsfunktionen.
from plc_branding import app_icon, logos_pixmap, set_windows_app_id
from plc_common import (BASE_DIR, LAYOUTS, PAGE_LAYOUTS, PALETTE, Axis, Chart, Variable, load_config,
                       load_plcs, logo_file, remember_config_path,
                        load_settings, program_command, save_settings)
from plc_events import EventLog, event_log_path
from plc_export import stats
from plc_recorder import Recorder, csv_base, demo_config
from plc_splash import LogoLabel
from plc_svg import build_svg
from plc_util import fmt_time, fmt_value, to_step
from plc_i18n import tr
import plc_filedlg


# ---------------------------------------------------------------------------------------
# Balkenanzeige (schmale Balken für die Aktualwerte)
# ---------------------------------------------------------------------------------------
# ------------------------------------------------------------------ Balkenanzeige
class BarStrip(QWidget):
    """Schmale Balken (ein Balken je Variable), skaliert wie die jeweilige Y-Achse."""
    # Breite eines Balkens (Vorgabe, einstellbar: Konfiguration › Ansicht › Balkenbreite) und Abstand in Pixeln.
    BAR_W = 14
    GAP = 3

    # colors/names: Farbe und Name je Balken; width: Balkenbreite in Pixeln (None = Vorgabe). Es wird nichts in einer
    # Liste vorgehalten außer den letzten Werten.
    def __init__(self, colors, names, width=None):
        """Balken je Variable in deren Farbe; ``width``: Balkenbreite in Pixel (Abstand passt sich an)."""
        super().__init__()
        if width:
            self.BAR_W = max(2, int(width))
            self.GAP = 2 if self.BAR_W < 8 else 3
        self.colors = [QColor(c) for c in colors]
        self.names = names
        # Anfangs 'kein Wert' (NaN): leere Balken.
        self.values = [float("nan")] * len(colors)
        # Skalierung je Balken (min, max) = sichtbarer Bereich der zugehörigen Y-Achse.
        self.ranges = [(0.0, 1.0)] * len(colors)
        # Oberer/unterer Rand: Der Balken füllt genau die Höhe der Plotfläche (ohne Achsenbeschriftung).
        self.top = 0
        self.bottom = 0
        # Feste Breite: Anzahl der Balken * (Balkenbreite + Abstand).
        self.setFixedWidth(len(colors) * (self.BAR_W + self.GAP) + self.GAP)

    # Skalierungsbereiche der Balken setzen (bei Änderung der Y-Achsen).
    def set_ranges(self, ranges):
        """Skalierung je Balken (min, max) – die der Y-Achse seiner Kurve."""
        self.ranges = ranges
        self.update()

    # Ränder setzen, damit die Balken mit der Plotfläche des Diagramms bündig sind.
    def set_margins(self, top, bottom):
        """Oberen und unteren Rand so setzen, dass die Balken genau neben der Zeichenfläche des Diagramms liegen."""
        self.top, self.bottom = int(round(top)), int(round(bottom))   # Qt erwartet ganze Pixel
        self.update()

    # Neue Werte übernehmen; der Tooltip zeigt Name und Wert aller Balken.
    def set_values(self, values):
        """Aktuelle Werte setzen (Tooltip mit Namen und Werten) und neu zeichnen."""
        self.values = values
        self.setToolTip("\n".join(f"{n}: {v:.4g}" for n, v in zip(self.names, values)))
        self.update()

    # Zeichnet Rahmen und Füllung jedes Balkens. Füllhöhe = (Wert - min) / (max - min), auf 0..1 begrenzt.
    def paintEvent(self, _event):
        """Balken von unten bis zum Wert zeichnen, auf die Höhe der Zeichenfläche bezogen; Werte außerhalb werden an den
        Rand geklemmt."""
        h = self.height() - self.top - self.bottom
        if h <= 2:
            return
        p = QPainter(self)
        for k, (color, v) in enumerate(zip(self.colors, self.values)):
            # Skalierung der Y-Achse dieses Balkens; bei min == max Division durch 0 vermeiden.
            ymin, ymax = self.ranges[k]
            span = (ymax - ymin) or 1.0
            x = self.GAP + k * (self.BAR_W + self.GAP)
            if not math.isnan(v):
                frac = min(max((v - ymin) / span, 0.0), 1.0)
                fh = int(round(frac * (h - 1)))
                p.fillRect(x + 1, self.top + h - fh, self.BAR_W - 1, fh, color)
            p.setPen(QPen(QColor("#888888"), 1))
            p.drawRect(x, self.top, self.BAR_W, h)
        p.end()


# ---------------------------------------------------------------------------------------
# Legende und Titelzeile
# ---------------------------------------------------------------------------------------
# ------------------------------------------------------------------ Legende / Titelzeile
# MIME-Typ für das Umordnen der Diagramme per Drag & Drop (Titelzeile).
MIME_CHART = "application/x-s7chart"
# MIME-Typ für eine Variable, die aus der Werteanzeige auf ein Diagramm gezogen wird (Inhalt: Variablen-Index).
MIME_VAR = "application/x-plc-variable"


class ValueTable(QTableWidget):
    """Werteanzeige; eine Zeile (Variable) lässt sich auf ein Diagramm ziehen und dort zusätzlich anzeigen."""

    def startDrag(self, _actions):
        """Ziehen mit dem Variablen-Index der aktuellen Zeile (Spalte 0, UserRole) beginnen."""
        item = self.item(self.currentRow(), 0)
        vi = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if vi is None:
            return
        drag = QDrag(self)
        md = QMimeData()
        md.setData(MIME_VAR, str(int(vi)).encode())
        md.setText(item.text())
        drag.setMimeData(md)
        drag.exec(Qt.DropAction.CopyAction)


# Muster in der Legende, das Mausklicks nicht selbst auswertet (siehe Klassenbeschreibung).
class _NoClickSample(ItemSample):
    """Legenden-Muster ohne eigene Klickbehandlung.

    pyqtgraph blendet die Kurve standardmäßig bei Linksklick auf das Muster aus. Das würde am
    Zustand des Programms (Tabellen-Häkchen, gemerkte Auswahl) vorbei laufen. Deshalb wird der
    Klick an die Legende weitergereicht, die ihn zentral auswertet."""

    # ev.ignore(): der Klick wird an das nächste Element darunter (die Legende) weitergegeben.
    def mouseClickEvent(self, ev):
        """Klick auf das Farbmuster der Legende weiterreichen (pyqtgraph würde sonst die Kurve ausblenden; das macht hier
        das Kontextmenü)."""
        ev.ignore()


# Unverändertes pyqtgraph-Muster für analoge Kurven; die Klasse existiert nur, um die Klickbehandlung zu ersetzen.
class CurveSample(_NoClickSample):
    """Muster für analoge Kurven (zeichnet wie das pyqtgraph-Standardmuster)."""


# Muster für BOOL-Variablen in der Legende: normales Linienstück wie bei analogen Kurven. Zusätzlich hält es den Zeitverlauf
# des BOOL-Signals (Auflösung N Punkte über den sichtbaren Zeitbereich), den BoolLanes neben der Legende zeichnet.
class BoolSample(_NoClickSample):
    """Legenden-Muster einer BOOL-Variable plus Halter ihres Zeitverlaufs für die Streifen im Diagramm."""
    N = 800      # Anzahl der Zeitpunkte des Verlaufs über die Diagrammbreite

    def __init__(self, item, color):
        """Muster für die Kurve ``item`` in der Farbe ``color``; der Verlauf kommt später über ``set_history``."""
        super().__init__(item)
        self.color = QColor(color)
        self.vals = None        # auf N Zeitpunkte abgetasteter Verlauf (numpy) oder None
        self.dim = False        # Kurve ausgeblendet
        self.bold = False       # Kurve hervorgehoben -> dickerer Streifen
        self.faded = False      # eine andere Kurve ist hervorgehoben -> abblenden
        self.on_change = None   # Rückruf, wenn sich Verlauf oder Stil ändern (zeichnet die Streifen neu)

    def _changed(self):
        """Muster neu zeichnen und die Streifen im Diagramm benachrichtigen (``on_change``)."""
        self.update()
        if self.on_change:
            self.on_change()

    # Ausgeblendete Kurve: Streifen entfällt.
    def set_dim(self, flag):
        """Ausgeblendete Kurve: Muster abgeschwächt zeichnen."""
        self.dim = flag
        self._changed()

    # bold: Kurve ist hervorgehoben (dicker); faded: eine andere Kurve ist hervorgehoben (abblenden).
    def set_emphasis(self, bold, faded):
        """Hervorhebung: ``bold`` = diese Kurve hervorgehoben, ``faded`` = eine andere ist hervorgehoben."""
        self.bold, self.faded = bold, faded
        self._changed()

    def set_history(self, tt, yy, x0, x1):
        """Verlauf aus den Messwerten (tt, yy) für den Zeitbereich x0..x1 übernehmen."""
        if len(tt) == 0 or x1 <= x0:
            self.vals = None
        else:
            grid = np.linspace(x0, x1, self.N)
            # Für jeden Rasterzeitpunkt der letzte Messwert davor (Halte-Verhalten wie bei einer SPS-Variable);
            # davor: NaN (kein Wert).
            idx = np.searchsorted(tt, grid, side="right") - 1
            self.vals = np.where(idx >= 0, yy[np.clip(idx, 0, None)], np.nan)
        self._changed()


# Zeichnet die BOOL-Verläufe neben der Legende über die Breite des Diagramms: je BOOL-Variable in der Höhe ihrer
# Legendenzeile eine Linie (Wert 0) auf der Grundlinie bzw. ein nach oben gehender Streifen (Wert 1) über den dargestellten
# Zeitbereich - wie ein digitales Signal.
class BoolLanes(QGraphicsItem):
    """Kindobjekt der ViewBox (Pixelkoordinaten); liest Verläufe und Zeilenhöhen vom ChartPanel."""

    def __init__(self, panel, vb):
        """Streifen-Element in der ViewBox ``vb`` des Diagramms ``panel`` anlegen (über den Kurven, Z-Wert 5)."""
        super().__init__(vb)
        self.panel, self.vb = panel, vb
        self.setZValue(5)

    def boundingRect(self):
        """Zeichenbereich = ganze Plotfläche (Pflichtmethode jedes QGraphicsItem)."""
        return QRectF(self.vb.boundingRect())

    def paint(self, p, *args):
        """Je sichtbarer BOOL-Variable eine Spur in Höhe ihrer Legendenzeile zeichnen.

        Der abgetastete Verlauf (``BoolSample.vals``) wird in Abschnitte gleichen Zustands zerlegt: Abschnitte mit 1 als
        gefülltes Rechteck über der Grundlinie, Abschnitte mit 0 als Linie auf der Grundlinie. Hervorgehobene Kurven
        werden dicker, andere bei einer Hervorhebung blasser gezeichnet.
        """
        panel = self.panel
        rect = self.vb.boundingRect()
        # Die Streifen beginnen rechts von der Legende und reichen bis zum rechten Diagrammrand.
        leg = panel.legend.mapRectToItem(self.vb, panel.legend.boundingRect())
        x_left = leg.right() + 8
        if rect.width() - x_left < 10:
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setClipRect(QRectF(x_left, 0, rect.width() - x_left, rect.height()))
        for vi, sample in panel.legend_samples.items():
            if not isinstance(sample, BoolSample) or sample.vals is None or not panel.user_visible.get(vi, True):
                continue
            label = panel.legend_labels.get(vi)
            if label is None:
                continue
            yc = label.mapToItem(self.vb, QPointF(0, label.boundingRect().height() / 2)).y()
            col = QColor(sample.color)
            col.setAlpha(int(255 * (0.25 if sample.faded else 1.0)))
            vals = sample.vals
            n = len(vals)
            on = np.where(np.isfinite(vals), vals >= 0.5, False)
            dx = rect.width() / (n - 1) if n > 1 else rect.width()
            base = yc + 5.0                              # Grundlinie (Wert 0) am unteren Rand der Legendenzeile
            height = 13.0 if sample.bold else 10.0       # Streifenhöhe (Wert 1) - nur nach oben
            k = 0
            while k < n:
                j = k
                while j + 1 < n and on[j + 1] == on[k]:
                    j += 1
                xa, xb = k * dx, min((j + 1) * dx, rect.width())
                if on[k]:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(col)
                    p.drawRect(QRectF(xa, base - height, max(xb - xa, 1.0), height))
                else:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(col, 3 if sample.bold else 2))
                    p.drawLine(QPointF(xa, base), QPointF(xb, base))
                k = j + 1


# pyqtgraph-Legende mit Mausbedienung für Namen und Muster. Die Klicks kommen über die pyqtgraph-eigene
# Szene an (mouseClickEvent), nicht über normale Qt-Mausereignisse.
class CurveLegend(pg.LegendItem):
    """Legende mit Mausbedienung auf den Einträgen (Muster und Name):
    Linksklick = Kurve hervorheben, Rechtsklick = Menü (Kurve aus-/einblenden)."""

    # on_menu(kurve, bildschirmposition): Rechtsklick; on_click(kurve): Linksklick; on_drag(kurve): Eintrag gezogen.
    def __init__(self, on_menu, on_click, on_drag=None, **kwargs):
        """Legende mit Rückrufen für Rechtsklick (Menü), Linksklick (hervorheben) und Ziehen eines Eintrags (auf ein
        anderes Diagramm: dort zusätzlich anzeigen)."""
        super().__init__(**kwargs)
        self.on_menu = on_menu
        self.on_click = on_click
        self.on_drag = on_drag

    def mouseDragEvent(self, ev):
        """Eintrag mit der linken Taste gezogen: als Variable ziehen (auf ein anderes Diagramm); neben den Einträgen
        verschiebt das Ziehen wie gewohnt die Legende."""
        if ev.button() == Qt.MouseButton.LeftButton and self.on_drag is not None:
            item = self._entry_at(ev.buttonDownScenePos())
            if item is not None:
                ev.accept()
                if ev.isStart():
                    self.on_drag(item)
                return
        super().mouseDragEvent(ev)

    # Findet den Eintrag, auf den geklickt wurde: Namensfeld oder Muster. None = daneben.
    def _entry_at(self, pos):
        """Kurve des Legendeneintrags unter der Szenenposition pos (oder None)."""
        for sample, label in self.items:
            if (label.sceneBoundingRect().contains(pos)
                    or sample.sceneBoundingRect().contains(pos)):
                return sample.item
        return None

    # Linksklick -> hervorheben; Rechtsklick -> Menü. ev.accept() verhindert, dass pyqtgraph den Klick weiterverarbeitet
    # (z. B. das Standard-Kontextmenü der Diagrammfläche).
    def mouseClickEvent(self, ev):
        """Klick auf einen Eintrag: rechts -> Menü (ein-/ausblenden …), links -> Kurve hervorheben; neben den Einträgen
        weiterreichen."""
        item = self._entry_at(ev.scenePos())
        if item is None:
            ev.ignore()
        elif ev.button() == Qt.MouseButton.RightButton:
            ev.accept()
            self.on_menu(item, ev.screenPos())
        elif ev.button() == Qt.MouseButton.LeftButton:
            ev.accept()
            self.on_click(item)
        else:
            ev.ignore()


# Titelzeile über dem Diagramm: zeigt den Namen und ist Quelle und Ziel beim Umordnen per Drag & Drop.
class ChartTitle(QLabel):
    """Titelzeile eines Diagramms. Ziehen und auf die Titelzeile eines anderen Diagramms ablegen ändert die
    Reihenfolge – auf derselben Seite oder auf einer anderen (dann wechselt das Diagramm die Seite). Rechtsklick:
    „Auf Seite verschieben“ (auch für Seiten in anderen Tabs)."""
    # Signal: Nummer des Diagramms, das auf diese Titelzeile gezogen wurde.
    dropped = Signal(int)

    def __init__(self, text, ci):
        """Titelzeile mit Text ``text`` für das Diagramm Nummer ``ci``; nimmt gezogene Titelzeilen an."""
        super().__init__(text)
        self.ci = ci
        # Position des Mausklicks, um den Beginn des Ziehens zu erkennen.
        self._press = QPoint()
        self.setStyleSheet("font-weight: bold; padding: 2px 4px;")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(tr("Zum Umordnen ziehen und auf die Titelzeile eines anderen Diagramms ablegen (auch auf einer "
                           "anderen Seite); Rechtsklick: auf eine andere Seite verschieben"))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    # Mausklick merken (Startpunkt des Ziehens).
    def mousePressEvent(self, ev):
        """Startpunkt merken (Ziehen beginnt erst nach einer Mindeststrecke)."""
        if ev.button() == Qt.MouseButton.LeftButton:
            self._press = ev.position().toPoint()

    # Maus bewegt bei gedrückter Taste: erst nach Überschreiten der Mindeststrecke (startDragDistance) beginnt das Ziehen.
    def mouseMoveEvent(self, ev):
        """Titel ziehen: Diagramm per Drag & Drop auf einen anderen Titel verschieben."""
        if (ev.buttons() & Qt.MouseButton.LeftButton
                and (ev.position().toPoint() - self._press).manhattanLength()
                >= QApplication.startDragDistance()):
            # Qt-Drag mit unserem MIME-Typ und der Diagrammnummer als Inhalt.
            drag = QDrag(self)
            md = QMimeData()
            md.setData(MIME_CHART, str(self.ci).encode())
            drag.setMimeData(md)
            drag.exec(Qt.DropAction.MoveAction)

    # Nur Ziehvorgänge mit unserem MIME-Typ annehmen.
    def dragEnterEvent(self, ev):
        """Nur gezogene Diagrammtitel annehmen."""
        if ev.mimeData().hasFormat(MIME_CHART):
            ev.acceptProposedAction()

    # Losgelassen auf dieser Titelzeile: Nummer des gezogenen Diagramms melden (die Seite ordnet um).
    def dropEvent(self, ev):
        """Diagramm ``src`` an die Stelle dieses Diagramms verschieben (Rückruf an das Hauptfenster)."""
        try:
            src = int(bytes(ev.mimeData().data(MIME_CHART)).decode())
        except ValueError:
            return
        ev.acceptProposedAction()
        self.dropped.emit(src)


# ---------------------------------------------------------------------------------------
# Diagramm
# ---------------------------------------------------------------------------------------
class ZoomViewBox(pg.ViewBox):
    """Hauptfläche eines Diagramms mit umschaltbarem Zoom-Rechteck.

    Ist ``rect_zoom`` gesetzt, zieht die linke Maustaste ein Rechteck auf (wie pyqtgraphs RectMode). Das fertige
    Rechteck wird nicht selbst angewendet, sondern als ``sigZoomRect`` (QRectF in Datenkoordinaten der Achse 0)
    gemeldet: Das Diagramm zoomt damit die Zeit und alle Y-Achsen gemeinsam (ChartPanel.zoom_y)."""
    sigZoomRect = Signal(object)

    def __init__(self, *a, **k):
        """ViewBox mit umschaltbarem Rechteck-Zoom (sonst Ziehen = Verschieben)."""
        super().__init__(*a, **k)
        self.rect_zoom = False

    def mouseDragEvent(self, ev, axis=None):
        """Linke Maustaste im Zoom-Modus: Rechteck aufziehen; sonst wie gewohnt (Verschieben der Zeitachse)."""
        if self.rect_zoom and axis is None and ev.button() == Qt.MouseButton.LeftButton:
            old = self.state["mouseMode"]
            self.state["mouseMode"] = pg.ViewBox.RectMode
            try:
                super().mouseDragEvent(ev, axis)
            finally:
                self.state["mouseMode"] = old
            return
        super().mouseDragEvent(ev, axis)

    def showAxRect(self, ax, **kwargs):
        """Fertiges Rechteck melden statt es nur auf diese Achse anzuwenden."""
        if self.rect_zoom:
            self.sigZoomRect.emit(ax.normalized())
            return
        super().showAxRect(ax, **kwargs)


# ------------------------------------------------------------------ Diagramm-Panel
class ChartPanel(QWidget):
    """Ein Diagramm mit beliebig vielen Y-Achsen (Achse 0 links, weitere rechts)."""

    # Signal: Sichtbarkeit einer Kurve wurde geändert (für die Wertetabelle).
    visibility_changed = Signal(int, bool)   # Variablen-Index, sichtbar
    # Signal: Titelzeile 'src' wurde auf die Titelzeile 'dst' dieses Diagramms gezogen.
    dropped = Signal(int, int)               # (verschobenes Diagramm, Ziel-Diagramm)
    # Signal: Variable aus der Werteanzeige auf dieses Diagramm gezogen bzw. zusätzliche Kurve wieder entfernt.
    var_dropped = Signal(int, int)           # (Variablen-Index, Diagramm)
    extra_removed = Signal(int, int)         # (Variablen-Index, Diagramm)

    # ci: Nummer des Diagramms; cfg: Chart (Name, Achsen); var_idx: Indizes der Variablen dieses Diagramms (in der
    # Gesamtliste); variables: Gesamtliste; show_bars: Balken anzeigen; bool_in_plot: BOOLs auch im Diagramm zeichnen;
    # bar_width: Breite der Balken in Pixeln (None = Vorgabe).
    def __init__(self, ci, cfg, var_idx, variables, show_bars, bool_in_plot=False, bar_width=None, axis_of=None):
        """Ein Diagramm: Titel, Plot mit einer ViewBox je Y-Achse, Legende, optional Balken; ``var_idx``: Indizes seiner
        Variablen, ``bool_in_plot``: BOOL zusätzlich als Kurve; ``axis_of``: Achse je zusätzlich angezeigter Variable
        (aus einem anderen Diagramm hierher gezogen, eigene Achse am Ende von ``cfg.axes``)."""
        super().__init__()
        self.user_visible = {}            # Variablen-Index -> vom Benutzer sichtbar geschaltet
        self.highlighted = None           # Variablen-Index der hervorgehobenen Kurve
        self.bool_in_plot = bool_in_plot  # BOOL-Kurven zusätzlich im Diagramm zeichnen?
        self.ci = ci
        # Zustand des Panels: Konfiguration, Variablenliste, zuletzt gezeigte Werte (für die Legende) und der Textcache
        # (damit Legendentexte nur bei Änderung neu gesetzt werden).
        self.cfg = cfg
        self.vars = variables
        self._vals = {}
        self._txt = {}
        self.var_idx = var_idx
        # Variablen mit eingeschaltetem Balken (Option 'Balken' in der Konfiguration).
        self.bar_idx = [i for i in var_idx if variables[i].bar]
        n_ax = len(cfg.axes)
        # Achse jeder Variable; ungültige Achsennummern werden auf den gültigen Bereich begrenzt.
        self.var_axis = {vi: min(max(variables[vi].axis, 0), n_ax - 1) for vi in var_idx}
        self.extra = dict(axis_of or {})  # zusätzlich angezeigte Variablen -> Achse
        self.var_axis.update({vi: min(max(a, 0), n_ax - 1) for vi, a in self.extra.items() if vi in self.var_axis})

        # Diagrammfläche mit Datums-/Zeitachse unten (die x-Werte sind Unix-Zeitstempel in Sekunden).
        self.plot = pg.PlotWidget(viewBox=ZoomViewBox(), axisItems={"bottom": pg.DateAxisItem()})
        self.win = None                   # eigene Fensterbreite online (s); None = „Fenster [s]“ des Hauptfensters
        self.y_zoomed = False             # Y-Achsen mit dem Zoom-Rechteck vergrößert (bis „Zoom zurücksetzen“)
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        # PlotItem = innere Hauptstruktur des PlotWidget (Achsen, Layout, ViewBox).
        pi = self.plot.plotItem
        # Eigene Legende (mit Klickbehandlung). Sie wird wie die pyqtgraph-Standardlegende in die ViewBox gehängt und beim
        # PlotItem registriert; die Einträge fügen wir unten selbst hinzu (Muster + Name je Variable).
        self.legend = CurveLegend(self._legend_menu, self._legend_click, self._legend_drag, offset=(10, 10))
        self.legend.setParentItem(pi.vb)
        pi.legend = self.legend
        # Hauptachse (Achse 0, links). Die Maus bedient im Online-Modus nichts; offline wird x freigegeben (MainWindow._apply_mode).
        main_vb = pi.vb
        main_vb.setMouseEnabled(x=False, y=False)

        # Jede weitere Y-Achse ist eine eigene ViewBox mit eigenem Wertebereich über derselben Fläche. Ihre x-Achse ist mit der
        # Hauptachse verknüpft, nur y ist unabhängig. Das ist das übliche pyqtgraph-Muster für mehrere Y-Achsen.
        # --- Y-Achsen: je Achse eine eigene ViewBox (X ist mit der Hauptachse verknüpft)
        self.axis_vbs = [main_vb]
        self.axis_items = [pi.getAxis("left")]
        for k in range(1, n_ax):
            # Zusätzliche ViewBox: nimmt keine Mausereignisse an (die Bedienung bleibt bei der Hauptachse).
            vb2 = pg.ViewBox()
            vb2.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            vb2.setMouseEnabled(x=False, y=False)
            # Erste zusätzliche Achse = die vorhandene rechte Achse des PlotItems; weitere werden daneben eingefügt (Spalte 2 + k).
            if k == 1:
                pi.showAxis("right")
                ax = pi.getAxis("right")
            else:
                ax = pg.AxisItem("right")
                pi.layout.addItem(ax, 2, 1 + k)
            # Die zusätzliche ViewBox liegt direkt in der Szene über der Hauptfläche (nicht im Layout); ihre Geometrie wird
            # in _update_views an die der Hauptfläche angeglichen.
            pi.scene().addItem(vb2)
            # Achse mit der ViewBox verbinden (Skala folgt dem Wertebereich der ViewBox) und x mit der Hauptachse koppeln.
            ax.linkToView(vb2)
            vb2.setXLink(main_vb)
            self.axis_vbs.append(vb2)
            self.axis_items.append(ax)
        # Bei jeder Größenänderung die zusätzlichen ViewBoxen an die Hauptfläche anpassen.
        main_vb.sigResized.connect(self._update_views)
        # Variablen aus der Werteanzeige annehmen: die Diagrammfläche gibt Ziehvorgänge an dieses Widget weiter.
        self.setAcceptDrops(True)
        self.plot.setAcceptDrops(False)
        self.plot.viewport().setAcceptDrops(False)

        # --- Kurven. Die Legendeneinträge legen wir selbst an (eigene Muster-Items); deshalb
        #     bekommen die Kurven keinen Namen, sonst würde PlotItem sie zusätzlich eintragen.
        self.curves = {}
        self.legend_samples = {}
        # Für jede Variable eine Kurve (PlotDataItem) in der ViewBox ihrer Achse und einen Legendeneintrag erzeugen.
        for vi in var_idx:
            v = variables[vi]
            ai = self.var_axis[vi]
            is_bool = v.dtype == "BOOL"
            # BOOL: transparent gefüllte Treppenlinie (fillLevel=0 füllt bis zur Nulllinie, fillBrush ist halbtransparent).
            if is_bool:                                    # Treppenlinie, transparent gefüllt
                fill = QColor(v.color)
                fill.setAlpha(60)
                item = pg.PlotDataItem(pen=pg.mkPen(v.color, width=2), fillLevel=0,
                                       fillBrush=pg.mkBrush(fill))
            else:
                item = pg.PlotDataItem(pen=pg.mkPen(v.color, width=2))
            # Achse 0: in das PlotItem einfügen (Hauptachse); alle anderen: in die ViewBox der jeweiligen Achse.
            if ai == 0:
                pi.addItem(item)
            else:
                self.axis_vbs[ai].addItem(item)
            # Nur den sichtbaren Ausschnitt zeichnen und bei vielen Punkten pro Pixel vergröbern ('peak' behält Spitzen).
            item.setClipToView(True)
            item.setDownsampling(auto=True, method="peak")
            # Legendenmuster: BOOL als kleiner Zeitverlauf, sonst das normale Linienstück; Name = Variablenname (wird später
            # mit dem aktuellen Wert überschrieben, siehe set_legend_values).
            sample = BoolSample(item, v.color) if is_bool else CurveSample(item)
            self.legend.addItem(sample, v.name)
            self.curves[vi] = item
            self.legend_samples[vi] = sample
            self.user_visible[vi] = True
            # BOOL-Kurven sind im Diagramm standardmäßig unsichtbar (Anzeige nur in der Legende, achsenunabhängig).
            if is_bool:                                    # BOOL: standardmäßig nur in der Legende
                item.setVisible(self.bool_in_plot)

        # Zu jeder Variable das Textfeld (Label) ihres Legendeneintrags merken, um den Text später ändern zu können.
        # --- Legendeneinträge (Label) je Variable
        self.legend_labels = {}
        for sample, label in self.legend.items:
            for vi, c in self.curves.items():
                if sample.item is c:
                    self.legend_labels[vi] = label
        # BOOL-Linien/-Streifen neben der Legende (über die Diagrammbreite); jede Änderung eines Verlaufs zeichnet sie neu.
        self.bool_lanes = BoolLanes(self, pi.vb)
        pi.vb.sigResized.connect(lambda *_: self.bool_lanes.update())
        for smp in self.legend_samples.values():
            if isinstance(smp, BoolSample):
                smp.on_change = self.bool_lanes.update

        # Achsen: Beschriftung = Achsenname, Farbe = Farbe der ersten Variable auf dieser Achse; feste Breite, damit
        # untereinanderliegende Diagramme bündig sind.
        # --- Achsenbeschriftung in der Farbe der ersten zugeordneten Variable
        self.axis_colors = []
        for ai, a in enumerate(cfg.axes):
            here = [variables[vi] for vi in var_idx if self.var_axis[vi] == ai]
            col = here[0].color if here else "#888888"
            self.axis_colors.append(col)
            ax = self.axis_items[ai]
            ax.setLabel(a.name, color=col)
            ax.setPen(pg.mkPen(col))
            ax.setTextPen(pg.mkPen(col))
            ax.setWidth(70)

        # Lineale: zwei senkrechte, verschiebbare Linien. Gelb = L1, Cyan = L2; die Beschriftung 'L1'/'L2' sitzt oben an der Linie.
        # Sie sind nur im Offline-Modus sichtbar und werden vom Hauptfenster über alle Diagramme synchronisiert.
        # --- zwei Lineale (nur offline sichtbar)
        self.rulers = []
        for k, col in enumerate(("#ffd400", "#00e5ff")):
            ln = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen(col, width=2),
                                 label=f"L{k + 1}",
                                 labelOpts={"position": 0.92, "color": col})
            ln.setVisible(False)
            # ignoreBounds: die Lineale beeinflussen die automatische Skalierung der Achsen nicht.
            self.plot.addItem(ln, ignoreBounds=True)
            self.rulers.append(ln)

        # Trigger-Marken: senkrechte, gestrichelte Linien mit Beschriftung unten an der Zeitachse (Ereignisse, Beginn von
        # Trigger-Aufnahmen, Notizen). Die Linien werden wiederverwendet (set_marks), damit beim Scrollen nichts neu entsteht.
        self.mark_lines = []
        # Werte am Mauszeiger (nur online, siehe MainWindow._apply_mode): senkrechte Linie am nächsten Messpunkt, Punkte
        # auf den Kurven und ein Kästchen mit Uhrzeit und Werten. Alles mit ignoreBounds (beeinflusst die Skalierung nicht).
        self.cursor_enabled = False
        self.cursor_data = None           # Funktion -> (t, y) der angezeigten Daten (vom Hauptfenster gesetzt)
        self._cursor_pos = None           # letzte Mausposition (Szenenkoordinaten) über der Plotfläche
        self.cursor_line = pg.InfiniteLine(angle=90, movable=False,
                                           pen=pg.mkPen("#bbbbbb", width=1, style=Qt.PenStyle.DashLine))
        self.plot.addItem(self.cursor_line, ignoreBounds=True)
        # Punkte: je Y-Achse ein Streudiagramm in deren ViewBox (die Kurven liegen in der ViewBox ihrer Achse).
        self.cursor_dots = []
        for vb in self.axis_vbs:
            dots = pg.ScatterPlotItem(size=8, pen=pg.mkPen("#000000"))
            dots.setZValue(20)
            vb.addItem(dots, ignoreBounds=True)
            self.cursor_dots.append(dots)
        self.cursor_text = pg.TextItem(anchor=(0, 0), fill=pg.mkBrush(20, 20, 20, 215), border=pg.mkPen("#666666"))
        self.cursor_text.setZValue(30)
        self.plot.addItem(self.cursor_text, ignoreBounds=True)
        self._show_cursor(False)
        self.plot.scene().sigMouseMoved.connect(self._on_mouse_moved)

        # Balken neben dem Diagramm: je ein Balken pro Variable mit eingeschalteter Balkenoption.
        # --- Balken
        self.bars = BarStrip([variables[i].color for i in self.bar_idx],
                             [variables[i].name for i in self.bar_idx], bar_width)
        self.bars.setVisible(show_bars and bool(self.bar_idx))
        # Ändert sich der Wertebereich einer Achse, muss die Balkenskalierung folgen.
        for vb in self.axis_vbs:
            vb.sigYRangeChanged.connect(lambda *_: self._update_bar_ranges())
        # Bei Größenänderung die Balken wieder bündig zur Plotfläche ausrichten.
        main_vb.sigResized.connect(self._sync_bars)

        # Titelzeile (Name des Diagramms) oben; Ziehen auf eine andere Titelzeile ordnet die Diagramme um.
        self.title = ChartTitle(cfg.name, ci)
        self.title.dropped.connect(lambda src: self.dropped.emit(src, self.ci))
        # Layout: oben die Titelzeile, darunter in einer Zeile die Diagrammfläche (dehnbar) und die Balken (feste Breite).
        row = QHBoxLayout()
        row.setSpacing(2)
        row.addWidget(self.plot, 1)
        row.addWidget(self.bars)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        lay.addWidget(self.title)
        lay.addLayout(row, 1)
        # Anfangszustand herstellen: Geometrien der Zusatzachsen und Balkenskalierung.
        self._update_views()
        self._update_bar_ranges()

    # Geometrie der zusätzlichen ViewBoxen an die der Hauptfläche anpassen (gleiche Position und Größe).
    def _update_views(self, *_):
        """Zusätzliche ViewBoxes (weitere Y-Achsen) über die Haupt-ViewBox legen und deren Zeitachse mitführen."""
        main = self.plot.plotItem.vb
        for vb2 in self.axis_vbs[1:]:
            vb2.setGeometry(main.sceneBoundingRect())
            vb2.linkedViewChanged(main, vb2.XAxis)

    # Balkenskalierung = aktuell sichtbarer y-Bereich der Achse jeder Variable.
    def _update_bar_ranges(self):
        """Balken nach Skalierungsänderung der Y-Achsen neu skalieren."""
        self.bars.set_ranges([tuple(self.axis_vbs[self.var_axis[vi]].viewRange()[1])
                              for vi in self.bar_idx])

    def _sync_bars(self, *_):
        """Balken vertikal exakt an der Plotfläche (ohne Achsenbeschriftung) ausrichten."""
        r = self.plot.plotItem.vb.sceneBoundingRect()
        tl = self.plot.mapFromScene(r.topLeft())
        br = self.plot.mapFromScene(r.bottomRight())
        self.bars.set_margins(max(tl.y(), 0), max(self.plot.height() - br.y(), 0))

    def zoom_y(self, y0, y1):
        """Y-Bereich (Datenkoordinaten der Achse 0) vergrößern; die übrigen Y-Achsen zoomen anteilig mit."""
        m0, m1 = self.axis_vbs[0].viewRange()[1]
        span = (m1 - m0) or 1.0
        f0, f1 = (y0 - m0) / span, (y1 - m0) / span
        if f1 - f0 < 1e-6:
            return
        new = []
        for vb in self.axis_vbs:
            a0, a1 = vb.viewRange()[1]
            new.append((vb, a0 + f0 * (a1 - a0), a0 + f1 * (a1 - a0)))
        for vb, a0, a1 in new:                      # erst alle Bereiche rechnen, dann setzen (Achse 0 ist die Bezugsachse)
            vb.setYRange(a0, a1, padding=0)        # schaltet die Auto-Skalierung dieser Achse ab
        self.y_zoomed = True

    def apply_scaling(self, force_auto):
        """Jede Y-Achse: Auto-Skalierung oder feste Grenzen. force_auto überschreibt alles."""
        self.y_zoomed = False
        # Je Achse: automatisch an die sichtbaren Daten anpassen (setAutoVisible: nur der gezeigte Zeitausschnitt zählt)
        # oder feste Grenzen aus der Konfiguration setzen.
        for ai, a in enumerate(self.cfg.axes):
            vb = self.axis_vbs[ai]
            if force_auto or a.auto:
                vb.setAutoVisible(y=True)
                vb.enableAutoRange(axis="y")
            else:
                vb.setYRange(a.y_min, a.y_max, padding=0)

    # --- Werte am Mauszeiger (online)
    def set_cursor_enabled(self, on):
        """Anzeige der Werte am Mauszeiger ein-/ausschalten (das Hauptfenster schaltet sie nur online ein)."""
        self.cursor_enabled = on
        if not on:
            self._cursor_pos = None
            self._show_cursor(False)

    def _show_cursor(self, on):
        """Linie, Wertekästchen und Punkte der Mauszeiger-Anzeige ein- bzw. ausblenden."""
        for item in (self.cursor_line, self.cursor_text, *self.cursor_dots):
            item.setVisible(on)

    def leaveEvent(self, ev):
        """Maus verlässt das Diagramm: Linie und Werte ausblenden."""
        self._cursor_pos = None
        self._show_cursor(False)
        super().leaveEvent(ev)

    def _on_mouse_moved(self, pos):
        """Mausbewegung über der Szene: über der Plotfläche die Werte am Mauszeiger anzeigen, sonst ausblenden."""
        if not self.cursor_enabled:
            return
        # Nur über der eigentlichen Plotfläche (nicht über Achsen und Beschriftung).
        if not self.plot.plotItem.vb.sceneBoundingRect().contains(pos):
            self._cursor_pos = None
            self._show_cursor(False)
            return
        self._cursor_pos = pos
        self.update_cursor()

    def update_cursor(self):
        """Linie, Punkte und Werte für die letzte Mausposition bestimmen. Wird auch bei jeder neuen Messung
        aufgerufen, weil die Kurven online unter der stehenden Maus weiterlaufen."""
        if not self.cursor_enabled or self._cursor_pos is None or self.cursor_data is None:
            return
        t, y = self.cursor_data()
        vb = self.plot.plotItem.vb
        x = vb.mapSceneToView(self._cursor_pos).x()
        if len(t) == 0 or x < t[0] - 1e-9:
            self._show_cursor(False)
            return
        # Nächster Messpunkt zur Mausposition; Linie, Punkte und Werte beziehen sich genau auf diesen Zeitpunkt.
        i = min(int(np.searchsorted(t, x)), len(t) - 1)
        if i > 0 and x - t[i - 1] < t[i] - x:
            i -= 1
        ts = float(t[i])
        lines = [f"<b>{fmt_time(ts)[11:]}</b>"]                    # nur die Uhrzeit (mit Millisekunden)
        spots = [[] for _ in self.axis_vbs]
        for vi in self.var_idx:
            if not self.user_visible.get(vi, True):            # ausgeblendete Kurven nicht aufführen
                continue
            v = self.vars[vi]
            val = float(y[vi][i])
            txt = f"{html.escape(v.name)}: {fmt_value(val, v.dtype)}"
            if vi == self.highlighted:
                txt = f"<b>{txt}</b>"
            lines.append(f"<span style='color:{v.color}'>{txt}</span>")
            if self.curves[vi].isVisible() and not math.isnan(val):
                spots[self.var_axis[vi]].append({"pos": (ts, val), "brush": pg.mkBrush(v.color)})
        for dots, sp in zip(self.cursor_dots, spots):
            dots.setData(sp)
        self.cursor_line.setPos(ts)
        # Kästchen oben neben der Linie; in der rechten Hälfte links davon, damit es im Bild bleibt.
        (x0, x1), (_y0, y1) = vb.viewRange()
        self.cursor_text.setAnchor((1, 0) if ts > (x0 + x1) / 2 else (0, 0))
        self.cursor_text.setHtml("<div style='color:#dddddd'>" + "<br>".join(lines) + "</div>")
        self.cursor_text.setPos(ts, y1)
        self._show_cursor(True)

    def set_marks(self, marks):
        """Trigger-Marken setzen: [(Zeit, Kurztext, Farbe, Tooltip)] (nur die im sichtbaren Bereich)."""
        while len(self.mark_lines) < len(marks):
            ln = pg.InfiniteLine(angle=90, movable=False, label="",
                                 labelOpts={"position": 0.03, "anchors": [(0, 1), (0, 1)],
                                            "fill": pg.mkBrush(20, 20, 20, 170)})
            ln.setZValue(5)
            self.plot.addItem(ln, ignoreBounds=True)
            self.mark_lines.append(ln)
        for k, ln in enumerate(self.mark_lines):
            if k >= len(marks):
                if ln.isVisible():
                    ln.setVisible(False)
                continue
            ts, text, col, tip = marks[k]
            ln.setPen(pg.mkPen(col, width=1.5, style=Qt.PenStyle.DashLine))
            ln.setPos(ts)
            ln.label.setFormat("▲ " + text.replace("{", "{{").replace("}", "}}"))
            ln.label.setColor(col)
            ln.setToolTip(tip)
            ln.label.setToolTip(tip)
            ln.setVisible(True)

    # Balken ein-/ausblenden; ohne Balken-Variablen bleibt der Streifen immer ausgeblendet.
    def set_bars_visible(self, flag):
        """Balken ein/aus (nur wenn das Diagramm Variablen mit Balken hat)."""
        self.bars.setVisible(flag and bool(self.bar_idx))

    # Titelzeile nur zeigen, wenn die Seite mehrere Diagramme enthält (sonst steht der Name schon im Tab).
    def dragEnterEvent(self, ev):
        """Variablen aus der Werteanzeige annehmen."""
        if ev.mimeData().hasFormat(MIME_VAR):
            ev.acceptProposedAction()

    def dragMoveEvent(self, ev):
        """Variablen aus der Werteanzeige annehmen (während des Ziehens)."""
        if ev.mimeData().hasFormat(MIME_VAR):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        """Variable abgelegt: dem Hauptfenster melden (es zeigt sie hier zusätzlich an)."""
        try:
            vi = int(bytes(ev.mimeData().data(MIME_VAR)).decode())
        except ValueError:
            return
        ev.acceptProposedAction()
        self.var_dropped.emit(vi, self.ci)

    def title_visible(self, flag):
        """Titelzeile ein/aus (z. B. bei nur einem Diagramm im Tab)."""
        self.title.setVisible(flag)

    # --- Kurven ein-/ausblenden (Rechtsklick auf den Namen in der Legende)
    def _curve_vi(self, item):
        """Variablen-Index der Kurve item."""
        return next((v for v, c in self.curves.items() if c is item), None)

    # Rechtsklick-Menü der Legende: Kurve ein-/ausblenden bzw. alle Kurven dieses Diagramms einblenden.
    def _legend_drag(self, item):
        """Legendeneintrag ziehen: Variable auf ein anderes Diagramm ziehen (dort zusätzlich anzeigen)."""
        vi = self._curve_vi(item)
        if vi is None:
            return
        drag = QDrag(self)
        md = QMimeData()
        md.setData(MIME_VAR, str(vi).encode())
        md.setText(self.vars[vi].name)
        drag.setMimeData(md)
        drag.exec(Qt.DropAction.CopyAction)

    def _legend_menu(self, item, pos):
        """Kontextmenü eines Legendeneintrags: ein-/ausblenden, hervorheben, Farbe …"""
        vi = self._curve_vi(item)
        if vi is None:
            return
        menu = QMenu(self)
        shown = self.user_visible.get(vi, True)
        act = menu.addAction(tr("Kurve ausblenden") if shown else tr("Kurve einblenden"))
        act_all = menu.addAction(tr("Alle Kurven dieses Diagramms einblenden"))
        act_rm = menu.addAction(tr("Aus diesem Diagramm entfernen")) if vi in self.extra else None
        # Menü an der Mausposition (Bildschirmkoordinaten) anzeigen und auf die Auswahl warten.
        chosen = menu.exec(QPoint(int(pos.x()), int(pos.y())))
        if chosen is not None and chosen is act_rm:
            self.extra_removed.emit(vi, self.ci)
        elif chosen is act:
            self.set_curve_visible(vi, not shown)
        elif chosen is act_all:
            for v in self.curves:
                self.set_curve_visible(v, True)

    # Der 'Benutzerzustand' (user_visible) unterscheidet sich vom tatsächlichen Zustand des Kurven-Items: BOOLs sind im Diagramm
    # auch dann unsichtbar, wenn sie 'eingeblendet' sind, solange 'Bool im Diagramm' aus ist.
    def set_curve_visible(self, vi, flag):
        """Kurve ein-/ausblenden (Zustand des Benutzers) und Tabelle/Legende nachziehen."""
        if vi not in self.curves or self.user_visible.get(vi, True) == flag:
            return
        self.user_visible[vi] = flag
        self._apply_visibility(vi)
        self.set_legend_values()
        self.visibility_changed.emit(vi, flag)

    # Tatsächliche Sichtbarkeit der Kurve setzen; das Legendenmuster wird bei ausgeblendeten BOOLs abgeblendet.
    def _apply_visibility(self, vi):
        """Sichtbarkeit des Kurven-Items aus Benutzerwunsch und Bool-Einstellung ableiten."""
        show = self.user_visible[vi]
        if self.vars[vi].dtype == "BOOL":
            show = show and self.bool_in_plot       # BOOLs sind sonst nur in der Legende zu sehen
        self.curves[vi].setVisible(show)
        sample = self.legend_samples[vi]
        if isinstance(sample, BoolSample):
            sample.set_dim(not self.user_visible[vi])
        sample.update()

    # Schalter 'Bool im Diagramm': BOOL-Kurven zusätzlich im Diagramm zeichnen.
    def set_bool_in_plot(self, flag):
        """BOOL-Kurven zusätzlich als gefüllte Treppenlinie im Diagramm zeichnen (abhängig von der Achse)."""
        self.bool_in_plot = flag
        for vi in self.curves:
            if self.vars[vi].dtype == "BOOL":
                self._apply_visibility(vi)

    # Wird von MainWindow.update_bool_strips aufgerufen.
    def set_bool_history(self, vi, tt, yy, x0, x1):
        """Zeitverlauf für den BOOL-Streifen in der Legende setzen."""
        sample = self.legend_samples.get(vi)
        if isinstance(sample, BoolSample):
            sample.set_history(tt, yy, x0, x1)

    # --- Hervorheben (Linksklick auf den Namen in der Legende)
    # Linksklick auf einen Legendeneintrag: Kurve hervorheben bzw. die Hervorhebung wieder aufheben.
    def _legend_click(self, item):
        """Linksklick auf einen Legendeneintrag: Kurve hervorheben bzw. wieder normal."""
        vi = self._curve_vi(item)
        if vi is not None:
            self.toggle_highlight(vi)

    def toggle_highlight(self, vi):
        """Kurve hervorheben (dicke Linie, fetter Name, übrige abgeblendet); nochmal klicken hebt auf."""
        # Nochmal auf dieselbe Kurve klicken hebt die Hervorhebung auf; sonst wird die neue Kurve hervorgehoben.
        self.highlighted = None if self.highlighted == vi else vi
        h = self.highlighted
        # Für jede Kurve: hervorgehoben = dicke Linie, im Vordergrund (ZValue), volle Deckkraft; die übrigen werden blass (30 %).
        for v, curve in self.curves.items():
            on = (v == h)
            curve.setPen(pg.mkPen(self.vars[v].color, width=4 if on else 2))
            curve.setZValue(10 if on else 0)
            curve.setOpacity(1.0 if (h is None or on) else 0.3)
            # BOOL-Streifen in der Legende folgen der Hervorhebung (dickere Linie bzw. abgeblendet).
            sample = self.legend_samples[v]
            if isinstance(sample, BoolSample):
                sample.set_emphasis(on, h is not None and not on)
        # Der Name der hervorgehobenen Kurve wird fett gesetzt (in set_legend_values).
        self.set_legend_values()

    # --- Werte in der Legende (Name: Wert, in der Farbe der Variable)
    # Legendentexte aktualisieren: 'Name: Wert' in der Farbe der Variable, fett bei Hervorhebung, grau mit '(aus)' wenn ausgeblendet.
    # values = {Variablen-Index: aktueller Wert}; None = vorherige Werte beibehalten (nur Stil neu setzen).
    def set_legend_values(self, values=None):
        """Werte hinter den Namen in der Legende (in Kurvenfarbe); ohne ``values`` die zuletzt gesetzten neu anzeigen."""
        if values is not None:
            self._vals = values
        for vi, label in self.legend_labels.items():
            v = self.vars[vi]
            val = self._vals.get(vi)
            txt = v.name if val is None else f"{v.name}: {fmt_value(val, v.dtype)}"
            bold = (vi == self.highlighted)
            if self.user_visible.get(vi, True):
                color = v.color
            else:
                txt, color = f"{txt} (aus)", "#888888"
            # Nur neu setzen, wenn sich Text, Farbe oder Fettdruck geändert haben (setText ist vergleichsweise teuer).
            key = (txt, color, bold)
            if self._txt.get(vi) == key:          # unverändert: nicht neu zeichnen
                continue
            self._txt[vi] = key
            label.setText(txt, color=color, bold=bold)
        # Die Legende an die neue Textbreite anpassen (Methode je nach pyqtgraph-Version vorhanden).
        if hasattr(self.legend, "updateSize"):
            self.legend.updateSize()
        # Muster neu zeichnen lassen (z. B. BOOL-Streifen).
        for sample, _label in self.legend.items:
            sample.update()
        self.bool_lanes.update()

    # Textfarbe aller Legendeneinträge einheitlich ändern (derzeit nicht verwendet, da die Einträge variablenfarbig sind).
    def _legend_text(self, color):
        """Schriftfarbe der Legende setzen (pyqtgraph-Versionen unterschiedlich)."""
        leg = self.legend
        if hasattr(leg, "setLabelTextColor"):
            leg.setLabelTextColor(color)
        else:  # ältere pyqtgraph-Versionen
            for _sample, lbl in getattr(leg, "items", []):
                lbl.setText(lbl.text, color=color)

    # Für Screenshots mit hellem Hintergrund: Hintergrund weiß, Zeitachse und Lineale dunkel. set_light_theme(False)
    # stellt den Normalzustand wieder her.
    def set_light_theme(self, on):
        """Heller Hintergrund mit dunkler Schrift (für Screenshots/Berichte); False stellt zurück."""
        fg = "#000000" if on else pg.getConfigOption("foreground")
        self.plot.setBackground("#ffffff" if on else "default")
        bottom = self.plot.getAxis("bottom")
        bottom.setPen(pg.mkPen(fg))
        bottom.setTextPen(pg.mkPen(fg))
        # Die gelben/cyanfarbenen Lineale sind auf Weiß schlecht zu erkennen -> dunklere Töne.
        cols = ("#b38f00", "#008ba3") if on else ("#ffd400", "#00e5ff")
        for ln, col in zip(self.rulers, cols):
            ln.setPen(pg.mkPen(col, width=2))
            # Beschriftung der Linie ('L1'/'L2') mit umfärben; falls die pyqtgraph-Version das nicht kann, ist es nicht schlimm.
            try:
                ln.label.setColor(QColor(col))
            except Exception:
                pass


    # ---- SVG-Export (eigene Zeichnung aus den Daten, siehe plc_svg.py) ----
    def svg_text(self, title, light=False):
        """SVG-Text dieses Diagramms: Achsen, sichtbare Kurven, Lineale und Legende wie auf dem Bildschirm.

        Das Diagramm wird nicht über Qt gerendert (QSvgGenerator gibt pyqtgraph-Kurven nicht zuverlässig wieder und
        verschiebt die Lineale), sondern aus den angezeigten Daten neu gezeichnet."""
        w, h = max(self.plot.width(), 480), max(self.plot.height(), 280)
        x0, x1 = self.axis_vbs[0].viewRange()[0]
        axes = []
        for ai, a in enumerate(self.cfg.axes):
            lo, hi = self.axis_vbs[ai].viewRange()[1]
            col = self.axis_colors[ai] if ai < len(self.axis_colors) else "#888888"
            axes.append(dict(name=a.name, color=col, lo=lo, hi=hi))
        # Kurven: die gerade angezeigten (sichtbaren) Daten; getData() liefert den sichtbaren, ggf. vergröberten Ausschnitt.
        series = []
        for vi, item in self.curves.items():
            if not item.isVisible():
                continue
            xd, yd = item.getData()
            if xd is None or len(xd) == 0:
                continue
            on = vi == self.highlighted
            faded = self.highlighted is not None and not on
            series.append(dict(x=np.asarray(xd, dtype=float), y=np.asarray(yd, dtype=float),
                               color=self.vars[vi].color, axis=self.var_axis[vi],
                               fill=self.vars[vi].dtype == "BOOL", width=4 if on else 2,
                               opacity=0.3 if faded else 1.0))
        # Lineale (nur offline sichtbar) in den Farben des jeweiligen Themas.
        cols = ("#b38f00", "#008ba3") if light else ("#ffd400", "#00e5ff")
        rulers = [dict(x=float(ln.value()), color=cols[k], label=f"L{k + 1}")
                  for k, ln in enumerate(self.rulers) if ln.isVisible()]
        # Legende mit den aktuell angezeigten Werten; BOOL als kleiner Verlauf (aus dem Legendenmuster).
        legend = []
        for vi in self.var_idx:
            v = self.vars[vi]
            val = self._vals.get(vi)
            txt = v.name if val is None else f"{v.name}: {fmt_value(val, v.dtype)}"
            shown = self.user_visible.get(vi, True)
            strip = None
            smp = self.legend_samples.get(vi)
            if isinstance(smp, BoolSample) and smp.vals is not None:
                strip = np.asarray(smp.vals)
            legend.append(dict(text=txt if shown else f"{txt} (aus)", color=v.color if shown else "#888888",
                               strip=strip, bold=vi == self.highlighted, dim=not shown))
        return build_svg(int(w), int(h), title, (x0, x1), axes, series, rulers, legend, light)

    def export_svg(self, path, title, light=False):
        """Diagramm als SVG-Datei speichern."""
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.svg_text(title, light))


# ---------------------------------------------------------------------------------------
# Seite (Tab/Dock) mit mehreren Diagrammen
# ---------------------------------------------------------------------------------------
class ChartPage(QScrollArea):
    """Eine Seite (Dock/Tab) mit einem oder mehreren Diagrammen. Jedes Diagramm hat eine Mindesthöhe
    (bzw. -breite); passen nicht alle ins Fenster, erscheint eine Scrollleiste.

    Anordnung der Diagramme: ``untereinander`` (eine Spalte), ``nebeneinander`` (eine Zeile) oder
    ``raster`` (Zeilen und Spalten; Spaltenzahl vorgegeben oder automatisch ~ Wurzel der Diagrammzahl)."""
    # Mindesthöhe jedes Diagramms (und -breite bei mehreren Spalten) in Pixeln.
    MIN_H = 240
    MIN_W = 380

    # Diagramm einer anderen Seite wurde hierher gezogen: (gezogenes Diagramm, Diagramm, vor/hinter das es soll, -1 = ans
    # Ende); das Hauptfenster verschiebt es (MainWindow.move_chart).
    moved_in = Signal(int, int)

    # panels: ChartPanel-Objekte dieser Seite; mode: Anordnung; columns: Spaltenzahl im Raster (0 = automatisch).
    def __init__(self, panels, mode="untereinander", columns=0):
        """Seite mit Diagrammen: untereinander (mit Mindesthöhe und Scrollleiste), nebeneinander oder im Raster mit
        ``columns`` Spalten."""
        super().__init__()
        self.panels = list(panels)
        self.mode, self.columns = mode, columns
        self.titles_always = False               # mehrere Seiten: Titel immer zeigen (Ziehen auf andere Seiten)
        self.setAcceptDrops(True)                # gezogenes Diagramm auf freie Fläche: ans Ende dieser Seite
        # widgetResizable: der Inhalt passt sich der Fensterbreite an; ist er höher als der sichtbare Bereich, erscheint die Scrollleiste.
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        # Auch eine sehr kleine Seite bleibt bedienbar (sie scrollt dann).
        self.setMinimumHeight(120)
        # Innenwidget mit dem Gitter-Layout (alle Anordnungen sind Spezialfälle eines Gitters), das alle Diagramme aufnimmt.
        body = QWidget()
        self.grid = QGridLayout(body)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        ncol = self.n_cols()
        # Jedes Diagramm: Mindestgröße setzen, Titelzeile nur zeigen, wenn es mehrere gibt, und das Umordnen per Drag & Drop anbinden.
        for p in self.panels:
            p.setMinimumHeight(self.MIN_H)
            if ncol > 1:
                p.setMinimumWidth(self.MIN_W)
            p.dropped.connect(self.on_dropped)
        self.update_titles()
        self.layout_panels()
        self.setWidget(body)

    def update_titles(self):
        """Titelzeilen zeigen, wenn es etwas zu ziehen gibt (mehrere Diagramme hier oder mehrere Seiten)."""
        for p in self.panels:
            p.title_visible(len(self.panels) > 1 or self.titles_always)

    def take(self, panel):
        """Diagramm von dieser Seite nehmen (wechselt auf eine andere)."""
        self.grid.removeWidget(panel)
        panel.dropped.disconnect(self.on_dropped)
        self.panels.remove(panel)
        self.update_titles()
        self.layout_panels()

    def put(self, panel, before=None):
        """Diagramm auf diese Seite setzen: vor ``before`` (ChartPanel dieser Seite), sonst ans Ende."""
        self.panels.insert(self.panels.index(before) if before in self.panels else len(self.panels), panel)
        panel.setMinimumHeight(self.MIN_H)
        panel.setMinimumWidth(self.MIN_W if self.n_cols() > 1 else 0)
        panel.dropped.connect(self.on_dropped)
        self.update_titles()
        self.layout_panels()
        panel.show()

    def dragEnterEvent(self, ev):
        """Gezogene Diagrammtitel (auch von anderen Seiten) annehmen."""
        if ev.mimeData().hasFormat(MIME_CHART):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        """Auf freie Fläche der Seite abgelegt: Diagramm einer anderen Seite ans Ende dieser setzen."""
        try:
            src = int(bytes(ev.mimeData().data(MIME_CHART)).decode())
        except ValueError:
            return
        ev.acceptProposedAction()
        if all(p.ci != src for p in self.panels):
            self.moved_in.emit(src, -1)

    def n_cols(self):
        """Anzahl der Spalten der aktuellen Anordnung."""
        n = max(len(self.panels), 1)
        if self.mode == "untereinander":
            return 1
        if self.mode == "nebeneinander":
            return n
        return min(self.columns if self.columns > 0 else math.ceil(math.sqrt(n)), n)

    def layout_panels(self):
        """Diagramme der Reihe nach in das Gitter setzen (Zeile für Zeile). Im Raster füllt das letzte Diagramm
        den Rest einer unvollständigen Zeile aus."""
        # Alte Positionen und Dehnungsfaktoren verwerfen.
        for p in self.panels:
            self.grid.removeWidget(p)
        for r in range(self.grid.rowCount()):
            self.grid.setRowStretch(r, 0)
        for c in range(self.grid.columnCount()):
            self.grid.setColumnStretch(c, 0)
        ncol, n = self.n_cols(), len(self.panels)
        for k, p in enumerate(self.panels):
            r, c = divmod(k, ncol)
            span = ncol - c if (k == n - 1 and self.mode == "raster") else 1
            self.grid.addWidget(p, r, c, 1, span)
        for r in range((n + ncol - 1) // ncol):
            self.grid.setRowStretch(r, 1)
        for c in range(ncol):
            self.grid.setColumnStretch(c, 1)

    def on_dropped(self, src_ci, dst_ci):
        """Diagramm per Drag & Drop an die Position eines anderen Diagramms verschieben."""
        src = next((p for p in self.panels if p.ci == src_ci), None)
        dst = next((p for p in self.panels if p.ci == dst_ci), None)
        if src is None and dst is not None:          # von einer anderen Seite: Hauptfenster verschiebt
            self.moved_in.emit(src_ci, dst_ci)
            return
        if src is None or dst is None or src is dst:
            return
        # Reihenfolge ändern: das gezogene Diagramm hinter (bei Ziehen nach hinten) bzw. vor (bei Ziehen nach vorn) das Ziel setzen.
        si, di = self.panels.index(src), self.panels.index(dst)
        self.panels.remove(src)
        self.panels.insert(self.panels.index(dst) + (1 if si < di else 0), src)
        # Gitter neu aufbauen: alle Diagramme in neuer Reihenfolge wieder einsetzen.
        self.layout_panels()


# ---------------------------------------------------------------------------------------
# Status-LED einer Steuerung
# ---------------------------------------------------------------------------------------
# Farben der Zustände: grau = aus/gestoppt, gelb = Verbindungsaufbau, grün = verbunden, rot = Fehler.
LED_COLORS = {"off": "#7d8590", "connecting": "#e6b800", "ok": "#2ecc71", "error": "#e5484d"}


class _Dot(QWidget):
    """Ein farbiger Punkt (die eigentliche LED)."""

    def __init__(self):
        """Punkt mit 14 × 14 Pixeln, anfangs grau (Zustand „aus“)."""
        super().__init__()
        self.setFixedSize(14, 14)
        self.color = QColor(LED_COLORS["off"])

    def paintEvent(self, _ev):
        """Gefüllten Kreis in der Zustandsfarbe mit etwas dunklerem Rand zeichnen."""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(self.color.darker(160), 1))
        p.setBrush(QBrush(self.color))
        p.drawEllipse(1, 1, 11, 11)
        p.end()


class PlcLed(QWidget):
    """Status-LED mit Name; der Tooltip zeigt den Text des Zustands (Verbindung, Fehler, Zykluszeit)."""

    def __init__(self, name):
        """LED (Punkt) und Name der Steuerung nebeneinander; ``_key`` merkt den zuletzt gezeigten Zustand."""
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 0, 6, 0)
        lay.setSpacing(4)
        self.dot = _Dot()
        self.lbl = QLabel(name)
        lay.addWidget(self.dot)
        lay.addWidget(self.lbl)
        self._key = None

    def set_state(self, state, text):
        """Zustand anzeigen; wird nur neu gezeichnet, wenn er sich geändert hat."""
        if self._key == (state, text):
            return
        self._key = (state, text)
        self.dot.color = QColor(LED_COLORS.get(state, LED_COLORS["off"]))
        self.dot.update()
        self.setToolTip(text)


# ---------------------------------------------------------------------------------------
# Hauptfenster
# ---------------------------------------------------------------------------------------

def dock_features(dock):
    """Unter Wayland (ohne XWayland, siehe ``plc_common.qt_platform_setup``) Docks nicht verschieben oder abtrennen
    lassen: Qt zieht sie dort über eine Drag-and-Drop-Schleife, die abstürzen kann. Anordnen geht weiter über das Menü
    Ansicht (untereinander, nebeneinander, Tabs)."""
    if QApplication.platformName() == "wayland":
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetClosable)

class MainWindow(QMainWindow):
    """Hauptfenster des Loggers: Diagramme (Docks), Werteanzeige, Online/Offline, Lineale, Menüs, Status-LEDs. Datenquelle:
    lokaler Recorder, CSV-Datei, Datenbank oder (Client) Webserver eines anderen Loggers."""
    # config_path: Konfigurationsdatei (JSON); demo: Demo-Modus vorwählen; client: angemeldete plc_client.Connection
    # (Betriebsart Client: Konfiguration und Messwerte kommen vom Webserver eines anderen Loggers).
    def __init__(self, config_path, demo=False, client=None):
        """Konfiguration laden, Oberfläche aufbauen, Zeitgeber starten; ``demo``: Demo-Modus vorwählen, ``client``:
        angemeldete Verbindung zu einem anderen Logger."""
        super().__init__()
        # Menüleiste im Fenster: Unter Linux (KDE Plasma, Ubuntu mit globalem Menü …) wandert sie sonst in die
        # Leiste der Arbeitsoberfläche und fehlt im Fenster – samt Logo rechts oben. macOS: wie üblich oben am Bildschirm.
        self.menuBar().setNativeMenuBar(sys.platform == "darwin")
        self.resize(1400, 800)
        self.config_path = config_path
        self.client = client
        # Konfiguration laden; ohne Konfigurationsdatei erscheint eine leere Standardkonfiguration, bei einer fehlerhaften Datei
        # eine Meldung (das Fenster öffnet trotzdem, die Konfiguration kann dann neu geladen werden).
        # Als Client: Konfiguration vom Server.
        if client is not None:
            from plc_client import model_from_konfig
            self.conn, self.charts, self.vars, self.plcs = model_from_konfig(client.konfig or client.connect())
        else:
            self.conn, self.charts, self.vars, self.plcs = self._read_config(config_path)
        # Aktuelle Anordnung der Seiten (untereinander/nebeneinander/tabs) und der Diagramme innerhalb einer Seite.
        self.layout_mode = self.conn["anordnung"]
        self.page_mode = self._page_mode_from(self.conn)
        # Aufzeichnung: der Recorder (Threads, Puffer, CSV, Archiv). source: Herkunft der angezeigten Daten
        # ('rec' = laufende/gestoppte Aufzeichnung, 'csv' = geladene Datei, 'none' = noch nichts).
        self.rec = None
        self.source = "none"
        # Webserver (optional) und der Schlüssel seiner Einstellungen (zum Erkennen von Änderungen).
        self.web = None
        self._web_key = None
        # Betriebsart: True = online (fortlaufend), False = offline (Rückblick). dirty: Anzeige muss beim nächsten Takt
        # aktualisiert werden, auch ohne neue Daten (z. B. nach Änderung der Fensterbreite).
        self.online = True
        self.dirty = False
        # _block/_rblock: Sperren gegen Rückkopplung (Programm ändert Zeitbereich bzw. Lineale und löst dabei selbst Ereignisse aus).
        self._block = False
        self._rblock = False
        self._busy = False              # _wait läuft (Stoppen, Laden, Export): Start/Stop und Schließen gesperrt
        # Werte an den Linealen gebündelt berechnen (beim Ziehen höchstens alle 40 ms, Kennwerte über viele Punkte)
        self._ruler_timer = QTimer(self)
        self._ruler_timer.setSingleShot(True)
        self._ruler_timer.setInterval(40)
        self._ruler_timer.timeout.connect(self.update_offline_values)
        # Offline: Zeitgrenzen der Momentaufnahme, aktueller Ausschnitt (view_x) und Lineal-Zeitpunkte.
        self.snap_t0 = 0.0
        self.snap_t1 = 0.0
        self.view_x = (0.0, 1.0)
        self.ruler_t = [None, None]
        # Angezeigte Daten: self.t = Zeitstempel (aufsteigend), self.y[i] = Werte der Variable i (numpy-Felder).
        # Online ist das der Ausschnitt des Zeitfensters, offline eine Kopie aller Daten.
        self.t = np.empty(0)
        self.y = np.empty((len(self.vars), 0))
        # Anzeigeobjekte: Kurven je Variable, Panels je Diagramm, Docks je Seite sowie Zuordnungen für den schnellen Zugriff.
        self.curves = []
        self.panels = []
        self.page_docks = []
        self.dock_of_chart = {}
        self.panel_of_var = {}
        # Vom Benutzer ausgeblendete Kurven (nach Variablenname), bleiben beim Neuaufbau der Anzeige erhalten.
        self.hidden = set()     # ausgeblendete Kurven (Variablennamen)
        # master: erstes Diagramm (alle anderen sind mit seiner Zeitachse verknüpft); row_of: Variable -> Zeile der Wertetabelle.
        self.master = None
        self.row_of = {}
        # Zeitachsen: Mausrad, Ziehen und Zoom-Rechteck wirken nur auf das Diagramm unter dem Mauszeiger (active = zuletzt
        # bedientes Diagramm). synced: alle Diagramme zeigen denselben Ausschnitt („Zeitachsen angleichen“).
        self.active = None
        self.synced = True
        # Status-LEDs (eine je Steuerung) und der Textspeicher der letzten Meldungen.
        self.leds = []
        # Gemerkte Dock-Anordnungen (QMainWindow.saveState) je Seitenstruktur, damit sie beim Neuaufbau erhalten bleiben.
        self._states = {}
        self._sig = None
        self._shot_dir = BASE_DIR
        # Ereignisprotokoll der Trigger: Viewer-Fenster (bei Bedarf angelegt) und Protokoll ohne laufende Aufzeichnung.
        self.event_viewer = None
        self._offline_events = None
        self._ev_seen = None
        # Trigger-Marken an der Zeitachse: alle Marken des Ereignisprotokolls (sortiert) und die zuletzt gezeigten.
        self._marks, self._mark_times, self._marks_key, self._marks_shown = [], [], None, None
        # Oberfläche und Anzeige aufbauen, dann den 100-ms-Takt starten, der die Anzeige aktualisiert (refresh).
        self._build_ui()
        # Fensteranordnung und Demo-Schalter aus der Konfiguration (Block „fenster“, beim Schließen gespeichert)
        win = self._read_window_block(config_path)
        if win.get("geometrie"):
            self.restoreGeometry(QByteArray.fromBase64(win["geometrie"].encode("ascii")))
        self.act_demo.setChecked(demo or (bool(win.get("demo")) and client is None))
        self.setWindowTitle(self._title())
        self._sync_menus()
        self._rebuild()
        self._rebuild_leds()
        self._apply_web()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(100)
        # Zähler der offenen Ereignisse jede Sekunde prüfen (auch ohne Aufzeichnung, z. B. neben einem Headless-Logger).
        self.ev_timer = QTimer(self)
        self.ev_timer.timeout.connect(self.update_event_button)
        self.ev_timer.start(1000)
        self.update_event_button()
        self._client_ui()
        if client is not None:
            QTimer.singleShot(0, lambda: self.act_run.setChecked(True))       # gleich verbinden

    # Konfiguration einer Datei lesen -> (conn, charts, variables, plcs); bei Fehlern Meldung und Standardkonfiguration.
    def _read_config(self, path):
        """Konfiguration lesen -> (conn, charts, variables, plcs) oder None mit Meldung."""
        try:
            conn, charts, variables = load_config(path)
            return conn, charts, variables, load_plcs(path)
        except Exception as e:
            QMessageBox.warning(self, tr("Konfiguration"), tr("Die Konfiguration konnte nicht gelesen werden:\n{0}\n\n{1}").format(path, e))
            from plc_common import Chart, Plc, default_connection
            return default_connection(), [Chart()], [], [Plc()]

    # Anordnung der Diagramme innerhalb einer Seite: aus der Konfiguration, sonst abgeleitet von der Seitenanordnung
    # (ältere Konfigurationen: 'nebeneinander' stellte auch die Diagramme einer Seite nebeneinander).
    @staticmethod
    def _page_mode_from(conn):
        """Anordnung der Diagramme aus der Konfiguration (neue Einstellung oder aus der alten abgeleitet)."""
        return conn.get("seite_anordnung") or ("nebeneinander" if conn["anordnung"] == "nebeneinander"
                                               else "untereinander")

    # Fenstertitel: Programmname, Projektname und Name der Konfigurationsdatei.
    def _title(self):
        """Fenstertitel: Projekt und Konfigurationsdatei bzw. Adresse des Servers im Client-Betrieb."""
        proj = self.conn.get("projekt", "")
        if self.client is not None:
            return "PLC Datenlogger" + (f" – {proj}" if proj else "") + "  [" + tr("Client: {0}").format(
                self.client.url) + "]"
        return "PLC Datenlogger" + (f" – {proj}" if proj else "") + f"  [{os.path.basename(self.config_path)}]"

    # ---------------- UI ----------------
    def _build_ui(self):
        """Menüs, Werkzeugleiste, Statuszeile mit LEDs und die Diagramme (Docks) aufbauen."""
        # Fenster-Icon: konfiguriertes Icon, sonst das Logo, sonst das Standard-Symbol.
        self.setWindowIcon(app_icon(self.conn.get("icon", ""), self.conn.get("logo", "")))
        # Verschachtelte Docks erlauben (frei kombinierbar: nebeneinander, übereinander, als Tabs).
        self.setDockNestingEnabled(True)
        # Die Diagramme liegen alle in Docks; das zentrale Widget bleibt leer und wird versteckt, damit die Docks das ganze Fenster füllen.
        central = QWidget()
        self.setCentralWidget(central)
        central.hide()  # Diagramm-Docks füllen das gesamte Fenster

        # Wertetabelle als Dock rechts: online 'Aktuell', offline Lineal 1, Lineal 2 und Differenz.
        # Werte-/Lineal-Tabelle
        self.dock = QDockWidget(tr("Werte"), self)
        self.dock.setObjectName("werte")
        from plc_about import set_help
        set_help(self.dock, "Wertetabelle (Werteanzeige)")
        box = QWidget()
        bl = QVBoxLayout(box)
        self.lbl_time = QLabel("–")
        # Spalten: Variable, Wert (online aktuell / offline Lineal 1), Lineal 2, Differenz und offline die Kennwerte
        # zwischen den Linealen (Minimum, Maximum, Mittelwert, Standardabweichung).
        self.table = ValueTable(0, 8)
        self.table.setDragEnabled(True)               # Zeile auf ein Diagramm ziehen: dort zusätzlich anzeigen
        self.table.setDragDropMode(QTableWidget.DragDropMode.DragOnly)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setMinimumSectionSize(70)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemChanged.connect(self.on_item_changed)
        bl.addWidget(self.lbl_time)
        bl.addWidget(self.table)
        self.dock.setWidget(box)
        dock_features(self.dock)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

        # ---- Aktionen (Werkzeugleiste und Menüs) ----
        # Aktionen
        # Start/Stop: umschaltbar; toggled meldet sowohl das Anhaken als auch das Abhaken.
        self.act_run = QAction(tr("▶ Start"), self)
        self.act_run.setCheckable(True)
        self.act_run.toggled.connect(self.on_run_toggled)
        # Online/Offline-Umschalter (Standard: online).
        self.act_online = QAction(tr("Online"), self)
        self.act_online.setCheckable(True)
        self.act_online.setChecked(True)
        self.act_online.toggled.connect(self.set_online)
        act_load = QAction(tr("CSV laden"), self)
        act_load.triggered.connect(self.load_csv)
        self.act_load_db = act_load_db = QAction(tr("Aus Datenbank laden …"), self)
        act_load_db.setShortcut("Ctrl+D")
        act_load_db.setToolTip(tr("Zeitraum aus der Datenbank wählen und offline anzeigen"))
        act_load_db.triggered.connect(self.load_db)
        self.act_cfg = act_cfg = QAction(tr("Konfig-Editor"), self)
        act_cfg.setToolTip(tr("Konfigurationsprogramm mit dieser Konfigurationsdatei öffnen"))
        act_cfg.triggered.connect(self.open_config)
        # Konfigurationsdatei laden (beliebiger Dateiname) bzw. die aktuelle neu einlesen (nach Änderungen im Editor).
        self.act_cfg_load = act_cfg_load = QAction(tr("Config laden …"), self)
        act_cfg_load.setShortcut("Ctrl+O")
        act_cfg_load.setToolTip(tr("Andere Konfigurationsdatei laden (beliebiger Dateiname)"))
        act_cfg_load.triggered.connect(self.load_config_file)
        self.act_cfg_reload = act_cfg_reload = QAction(tr("Konfiguration neu laden"), self)
        act_cfg_reload.setShortcut("F5")
        act_cfg_reload.triggered.connect(lambda: self.set_config(self.config_path))
        self.act_web = act_web = QAction(tr("Webserver-Adresse …"), self)
        act_web.triggered.connect(self.show_web_url)
        self.act_proc = act_proc = QAction(tr("Prozessbild im Browser"), self)
        act_proc.setToolTip(tr("Prozessbild (Kacheln mit Werten, Zeigern, Lampen) des Webservers im Browser öffnen"))
        act_proc.triggered.connect(self.open_process_view)
        act_quit = QAction(tr("Beenden"), self)
        act_quit.triggered.connect(self.close)
        # Die Werteanzeige schaltet das Dock der Wertetabelle (dessen eigene Anzeigen-Aktion wird wiederverwendet).
        self.act_vals = self.dock.toggleViewAction()
        self.act_vals.setText(tr("Werteanzeige"))
        # Balken: Anfangszustand aus der Konfiguration; Umschalten wirkt sofort auf alle Diagramme.
        self.act_bars = QAction(tr("Balken"), self)
        self.act_bars.setCheckable(True)
        self.act_bars.setChecked(bool(self.conn["balken"]))
        self.act_bars.toggled.connect(
            lambda on: [p.set_bars_visible(on) for p in self.panels])
        # Lineale auf 1/3 und 2/3 des sichtbaren Zeitbereichs zurücksetzen (nur offline sinnvoll).
        act_rul = QAction(tr("Lineale zurücksetzen"), self)
        act_rul.triggered.connect(self.reset_rulers)
        # Demo-Modus: simulierte Werte; wird vor dem Start gewählt und ist während der Aufzeichnung gesperrt.
        self.act_demo = QAction(tr("Demo"), self)
        self.act_demo.setCheckable(True)
        self.act_demo.setToolTip(tr("Simulierte Werte statt SPS-Verbindung (vor dem Start wählen)"))
        # BOOL-Kurven zusätzlich im Diagramm zeichnen (Standard aus: nur Streifen in der Legende).
        self.act_boolplot = QAction(tr("Bool im Diagramm"), self)
        self.act_boolplot.setCheckable(True)
        self.act_boolplot.setToolTip(tr("BOOL-Kurven zusätzlich im Diagramm zeichnen (sonst nur als Linie/Streifen neben dem Namen in der Legende)"))
        self.act_boolplot.toggled.connect(
            lambda on: ([p.set_bool_in_plot(on) for p in self.panels], setattr(self, "dirty", True)))
        # Y-Auto: alle Y-Achsen automatisch skalieren (überschreibt feste Bereiche aus der Konfiguration).
        self.act_yauto = QAction(tr("Y-Auto"), self)
        self.act_yauto.setCheckable(True)
        self.act_yauto.setToolTip(tr("Alle Y-Achsen automatisch skalieren (überschreibt feste Bereiche)"))
        self.act_yauto.toggled.connect(
            lambda on: [p.apply_scaling(on) for p in self.panels])
        # Zoom: Rechteck mit der linken Maustaste (umschaltbar), Zeitachsen angleichen, Zoom zurücksetzen.
        self.act_zoomrect = QAction(tr("Zoom-Rechteck"), self)
        self.act_zoomrect.setCheckable(True)
        self.act_zoomrect.setToolTip(tr("Mit der linken Maustaste einen Bereich aufziehen: Zeit und Werte dieses Diagramms "
                                        "vergrößern (aus: linke Maustaste verschiebt die Zeitachse)"))
        self.act_zoomrect.toggled.connect(
            lambda on: [setattr(p.plot.getViewBox(), "rect_zoom", on) for p in self.panels])
        self.act_sync = QAction(tr("Zeitachsen angleichen"), self)
        self.act_sync.setToolTip(tr("Alle Diagramme auf den Zeitausschnitt des zuletzt bedienten Diagramms setzen "
                                    "(Mausrad und Zoom wirken nur auf das Diagramm unter dem Mauszeiger)"))
        self.act_sync.triggered.connect(lambda: self.sync_axes())
        self.act_zoomreset = QAction(tr("Zoom zurücksetzen"), self)
        self.act_zoomreset.setToolTip(tr("Y-Achsen wieder wie konfiguriert skalieren und die Zeitachsen angleichen"))
        self.act_zoomreset.triggered.connect(self.reset_zoom)
        # Werte am Mauszeiger (online): Linie am nächsten Messpunkt mit Uhrzeit und Werten; Einstellung bleibt gespeichert.
        self.act_mousevals = QAction(tr("Werte am Mauszeiger (online)"), self)
        self.act_mousevals.setCheckable(True)
        self.act_mousevals.setChecked(bool(load_settings().get("mauswerte", True)))
        self.act_mousevals.setToolTip(tr("Im Online-Modus Zeit und Werte aller Kurven an der Mausposition anzeigen"))
        self.act_mousevals.toggled.connect(lambda on: (save_settings(mauswerte=on), self._apply_mode()))
        # Trigger-Marken an der Zeitachse (Ereignisse, Aufnahmen per Trigger, Notizen); Einstellung bleibt gespeichert.
        self.act_marks = QAction(tr("Trigger-Marken an der Zeitachse"), self)
        self.act_marks.setCheckable(True)
        self.act_marks.setChecked(bool(load_settings().get("marken", True)))
        self.act_marks.setToolTip(tr("Ereignisse, Beginn von Trigger-Aufnahmen und Notizen als senkrechte Linie im Diagramm"))
        self.act_marks.toggled.connect(lambda on: (save_settings(marken=on), self.show_marks(force=True)))

        # Screenshot-Menü (Einträge je Diagramm werden in _rebuild erzeugt) und die Option für hellen Hintergrund.
        self.menu_shot = QMenu(tr("Screenshot"), self)  # wird je Diagramm gefüllt
        self.act_shot_light = QAction(tr("Heller Hintergrund (für Berichte/Druck)"), self)
        self.act_shot_light.setCheckable(True)
        # Werkzeugleiste oben (nicht verschiebbar). Die Objektnamen werden für saveState/restoreState benötigt.
        tb = self.addToolBar(tr("Steuerung"))
        tb.setObjectName("tb_steuerung")
        tb.setMovable(False)
        for a in (self.act_run, self.act_online, act_load, act_cfg_load, act_cfg,
                  self.act_vals, self.act_bars, self.act_yauto, self.act_boolplot,
                  act_rul, self.act_demo, self.act_zoomrect, self.act_sync, self.act_zoomreset):
            tb.addAction(a)
        # Breite des sichtbaren Zeitfensters in Sekunden (online: letzte N Sekunden, offline: Breite des Ausschnitts).
        tb.addWidget(QLabel(tr("  Fenster [s]: ")))
        self.win_spin = QSpinBox()
        self.win_spin.setRange(1, 604800)
        self.win_spin.setValue(self.conn["fenster_s"])
        self.win_spin.valueChanged.connect(self.on_window_changed)
        tb.addWidget(self.win_spin)
        # Screenshot-Knopf mit Auswahlmenü (InstantPopup: das Menü öffnet sich beim Klick).
        btn_shot = QToolButton()
        btn_shot.setText(tr("Screenshot"))
        btn_shot.setToolTip(tr("Einzelnes Diagramm als PNG oder SVG speichern"))
        btn_shot.setMenu(self.menu_shot)
        btn_shot.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tb.addWidget(btn_shot)

        # Zeit-Scrollleiste in einer zweiten Werkzeugleiste am unteren Rand (nur offline aktiv). Wertebereich 0..1000
        # entspricht der Position innerhalb der aufgezeichneten Zeit.
        # Zeit-Scrollbar (offline) unten
        self.scroll = QScrollBar(Qt.Orientation.Horizontal)
        self.scroll.setRange(0, 1000)
        self.scroll.setValue(1000)
        self.scroll.setEnabled(False)
        self.scroll.setMinimumWidth(300)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.scroll.valueChanged.connect(self.apply_offline_view)
        tb2 = QToolBar(tr("Zeit"))
        tb2.setObjectName("tb_zeit")
        tb2.setMovable(False)
        tb2.addWidget(self.scroll)
        self.addToolBar(Qt.ToolBarArea.BottomToolBarArea, tb2)

        # Menü 'Datei': Konfiguration laden/neu laden, Konfigurationsprogramm, CSV laden, Webserver-Adresse, Beenden.
        m_file = self.menuBar().addMenu(tr("Datei"))
        for a in (act_cfg_load, act_cfg_reload, act_cfg):
            m_file.addAction(a)
        m_file.addSeparator()
        # Betriebsart Client: Aufzeichnung eines anderen Loggers anzeigen (Konfiguration kommt vom Server).
        self.act_client = QAction(tr("Mit Logger verbinden (Client) …"), self)
        self.act_client.setShortcut("Ctrl+K")
        self.act_client.setToolTip(tr("Aufzeichnung eines anderen Loggers über dessen Webserver anzeigen (ohne "
                                      "eigene Konfiguration und Steuerung)"))
        self.act_client.triggered.connect(self.connect_client)
        m_file.addAction(self.act_client)
        self.act_leave = QAction(tr("Verbindung trennen (eigene Konfiguration)"), self)
        self.act_leave.triggered.connect(self.leave_client)
        m_file.addAction(self.act_leave)
        m_file.addSeparator()
        m_file.addAction(act_load)
        act_join = QAction(tr("CSV-Dateien aneinanderhängen und speichern …"), self)
        act_join.setToolTip(tr("Mehrere Aufzeichnungen nach der Zeit zusammenfügen, als neue CSV-Datei speichern "
                               "und offline anzeigen"))
        act_join.triggered.connect(self.join_csv)
        m_file.addAction(act_join)
        m_file.addAction(act_load_db)
        act_export = QAction(tr("Werte exportieren (CSV/Excel) …"), self)
        act_export.setShortcut("Ctrl+Shift+E")
        act_export.setToolTip(tr("Messwerte eines Zeitbereichs als CSV- oder Excel-Datei speichern, optional verdichtet"))
        act_export.triggered.connect(self.export_values)
        m_file.addAction(act_export)
        m_file.addAction(act_web)
        m_file.addAction(act_proc)
        act_events = QAction(tr("Ereignisprotokoll …"), self)
        act_events.setShortcut("Ctrl+E")
        act_events.setToolTip(tr("Ereignisse der Trigger anzeigen und quittieren"))
        act_events.triggered.connect(self.show_events)
        m_file.addAction(act_events)
        act_note = QAction(tr("Notiz ins Ereignisprotokoll …"), self)
        act_note.setShortcut("Ctrl+M")
        act_note.setToolTip(tr("Eigenen Eintrag mit Zeitstempel ins Ereignisprotokoll schreiben "
                            "(offline: Zeitpunkt von Lineal 1)"))
        act_note.triggered.connect(self.add_note)
        m_file.addAction(act_note)
        m_file.addSeparator()
        self.act_startbild = QAction(tr("Startbild beim Programmstart zeigen"), self)
        self.act_startbild.setCheckable(True)
        self.act_startbild.setChecked(bool(load_settings().get("startbild", True)))
        self.act_startbild.toggled.connect(lambda on: save_settings(startbild=on))
        m_file.addAction(self.act_startbild)
        m_file.addSeparator()
        m_file.addAction(act_quit)
        # Menü 'Sprache': alle Sprachdateien im Ordner 'sprachen' (Umschalten mit Neustart).
        self.menu_lang = self.menuBar().addMenu(tr("Sprache"))
        from plc_i18n import fill_language_menu
        fill_language_menu(self.menu_lang, self, lambda: program_command("logger", self.config_path))
        # Menü 'Ansicht': Anordnung der Seiten (Auswahl: genau eine), Seiten ein-/ausblenden, Werteanzeige, Balken.
        # Menü Ansicht
        m_view = self.menuBar().addMenu(tr("Ansicht"))
        m_arr = m_view.addMenu(tr("Anordnung"))
        # QActionGroup mit exclusive: immer genau ein Modus ist angehakt.
        grp = QActionGroup(self)
        grp.setExclusive(True)
        self.arr_actions = {}
        # Je Anordnungsmodus ein Menüeintrag; bei Auswahl wird die Anzeige mit set_layout neu aufgebaut.
        for key, text in LAYOUTS.items():
            a = QAction(tr(text), self)
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, k=key: self.set_layout(k))
            grp.addAction(a)
            m_arr.addAction(a)
            self.arr_actions[key] = a
        # Anordnung der Diagramme INNERHALB einer Seite: untereinander, nebeneinander oder als Raster (Spaltenzahl wählbar).
        m_page = m_view.addMenu(tr("Diagramme auf der Seite"))
        grp2 = QActionGroup(self)
        grp2.setExclusive(True)
        self.page_actions = {}
        for key, text in PAGE_LAYOUTS.items():
            a = QAction(tr(text), self)
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, k=key: self.set_page_mode(k))
            grp2.addAction(a)
            m_page.addAction(a)
            self.page_actions[key] = a
        m_cols = m_view.addMenu(tr("Raster-Spalten"))
        grp3 = QActionGroup(self)
        grp3.setExclusive(True)
        self.col_actions = {}
        for n in range(0, 7):
            a = QAction(tr("Automatisch") if n == 0 else str(n), self)
            a.setCheckable(True)
            a.triggered.connect(lambda _=False, c=n: self.set_columns(c))
            grp3.addAction(a)
            m_cols.addAction(a)
            self.col_actions[n] = a
        self.menu_charts = m_view.addMenu(tr("Seiten / Diagramme"))
        # Menü 'Screenshot' in der Menüleiste (zusätzlich zum Knopf in der Werkzeugleiste).
        self.menuBar().addMenu(self.menu_shot)
        # Menü 'Analyse': PID-Regler-Optimierung je Diagramm, bei dem sie in der Konfiguration eingeschaltet ist.
        self.menu_pid = self.menuBar().addMenu(tr("Analyse"))
        # Menü 'Hilfe': Bedienungsanleitung (F1) und Dialog „Über …“ (Version, Lizenz, Bibliotheken).
        from plc_about import add_help_menu
        add_help_menu(self)
        m_view.addAction(self.act_vals)
        m_view.addAction(self.act_mousevals)
        m_view.addAction(self.act_marks)
        m_view.addAction(self.act_bars)
        # Kundenlogo und Logo rechts oben in der Menüleiste (Eckenwidget), 28 Pixel hoch; ohne Angabe kein Logo.
        self.logo_lbl = LogoLabel()                # Strg + Umschalt + Doppelklick: verstecktes Info-Fenster
        self.logo_lbl.setPixmap(logos_pixmap((self.conn.get("kundenlogo", ""), logo_file(self.conn)), 28))
        self.logo_lbl.setContentsMargins(8, 0, 8, 0)
        self.menuBar().setCornerWidget(self.logo_lbl, Qt.Corner.TopRightCorner)  # Logo rechts oben
        # Statusleiste: links die Meldungen, rechts die Webserver-Adresse und je Steuerung eine Status-LED.
        # Aufzeichnung per Trigger: „wartet“ bzw. „Aufnahme läuft“ (nur in dieser Betriebsart sichtbar).
        self.lbl_capture = QLabel("")
        self.lbl_capture.setVisible(False)
        self.statusBar().addPermanentWidget(self.lbl_capture)
        self.lbl_web = QLabel("")
        self.statusBar().addPermanentWidget(self.lbl_web)
        # Zähler der offenen (unquittierten) Ereignisse; Klick öffnet den Ereignis-Viewer zum Quittieren.
        self.btn_events = QToolButton()
        self.btn_events.setAutoRaise(True)
        self.btn_events.clicked.connect(self.show_events)
        self.statusBar().addPermanentWidget(self.btn_events)
        self.led_box = QWidget()
        self.led_lay = QHBoxLayout(self.led_box)
        self.led_lay.setContentsMargins(0, 0, 0, 0)
        self.led_lay.setSpacing(2)
        self.statusBar().addPermanentWidget(self.led_box)
        self.statusBar().showMessage(tr("Bereit"))

    # ---------------- Variablen zusätzlich in anderen Diagrammen ----------------
    def _extra_indices(self):
        """Zusätzlich angezeigte Variablen: {Diagramm: [(Variablen-Index, Achse oder None)]}.

        Aus der Konfiguration (``Variable.extra``: feste Achse des Zieldiagramms) und hierher gezogene (``self.extra``,
        Namen; Achse None = eigene Achse mit Name und Skalierung der Herkunft). Einträge zu nicht mehr vorhandenen oder
        ausgeblendeten Variablen/Diagrammen entfallen."""
        out = {}
        for vi, v in enumerate(self.vars):
            if v.shown:
                for c, a in v.extra:
                    if 0 <= c < len(self.charts) and c != v.chart and all(x != vi for x, _a in out.get(c, [])):
                        out.setdefault(c, []).append((vi, a))
        vi_of = {}
        for i, v in enumerate(self.vars):
            vi_of.setdefault(v.name, i)
        ci_of = {}
        for i, c in enumerate(self.charts):
            ci_of.setdefault(c.name, i)
        for var, chart in self.extra:
            vi, ci = vi_of.get(var), ci_of.get(chart)
            if vi is None or ci is None or self.vars[vi].chart == ci or not self.vars[vi].shown:
                continue
            if all(x != vi for x, _a in out.get(ci, [])):
                out.setdefault(ci, []).append((vi, None))
        return out

    def on_var_dropped(self, vi, ci):
        """Variable aus der Werteanzeige auf Diagramm ``ci`` gezogen: dort zusätzlich anzeigen (eigene Achse mit Name und
        Skalierung der Herkunftsachse; gemerkt in der Konfigurationsdatei, Abschnitt „fenster“)."""
        if not (0 <= vi < len(self.vars) and 0 <= ci < len(self.charts)):
            return
        v, ch = self.vars[vi], self.charts[ci]
        if v.chart == ci or any(x == vi for x, _a in self._extra_indices().get(ci, [])):
            self.statusBar().showMessage(tr("„{0}“ wird in „{1}“ bereits angezeigt").format(v.name, ch.name), 5000)
            return
        self.extra.append((v.name, ch.name))
        self._rebuild_keep_view()
        self.statusBar().showMessage(tr("„{0}“ zusätzlich in „{1}“ angezeigt").format(v.name, ch.name), 5000)

    def on_extra_removed(self, vi, ci):
        """Zusätzlich angezeigte Variable aus Diagramm ``ci`` entfernen (Rechtsklick auf den Legendeneintrag)."""
        key = (self.vars[vi].name, self.charts[ci].name)
        if key not in [tuple(e) for e in self.extra]:      # in der Konfiguration festgelegt
            self.statusBar().showMessage(tr("„{0}“ ist diesem Diagramm in der Konfiguration zugeordnet (ändern im "
                                            "Konfigurationsprogramm: Rechtsklick auf den Eintrag im Baum)").format(key[0]), 8000)
            return
        self.extra = [e for e in self.extra if tuple(e) != key]
        self._rebuild_keep_view()

    def _rebuild_keep_view(self):
        """Diagramme neu aufbauen und Daten, Zeitausschnitt und Lineale wie vorher zeigen."""
        rulers, view = list(self.ruler_t), self.view_x
        self._rebuild()
        if len(self.t) == 0 or not self.master:
            return
        if self.online:
            self.dirty = True
            return
        for i in range(len(self.curves)):
            self.set_curve(i, self.t, self.y[i])
        for i, p in self.copies:
            self.set_curve(i, self.t, self.y[i], p.curves[i])
        for p in self.panels:
            self.set_view(p, *view)
        self.view_x = view
        for k, pos in enumerate(rulers):
            if pos is not None:
                self.set_rulers(k, pos)
        self.update_bool_strips()
        self.update_offline_values()

    def move_chart(self, ci, page, before_ci=-1):
        """Diagramm ``ci`` auf die Seite ``page`` (ChartPage) verschieben, vor das Diagramm ``before_ci`` (-1: ans
        Ende). Kurven, Daten, Zoom und Dock-Anordnung bleiben; die Seitenangabe des Diagramms ändert sich für diese
        Sitzung (die Konfiguration bleibt unverändert). Eine leer gewordene Seite wird ausgeblendet."""
        panel = next((p for p in self.panels if p.ci == ci), None)
        dock = next((d for d in self.page_docks if d.widget() is page), None)
        old = self.dock_of_chart.get(ci)
        if panel is None or dock is None or old is None or old is dock:
            return
        old.widget().take(panel)
        before = next((p for p in page.panels if p.ci == before_ci), None)
        page.put(panel, before)
        self.dock_of_chart[ci] = dock
        self.charts[ci].page = dock.windowTitle()    # ein späterer Neuaufbau (z. B. Variablen) behält die Seite
        if not old.widget().panels:
            old.hide()
        dock.show()
        dock.raise_()
        self.statusBar().showMessage(tr("„{0}“ auf Seite „{1}“ verschoben").format(self.charts[ci].name,
                                                                                  dock.windowTitle()), 5000)

    def _chart_page_menu(self, panel, pos):
        """Rechtsklick auf eine Titelzeile: Menü „Auf Seite verschieben“ mit den übrigen Seiten."""
        cur = self.dock_of_chart.get(panel.ci)
        others = [d for d in self.page_docks if d is not cur]
        if not others:
            return
        menu = QMenu(self)
        sub = menu.addMenu(tr("Auf Seite verschieben"))
        for d in others:
            sub.addAction(d.windowTitle()).triggered.connect(
                lambda _=False, d=d: self.move_chart(panel.ci, d.widget()))
        menu.exec(pos)

    def page_groups(self):
        """Seiten (Docks/Tabs) bestimmen: [(Seitenname, [Diagramm-Indizes])].

        Diagramme mit gleichem Seitennamen (Konfiguration) teilen sich eine Seite. Ohne Seitenangaben
        liegen alle Diagramme auf einer Seite - im Modus "Tabs" je Diagramm ein Tab."""
        # Ohne Seitenangaben in der Konfiguration: alle Diagramme auf einer Seite; im Modus 'Tabs' dagegen je Diagramm ein Tab.
        if not any(c.page for c in self.charts):
            if self.layout_mode == "tabs":
                return [(c.name, [ci]) for ci, c in enumerate(self.charts)]
            return [(tr("Diagramme"), list(range(len(self.charts))))]
        # Mit Seitenangaben: Diagramme mit gleichem Seitennamen gruppieren; Diagramme ohne Seitenname bilden eine eigene Seite.
        groups = {}
        for ci, c in enumerate(self.charts):
            groups.setdefault(c.page or c.name, []).append(ci)
        return list(groups.items())

    def _rebuild(self):
        """Seiten, Diagramme, Kurven und Werte-Tabelle passend zu Konfiguration/Variablen aufbauen."""
        # Aktuelle Dock-Anordnung merken (Größen, Positionen), bevor die Docks abgebaut werden.
        if self.page_docks and self._sig is not None:
            self._states[self._sig] = self.saveState()
        # Alte Seiten und Diagramme entfernen und die Zuordnungstabellen zurücksetzen.
        for d in self.page_docks:
            self.removeDockWidget(d)
            d.deleteLater()
        self.page_docks, self.panels = [], []
        self.dock_of_chart, self.panel_of_var = {}, {}
        self.curves = [None] * len(self.vars)
        self.copies = []                         # zusätzlich angezeigte Kurven: (Variablen-Index, ChartPanel)
        extra_of = self._extra_indices()
        self.master = None
        self.active = None
        self.synced = True
        self.ruler_t = [None, None]
        self._marks_shown = None                 # neue Diagramme: Marken beim nächsten Anzeigen neu setzen
        show_bars = self.act_bars.isChecked()

        # Pro Diagramm ein ChartPanel (Kurven, Legende, Balken, Lineale) anlegen.
        for ci, ch in enumerate(self.charts):
            # Variablen dieses Diagramms: alle, deren Diagramm-Index passt (Reihenfolge wie in der Konfiguration).
            idx = [i for i, v in enumerate(self.vars) if v.chart == ci and v.shown]
            # zusätzlich hierher gezogene Variablen: je Herkunftsachse eine eigene Achse (Name und Skalierung von dort)
            cfg, axis_of, own = ch, {}, {}
            for vi, ai in extra_of.get(ci, []):
                v = self.vars[vi]
                if ai is not None:                   # Konfiguration: Achse des Zieldiagramms
                    axis_of[vi] = min(max(ai, 0), len(ch.axes) - 1)
                    continue
                src = self.charts[v.chart].axes if 0 <= v.chart < len(self.charts) and self.charts[v.chart].axes else []
                key = (v.chart, min(max(v.axis, 0), len(src) - 1) if src else 0)
                if key not in own:
                    if cfg is ch:
                        cfg = dataclasses.replace(ch, axes=list(ch.axes))
                    cfg.axes.append(dataclasses.replace(src[key[1]]) if src else Axis(v.name))
                    own[key] = len(cfg.axes) - 1
                axis_of[vi] = own[key]
            panel = ChartPanel(ci, cfg, idx + list(axis_of), self.vars, show_bars, self.act_boolplot.isChecked(),
                               int(self.conn.get("balken_breite", 14) or 14), axis_of=axis_of)
            panel.var_dropped.connect(self.on_var_dropped)
            panel.extra_removed.connect(self.on_extra_removed)
            panel.apply_scaling(self.act_yauto.isChecked())
            self.panels.append(panel)
            # Kurven und Panel je Variable eintragen; vom Benutzer ausgeblendete Kurven (Namen in self.hidden) bleiben ausgeblendet.
            for vi, c in panel.curves.items():
                if vi in axis_of:
                    self.copies.append((vi, panel))
                else:
                    self.curves[vi] = c
                    self.panel_of_var[vi] = panel
                if self.vars[vi].name in self.hidden:
                    panel.set_curve_visible(vi, False)
            # Legendeneinträge zunächst nur mit Name und Farbe (Werte folgen mit der ersten Messung).
            panel.set_legend_values({})
            # Wird eine Kurve in der Legende ein-/ausgeblendet, muss die Wertetabelle (Häkchen) folgen.
            panel.visibility_changed.connect(self.on_curve_visibility)
            # Werte am Mauszeiger lesen die angezeigten Daten des Hauptfensters (online: aktuelles Zeitfenster).
            panel.cursor_data = lambda: (self.t, self.y)
            # Jedes Diagramm hat seine eigene Zeitachse. Benutzeraktionen (Mausrad, Ziehen, Zoom-Rechteck) wirken nur dort;
            # Scrollleiste, „Fenster [s]“ und „Zeitachsen angleichen“ führen alle gemeinsam (siehe set_view, on_user_x).
            # Das erste Diagramm ist das Leitdiagramm (Bezug, solange noch keines bedient wurde).
            if self.master is None:
                self.master = panel
            vb = panel.plot.getViewBox()
            vb.sigRangeChangedManually.connect(lambda *_a, p=panel: self.on_user_x(p))
            vb.sigZoomRect.connect(lambda r, p=panel: self.on_zoom_rect(p, r))
            vb.rect_zoom = self.act_zoomrect.isChecked()
            # Lineale aller Diagramme melden Verschiebungen an das Hauptfenster, das sie synchronisiert.
            for k, ln in enumerate(panel.rulers):
                ln.sigPositionChanged.connect(lambda l, k=k: self.on_ruler(k, l.value()))

        # Seiten bilden: je Seite ein Dock mit einer ChartPage (scrollbar, Mindesthöhe); die Diagramme einer Seite stehen untereinander, nebeneinander oder im Raster (page_mode).
        groups = self.page_groups()
        columns = int(self.conn.get("raster_spalten", 0))
        for k, (pname, members) in enumerate(groups):
            page = ChartPage([self.panels[ci] for ci in members], self.page_mode, columns)
            page.titles_always = len(groups) > 1
            page.update_titles()
            page.moved_in.connect(lambda src, before, pg=page: self.move_chart(src, pg, before))
            dock = QDockWidget(pname, self)
            dock.setObjectName(f"page{k}")
            dock.setWidget(page)
            dock_features(dock)
            self.page_docks.append(dock)
            for ci in members:
                self.dock_of_chart[ci] = dock

        for panel in self.panels:                # Rechtsklick auf den Titel: auf eine andere Seite verschieben
            panel.title.customContextMenuRequested.connect(
                lambda pos, p=panel: self._chart_page_menu(p, p.title.mapToGlobal(pos)))
        # Signatur der Seitenstruktur: Anordnung + Seitennamen. Gleiche Signatur = gespeicherte Dock-Anordnung wiederverwendbar.
        self._sig = (self.layout_mode,) + tuple(n for n, _ in groups)
        # Menüs aktualisieren: Seiten ein-/ausblenden und Screenshot-Einträge je Diagramm.
        self.menu_charts.clear()
        for d in self.page_docks:
            self.menu_charts.addAction(d.toggleViewAction())
        self.menu_shot.clear()
        for ci, ch in enumerate(self.charts):
            act = self.menu_shot.addAction(f"{ch.name} …")
            act.triggered.connect(lambda _=False, c=ci: self.save_screenshot(c))
        self.menu_shot.addSeparator()
        self.menu_shot.addAction(self.act_shot_light)
        # PID-Optimierung: Menü 'Analyse' und Rechtsklickmenü der betroffenen Diagramme.
        self.menu_pid.clear()
        a_io = self.menu_pid.addAction(tr("IO-Check …"))
        a_io.setToolTip(tr("Inbetriebnahme: Signalliste prüfen, Ein-/Ausgänge als Matrix, Vertauschungen erkennen"))
        a_io.triggered.connect(lambda _=False: self.open_iocheck())
        a_io.setEnabled(self.client is None)          # Client: keine eigenen Steuerungen
        a_st = self.menu_pid.addAction(tr("Steuertabelle …"))
        a_st.setToolTip(tr("Variablen beobachten und Werte (Merker, Datenbausteine, Ausgänge) in die Steuerung "
                           "schreiben"))
        a_st.triggered.connect(lambda _=False: self.open_control_table())
        a_st.setEnabled(self.client is None)
        self.menu_pid.addSeparator()
        a_xy = self.menu_pid.addAction(tr("XY-Diagramm …"))
        a_xy.setToolTip(tr("Variablen über einer anderen Variable darstellen (z. B. Druck über Hub)"))
        a_xy.triggered.connect(lambda _=False: self.open_analysis("xy"))
        a_fft = self.menu_pid.addAction(tr("Frequenzanalyse (FFT) …"))
        a_fft.setToolTip(tr("Amplitudenspektrum einer Variable, z. B. für Schwingungen"))
        a_fft.triggered.connect(lambda _=False: self.open_analysis("fft"))
        a_rep = self.menu_pid.addAction(tr("PDF-Bericht erstellen …"))
        a_rep.setToolTip(tr("Bericht mit Kennwerten, Verlauf und Ereignissen für einen Zeitbereich als PDF"))
        a_rep.triggered.connect(lambda _=False: self.make_report())
        self.menu_pid.addSeparator()
        for ci, ch in enumerate(self.charts):
            if not ch.pid:
                continue
            act = self.menu_pid.addAction(tr("PID-Optimierung: {0} …").format(ch.name))
            act.triggered.connect(lambda _=False, c=ci: self.open_pid(c))
            vb_menu = getattr(self.panels[ci].plot.getViewBox(), "menu", None)
            if vb_menu is not None:
                vb_menu.addSeparator()
                a2 = vb_menu.addAction(tr("PID-Regler optimieren …"))
                a2.triggered.connect(lambda _=False, c=ci: self.open_pid(c))
        if not any(ch.pid for ch in self.charts):
            a = self.menu_pid.addAction(tr("PID-Optimierung (im Konfigurationsprogramm beim Diagramm einschalten)"))
            a.setEnabled(False)
        # Docks anordnen; danach die früher gespeicherte Anordnung (vom Benutzer per Drag & Drop angepasst) wiederherstellen.
        self._arrange_docks(self.layout_mode)
        if self._sig in self._states:  # frühere, per Drag & Drop angepasste Anordnung
            self.restoreState(self._states[self._sig])
        self._apply_mode()

        # Wertetabelle neu füllen: eine Zeile je Variable mit eingeschalteter Werteanzeige. Spalten: Name (mit Kontrollkästchen
        # zum Ein-/Ausblenden der Kurve), Wert/Lineal 1, Lineal 2, Differenz. Die Variablen-Nummer steht in UserRole.
        # Werte-Tabelle
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.row_of = {}
        for i, v in enumerate(self.vars):
            if not v.show_value or not v.shown:
                continue
            r = self.table.rowCount()
            self.table.insertRow(r)
            name = QTableWidgetItem(v.name)
            name.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable
                          | Qt.ItemFlag.ItemIsDragEnabled)
            name.setToolTip(tr("Auf ein Diagramm ziehen, um die Variable dort zusätzlich anzuzeigen"))
            # Kontrollkästchen: angehakt = Kurve sichtbar (ausgeblendete Kurven bleiben abgehakt).
            name.setCheckState(Qt.CheckState.Unchecked if v.name in self.hidden
                               else Qt.CheckState.Checked)
            name.setForeground(QBrush(QColor(v.color)))
            name.setData(Qt.ItemDataRole.UserRole, i)
            # Tooltip: Formel (berechnete Variable) oder SPS-Adresse.
            name.setToolTip(v.formula if v.formula else v.address)
            self.table.setItem(r, 0, name)
            for col in range(1, 8):
                it = QTableWidgetItem("—")
                it.setFlags(Qt.ItemFlag.ItemIsEnabled)
                it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, col, it)
            self.row_of[i] = r
        self.table.blockSignals(False)

    # Haken in den Ansichtsmenüs passend zum Zustand setzen (Seitenanordnung, Diagrammanordnung, Rasterspalten).
    def _sync_menus(self):
        """Häkchen der Menüs (Anordnung, Seiten, Spalten) an die aktuellen Einstellungen anpassen."""
        self.arr_actions[self.layout_mode].setChecked(True)
        self.page_actions[self.page_mode].setChecked(True)
        self.col_actions.get(int(self.conn.get("raster_spalten", 0)), self.col_actions[0]).setChecked(True)

    # Eine Status-LED je Steuerung (Name aus der Konfiguration) in der Statusleiste anlegen.
    def _rebuild_leds(self):
        """Status-LEDs neu anlegen (je Steuerung eine), z. B. nach Laden einer anderen Konfiguration."""
        for led in self.leds:
            self.led_lay.removeWidget(led)
            led.deleteLater()
        self.leds = []
        plcs = self.rec.plcs if self.rec is not None and self.source == "rec" else self.plcs
        for p in plcs:
            led = PlcLed(p.name)
            led.set_state("off", tr("{0}: nicht verbunden ({1})").format(p.name, p.summary()))
            self.led_lay.addWidget(led)
            self.leds.append(led)
        # Zusätzliche LED für die Datenbank (wenn in der Konfiguration eine gewählt ist).
        conn = self.rec.conn if self.rec is not None and self.source == "rec" else self.conn
        if conn.get("db_typ"):
            led = PlcLed(tr("Datenbank"))
            led.set_state("off", tr("Datenbank: nicht verbunden"))
            self.led_lay.addWidget(led)
            self.leds.append(led)

    # Meldungen und Verbindungszustände vom Recorder abholen (wird vom 100-ms-Takt aufgerufen; billig).
    def poll_recorder(self):
        """Im Takt der Anzeige: Meldungen und Zustände des Recorders übernehmen (Statuszeile, LEDs, Ereignisse)."""
        rec = self.rec
        if rec is None:
            return
        for m in rec.drain_messages():
            self.statusBar().showMessage(m, 20000)
        for led, (name, state, text, ms) in zip(self.leds, rec.status_list()):
            led.set_state(state, f"{name}: {text}" + (tr("\nZykluszeit {0:.0f} ms").format(ms) if ms else ""))
        if rec.events.version != self._ev_seen:          # neues Ereignis: Zähler sofort aktualisieren
            self.update_event_button()
        self._update_capture_label(rec.capture_state() if rec.running else None)
        if getattr(rec, "reconfigure", False):
            self._client_poll(rec)

    def _update_capture_label(self, state):
        """Anzeige der Aufzeichnung per Trigger in der Statusleiste."""
        if state == getattr(self, "_cap_state", None):
            return
        self._cap_state = state
        self.lbl_capture.setVisible(state is not None)
        if state == "rec":
            self.lbl_capture.setText(tr("⏺ Aufnahme läuft"))
            self.lbl_capture.setStyleSheet("QLabel{background:#2e7d32;color:white;font-weight:bold;"
                                           "border-radius:3px;padding:0 6px}")
        elif state == "wait":
            self.lbl_capture.setText(tr("⏸ wartet auf Trigger"))
            self.lbl_capture.setStyleSheet("QLabel{color:#2e7d32;padding:0 6px}")
        self.lbl_capture.setToolTip(tr("Aufzeichnung per Trigger: gespeichert wird nur bei erfüllter Startbedingung "
                                       "(mit Vor- und Nachlauf)"))

    # ---------------------------------------------------------------------------------------
    # PID-Regler-Optimierung
    # ---------------------------------------------------------------------------------------
    # Alle Messdaten (Zeiten, Werte je Variable): während der Aufzeichnung aus dem Recorder, sonst die angezeigten.
    def _pid_source(self):
        """Messdaten für die PID-Optimierung: online der Pufferinhalt, sonst die geladenen Daten."""
        if self.online and self.rec is not None and self.source == "rec":
            return self.rec.snapshot()
        return self.t, self.y

    def _pid_data(self, t0, t1, names):
        """Messwerte der Variablen ``names`` im Zeitraum t0 … t1 -> (Zeiten, {Name: Werte}) für die PID-Optimierung."""
        t, y = self._pid_source()
        i0 = int(np.searchsorted(t, t0, side="left"))
        i1 = int(np.searchsorted(t, t1, side="right"))
        index = {v.name: i for i, v in enumerate(self.vars)}
        return t[i0:i1], {n: y[index[n]][i0:i1] for n in names if n in index}

    # Dialog der PID-Optimierung für Diagramm ci öffnen; Zeitbereiche: sichtbar, zwischen den Linealen, alle Daten.
    def open_pid(self, ci):
        """PID-Optimierung für Diagramm ``ci`` öffnen (braucht mindestens 20 Messpunkte)."""
        from plc_pid_dialog import PidTuneDialog
        t, _y = self._pid_source()
        if len(t) < 20:
            QMessageBox.information(self, tr("PID-Optimierung"), tr("Es sind noch keine (oder zu wenige) Messdaten "
                                    "vorhanden. Bitte aufzeichnen oder eine CSV-Datei laden."))
            return
        first, last = float(t[0]), float(t[-1])
        ranges = []
        panel = self.panels[ci] if ci < len(self.panels) else None
        r1, r2 = self.ruler_t
        if not self.online and r1 is not None and r2 is not None and abs(r2 - r1) > 0:
            ranges.append((tr("Zwischen Lineal 1 und 2"), min(r1, r2), max(r1, r2)))
        if panel is not None:
            x0, x1 = panel.axis_vbs[0].viewRange()[0]
            x0, x1 = max(x0, first), min(x1, last)
            if x1 > x0:
                ranges.append((tr("Sichtbarer Bereich"), x0, x1))
        ranges.append((tr("Alle Daten"), first, last))
        dlg = PidTuneDialog(self, self.charts[ci], [v.name for v in self.vars], self._pid_data, ranges)
        dlg.show()
        self._pid_dialogs = [d for d in getattr(self, "_pid_dialogs", []) if isValid(d) and d.isVisible()] + [dlg]

    def analysis_ranges(self, panel=None, live=False):
        """Wählbare Zeitbereiche für Auswertungen: [(Text, t0, t1)] (zwischen den Linealen, sichtbar, alles).
        ``live``: „Alle Daten“ ohne feste Grenzen (Analyse-Dialoge holen bei „Aktualisieren“ auch neue Werte)."""
        t, _y = self._pid_source()
        if len(t) == 0:
            return []
        first, last = float(t[0]), float(t[-1])
        ranges = []
        r1, r2 = self.ruler_t
        if not self.online and r1 is not None and r2 is not None and abs(r2 - r1) > 0:
            ranges.append((tr("Zwischen Lineal 1 und 2"), min(r1, r2), max(r1, r2)))
        panel = panel or self.master
        if panel is not None:
            x0, x1 = panel.axis_vbs[0].viewRange()[0]
            x0, x1 = max(x0, first), min(x1, last)
            if x1 > x0:
                ranges.append((tr("Sichtbarer Bereich"), x0, x1))
        ranges.append((tr("Alle Daten"), -math.inf, math.inf) if live else (tr("Alle Daten"), first, last))
        return ranges

    def make_report(self):
        """PDF-Bericht für einen wählbaren Zeitbereich der angezeigten Daten erstellen und öffnen."""
        from PySide6.QtCore import QUrl
        from plc_branding import open_url
        from PySide6.QtWidgets import QInputDialog
        from plc_report import ReportAccumulator, events_in, write_report
        ranges = self.analysis_ranges()
        if not ranges or not self.vars:
            QMessageBox.information(self, tr("PDF-Bericht"), tr("Es sind noch keine Messdaten vorhanden."))
            return
        labels = [f"{text}  ({fmt_time(a)[:19]} – {fmt_time(b)[:19]})" for text, a, b in ranges]
        choice, ok = QInputDialog.getItem(self, tr("PDF-Bericht"), tr("Zeitbereich:"), labels, len(labels) - 1, False)
        if not ok:
            return
        _text, a, b = ranges[labels.index(choice)]
        stem = re.sub(r"[^\w\-]+", "_", self.conn.get("csv_name") or "log").strip("_") or "log"
        from plc_report import report_dir
        os.makedirs(report_dir(self.conn), exist_ok=True)
        default = os.path.join(report_dir(self.conn), f"{stem}_bericht_{datetime.fromtimestamp(a):%Y%m%d_%H%M%S}.pdf")
        path, _ = plc_filedlg.save_name(self, tr("PDF-Bericht speichern"), default, tr("PDF-Datei (*.pdf)"))
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        t, y = self._pid_source()
        t = np.asarray(t, dtype=float)
        i0, i1 = int(np.searchsorted(t, a, side="left")), int(np.searchsorted(t, b, side="right"))
        from plc_common import logo_paths
        keep = [i for i, v in enumerate(self.vars) if v.record]           # nur aufgezeichnete Variablen
        charts, variables, project, logos = self.charts, list(self.vars), self.conn.get("projekt", ""), logo_paths(self.conn)

        def build():
            """Im Hintergrund (plc_report kommt ohne Qt aus): Kennwerte sammeln, PDF schreiben."""
            acc = ReportAccumulator([variables[i].name for i in keep], [variables[i].dtype for i in keep], a, b,
                                    label=f"{fmt_time(a)[:16]} – {fmt_time(b)[:16]}")
            acc.add_many(t[i0:i1], np.asarray(y, dtype=float)[keep, i0:i1])
            write_report(path, acc, charts, variables, project, evs, logos=logos)
        try:
            evs = events_in(self.event_log(), a, b)
            self._wait(tr("Bericht wird erstellt …"), build)
        except Exception as e:
            QMessageBox.warning(self, tr("PDF-Bericht"), tr("Der Bericht konnte nicht erstellt werden:\n{0}").format(e))
            return
        self.statusBar().showMessage(tr("Bericht erstellt: {0}").format(path), 10000)
        open_url(QUrl.fromLocalFile(path))

    def open_control_table(self):
        """Steuertabelle (eigenes Fenster, eigene Verbindungen zu den Steuerungen der Konfiguration)."""
        from plc_steuertabelle import open_control_table
        open_control_table(self, self.config_path, self.plcs, self.conn)

    def open_iocheck(self):
        """IO-Check (eigenes Fenster, liest selbst aus den Steuerungen der Konfiguration)."""
        from plc_iocheck_dialog import IoCheckWindow
        win = getattr(self, "_iocheck", None)
        if win is None or not win.isVisible():
            self._iocheck = win = IoCheckWindow(config_path=self.config_path, plcs=self.plcs,
                                                demo=self.act_demo.isChecked())
        win.show()
        win.raise_()
        win.activateWindow()

    def open_analysis(self, kind):
        """XY-Diagramm oder Frequenzanalyse öffnen (nicht modal)."""
        from plc_analysis_dialog import FftDialog, XYDialog
        ranges = self.analysis_ranges(live=True)
        if not ranges or not self.vars:
            QMessageBox.information(self, tr("Analyse"), tr("Es sind noch keine Messdaten vorhanden. Bitte aufzeichnen "
                                                            "oder eine CSV-Datei laden."))
            return
        visible = [v for v in self.vars if v.name not in self.hidden]
        if kind == "xy":
            dlg = XYDialog(self, self.vars, self._pid_data, ranges, self.csv_dir(),
                           x_name=visible[0].name if visible else "",
                           y_names=[v.name for v in visible[1:2]])
        else:
            first = next((v.name for v in visible if v.dtype != "BOOL"), "")
            dlg = FftDialog(self, self.vars, self._pid_data, ranges, self.csv_dir(), name=first)
        dlg.show()
        self._pid_dialogs = [d for d in getattr(self, "_pid_dialogs", []) if isValid(d) and d.isVisible()] + [dlg]

    # ---------------------------------------------------------------------------------------
    # Ereignisse (Trigger)
    # ---------------------------------------------------------------------------------------
    # Aktuelles Ereignisprotokoll: das der Aufzeichnung, sonst das der geladenen Konfiguration.
    def event_log(self):
        """Ereignisprotokoll der aktuellen Quelle: des Recorders bzw. des Servers, offline die Datei der Konfiguration."""
        if self.rec is not None and self.source in ("rec", "client"):
            return self.rec.events
        path = event_log_path(self.conn)
        if self._offline_events is None or self._offline_events.path != path:
            self._offline_events = EventLog(path)
        return self._offline_events

    # Knopf in der Statusleiste: Anzahl offener Ereignisse, rot hinterlegt, solange etwas zu quittieren ist.
    def update_event_button(self):
        """Zähler offener Ereignisse in der Statuszeile aktualisieren (auch nach Änderungen durch andere Programme)."""
        log = self.event_log()
        try:
            if log.changed_on_disk():                     # z. B. von einem anderen Programm quittiert
                log.reload()
        except Exception:
            pass
        n = log.open_count()
        self._ev_seen = log.version
        self.update_marks_source(log)
        if self.event_viewer is not None and self.event_viewer.log is not log:
            self.event_viewer.set_log(log)
        if getattr(self, "_ev_shown", None) == (n, log.path):
            return                                       # unverändert: Knopf nicht neu zeichnen
        self._ev_shown = (n, log.path)
        if n:
            self.btn_events.setText(tr("🔔 {0} offen").format(n))
            self.btn_events.setStyleSheet("QToolButton{background:#c62828;color:white;font-weight:bold;"
                                          "border-radius:3px;padding:0 6px}")
        else:
            self.btn_events.setText("🔔 0")
            self.btn_events.setStyleSheet("")
        self.btn_events.setToolTip(tr("{0} offene (nicht quittierte) Ereignisse\n{1}\nKlicken: Ereignisprotokoll öffnen und quittieren").format(n, log.path))

    # ---- Trigger-Marken an der Zeitachse
    def update_marks_source(self, log=None):
        """Marken neu aus dem Ereignisprotokoll lesen, wenn es sich geändert hat."""
        from plc_events import event_marks
        log = log or self.event_log()
        key = (log.path, log.version)
        if key == self._marks_key:
            return
        self._marks_key = key
        try:
            self._marks = event_marks(log.events())
        except (OSError, ValueError):
            self._marks = []
        self._mark_times = [m[0] for m in self._marks]
        self.show_marks(force=True)

    def show_marks(self, x0=None, x1=None, force=False):
        """Marken im sichtbaren Zeitbereich in allen Diagrammen anzeigen (höchstens 150 je Diagramm)."""
        import bisect
        if not self.panels:
            return
        if x0 is None or x1 is None:
            if not self.master:
                return
            x0, x1 = self._union_range()
        sel = []
        if self.act_marks.isChecked() and self._marks:
            i0 = bisect.bisect_left(self._mark_times, x0)
            i1 = bisect.bisect_right(self._mark_times, x1)
            sel = self._marks[i0:i1]
            if len(sel) > 150:                       # sehr viele Marken: gleichmäßig ausdünnen
                step = len(sel) / 150.0
                sel = [sel[int(k * step)] for k in range(150)]
        key = tuple(m[0] for m in sel) + (self._marks_key,)
        if key == self._marks_shown and not force:
            return
        self._marks_shown = key
        for p in self.panels:
            p.set_marks(sel)

    # Notiz von Hand ins Ereignisprotokoll (offline mit dem Zeitpunkt von Lineal 1).
    def add_note(self):
        """Notiz ins Ereignisprotokoll – offline zur Zeit des ersten Lineals, sonst jetzt."""
        from plc_event_viewer import add_note
        when = self.ruler_t[0] if not self.online and self.ruler_t[0] is not None else None
        if add_note(self, self.event_log(), when):
            self.update_event_button()
            if self.event_viewer is not None:
                self.event_viewer.fill(force=True)
            self.statusBar().showMessage(tr("Notiz gespeichert."), 5000)

    # Ereignis-Viewer öffnen (nicht modal; bleibt neben dem Hauptfenster offen).
    def show_events(self):
        """Ereignisanzeige öffnen bzw. nach vorn holen."""
        if self.event_viewer is None:
            from plc_event_viewer import EventViewer
            self.event_viewer = EventViewer(self.event_log(), self, on_change=self.update_event_button,
                                            on_goto=self.goto_time)
        else:
            self.update_event_button()
            self.event_viewer.fill(force=True)
        self.event_viewer.show()
        self.event_viewer.raise_()
        self.event_viewer.activateWindow()

    # ---- Vom Ereignis zur Stelle im Diagramm ----------------------------------------------------------------------
    def _log_files_for(self, t0, t1):
        """CSV-/ZIP-Aufzeichnungen (CSV-Ordner und Archiv), die den Zeitraum t0..t1 enthalten können."""
        import glob
        stems = {csv_base(self.conn), "demo"}                # wie der Recorder die Dateien benennt
        archive = self.conn.get("archiv_ordner") or "archiv"
        if not os.path.isabs(archive):
            archive = os.path.join(BASE_DIR, archive)
        found = []
        for stem in stems:
            # Muster maskieren: „[“ o. Ä. im Ordner- oder CSV-Namen ist für glob sonst ein Platzhalter
            pats = [os.path.join(glob.escape(self.csv_dir()), glob.escape(stem) + "_*.csv"),
                    os.path.join(glob.escape(archive), glob.escape(stem), "**", glob.escape(stem) + "_*.zip")]
            for pat in pats:
                for path in glob.glob(pat, recursive=True):
                    m = re.search(r"_(\d{8}_\d{6})(?:_\d+)?\.(csv|zip)$", path)     # _1: gleiche Sekunde
                    if m:
                        found.append((datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").timestamp(), path))
        found.sort()
        out = []
        for k, (start, path) in enumerate(found):
            nxt = found[k + 1][0] if k + 1 < len(found) else float("inf")
            if start <= t1 and nxt > t0:
                out.append(path)
        return out

    def _load_db_for(self, t0, t1):
        """Werte des Zeitraums t0..t1 (plus je 10 min davor/danach) aus der Datenbank der Konfiguration laden und
        offline anzeigen. Rückgabe: True, wenn Werte geladen wurden (False: keine Datenbank, Fehler oder keine Werte)."""
        if self.client is not None:
            return self._client_load_range(t0 - 600.0, t1 + 600.0)
        from plc_db import create_reader, nice_raster
        try:
            conn, _charts, cfg_vars = load_config(self.config_path)
        except Exception:
            conn, cfg_vars = self.conn, self.vars
        if not conn.get("db_typ"):
            return False
        names = [v.name for v in cfg_vars]
        a, b = t0 - 600.0, t1 + 600.0
        project = conn.get("projekt") or None

        def read():
            """Im Hintergrund: verbinden, zählen, laden."""
            reader = create_reader(conn).connect()
            try:
                n = reader.count(names, a, b, project)
                raster = 0 if n <= 2_000_000 else nice_raster(b - a)     # sehr viele Werte: Mittelwerte
                t, nm, cols = reader.load(names, a, b, project, raster_s=raster,
                                          hold=bool(int(conn.get("db_nur_aenderungen", 0) or 0)))
                return t, nm, cols, reader.describe()
            finally:
                reader.close()
        try:
            t, nm, cols, desc = self._wait(tr("Werte werden aus der Datenbank geladen …"), read)
        except Exception as e:
            self.statusBar().showMessage(tr("Datenbank nicht lesbar ({0}) – suche CSV-Dateien").format(e), 10000)
            return False
        if not len(t):
            return False
        if self.rec is not None and self.rec.running:
            self.act_run.setChecked(False)      # Laden ersetzt die Daten im Speicher
        self._show_loaded(nm, list(t), cols, "db", tr("Geladen aus {0} ({1} Zeitpunkte)").format(desc, len(t)))
        return True

    def goto_time(self, t0, t1=None, label=""):
        """Zeitraum um ein Ereignis anzeigen (offline): aus dem Speicher, sonst aus der Datenbank der Konfiguration
        (falls eingestellt), sonst aus CSV-Dateien bzw. dem Archiv. Lineal 1 auf den Beginn, Lineal 2 auf das Ende (bzw.
        kurz danach)."""
        t1 = t1 if t1 and t1 > t0 else None
        dur = (t1 - t0) if t1 else 0.0
        margin = max(30.0, dur * 0.5)
        a, b = t0 - margin, (t1 or t0) + margin
        have = len(self.t) and float(self.t[0]) <= t0 <= float(self.t[-1])
        if not have and not self._load_db_for(a, b):       # zuerst die Datenbank, dann CSV-Dateien/Archiv
            paths = [] if self.client is not None else self._log_files_for(a, b)
            if not paths:
                QMessageBox.information(self, tr("Im Diagramm zeigen"), tr(
                    "Für {0} liegen keine Messwerte im Speicher, in der Datenbank oder in einer CSV-Datei vor.").format(
                    fmt_time(t0)[:19]))
                return
            self._load_logs(paths, save=False)
        if not (len(self.t) and float(self.t[0]) <= t0 <= float(self.t[-1])):
            return
        if self.online:
            self.act_online.setChecked(False)                 # Offline-Modus mit Momentaufnahme
        else:
            self.enter_offline()
        if self.snap_t1 <= self.snap_t0:
            return
        w = max(1, int(round(b - a)))
        self._block = True
        self.win_spin.setValue(min(w, self.win_spin.maximum()))
        span = (self.snap_t1 - self.snap_t0) - self.win_spin.value()
        pos = 1000 if span <= 0 else int(round(1000 * (a - self.snap_t0) / span))
        self.scroll.setValue(max(0, min(1000, pos)))
        self._block = False
        self.apply_offline_view()
        self.set_rulers(0, t0)
        self.set_rulers(1, t1 if t1 else min(t0 + margin / 2, float(self.t[-1])))
        self.update_offline_values()
        self.statusBar().showMessage(tr("Ereignis {0}: {1}").format(fmt_time(t0)[:19], label), 10000)
        self.raise_()
        self.activateWindow()

    # Menü 'Diagramme auf der Seite': Anordnung ändern -> Seiten neu aufbauen und Kurven wieder füllen.
    def set_page_mode(self, mode):
        """Anordnung der Seiten (Tabs, untereinander …) ändern und die Diagramme neu aufbauen."""
        if mode == self.page_mode:
            return
        self.page_mode = mode
        self._rebuild()
        self._reload_curves()

    # Menü 'Raster-Spalten' (0 = automatisch); wirkt nur im Raster, gilt bis zum nächsten Laden der Konfiguration.
    def set_columns(self, n):
        """Spaltenzahl im Raster ändern."""
        self.conn["raster_spalten"] = n
        if self.page_mode == "raster":
            self._rebuild()
            self._reload_curves()

    # Nach einem Neuaufbau der Anzeige die Kurven mit den vorhandenen Daten füllen.
    def _reload_curves(self):
        """Nach Neuaufbau die Kurven füllen: online beim nächsten Takt, offline sofort."""
        if self.online:
            self.dirty = True
        else:
            self.enter_offline()

    # ---------------------------------------------------------------------------------------
    # Konfiguration laden
    # ---------------------------------------------------------------------------------------
    # Dialog 'Konfiguration laden': beliebiger Dateiname (JSON); die Wahl wird für den nächsten Start gemerkt.
    def load_config_file(self):
        """Andere Konfiguration wählen und laden."""
        start = os.path.dirname(self.config_path) or BASE_DIR
        path, _ = plc_filedlg.open_name(self, tr("Konfiguration laden"), start,
                                        tr("Konfiguration (*.json);;Alle Dateien (*)"))
        if path:
            self.set_config(path)

    # Konfigurationsdatei laden: beendet eine laufende Aufzeichnung (ohne Archivierung) und baut die Anzeige neu auf.
    def set_config(self, path):
        """Konfiguration ``path`` übernehmen: Aufzeichnung beenden, Modell und Oberfläche neu aufbauen."""
        try:
            conn, charts, variables = load_config(path)
            plcs = load_plcs(path)
        except Exception as e:
            QMessageBox.warning(self, tr("Konfiguration"), tr("Die Konfiguration konnte nicht gelesen werden:\n{0}\n\n{1}").format(path, e))
            return False
        if self.rec is not None and self.rec.running:
            self.act_run.setChecked(False)          # stoppt die Aufzeichnung (on_run_toggled)
        self.save_window_block()                    # Anordnung der bisherigen Konfiguration merken
        self.config_path = path
        remember_config_path(path)
        if self.client is not None:                 # eigene Konfiguration: Betriebsart Client verlassen
            self.client = None
            self._client_ui()
        self.conn, self.charts, self.vars, self.plcs = conn, charts, variables, plcs
        # Die bisherigen Daten gehören zur alten Konfiguration: verwerfen.
        self.rec, self.source = None, "none"
        self.t, self.y = np.empty(0), np.empty((len(variables), 0))
        self.hidden = set()
        win = self._read_window_block(path)         # Anordnung und Demo-Schalter der neuen Konfiguration
        self.act_demo.setChecked(bool(win.get("demo")))
        self.layout_mode = conn["anordnung"]
        self.page_mode = self._page_mode_from(conn)
        self.act_bars.setChecked(bool(conn["balken"]))
        self.win_spin.setValue(conn["fenster_s"])
        self.setWindowIcon(app_icon(conn.get("icon", ""), conn.get("logo", "")))
        self.logo_lbl.setPixmap(logos_pixmap((conn.get("kundenlogo", ""), logo_file(conn)), 28))
        self.setWindowTitle(self._title())
        self._sync_menus()
        self._rebuild()
        self._rebuild_leds()
        self._apply_web()
        self.update_event_button()
        self.statusBar().showMessage(tr("Konfiguration geladen: {0}").format(path), 10000)
        return True

    # ---------------------------------------------------------------------------------------
    # Webserver (optional, Einstellung 'web_aktiv')
    # ---------------------------------------------------------------------------------------
    # Webserver passend zur Konfiguration starten, neu starten (geänderte Einstellungen) oder beenden.
    def _apply_web(self):
        """Webserver nach Konfiguration starten, neu starten (geänderte Einstellungen) oder beenden; im Client-Betrieb
        keiner."""
        from plc_web import web_settings
        want = bool(self.conn.get("web_aktiv")) and self.client is None    # Client: kein eigener Webserver
        key = web_settings(self.conn)
        if self.web is not None and (not want or self._web_key != key):
            self.web.stop()
            self.web = None
        if want and self.web is None:
            try:
                from plc_web import WebServer
                self.web = WebServer.from_conn(lambda: self.rec, self.conn)
                self.web.start()
                self._web_key = key
            except Exception as e:                  # Port belegt, Flask fehlt, Zertifikat ungültig ...
                self.web = None
                self.statusBar().showMessage(tr("Webserver nicht gestartet: {0}").format(e), 20000)
        if self.web is not None:
            self.web.set_logos(self.conn)           # geänderte Logos ohne Neustart übernehmen
        self.lbl_web.setText(tr("Web: {0}   ").format(self.web.url()) if self.web else "")

    # Menü 'Webserver-Adresse': zeigt die Adresse für Tablet/Smartphone und kopiert sie in die Zwischenablage.
    def show_web_url(self):
        """Webserver-Adresse mit QR-Code anzeigen (zum Kopieren und für das Handy)."""
        if self.web is None:
            QMessageBox.information(self, tr("Webserver"), tr("Der Webserver ist nicht aktiviert.\n"
                                    "Aktivierung: Konfigurationsprogramm → Webserver."))
            return
        url = self.web.url()
        token_url = url + "?token=" + self.web.token if self.web.token else ""
        QGuiApplication.clipboard().setText(token_url if token_url and not self.web.users else url)
        text = tr("Adresse für Tablet/Smartphone im selben Netz:\n\n{0}").format(url)
        if self.web.users:
            text += "\n\n" + tr("Anmeldung erforderlich ({0} Benutzer).").format(len(self.web.users))
        if token_url:
            text += "\n\n" + tr("Mit Zugriffscode (ohne Anmeldung):\n{0}").format(token_url)
        fp = self.web.fingerprint()
        if fp:
            text += "\n\n" + tr("HTTPS-Zertifikat, SHA-256-Fingerabdruck (zum Vergleich mit der Anzeige im Browser):"
                                  "\n{0}").format(fp)
        elif not self.web.https:
            text += "\n\n" + tr("Hinweis: unverschlüsselte Verbindung (HTTP).")
        text += "\n\n" + tr("Prozessbild: {0}").format(url + "prozess")
        text += "\n\n" + tr("(Adresse in die Zwischenablage kopiert)")
        from html import escape
        from plc_iocheck_dialog import qr_dialog
        qr_url = token_url if token_url and not self.web.users else url
        self._web_dialog = qr_dialog(self, tr("Webserver"), qr_url, escape(text).replace("\n", "<br>"))
        self._web_dialog.exec()

    def open_process_view(self):
        """Prozessbild des eigenen Webservers im Standardbrowser öffnen (auf diesem Rechner)."""
        if self.web is None:
            QMessageBox.information(self, tr("Prozessbild"), tr("Der Webserver ist nicht aktiviert.\n"
                                    "Aktivierung: Konfigurationsprogramm → Webserver."))
            return
        from PySide6.QtCore import QUrl
        from plc_branding import open_url
        host = "127.0.0.1" if self.web.host in ("0.0.0.0", "") else self.web.host
        url = f"{'https' if self.web.https else 'http'}://{host}:{self.web.port}/prozess"
        if self.web.token and not self.web.users:
            url += "?token=" + self.web.token
        open_url(QUrl(url))

    def set_layout(self, mode):
        """Anordnung wechseln: baut die Seiten neu auf (Gruppierung/Ausrichtung hängen vom Modus ab)."""
        # Gleicher Modus gewählt: nur die Standardanordnung der Docks herstellen (setzt Drag & Drop-Änderungen zurück).
        if mode == self.layout_mode:
            self._arrange_docks(mode)   # gleiche Anordnung: Standardanordnung wiederherstellen
            return
        # Neuer Modus: Seiten neu aufbauen, weil Gruppierung (Tabs) und Ausrichtung (nebeneinander) vom Modus abhängen;
        # danach die Kurven mit den vorhandenen Daten füllen.
        self.layout_mode = mode
        self._rebuild()
        if self.online:
            self.dirty = True
        else:
            self.enter_offline()

    def _arrange_docks(self, mode):
        """Seiten-Docks untereinander, nebeneinander oder als Tabs anordnen."""
        self.layout_mode = mode
        self.arr_actions[mode].setChecked(True)
        docks = self.page_docks
        if not docks:
            return
        # Zuerst alle Docks aus dem Fenster nehmen, damit sie frisch angeordnet werden können.
        for d in docks:
            self.removeDockWidget(d)
        first = docks[0]
        self.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, first)
        first.show()
        # Erstes Dock oben anlegen; die weiteren werden daran angedockt.
        prev = first
        # Ausrichtung beim Teilen: 'untereinander' = vertikal, sonst nebeneinander = horizontal.
        orient = (Qt.Orientation.Vertical if mode == "untereinander"
                  else Qt.Orientation.Horizontal)
        # Tabs: alle Docks mit dem ersten zusammenlegen (tabifyDockWidget); sonst jedes Dock an das vorherige anteilen (splitDockWidget).
        for d in docks[1:]:
            if mode == "tabs":
                self.tabifyDockWidget(first, d)
            else:
                self.splitDockWidget(prev, d, orient)
                prev = d
            d.show()
        # Im Tab-Modus das erste Tab in den Vordergrund holen.
        first.raise_()
        # Gleichmäßig verteilen: Platz je Dock = 1000 / Anzahl (relative Größen).
        if mode != "tabs":
            self.resizeDocks(docks, [1000 // len(docks)] * len(docks), orient)

    def _apply_mode(self):
        """Online/Offline: Mausbedienung, Lineale und Tabellenspalten umschalten."""
        for p in self.panels:
            # Mausbedienung nur der Zeitachse des Diagramms unter dem Mauszeiger: offline Verschieben und Zoomen, online
            # Zoomen (Mausrad ändert sein Anzeigefenster, siehe on_user_x); y nur über das Zoom-Rechteck.
            p.plot.getViewBox().setMouseEnabled(x=True, y=False)
            # Lineale sind nur offline sichtbar, die Werte am Mauszeiger nur online.
            for ln in p.rulers:
                ln.setVisible(not self.online)
            p.set_cursor_enabled(self.online and self.act_mousevals.isChecked())
        # Tabellenüberschriften: online 'Aktuell'; offline 'Lineal 1', 'Lineal 2' und die Differenz. Die Spalten 2 und 3 gibt es nur offline.
        self.table.setHorizontalHeaderLabels(
            [tr("Variable"), tr("Aktuell") if self.online else tr("Lineal 1"), tr("Lineal 2"), "Δ (L2 − L1)",
             tr("Minimum"), tr("Maximum"), tr("Mittelwert"), tr("Std.-Abw.")])
        # Kennwerte zwischen den Linealen (Spalten 4 bis 7): Tooltip erklärt den Bereich.
        for col in range(4, 8):
            self.table.horizontalHeaderItem(col).setToolTip(
                tr("Zwischen Lineal 1 und Lineal 2 (einschließlich); Standardabweichung der Stichprobe"))
        for col in range(2, 8):
            self.table.setColumnHidden(col, self.online)

    # Kontrollkästchen vor einem Namen in der Wertetabelle: Kurve ein-/ausblenden (das Diagramm macht die Arbeit).
    def on_item_changed(self, item):
        """Häkchen in der Werteanzeige: Kurve ein-/ausblenden."""
        if item.column() == 0:
            i = item.data(Qt.ItemDataRole.UserRole)
            flag = item.checkState() == Qt.CheckState.Checked
            panel = self.panel_of_var.get(i)
            if panel is not None:
                panel.set_curve_visible(i, flag)
            for vi, p in self.copies:            # auch in den Diagrammen, in denen sie zusätzlich steht
                if vi == i:
                    p.set_curve_visible(i, flag)

    def on_curve_visibility(self, vi, flag):
        """Kurve wurde (z. B. per Rechtsklick in der Legende) ein-/ausgeblendet: Tabelle nachziehen."""
        # Zustand merken (self.hidden), damit er einen Neuaufbau der Anzeige überlebt, und das Kontrollkästchen ohne Rückkopplung anpassen.
        self.dirty = True            # unsichtbare Kurven werden online nicht aktualisiert: jetzt nachholen
        if flag:
            self.hidden.discard(self.vars[vi].name)
        else:
            self.hidden.add(self.vars[vi].name)
        r = self.row_of.get(vi)
        if r is not None:
            self.table.blockSignals(True)
            self.table.item(r, 0).setCheckState(
                Qt.CheckState.Checked if flag else Qt.CheckState.Unchecked)
            self.table.blockSignals(False)

    # CSV-Ordner als absoluter Pfad (relativ = ab dem Basisordner des Programms).
    def _wait(self, text, fn):
        """``fn()`` in einem eigenen Thread ausführen und bis dahin eine Fortschrittsanzeige zeigen (nach 0,3 s; ohne
        Abbrechen) – das Fenster zeichnet weiter, statt „Keine Rückmeldung“ zu zeigen. Für den Aufrufer synchron:
        Rückgabe bzw. Ausnahme wie bei ``fn``. Solange es läuft, sind Start/Stop und Schließen gesperrt (``_busy``)."""
        box, loop = {}, QEventLoop()

        def run():
            """Im Hintergrund: ausführen, Ergebnis bzw. Ausnahme ablegen."""
            try:
                box["res"] = fn()
            except BaseException as e:
                box["err"] = e
        th = threading.Thread(target=run, name="warten", daemon=True)
        prog = QProgressDialog(text, None, 0, 0, self)
        prog.setWindowTitle(QApplication.applicationDisplayName() or self.windowTitle())
        prog.setWindowModality(Qt.WindowModality.WindowModal)
        prog.setMinimumDuration(300)
        timer = QTimer(prog)
        timer.setInterval(50)
        timer.timeout.connect(lambda: th.is_alive() or loop.quit())
        was_busy, self._busy = self._busy, True
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            th.start()
            timer.start()
            loop.exec()
        finally:
            timer.stop()
            QApplication.restoreOverrideCursor()
            self._busy = was_busy
            prog.reset()
            prog.deleteLater()
        if "err" in box:
            raise box["err"]
        return box.get("res")

    def csv_dir(self):
        """CSV-Ordner als absoluter Pfad (relativ zum Datenordner)."""
        d = self.conn["csv_ordner"]
        return d if os.path.isabs(d) else os.path.join(BASE_DIR, d)

    # Start-Taste angehakt -> start(), abgehakt -> stop().
    def on_run_toggled(self, on):
        """Knopf Start/Stop."""
        self.start() if on else self.stop()

    # Start-Taste abhaken, ohne on_run_toggled auszulösen.
    def _uncheck_run(self):
        """Knopf Start/Stop zurücksetzen, ohne erneut zu stoppen."""
        self.act_run.blockSignals(True)
        self.act_run.setChecked(False)
        self.act_run.blockSignals(False)

    # Aufzeichnung starten: Konfiguration neu laden (Änderungen wirken so sofort), Recorder anlegen, Anzeige neu aufbauen,
    # dann starten (CSV-Datei öffnen, je Steuerung ein Lese-Thread).
    def start(self):
        """Aufzeichnung starten (Konfiguration frisch laden, Recorder anlegen); im Client-Betrieb die Verbindung zum
        Server."""
        if self.client is not None:
            return self._start_client()
        try:
            conn, charts, variables = load_config(self.config_path)
            plcs = load_plcs(self.config_path)
        except Exception as e:
            QMessageBox.warning(self, tr("Konfiguration"), tr("Die Konfiguration konnte nicht gelesen werden:\n{0}\n\n{1}").format(self.config_path, e))
            self._uncheck_run()
            return
        demo = self.act_demo.isChecked()
        # Demo ohne konfigurierte Variablen: Beispielkonfiguration verwenden.
        if demo and not variables:
            charts, variables = demo_config()
        # Ohne Variablen gibt es nichts aufzuzeichnen: Hinweis, Start-Taste wieder abhaken (ohne erneutes Auslösen).
        if not variables:
            QMessageBox.warning(self, tr("Keine Variablen"),
                                tr("Bitte zuerst im Konfigurationsprogramm Variablen anlegen."))
            self._uncheck_run()
            return
        # Konfiguration übernehmen; der Recorder bekommt eine eigene Sicht darauf (Formeln werden dort kompiliert).
        self.conn, self.charts, self.vars, self.plcs = conn, charts, variables, plcs
        rec = Recorder(conn, plcs, charts, variables, demo=demo, config_path=self.config_path)
        if rec.formula_errors:
            QMessageBox.warning(self, tr("Fehler in Formeln"),
                                "\n".join(rec.formula_errors) + tr("\n\nDiese berechneten Variablen bleiben ohne Wert."))
        # Neuer Datenbestand; Diagramme, LEDs und Webserver passend aufbauen.
        self.rec, self.source = rec, "rec"
        self.t, self.y = np.empty(0), np.empty((len(variables), 0))
        self._rebuild()
        self._rebuild_leds()
        self._apply_web()
        self.update_event_button()
        try:
            rec.start()
        except Exception as e:                       # CSV-Ordner nicht beschreibbar, OPC-UA-Server o. Ä.
            if isinstance(e, OSError):
                QMessageBox.critical(self, tr("CSV-Datei"), tr("Die CSV-Datei konnte nicht angelegt werden:\n{0}").format(e))
            else:
                QMessageBox.critical(self, tr("Aufzeichnung"),
                                     tr("Die Aufzeichnung konnte nicht gestartet werden:\n{0}").format(e))
            self.rec, self.source = None, "none"
            self._uncheck_run()
            return
        # Demo-Schalter während der Aufzeichnung sperren (Wechsel nur vor dem Start); zurück auf Online schalten.
        self.act_demo.setEnabled(False)
        self.act_run.setText(tr("■ Stop"))
        self.act_online.setChecked(True)

    # Aufzeichnung beenden: Threads stoppen, CSV-Datei schließen (bleibt ungepackt im CSV-Ordner; archiviert wird beim
    # Beenden des Programms, Einstellung 'archiv_beenden'). Die Daten bleiben für den Offline-Modus erhalten.
    def stop(self):
        """Aufzeichnung beenden (wartet auf die Lese-Threads, Sanduhr)."""
        if self.rec is not None and self.rec.running:
            self.act_run.setEnabled(False)            # kein erneuter Start, solange gestoppt wird
            try:
                self._wait(tr("Aufzeichnung wird beendet …"), self.rec.stop)
            finally:
                self.act_run.setEnabled(True)
            self.poll_recorder()
        self.act_run.setText(tr("▶ Verbinden") if self.client is not None else tr("▶ Start"))
        self.act_demo.setEnabled(self.client is None)

    # ---------------------------------------------------------------------------------------
    # Betriebsart Client (plc_client): Anzeige der Aufzeichnung eines anderen Loggers
    # ---------------------------------------------------------------------------------------
    def _start_client(self):
        """Mit dem Server verbinden: Konfiguration holen, Anzeige aufbauen, neue Zeilen fortlaufend abholen."""
        from plc_client import ClientError, RemoteRecorder
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            konfig = self.client.connect()
        except ClientError as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.warning(self, tr("Client"), tr("Keine Verbindung zum Logger {0}:\n{1}").format(
                self.client.url, e))
            self._uncheck_run()
            self.act_run.setText(tr("▶ Verbinden"))
            return
        QApplication.restoreOverrideCursor()
        if self.rec is not None and self.rec.running:
            self.rec.stop()
        rec = RemoteRecorder(self.client, konfig)
        self.conn, self.charts, self.vars, self.plcs = rec.conn, rec.charts, rec.vars, rec.plcs
        self.layout_mode = self.conn["anordnung"]
        self.page_mode = self._page_mode_from(self.conn)
        self.act_bars.setChecked(bool(self.conn["balken"]))
        self.win_spin.setValue(int(self.conn["fenster_s"]))
        self.rec, self.source = rec, "rec"
        self.t, self.y = np.empty(0), np.empty((len(self.vars), 0))
        self.setWindowTitle(self._title())
        self._sync_menus()
        self._rebuild()
        self._rebuild_leds()
        self._apply_web()
        self._ev_shown = None
        self.update_event_button()
        rec.start()
        self.act_demo.setEnabled(False)
        self.act_run.setText(tr("■ Trennen"))
        self.act_online.setChecked(True)
        self.statusBar().showMessage(tr("Verbunden mit {0}").format(rec.describe()) +
                                     ("" if rec.write else "  " + tr("(nur Leserecht)")), 10000)

    def _client_ui(self):
        """Menüs passend zur Betriebsart: als Client gibt es keine eigene Konfiguration, Steuerung oder Webserver."""
        own = self.client is None
        for a in (self.act_cfg_reload, self.act_cfg, self.act_demo, self.act_web, self.act_proc):
            a.setEnabled(own)
        self.act_leave.setEnabled(not own)
        if self.rec is None or not self.rec.running:
            self.act_run.setText(tr("▶ Start") if own else tr("▶ Verbinden"))

    def connect_client(self, url="", user=""):
        """Dialog „Mit Logger verbinden“; danach Betriebsart Client. Rückgabe: True bei Erfolg."""
        from plc_client_dialog import ClientDialog
        dlg = ClientDialog(self, url or (self.client.url if self.client else ""), user)
        if not dlg.exec() or dlg.connection is None:
            return False
        if self.rec is not None and self.rec.running:
            self.act_run.setChecked(False)                # eigene Aufzeichnung bzw. alte Verbindung beenden
        if self.web is not None:
            self.web.stop()
            self.web = None
        self.client = dlg.connection
        self.hidden = set()
        self._states = {}
        self._client_ui()
        self.act_run.setChecked(True)                     # verbinden (start -> _start_client)
        return True

    def leave_client(self):
        """Betriebsart Client verlassen: Verbindung trennen und wieder die eigene Konfiguration laden."""
        if self.client is None:
            return
        if self.rec is not None and self.rec.running:
            self.act_run.setChecked(False)
        self.client = None
        self.set_config(self.config_path)
        self._client_ui()

    def _client_poll(self, rec):
        """Server hat eine neue Aufzeichnung begonnen (andere Konfiguration): neu verbinden."""
        if self.client is None or rec is not self.rec or not rec.reconfigure or rec.running:
            return
        rec.reconfigure = False
        self._uncheck_run()
        QTimer.singleShot(500, lambda: self.act_run.setChecked(True))

    # ---------------------------------------------------------------------------------------
    # Online- und Offline-Anzeige
    # ---------------------------------------------------------------------------------------
    # ---------------- Online / Offline ----------------
    # Zwischen Online (fortlaufend) und Offline (Rückblick mit Scrollleiste und Linealen) umschalten.
    def set_online(self, flag):
        """Online (laufende Anzeige) bzw. Offline (Scrollen, Lineale) umschalten."""
        self.online = flag
        if flag and self.source == "client":         # Client: vom Server geladener Zeitraum -> wieder live
            self.source = "rec"
        self.act_online.setText(tr("Online") if flag else tr("Offline"))
        self.scroll.setEnabled(not flag)
        self._apply_mode()
        if flag:
            self.dirty = True
        else:
            self.enter_offline()

    # Daten einer Kurve setzen. BOOL-Kurven werden als Treppenlinie gezeichnet; 'finite' trennt die Linie bei fehlenden Werten (NaN).
    def set_curve(self, i, tt, yy, c=None):
        """Daten einer Kurve setzen (``c``: zusätzliche Kurve, sonst die im eigenen Diagramm); BOOL als Stufenlinie."""
        c = self.curves[i] if c is None else c
        if c is None:
            return
        if self.vars[i].dtype == "BOOL":
            tt, yy = to_step(tt, yy)
        c.setData(tt, yy, connect="finite")

    # Wird alle 100 ms vom Timer aufgerufen: Meldungen/LEDs aktualisieren; online und bei neuen Daten das Zeitfenster
    # (letzte N Sekunden) vom Recorder holen, Kurven neu setzen, Zeitachse nachführen und Wertetabelle/Legende/Balken
    # aktualisieren. Alles Aufwendige (Lesen, Rechnen, CSV) läuft in den Threads des Recorders.
    def refresh(self):
        """Online-Anzeige: letzte N Sekunden, läuft mit den Daten mit."""
        self.poll_recorder()
        rec = self.rec
        if not (self.online and self.source == "rec" and rec is not None and self.master):
            return
        if not (rec.dirty or self.dirty):
            return
        rec.dirty = self.dirty = False
        widths = [p.win or self.win_spin.value() for p in self.panels]   # jedes Diagramm mit eigener Fensterbreite
        w = max(widths)
        tt, yy = rec.window(int(math.ceil(w)))
        if len(tt) == 0:
            return
        self.t, self.y = tt, yy
        t_end = float(tt[-1])
        for i in range(len(self.curves)):
            c = self.curves[i]
            if c is not None and c.isVisible():      # unsichtbare Kurven (z. B. BOOL nur in der Legende) nicht neu setzen
                self.set_curve(i, tt, yy[i])
        for i, p in self.copies:
            if p.curves[i].isVisible():
                self.set_curve(i, tt, yy[i], p.curves[i])
        # Zeitachse jedes Diagramms: seine Fensterbreite, rechts der neueste Wert.
        for p, wp in zip(self.panels, widths):
            self.set_view(p, t_end - wp, t_end)
        # BOOL-Streifen in den Legenden und Trigger-Marken für den sichtbaren Zeitbereich nachführen.
        self.update_bool_strips(t_end - w, t_end)
        self.show_marks(t_end - w, t_end)
        # Wertetabelle, Balken und Legende mit dem letzten Messwert aktualisieren.
        self.update_values(len(tt) - 1)
        # Werte am Mauszeiger: die Kurven sind unter der Maus weitergelaufen.
        for p in self.panels:
            p.update_cursor()

    def enter_offline(self):
        """Momentaufnahme aller Daten laden; danach frei scrollbar."""
        # Aus einer Aufzeichnung: Kopie ALLER Daten im Speicher des Recorders (geladene CSV-Daten liegen schon in self.t/self.y).
        if self.source == "rec" and self.rec is not None:
            self.t, self.y = self.rec.snapshot()
        # Ohne Daten (oder ohne Diagramme) gibt es nichts zu zeigen.
        if len(self.t) == 0 or not self.master:
            return
        # Momentaufnahme: ALLE Daten in die Kurven laden. pyqtgraph schneidet beim Zeichnen auf den sichtbaren Bereich
        # zu und vergröbert bei Bedarf ('peak'), daher bleibt das Scrollen auch bei vielen Punkten flüssig.
        tt = self.t
        for i in range(len(self.curves)):
            self.set_curve(i, tt, self.y[i])
        for i, p in self.copies:
            self.set_curve(i, tt, self.y[i], p.curves[i])
        # Zeitgrenzen der Momentaufnahme: Grundlage der Scrollleisten-Berechnung.
        self.snap_t0, self.snap_t1 = float(tt[0]), float(tt[-1])
        self._block = True
        # Scrollleiste ganz rechts = neueste Daten (ohne dabei apply_offline_view auszulösen).
        self.scroll.setValue(1000)  # ans Ende (neueste Daten)
        self._block = False
        self.apply_offline_view()
        # Beim ersten Wechsel in den Offline-Modus die Lineale platzieren; später bleiben sie, wo der Benutzer sie hingestellt hat.
        if self.ruler_t[0] is None:
            self.reset_rulers()
        else:
            self.update_offline_values()

    # Sichtbaren Ausschnitt aus Scrollleiste und Fensterbreite berechnen und auf die Zeitachse anwenden.
    def apply_offline_view(self, *_):
        """Offline: angezeigten Zeitbereich aus Fensterbreite und Scrollposition setzen."""
        if self.online or self._block or len(self.t) == 0 or not self.master:
            return
        w = self.win_spin.value()
        # Scrollbereich = Gesamtdauer - Fensterbreite; die Scrollleistenposition (0..1000) wird darauf abgebildet.
        span = max((self.snap_t1 - self.snap_t0) - w, 0.0)
        x0 = self.snap_t0 + span * self.scroll.value() / 1000.0
        self.view_x = (x0, x0 + w)
        ref = self.active or self.master
        if self.synced or len(self.panels) < 2:
            for p in self.panels:
                self.set_view(p, x0, x0 + w)
        else:
            # Unterschiedliche Zeitachsen: die Scrollleiste verschiebt alle Diagramme gemeinsam (jedes behält seine Breite);
            # Bezug ist das zuletzt bediente Diagramm mit seiner tatsächlichen Breite.
            a0, a1 = ref.plot.getViewBox().viewRange()[0]
            span = max((self.snap_t1 - self.snap_t0) - (a1 - a0), 0.0)
            d = self.snap_t0 + span * self.scroll.value() / 1000.0 - a0
            for p in self.panels:
                b0, b1 = p.plot.getViewBox().viewRange()[0]
                self.set_view(p, b0 + d, b1 + d)
            self.view_x = (a0 + d, a1 + d)
        self.update_bool_strips()
        self.show_marks()

    def update_bool_strips(self, *_):
        """Zeitverlauf der BOOL-Streifen in den Legenden für den sichtbaren Bereich ihres Diagramms setzen."""
        if len(self.t) == 0:
            return
        for vi, panel in list(self.panel_of_var.items()) + self.copies:
            if self.vars[vi].dtype != "BOOL":
                continue
            x0, x1 = panel.plot.getViewBox().viewRange()[0]
            # Ab einem Messpunkt vor dem Bereich beginnen, damit der Zustand am linken Rand bekannt ist.
            i0 = max(int(np.searchsorted(self.t, x0, side="left")) - 1, 0)      # einen Wert davor: Zustand am Anfang
            i1 = int(np.searchsorted(self.t, x1, side="right"))
            panel.set_bool_history(vi, self.t[i0:i1], self.y[vi][i0:i1], x0, x1)

    # ---------------- Zeitachsen der einzelnen Diagramme ----------------
    def set_view(self, panel, x0, x1):
        """Zeitausschnitt eines Diagramms setzen (vom Programm, löst keine Benutzerreaktion aus)."""
        self._block = True
        try:
            panel.plot.setXRange(x0, x1, padding=0)
        finally:
            self._block = False

    def _union_range(self):
        """Zeitbereich, den alle Diagramme zusammen zeigen."""
        rs = [p.plot.getViewBox().viewRange()[0] for p in self.panels]
        return (min(r[0] for r in rs), max(r[1] for r in rs)) if rs else (0.0, 1.0)

    def _show_active(self):
        """„Fenster [s]“ und Scrollleiste zeigen den Ausschnitt des zuletzt bedienten Diagramms."""
        p = self.active or self.master
        if p is None:
            return
        x0, x1 = p.plot.getViewBox().viewRange()[0]
        self._block = True
        try:
            self.win_spin.setValue(max(1, min(int(round(x1 - x0)), self.win_spin.maximum())))
            if not self.online and self.snap_t1 > self.snap_t0:
                span = (self.snap_t1 - self.snap_t0) - (x1 - x0)
                pos = 1000 if span <= 0 else int(round(1000 * (x0 - self.snap_t0) / span))
                self.scroll.setValue(max(0, min(1000, pos)))
        finally:
            self._block = False
        if not self.online:
            self.view_x = (x0, x1)

    def on_user_x(self, panel):
        """Der Benutzer hat die Zeitachse EINES Diagramms geändert (Mausrad, Ziehen, Zoom-Rechteck): nur dieses Diagramm;
        online wird die neue Breite zu seiner Fensterbreite (das rechte Ende folgt weiter den neuesten Werten)."""
        if self._block:
            return
        self.active = panel
        if len(self.panels) > 1:
            self.synced = False
        x0, x1 = panel.plot.getViewBox().viewRange()[0]
        if self.online:
            # Die übrigen Diagramme behalten ihre bisherige Breite fest („Fenster [s]“ zeigt ab jetzt die des aktiven).
            for p in self.panels:
                if p.win is None and p is not panel:
                    p.win = float(self.win_spin.value())
            panel.win = max(1.0, x1 - x0)
            self._show_active()
            self.dirty = True
            return
        if self.snap_t1 <= self.snap_t0:
            return
        self._show_active()
        self.update_bool_strips()
        self.show_marks()

    def on_zoom_rect(self, panel, rect):
        """Zoom-Rechteck: Zeit und Y-Achsen dieses Diagramms auf den Bereich setzen."""
        x0, x1 = rect.left(), rect.right()
        v0, v1 = panel.plot.getViewBox().viewRange()[0]
        if x1 - x0 <= (v1 - v0) * 0.005:            # versehentlicher Klick statt Rechteck
            return
        panel.zoom_y(rect.top(), rect.bottom())
        self.set_view(panel, x0, x1)
        self.on_user_x(panel)

    def sync_axes(self, panel=None):
        """Alle Diagramme auf den Zeitausschnitt eines Diagramms setzen (Standard: das zuletzt bediente)."""
        ref = panel or self.active or self.master
        if ref is None:
            return
        x0, x1 = ref.plot.getViewBox().viewRange()[0]
        if self.online:
            w = ref.win or self.win_spin.value()
            for p in self.panels:
                p.win = None
            self._block = True
            self.win_spin.setValue(max(1, min(int(round(w)), self.win_spin.maximum())))
            self._block = False
            self.dirty = True
        else:
            for p in self.panels:
                self.set_view(p, x0, x1)
        self.synced = True
        self.active = ref
        if not self.online:
            self._show_active()
            self.update_bool_strips()
            self.show_marks()

    def reset_zoom(self):
        """Y-Achsen wie konfiguriert skalieren und die Zeitachsen angleichen."""
        for p in self.panels:
            p.apply_scaling(self.act_yauto.isChecked())
        self.sync_axes()

    # Fensterbreite geändert: online beim nächsten Takt neu zeichnen, offline den Ausschnitt neu berechnen.
    def on_window_changed(self, *_):
        """Neue Fensterbreite (Sekunden) für alle Diagramme übernehmen."""
        if self._block:
            return
        # Eine neue Fensterbreite gilt für alle Diagramme (gleicht die Zeitachsen an).
        for p in self.panels:
            p.win = None
        self.synced = True
        if self.online:
            self.dirty = True
        else:
            self.apply_offline_view()

    # ---------------------------------------------------------------------------------------
    # Lineale (nur offline)
    # ---------------------------------------------------------------------------------------
    # ---------------- Lineale ----------------
    def reset_rulers(self):
        """Lineale auf 1/3 und 2/3 des sichtbaren Zeitbereichs setzen."""
        if not self.master or self.online:
            return
        # Der sichtbare Zeitbereich (view_x) wird in Drittel geteilt: L1 bei 1/3, L2 bei 2/3.
        x0, x1 = self.view_x
        self.set_rulers(0, x0 + (x1 - x0) / 3)
        self.set_rulers(1, x0 + 2 * (x1 - x0) / 3)
        self.update_offline_values()

    # Lineal k (0 = L1, 1 = L2) in allen Diagrammen auf die Zeit pos setzen. _rblock verhindert Endlosschleifen, weil das Setzen
    # selbst wieder das Signal 'Lineal verschoben' auslöst.
    def set_rulers(self, k, pos):
        """Lineal ``k`` (0/1) in allen Diagrammen auf ``pos`` setzen (ohne Rückkopplung)."""
        self._rblock = True
        for p in self.panels:
            p.rulers[k].setValue(pos)
        self._rblock = False
        self.ruler_t[k] = pos

    # Der Benutzer hat ein Lineal in einem Diagramm verschoben: in allen anderen nachziehen und die Werte aktualisieren.
    def on_ruler(self, k, pos):
        """Lineal in einem Diagramm gezogen: in allen nachführen, Werte und Delta anzeigen."""
        if self._rblock:
            return
        self.set_rulers(k, pos)
        if not self._ruler_timer.isActive():   # Werte gebündelt: beim Ziehen höchstens alle 40 ms neu berechnen
            self._ruler_timer.start()

    def idx_at(self, ts):
        """Index des zeitlich nächsten Messwerts."""
        # Binäre Suche in den sortierten Zeiten; dann den näheren der beiden Nachbarn nehmen (keine Interpolation).
        n = len(self.t)
        i = int(np.searchsorted(self.t, ts, side="left"))
        if i >= n:
            return n - 1
        if i > 0 and abs(self.t[i - 1] - ts) <= abs(self.t[i] - ts):
            return i - 1
        return i

    # ---------------------------------------------------------------------------------------
    # Werteanzeige: Tabelle, Balken, Legende
    # ---------------------------------------------------------------------------------------
    # ---------------- Werteanzeige ----------------
    @staticmethod
    def set_cell(item, val, v):
        # BOOL: bei 1 ist die Zelle in der Variablenfarbe gefüllt (weiße Schrift), bei 0 normal.
        """Wert anzeigen; BOOL zusätzlich als gefüllte Linie (Zelle in Variablenfarbe) bei 1."""
        item.setText(fmt_value(val, v.dtype))
        if v.dtype == "BOOL":
            on = not math.isnan(val) and val >= 0.5
            item.setBackground(QBrush(QColor(v.color)) if on else QBrush())
            item.setForeground(QBrush(QColor("#ffffff")) if on else QBrush())

    def update_values(self, idx):
        """Online: Aktualwerte in Tabelle und Balken."""
        if not (0 <= idx < len(self.t)):
            return
        self.lbl_time.setText(fmt_time(self.t[idx]))
        # Jede Zeile der Tabelle: aktueller Wert in Spalte 1.
        for i, r in self.row_of.items():
            self.set_cell(self.table.item(r, 1), self.y[i][idx], self.vars[i])
        self.update_bars(idx)
        self.update_legends(idx)

    def update_offline_values(self):
        """Offline: Werte an Lineal 1 und 2 sowie Delta."""
        t1, t2 = self.ruler_t
        if len(self.t) == 0 or t1 is None or t2 is None:
            return
        i1, i2 = self.idx_at(t1), self.idx_at(t2)
        # Kopf über der Tabelle: Zeitpunkte der beiden Lineale und ihr Abstand in Sekunden.
        self.lbl_time.setText("L1: {0}\nL2: {1}\nΔt: {2:.3f} s".format(fmt_time(t1), fmt_time(t2), t2 - t1))
        for i, r in self.row_of.items():
            # Je Variable: Wert an L1 (Spalte 1), an L2 (Spalte 2) und Differenz L2 - L1 (Spalte 3); ungültige Werte ergeben '—'.
            dt = self.vars[i].dtype
            a, b = self.y[i][i1], self.y[i][i2]
            self.set_cell(self.table.item(r, 1), a, self.vars[i])
            self.set_cell(self.table.item(r, 2), b, self.vars[i])
            self.table.item(r, 3).setText(
                "—" if math.isnan(a) or math.isnan(b) else fmt_value(b - a, dt))
            # Kennwerte aller Messpunkte zwischen den Linealen; Mittelwert und Streuung immer mit Nachkommastellen.
            lo, hi = min(i1, i2), max(i1, i2)
            mn, mx, mean, sd = stats(self.y[i][lo:hi + 1])
            for col, val, d in ((4, mn, dt), (5, mx, dt), (6, mean, "REAL"), (7, sd, "REAL")):
                self.table.item(r, col).setText(fmt_value(val, d))
        self.update_bars(i1)  # Balken und Legende zeigen offline die Werte an Lineal 1
        self.update_legends(i1)

    # Legenden aller Diagramme mit den Werten des Messpunkts idx aktualisieren.
    def update_legends(self, idx):
        """Legendenwerte aller Diagramme auf Zeile ``idx``."""
        for p in self.panels:
            p.set_legend_values({vi: self.y[vi][idx] for vi in p.var_idx})

    # Balken der Diagramme mit den Werten des Messpunkts idx setzen (nur sichtbare Balken).
    def update_bars(self, idx):
        """Balken aller Diagramme auf Zeile ``idx``."""
        for p in self.panels:
            if p.bars.isVisible():
                p.bars.set_values([self.y[vi][idx] for vi in p.bar_idx])

    # ---------------------------------------------------------------------------------------
    # CSV laden, Konfiguration
    # ---------------------------------------------------------------------------------------
    # ---------------- CSV laden / Konfiguration ----------------
    # Gespeicherte Aufzeichnung (CSV oder ZIP-Archiv) laden und offline anzeigen.
    def load_csv(self):
        """Eine oder mehrere Aufzeichnungen (CSV/ZIP) laden; mehrere Dateien werden nach der Zeit aneinandergehängt."""
        paths, _ = plc_filedlg.open_names(self, tr("CSV laden (mehrere Dateien = aneinanderhängen)"), self.csv_dir(),
                                          tr("CSV/ZIP (*.csv *.zip);;Alle Dateien (*)"))
        if paths:
            self._load_logs(paths, save=False)

    def join_csv(self):
        """Mehrere Aufzeichnungen aneinanderhängen, als neue CSV-Datei speichern und offline anzeigen."""
        paths, _ = plc_filedlg.open_names(self, tr("CSV-Dateien zum Aneinanderhängen wählen"), self.csv_dir(),
                                          tr("CSV/ZIP (*.csv *.zip);;Alle Dateien (*)"))
        if paths:
            self._load_logs(paths, save=True)

    def _load_logs(self, paths, save):
        """CSV-/ZIP-Dateien laden (mehrere werden zeitlich aneinandergehängt) und offline anzeigen.

        Mit ``save=True`` wird angeboten, die zusammengefügten Daten als eine neue CSV-Datei zu speichern (die
        Quelldateien werden nie überschrieben). Die Datentypen für das Format der Werte kommen aus der aktuellen bzw.
        der Konfigurationsdatei; unbekannte Spalten gelten als REAL.
        """
        from plc_csvjoin import read_and_join
        from plc_export import write_values
        # Läuft gerade eine Aufzeichnung, wird sie beendet (Laden ersetzt die Daten im Speicher).
        if self.rec is not None and self.rec.running:
            self.act_run.setChecked(False)  # stoppt das Logging
        names, t, cols, errors = self._wait(tr("Aufzeichnung wird geladen …"), lambda: read_and_join(paths))
        if errors:
            QMessageBox.warning(self, tr("Fehler beim Laden"), "\n".join(f"{os.path.basename(p)}: {e}"
                                                                         for p, e in errors[:15]))
        if len(t) == 0:
            if not errors:
                QMessageBox.information(self, tr("Leer"), tr("Die Datei enthält keine Daten."))
            return
        n_ok = len(paths) - len(errors)
        if n_ok > 1:
            msg = tr("{0} Dateien aneinandergehängt: {1} bis {2} ({3} Zeilen)").format(
                n_ok, fmt_time(t[0]), fmt_time(t[-1]), len(t))
        else:
            msg = tr("Geladen: {0} ({1} Zeilen)").format(next(p for p in paths if p not in dict(errors)), len(t))
        if save:
            stem = re.sub(r"[^\w\-]+", "_", self.conn.get("csv_name") or "log").strip("_") or "log"
            default = os.path.join(self.csv_dir(), "{0}_{1:%Y%m%d_%H%M%S}-{2:%Y%m%d_%H%M%S}.csv".format(
                stem, datetime.fromtimestamp(t[0]), datetime.fromtimestamp(t[-1])))
            out, _ = plc_filedlg.save_name(self, tr("Zusammengefügte Aufzeichnung speichern"), default,
                                           tr("CSV-Datei (*.csv)"))
            if out:
                if not out.lower().endswith(".csv"):
                    out += ".csv"
                if os.path.abspath(out) in {os.path.abspath(p) for p in paths}:
                    QMessageBox.warning(self, tr("Speichern"), tr("Bitte einen neuen Dateinamen wählen – die "
                                                                   "gewählten Dateien werden nicht überschrieben."))
                else:
                    ref = {v.name: v.dtype for v in self.vars}
                    try:
                        _c, _ch, cfg_vars = load_config(self.config_path)
                        ref.update({v.name: v.dtype for v in cfg_vars})
                    except Exception:
                        pass
                    try:
                        self._wait(tr("Speichern …"),
                                   lambda: write_values(out, t, names, [ref.get(n, "REAL") for n in names], cols))
                        msg += " → " + tr("gespeichert: {0}").format(out)
                    except OSError as e:
                        QMessageBox.warning(self, tr("Speichern"), tr("Die Datei konnte nicht geschrieben werden:\n{0}").format(e))
        self._show_loaded(names, t, cols, "csv", msg)

    def load_db(self):
        """Lesemodus Datenbank: Zeitraum und Variablen wählen, Werte laden und offline anzeigen."""
        if self.client is not None:
            return self._client_load_range_dialog()
        from plc_db_dialog import DbLoadDialog
        conn = self.conn
        names = [v.name for v in self.vars]
        try:
            conn, _charts, cfg_vars = load_config(self.config_path)
            names = [v.name for v in cfg_vars if v.record]
        except Exception:
            pass
        dlg = DbLoadDialog(self, conn, names, conn.get("projekt", ""))
        if not dlg.exec() or dlg.result is None:
            return
        t, names, cols, label = dlg.result
        if self.rec is not None and self.rec.running:
            self.act_run.setChecked(False)  # stoppt das Logging (Laden ersetzt die Daten im Speicher)
        self._show_loaded(names, list(t), cols, "db", tr("Geladen: {0} ({1} Zeitpunkte)").format(label, len(t)))

    def _client_load_range(self, t0, t1):
        """Client: Werte t0..t1 vom Server laden (sein Speicher, davor seine Datenbank) und offline anzeigen.
        Die Verbindung bleibt bestehen; zurück zur Live-Anzeige mit „Online“. Rückgabe: True, wenn Werte kamen."""
        from plc_client import ClientError
        rec = self.rec
        if rec is None or not hasattr(rec, "load_range"):
            return False
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            t, y, source, err = rec.load_range(t0, t1)
        except ClientError as e:
            QApplication.restoreOverrideCursor()
            self.statusBar().showMessage(tr("Laden vom Server fehlgeschlagen: {0}").format(e), 10000)
            return False
        QApplication.restoreOverrideCursor()
        if err:
            self.statusBar().showMessage(err, 10000)
        if not len(t):
            return False
        if self.online:
            self.act_online.setChecked(False)
        self.t, self.y = t, y
        self.source = "client"
        self.enter_offline()
        self.statusBar().showMessage(tr("Vom Server geladen: {0} bis {1} ({2} Zeitpunkte, {3})").format(
            fmt_time(t[0])[:19], fmt_time(t[-1])[:19], len(t), source), 15000)
        return True

    def _client_load_range_dialog(self):
        """Client: Zeitraum wählen und vom Server laden."""
        from PySide6.QtWidgets import QDateTimeEdit, QDialog, QDialogButtonBox, QFormLayout
        from PySide6.QtCore import QDateTime
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Zeitraum vom Server laden"))
        form = QFormLayout(dlg)
        now = QDateTime.currentDateTime()
        ed0, ed1 = QDateTimeEdit(now.addSecs(-3600)), QDateTimeEdit(now)
        for ed in (ed0, ed1):
            ed.setCalendarPopup(True)
            ed.setDisplayFormat("dd.MM.yyyy HH:mm:ss")
        form.addRow(tr("Von:"), ed0)
        form.addRow(tr("Bis:"), ed1)
        form.addRow(QLabel(tr("Werte aus dem Speicher des Loggers, ältere aus seiner Datenbank (lange Zeiträume als "
                              "Mittelwerte).")))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if not dlg.exec():
            return False
        t0, t1 = ed0.dateTime().toSecsSinceEpoch(), ed1.dateTime().toSecsSinceEpoch()
        if t1 <= t0:
            return False
        if not self._client_load_range(float(t0), float(t1)):
            QMessageBox.information(self, tr("Zeitraum vom Server laden"),
                                    tr("Im gewählten Zeitraum liegen am Logger keine Messwerte vor."))
            return False
        return True

    def export_values(self):
        """Messwerte eines Zeitbereichs (Lineale, sichtbarer Ausschnitt oder alles) als CSV oder Excel speichern,
        wahlweise mit Downsampling. Grundlage: die ganze Aufzeichnung im Speicher bzw. die geladenen Daten."""
        from plc_export import downsample, export_dialog_class, write_values
        if self.source == "rec" and self.rec is not None:
            t, y = self.rec.snapshot()
        else:
            t, y = self.t, self.y
        t = np.asarray(t, dtype=float)
        if len(t) == 0 or not self.vars:
            QMessageBox.information(self, tr("Werte exportieren"), tr("Es sind keine Messwerte vorhanden."))
            return
        y = np.asarray(y, dtype=float).reshape(len(self.vars), len(t))
        # Wählbare Zeitbereiche; die Lineale gibt es nur offline.
        # Lineale: wie in der Wertetabelle die nächstgelegenen Messpunkte (einschließlich).
        r1, r2 = self.ruler_t
        rulers = None
        if not self.online and None not in (r1, r2):
            k1, k2 = (int(np.abs(t - r).argmin()) for r in (r1, r2))
            rulers = (float(t[min(k1, k2)]), float(t[max(k1, k2)]))
        ref = self.active or self.master
        view = tuple(ref.plot.getViewBox().viewRange()[0]) if ref else None
        span = (float(t[0]), float(t[-1]))
        ranges = [("lineale", tr("Zwischen Lineal 1 und Lineal 2") if rulers else
                   tr("Zwischen Lineal 1 und Lineal 2 (nur im Offline-Modus)"), rulers),
                  ("sichtbar", tr("Sichtbarer Ausschnitt"), view),
                  ("alle", tr("Alle Daten ({0} bis {1})").format(fmt_time(span[0]), fmt_time(span[1])), span)]

        def count(a, b):
            """Messpunkte im Bereich a..b -> (Anzahl, erster, letzter Zeitpunkt)."""
            i0, i1 = int(np.searchsorted(t, a, side="left")), int(np.searchsorted(t, b, side="right"))
            return (i1 - i0, float(t[i0]), float(t[i1 - 1])) if i1 > i0 else (0, a, a)

        n_rec = sum(1 for v in self.vars if v.record)
        n_visible = sum(1 for v in self.vars if v.shown and v.name not in self.hidden)
        dlg = export_dialog_class()(self, ranges, count, n_rec, n_visible)
        if not dlg.exec() or dlg.result is None:
            return
        res = dlg.result
        stem = re.sub(r"[^\w\-]+", "_", self.conn.get("csv_name") or "export").strip("_") or "export"
        default = os.path.join(self.csv_dir(), f"{stem}_{res['key']}_{datetime.now():%Y%m%d_%H%M%S}.xlsx")
        path, flt = plc_filedlg.save_name(self, tr("Werte exportieren"), default,
                                          tr("Excel-Datei (*.xlsx);;CSV-Datei (*.csv)"))
        if not path:
            return
        if os.path.splitext(path)[1].lower() not in (".xlsx", ".csv"):
            path += ".csv" if "csv" in flt.lower() else ".xlsx"
        # Variablen und Zeitbereich auswählen, dann ggf. verdichten.
        # Nur aufgezeichnete Variablen (wie in der CSV-Datei); „nur sichtbare“: angezeigt und nicht ausgeblendet.
        idx = [k for k, v in enumerate(self.vars)
               if v.record and not (res["visible_only"] and (v.name in self.hidden or not v.shown))]
        a, b = res["range"]
        i0, i1 = int(np.searchsorted(t, a, side="left")), int(np.searchsorted(t, b, side="right"))
        tt, yy = t[i0:i1], y[idx, i0:i1]
        if len(tt) == 0:
            QMessageBox.information(self, tr("Werte exportieren"), tr("Im gewählten Zeitbereich liegen keine Messwerte."))
            return
        dtypes = [self.vars[k].dtype for k in idx]
        if res["interval"] > 0:
            tt, yy = downsample(tt, yy, res["interval"], res["method"], dtypes)
        try:
            self._wait(tr("Werte werden exportiert …"),
                       lambda: write_values(path, tt, [self.vars[k].name for k in idx], dtypes, yy))
        except Exception as e:
            QMessageBox.warning(self, tr("Werte exportieren"), tr("Die Datei konnte nicht geschrieben werden:\n{0}").format(e))
            return
        self.statusBar().showMessage(tr("Exportiert: {0} ({1} Zeilen, {2} Variablen)").format(path, len(tt), len(idx)), 10000)

    def _show_loaded(self, names, t, cols, source, message):
        """Geladene Daten (CSV oder Datenbank) offline anzeigen."""
        # Farben, Diagramm- und Achsenzuordnung der Variablen kommen aus der aktuellen Konfiguration, soweit der Name dort vorkommt;
        # unbekannte Variablen erscheinen auf der ersten Achse des ersten Diagramms.
        # Was in der Datei steht, wurde aufgezeichnet (record=True); „anzeigen“ gilt wie in der Konfiguration.
        if self.client is not None and self.rec is not None and hasattr(self.rec, "konfig"):
            charts, cfg_vars = self.rec.charts, self.rec.vars           # Client: Konfiguration des Servers
        else:
            try:
                _conn, charts, cfg_vars = load_config(self.config_path, alle=True)
            except Exception:                    # Konfiguration fehlt/beschädigt: geladene Daten trotzdem zeigen
                charts, cfg_vars = [Chart()], []
        ref = {v.name: dataclasses.replace(v, record=True) for v in cfg_vars}
        self.charts = charts
        self.vars = [ref.get(n) or Variable(name=n, color=PALETTE[k % len(PALETTE)])
                     for k, n in enumerate(names)]
        self.t, self.y = np.asarray(t, dtype=float), np.asarray(cols, dtype=float).reshape(len(names), len(t))
        self.source = source
        # Anzeige für die geladenen Variablen neu aufbauen.
        self._rebuild()
        self.statusBar().showMessage(message)
        # In den Offline-Modus wechseln (löst enter_offline aus) bzw. die Anzeige direkt aktualisieren, wenn schon offline.
        if self.act_online.isChecked():
            self.act_online.setChecked(False)  # ruft enter_offline() auf
        else:
            self.enter_offline()

    def save_screenshot(self, ci):
        """Ein einzelnes Diagramm (inkl. Achsen, Legende, Balken, Lineale) als PNG oder SVG speichern."""
        if not (0 <= ci < len(self.panels)):
            return
        # Panel, Dock und Titel des gewählten Diagramms nachschlagen.
        panel, dock, title = self.panels[ci], self.dock_of_chart[ci], self.charts[ci].name
        # Vorschlag für den Dateinamen: Diagrammname ohne Sonderzeichen.
        name = re.sub(r"[^\w\-]+", "_", title).strip("_") or f"Diagramm{ci + 1}"
        default = os.path.join(self._shot_dir, f"{name}_{datetime.now():%Y%m%d_%H%M%S}.png")
        # Speichern-Dialog; die Filterauswahl (PNG/SVG) bestimmt das Format, wenn keine Endung getippt wurde.
        path, flt = plc_filedlg.save_name(
            self, tr("Screenshot – {0}").format(title), default,
            tr("PNG-Bild (*.png);;SVG-Vektorgrafik (*.svg)"))
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        # Format aus der Dateiendung ableiten, sonst aus dem gewählten Filter.
        fmt = ext[1:] if ext in (".png", ".svg") else ("svg" if "svg" in flt.lower() else "png")
        if ext not in (".png", ".svg"):
            path += "." + fmt
        # Zielordner für den nächsten Screenshot merken.
        self._shot_dir = os.path.dirname(path) or BASE_DIR
        # Optional heller Hintergrund (für Ausdrucke/Berichte).
        light = self.act_shot_light.isChecked()
        try:
            if fmt == "svg":
                # SVG wird aus den Daten gezeichnet (plc_svg) und braucht weder Umschalten des Themas noch ein sichtbares Panel.
                panel.export_svg(path, title, light)
            else:
                # PNG: das Panel wird gerendert; ein verdecktes Panel (anderer Tab) muss dazu erst sichtbar sein.
                if not panel.isVisible():
                    dock.show()
                    dock.raise_()
                    QApplication.processEvents()
                # try/finally: Das dunkle Theme wird auch bei einem Fehler wiederhergestellt.
                try:
                    if light:
                        panel.set_light_theme(True)
                        QApplication.processEvents()
                    self._render_png(panel, path)
                finally:
                    if light:
                        panel.set_light_theme(False)
        except Exception as e:
            QMessageBox.warning(self, tr("Screenshot fehlgeschlagen"), str(e))
            return
        self.statusBar().showMessage(tr("Screenshot gespeichert: {0}").format(path), 8000)

    @staticmethod
    def _render_png(panel, path, scale=2):
        """PNG mit doppelter Auflösung (Vektorinhalt wird neu gezeichnet, nicht hochskaliert)."""
        w, h = panel.width(), panel.height()
        # Bild mit doppelter Größe anlegen; weißer Untergrund.
        img = QImage(w * scale, h * scale, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.white)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Zeichenfläche skalieren: Vektorinhalte werden scharf neu gezeichnet.
        p.scale(scale, scale)
        # PySide6 verlangt beim Zeichnen in einen QPainter den Ziel-Versatz ausdrücklich (QPoint() = oben links).
        panel.render(p, QPoint())
        p.end()
        # Speichern fehlgeschlagen (Pfad, Rechte) -> Fehlermeldung.
        if not img.save(path, "PNG"):
            raise OSError(tr("Datei konnte nicht geschrieben werden:\n{0}").format(path))

    def open_config(self):
        """Konfigurationsprogramm mit der aktuellen Konfigurationsdatei öffnen.

        Windows: eigener Prozess (``PLCKonfiguration.exe``). Linux/macOS: im selben Prozess als eigenes Fenster – ein
        zweiter Start des AppImages (bzw. der Programmdatei) scheitert dort je nach System still."""
        if sys.platform != "win32":
            import plc_config
            win = getattr(self, "_config_win", None)
            if win is None or not win.isVisible():
                try:
                    self._config_win = win = plc_config.ConfigWindow(self.config_path)
                except Exception as e:
                    QMessageBox.critical(self, tr("Konfigurationsprogramm"),
                                         tr("Das Programm konnte nicht gestartet werden:\n{0}").format(e))
                    return
            win.show()
            win.raise_()
            win.activateWindow()
            return
        from plc_branding import launch
        launch(self, "config", self.config_path, title=tr("Konfigurationsprogramm"))

    # ---------------------------------------------------------------------------------------
    # Fensteranordnung und Demo-Schalter in der Konfigurationsdatei (Block „fenster“)
    # ---------------------------------------------------------------------------------------
    WINDOW_STATES_MAX = 12              # gemerkte Dock-Anordnungen (je Seitenstruktur und Anordnung) in der Datei

    def _read_window_block(self, path):
        """Block „fenster“ der Konfiguration lesen und die Dock-Anordnungen übernehmen (``self._states``) -> Block."""
        from plc_common import config_blocks
        win = config_blocks(path).get("fenster") if path and self.client is None else None
        win = win if isinstance(win, dict) else {}
        self._states = {}
        self.extra = [(e.get("variable", ""), e.get("diagramm", "")) for e in win.get("zusatzkurven", [])
                      if isinstance(e, dict)]
        for entry in win.get("docks", []):
            try:
                self._states[tuple(entry["seiten"])] = QByteArray.fromBase64(entry["zustand"].encode("ascii"))
            except (KeyError, TypeError, AttributeError, ValueError):
                continue                        # von Hand verändert: Eintrag überspringen
        return win

    def window_block(self):
        """Aktuelle Fensteranordnung als Block „fenster“: Fenstergröße und -lage, Dock-Anordnungen je Seitenstruktur
        (zuletzt benutzte zuerst) und Demo-Schalter."""
        if self.page_docks and self._sig is not None:
            self._states[self._sig] = self.saveState()
        order = [self._sig] if self._sig in self._states else []
        order += [k for k in reversed(list(self._states)) if k != self._sig]
        b64 = lambda data: bytes(data.toBase64()).decode("ascii")       # noqa: E731
        return {"geometrie": b64(self.saveGeometry()),
                "docks": [{"seiten": list(k), "zustand": b64(self._states[k])}
                          for k in order[:self.WINDOW_STATES_MAX]],
                "demo": self.act_demo.isChecked(),
                "zusatzkurven": [{"variable": var, "diagramm": chart} for var, chart in self.extra]}

    def save_window_block(self):
        """Fensteranordnung und Demo-Schalter in die Konfigurationsdatei schreiben (nur eigene, vorhandene Datei, nur bei
        einer Änderung; Fehler, z. B. schreibgeschützte Datei, sind unkritisch)."""
        if self.client is not None or not self.config_path or not os.path.isfile(self.config_path):
            return
        from plc_common import write_config_block
        try:
            write_config_block(self.config_path, "fenster", self.window_block())
        except (OSError, ValueError):
            pass

    def closeEvent(self, event):
        """Beim Schließen: Webserver beenden, Aufzeichnung stoppen und die aktuelle CSV-Datei archivieren
        (Einstellung 'archiv_beenden'; das Programm wartet, bis das Archiv geschrieben ist)."""
        if self._busy:                           # Stoppen/Laden/Export läuft noch (Fortschrittsanzeige)
            event.ignore()
            return
        self.save_window_block()
        self.statusBar().showMessage(tr("Beende … (Aufzeichnung stoppen, CSV archivieren)"))
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        QApplication.processEvents()
        try:
            if self.web is not None:
                self.web.stop()
            if self.rec is not None:
                self.rec.shutdown()
        finally:
            QApplication.restoreOverrideCursor()
        event.accept()


# Programmstart der Oberfläche (von plc_logger.py aufgerufen): Windows-App-ID (Taskleistensymbol), QApplication,
# Hauptfenster, Ereignisschleife. Rückgabe: Exit-Code.
def run_gui(config_path, demo=False, splash=None, client=None):
    """client: plc_client.Connection oder {"url", "user"} (erst den Verbindungsdialog zeigen; abgebrochen ->
    Hauptfenster mit der eigenen Konfiguration bzw. ohne Startbild: Programmende)."""
    set_windows_app_id()
    from plc_common import qt_platform_setup
    qt_platform_setup()                      # Linux/Wayland: über XWayland (siehe dort)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    if splash is None:
        from plc_i18n import install_qt
        install_qt(app)
    if isinstance(client, dict):
        from plc_client_dialog import ClientDialog
        if splash is not None:
            splash.hide()
        dlg = ClientDialog(None, client.get("url", ""), client.get("user", ""))
        client = dlg.connection if dlg.exec() else None
        if client is None and splash is None:
            return 0
        if splash is not None:
            splash.show()
            QApplication.processEvents()
    win = MainWindow(config_path, demo, client=client)
    app.setWindowIcon(win.windowIcon())
    win.show()
    if splash is not None:
        splash.close()
    return app.exec()
