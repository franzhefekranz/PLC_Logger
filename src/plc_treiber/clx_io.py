# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Lesen von Tags aus Logix-Steuerungen (ControlLogix, CompactLogix, Micro800) mit libplctag.

libplctag ist eine C-Bibliothek für EtherNet/IP (CIP). Dieses Modul spricht ihre stabile C-Schnittstelle direkt über
``ctypes`` an. Es gibt dafür kein pip-Paket: Die Bibliothek (``plctag.dll`` unter Windows, ``libplctag.so`` unter
Linux) stammt aus dem offiziellen Release (https://github.com/libplctag/libplctag/releases, Paket
``libplctag_<Version>_windows_x64.zip``) und liegt neben den Programmdateien; alternativ kann ihr Pfad in der
Umgebungsvariablen ``CLX_PLCTAG_LIB`` stehen (siehe find_library). Die Windows-DLL braucht nur Systembibliotheken.

Warum direkt die C-Schnittstelle?
---------------------------------
* Sie ist seit Jahren stabil und genau dokumentiert (plc_tag_create/read/status/get_*), unabhängig davon, welche
  Version des Python-Wrappers installiert ist.
* Asynchrones Lesen: Für jeden Messzyklus werden ALLE Tags einer Steuerung zugleich angestoßen
  (``plc_tag_read(tag, 0)``); libplctag fasst die Anfragen selbstständig zu CIP-"Multiple Service Packets" zusammen.
  Danach wird gewartet, bis alle fertig sind. Das ist deutlich schneller als Tag für Tag nacheinander.
* ctypes gibt während der C-Aufrufe die Python-Sperre (GIL) frei; die Lese-Threads mehrerer Steuerungen und die
  Oberfläche laufen dadurch wirklich parallel.

Blocklesemodus
--------------
Ein Block ist ein Ausschnitt eines Array-Tags. Er wird als EIN libplctag-Tag mit ``elem_count = Anzahl`` und dem
Namen des ersten Elements (z. B. ``Messwerte[10]``) angelegt und mit einer Anfrage gelesen; die Werte stehen dann
im Abstand der Elementgröße hintereinander im Puffer.

Ringpuffer (zyklussynchrone Aufzeichnung)
-----------------------------------------
Ein Ringpuffer ist ein Tag eines UDT mit den Elementen ``Zaehler`` (DINT) und ``Daten`` (Array von Datensätzen mit
``Seq``, ``Zeit``, ``Werte[]``, siehe ringbuffer.py und Vorlage im Ordner ``vorlagen``). Je Puffer gibt es zwei
libplctag-Tags: ``<Puffer>.Zaehler`` und ``<Puffer>.Daten`` (elem_count = Anzahl Datensätze, die Größe eines
Datensatzes meldet die Steuerung). Beim Abholen werden Zähler, ganzes Array und noch einmal der Zähler gelesen.

Klassen
-------
* ``PlcTagLib``  – dünne ctypes-Hülle um die C-Funktionen (eine Instanz je Prozess, siehe ``get_lib``).
* ``TagReader``  – liest die Variablen EINER Steuerung (wird vom Lese-Thread des Recorders benutzt).
* ``FakeLib``    – Ersatz ohne Steuerung (simulierte Werte) für Tests.
"""
import ctypes
import ctypes.util
import glob
import math
import os
import sys
import threading
import time

from plc_treiber.clx_common import BASE_DIR, TYPES, Plc, check_tag_name
from plc_treiber.ringbuffer import RECORD_HEAD, RingSupport
from plc_i18n import tr

# Statuscodes von libplctag (Auszug aus libplctag.h).
PLCTAG_STATUS_PENDING = 1
PLCTAG_STATUS_OK = 0
PLCTAG_ERR_TIMEOUT = -32
# Fehler, bei denen die Verbindung als gestört gilt (statt nur ein einzelner Tag fehlerhaft).
# ABORT -1, BAD_CONNECTION -3, BAD_GATEWAY -6, CLOSE -10, OPEN -26, READ -28, TIMEOUT -32, WINSOCK -36, WRITE -37.
CONNECTION_ERRORS = {-1, -3, -6, -10, -26, -28, -32, -36, -37}
RETRY_S = 30.0          # beim Verbinden gescheiterte Tags so oft neu anlegen (CPU im Hochlauf, Programm-Download …)

# Getter-Funktion von libplctag je Datentyp (Wert an Byte-Offset lesen).
GETTERS = {
    "SINT": "plc_tag_get_int8", "INT": "plc_tag_get_int16", "DINT": "plc_tag_get_int32",
    "LINT": "plc_tag_get_int64", "USINT": "plc_tag_get_uint8", "UINT": "plc_tag_get_uint16",
    "UDINT": "plc_tag_get_uint32", "ULINT": "plc_tag_get_uint64", "REAL": "plc_tag_get_float32",
    "LREAL": "plc_tag_get_float64", "BOOL": "plc_tag_get_uint8",
}
# Setter-Funktion je Datentyp (Wert an Byte-Offset in den Puffer schreiben); BOOL über plc_tag_set_bit.
SETTERS = {k: v.replace("_get_", "_set_") for k, v in GETTERS.items() if k != "BOOL"}
_CTYPES = {
    "plc_tag_get_int8": ctypes.c_int8, "plc_tag_get_int16": ctypes.c_int16, "plc_tag_get_int32": ctypes.c_int32,
    "plc_tag_get_int64": ctypes.c_int64, "plc_tag_get_uint8": ctypes.c_uint8, "plc_tag_get_uint16": ctypes.c_uint16,
    "plc_tag_get_uint32": ctypes.c_uint32, "plc_tag_get_uint64": ctypes.c_uint64,
    "plc_tag_get_float32": ctypes.c_float, "plc_tag_get_float64": ctypes.c_double,
}


def is_bit_tag(tag: str) -> bool:
    """True für Bit-Zugriffe wie ``Status.3`` (letztes Glied ist eine Zahl)."""
    last = tag.rsplit(".", 1)
    return len(last) == 2 and last[1].isdigit()


# ---------------------------------------------------------------------------------------
# Bibliothek finden und laden
# ---------------------------------------------------------------------------------------
_LIB_NAMES = ("plctag.dll", "libplctag.dll", "libplctag.so", "libplctag.so.*", "libplctag.dylib", "libplctag*.dylib")


def find_library():
    """Pfad der nativen libplctag-Bibliothek suchen (oder None).

    Reihenfolge: Umgebungsvariable CLX_PLCTAG_LIB, Ordner eines evtl. installierten Python-Wrappers ``libplctag``, Programmordner
    bzw. Ordner der .exe/PyInstaller-Dateien, zuletzt die Systemsuche (ctypes.util.find_library)."""
    env = os.environ.get("CLX_PLCTAG_LIB")
    if env and os.path.exists(env):
        return env
    dirs = []
    try:
        import importlib.util
        spec = importlib.util.find_spec("libplctag")
        if spec and spec.submodule_search_locations:
            dirs.extend(spec.submodule_search_locations)
    except (ImportError, ValueError):
        pass
    dirs += [BASE_DIR, os.path.dirname(os.path.abspath(__file__))]
    if getattr(sys, "frozen", False):
        dirs += [getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.executable)]
    # Nur Dateien des eigenen Betriebssystems (unter Linux z. B. nicht die mitgelieferte Windows-DLL).
    ext = ".dll" if sys.platform == "win32" else (".dylib" if sys.platform == "darwin" else ".so")
    names = [n for n in _LIB_NAMES if ext in n]
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for pattern in names:
            hits = glob.glob(os.path.join(d, pattern))
            if not hits and d != BASE_DIR:          # im Datenordner (CSV, Archiv) nicht rekursiv suchen
                hits = glob.glob(os.path.join(d, "**", pattern), recursive=True)
            if hits:
                return sorted(hits)[0]
    return ctypes.util.find_library("plctag")


class PlcTagLib:
    """ctypes-Hülle der benötigten libplctag-Funktionen."""

    def __init__(self, path=None):
        """Bibliothek laden und die Signaturen (Rückgabe- und Argumenttypen) der benutzten C-Funktionen festlegen – ohne
        sie würde ctypes Zahlen falsch übergeben.
        """
        path = path or find_library()
        if not path:
            raise RuntimeError(tr("libplctag wurde nicht gefunden: plctag.dll (64 Bit, aus "
                               "https://github.com/libplctag/libplctag/releases, Paket ..._windows_x64.zip) neben die "
                               "Programmdateien legen oder ihren Pfad in CLX_PLCTAG_LIB angeben."))
        self.path = path
        self.dll = dll = ctypes.CDLL(path)
        i32, cp = ctypes.c_int32, ctypes.c_char_p
        self._sig("plc_tag_create", i32, [cp, ctypes.c_int])
        self._sig("plc_tag_destroy", ctypes.c_int, [i32])
        self._sig("plc_tag_read", ctypes.c_int, [i32, ctypes.c_int])
        self._sig("plc_tag_status", ctypes.c_int, [i32])
        self._sig("plc_tag_abort", ctypes.c_int, [i32])
        self._sig("plc_tag_decode_error", cp, [ctypes.c_int])
        self._sig("plc_tag_get_size", ctypes.c_int, [i32])
        self._sig("plc_tag_get_bit", ctypes.c_int, [i32, ctypes.c_int])
        self._sig("plc_tag_get_int_attribute", ctypes.c_int, [i32, cp, ctypes.c_int])
        for name, ct in _CTYPES.items():
            self._sig(name, ct, [i32, ctypes.c_int])
        # Schreiben (Steuertabelle, IO-Check); fehlt eine Funktion (sehr alte Bibliothek), kann nur nicht geschrieben
        # werden
        try:
            self._sig("plc_tag_write", ctypes.c_int, [i32, ctypes.c_int])
            self._sig("plc_tag_set_bit", ctypes.c_int, [i32, ctypes.c_int, ctypes.c_int])
            for name in SETTERS.values():
                self._sig(name, ctypes.c_int, [i32, ctypes.c_int, _CTYPES[name.replace("_set_", "_get_")]])
        except AttributeError:
            pass
        # Versionsnummer der Bibliothek (Attribute des "Tags" 0), nur zur Anzeige.
        self.version = ""
        try:
            v = [dll.plc_tag_get_int_attribute(0, k.encode(), 0)
                 for k in ("version_major", "version_minor", "version_patch")]
            self.version = ".".join(str(x) for x in v)
        except Exception:
            pass

    def _sig(self, name, restype, argtypes):
        """Rückgabe- und Argumenttypen einer C-Funktion setzen."""
        f = getattr(self.dll, name)
        f.restype, f.argtypes = restype, argtypes

    # --- dünne Aufrufe (Namen wie in C ohne Präfix)
    def create(self, attrs: str, timeout_ms: int) -> int:
        """plc_tag_create: Tag mit Attribut-Text anlegen -> Handle (>= 0) oder Fehlercode (< 0); timeout 0 = asynchron.
        """
        return self.dll.plc_tag_create(attrs.encode("utf-8"), timeout_ms)

    def destroy(self, h):
        """plc_tag_destroy: Tag freigeben."""
        return self.dll.plc_tag_destroy(h)

    def read(self, h, timeout_ms=0):
        """plc_tag_read: Lesen anstoßen (timeout 0 = asynchron, Ergebnis über ``status``)."""
        return self.dll.plc_tag_read(h, timeout_ms)

    def status(self, h):
        """plc_tag_status: Zustand eines Tags (0 = OK, 1 = in Arbeit, < 0 = Fehler)."""
        return self.dll.plc_tag_status(h)

    def abort(self, h):
        """plc_tag_abort: laufende Anfrage abbrechen."""
        return self.dll.plc_tag_abort(h)

    def decode(self, err) -> str:
        """Fehlercode als Text (plc_tag_decode_error)."""
        s = self.dll.plc_tag_decode_error(err)
        return s.decode("utf-8", "replace") if s else f"Fehler {err}"

    def elem_size(self, h, default):
        """Elementgröße eines Tags in Bytes (von der Steuerung gemeldet, sonst ``default``)."""
        v = self.dll.plc_tag_get_int_attribute(h, b"elem_size", 0)
        return v if v > 0 else default

    def get(self, h, dtype, offset):
        """Wert des Typs ``dtype`` am Byte-Offset ``offset`` des gelesenen Puffers."""
        return float(getattr(self.dll, GETTERS[dtype])(h, offset))

    def get_bit(self, h, bit):
        """Bit ``bit`` des gelesenen Puffers."""
        return float(self.dll.plc_tag_get_bit(h, bit) > 0)

    def write(self, h, timeout_ms):
        """plc_tag_write: Puffer in die Steuerung schreiben (synchron mit Zeitlimit) -> Status."""
        return self.dll.plc_tag_write(h, timeout_ms)

    def set(self, h, dtype, offset, value):
        """Wert des Typs ``dtype`` an den Byte-Offset ``offset`` des Puffers schreiben -> Status."""
        v = float(value) if dtype in ("REAL", "LREAL") else int(value)
        return getattr(self.dll, SETTERS[dtype])(h, offset, v)

    def set_bit(self, h, bit, value):
        """Bit ``bit`` des Puffers setzen/löschen (bei einem Bit-Tag wie ``Status.3`` gilt dessen Bit) -> Status."""
        return self.dll.plc_tag_set_bit(h, bit, 1 if value else 0)


_lib = None
_lib_lock = threading.Lock()


def get_lib():
    """Gemeinsame PlcTagLib-Instanz (wird beim ersten Aufruf geladen)."""
    global _lib
    with _lib_lock:
        if _lib is None:
            _lib = PlcTagLib()
        return _lib


def tag_attrs(plc: Plc, name: str, elem_count: int = 1) -> str:
    """Attribut-Text für plc_tag_create, z. B.
    ``protocol=ab-eip&gateway=192.168.1.10&path=1,0&plc=controllogix&name=Temp&elem_count=1``."""
    parts = ["protocol=ab-eip", f"gateway={plc.ip}"]
    if plc.pfad.strip():
        parts.append(f"path={plc.pfad.strip()}")
    parts += [f"plc={plc.cpu}", f"name={name}", f"elem_count={max(1, int(elem_count))}"]
    return "&".join(parts)


# ---------------------------------------------------------------------------------------
# Lesen der Variablen einer Steuerung
# ---------------------------------------------------------------------------------------
class _Entry:
    """Ein libplctag-Tag des Leseplans: eine Einzelvariable oder ein ganzer Block."""
    __slots__ = ("name", "handle", "dtype", "count", "items", "bit", "esize", "error", "retry_h")

    def __init__(self, name, dtype, count, items, bit):
        """Eintrag für den Tag ``name`` (bei Blöcken der Name des ersten Elements und ``count`` Elemente)."""
        self.name, self.dtype, self.count, self.items, self.bit = name, dtype, count, items, bit
        self.handle, self.esize, self.error = None, TYPES[dtype][0], ""
        self.retry_h = None             # neu angelegter Tag, solange die Steuerung ihn noch nicht bestätigt hat


class TagReader(RingSupport):
    """Liest die Variablen EINER Steuerung. Nicht thread-sicher: jeder Lese-Thread hat seinen eigenen Reader.

    variables: Liste von Variable (ohne berechnete). ``read()`` liefert die Werte in derselben Reihenfolge;
    nicht lesbare Werte sind NaN. Fehler einzelner Tags (z. B. Name falsch geschrieben) stehen in ``errors`` und
    stören die übrigen Tags nicht. Sind ALLE Tags gestört (Verbindung weg), löst ``read()`` ConnectionError aus."""

    def __init__(self, plc: Plc, variables, lib=None):
        """Leseplan aufstellen: je Einzelvariable ein Tag, je Block EIN Tag über alle Elemente (elem_count)."""
        self.plc, self.vars = plc, list(variables)
        self.lib = lib
        self.entries = []
        self.ring_order = "<"
        ring_pos = self._setup_rings(self.vars)
        for ring in self.rings:
            ring.h_cnt = ring.h_data = None
            if not check_tag_name(ring.address) or "[" in ring.address:
                ring.error = tr("Ungültiger Tag-Name des Ringpuffers „{0}“ (Tag des UDT ohne Index)").format(ring.address)
        blocks = {}
        for pos, v in enumerate(self.vars):
            if pos in ring_pos:
                continue
            if v.block:
                # Alle Elemente eines Blocks teilen sich einen Tag: Name des ersten Elements, elem_count = Anzahl.
                e = blocks.get(v.block)
                if e is None:
                    e = blocks[v.block] = _Entry("", v.dtype, 0, [], False)
                    self.entries.append(e)
                e.items.append((pos, v))
            else:
                self.entries.append(_Entry(v.tag, v.dtype, 1, [(pos, v)], v.dtype == "BOOL" and is_bit_tag(v.tag)))
        for e in blocks.values():
            e.items.sort(key=lambda it: it[1].block_idx)
            first = e.items[0][1]
            base = first.tag.rsplit("[", 1)[0]
            start = int(first.tag.rsplit("[", 1)[1].rstrip("]")) - first.block_idx
            e.name = f"{base}[{start}]"
            e.count = max(v.block_idx for _, v in e.items) + 1
        self.errors = {}          # Tag-Name -> Fehlertext (einzelne Tags)
        self._retry_at = 0.0      # nächster Versuch, gescheiterte Tags neu anzulegen (time.monotonic)

    @property
    def timeout_ms(self):
        """Zeitlimit je Lesezyklus (mindestens 100 ms)."""
        return max(100, int(self.plc.timeout_ms))

    def connect(self):
        """Alle Tags anlegen (asynchron) und warten, bis die Steuerung geantwortet hat.

        Rückgabe: Anzahl der nutzbaren Tags. ConnectionError, wenn keiner angelegt werden konnte."""
        self.close()
        lib = self.lib = self.lib or get_lib()
        self.errors = {}
        for e in self.entries:
            e.error = ""
            h = lib.create(tag_attrs(self.plc, e.name, e.count), 0)        # 0 = asynchron anlegen
            if h < 0:
                e.handle, e.error = None, lib.decode(h)
            else:
                e.handle = h
        self._create_ring_tags()
        self._wait([e for e in self.entries if e.handle is not None] + self._ring_waits())
        ok = 0
        for e in self.entries:
            if e.handle is None:
                self.errors[e.name] = e.error
                continue
            st = lib.status(e.handle)
            if st != PLCTAG_STATUS_OK:
                e.error = self._text(st)
                self.errors[e.name] = e.error
                lib.destroy(e.handle)
                e.handle = None
            else:
                e.esize = lib.elem_size(e.handle, TYPES[e.dtype][0])
                ok += 1
        self._retry_at = time.monotonic() + RETRY_S
        ok_rings = self._finish_ring_tags()
        if (self.entries or self.rings) and ok == 0 and ok_rings == 0:
            first = next(iter(self.errors.values()), tr("keine Antwort"))
            raise ConnectionError(f"{self.plc.ip}: {first}")
        # libplctag legt Tags teils ohne Rückfrage bei der Steuerung an. Erst ein erfolgreicher Lesezyklus beweist,
        # dass die Steuerung antwortet (sonst ConnectionError aus read()).
        try:
            if ok:
                self.read()
            if ok_rings:
                self.check_rings()
        except ConnectionError as e:
            self.close()
            raise ConnectionError(f"{self.plc.ip}: {e}") from None
        n_ring = sum(len(r.positions) for r in self.rings if r.h_data is not None and r.label not in self.errors)
        return n_ring + ok - sum(1 for e in self.entries if e.handle is not None and e.name in self.errors)

    # ------------------------------------------------------------------ Ringpuffer (siehe ringbuffer.py)
    def _create_ring_tags(self):
        """Je Ringpuffer die Tags ``<Puffer>.Zaehler`` und ``<Puffer>.Daten`` asynchron anlegen."""
        lib = self.lib
        for ring in self.rings:
            ring.h_cnt = ring.h_data = None
            if ring.error:
                self.errors[ring.label] = ring.error
                continue
            hc = lib.create(tag_attrs(self.plc, f"{ring.address}.Zaehler", 1), 0)
            hd = lib.create(tag_attrs(self.plc, f"{ring.address}.Daten", ring.records), 0)
            if hc < 0 or hd < 0:
                self.errors[ring.label] = lib.decode(hc if hc < 0 else hd)
                for h in (hc, hd):
                    if h >= 0:
                        lib.destroy(h)
                continue
            ring.h_cnt, ring.h_data = hc, hd

    def _ring_waits(self):
        """Ringpuffer-Tags als Einträge für ``_wait`` (dort zählt nur das Attribut ``handle``)."""
        out = []
        for ring in self.rings:
            for h in (ring.h_cnt, ring.h_data):
                if h is not None:
                    e = _Entry("", "DINT", 1, [], False)
                    e.handle = h
                    out.append(e)
        return out

    def _finish_ring_tags(self):
        """Status der angelegten Ringpuffer-Tags prüfen, Datensatzgröße übernehmen -> Anzahl nutzbarer Puffer."""
        lib, ok = self.lib, 0
        for ring in self.rings:
            if ring.h_data is None:
                continue
            bad = [lib.status(h) for h in (ring.h_cnt, ring.h_data) if lib.status(h) != PLCTAG_STATUS_OK]
            if bad:
                self.errors[ring.label] = self._text(bad[0])
                for h in (ring.h_cnt, ring.h_data):
                    lib.destroy(h)
                ring.h_cnt = ring.h_data = None
                continue
            ring.esize = lib.elem_size(ring.h_data, ring.record_size)    # Größe eines Datensatzes (UDT)
            ok += 1
        return ok

    def _ring_read(self, h):
        """Einen Ringpuffer-Tag synchron lesen; Verbindungsfehler -> ConnectionError, sonst RuntimeError."""
        rc = self.lib.read(h, self.timeout_ms)
        if rc != PLCTAG_STATUS_OK:
            rc = self.lib.status(h) if rc == PLCTAG_STATUS_PENDING else rc
        if rc != PLCTAG_STATUS_OK:
            if rc in CONNECTION_ERRORS or rc == PLCTAG_STATUS_PENDING:
                raise ConnectionError(self._text(rc))
            raise RuntimeError(self._text(rc))

    def _ring_counter(self, ring):
        """Zähler des Puffers (Tag ``<Puffer>.Zaehler``)."""
        if ring.h_cnt is None:
            raise RuntimeError(self.errors.get(ring.label) or tr("nicht verbunden"))
        self._ring_read(ring.h_cnt)
        return int(self.lib.get(ring.h_cnt, "DINT", 0))

    def _ring_fetch(self, ring, lo, hi):
        """Ganzes Array ``Daten`` lesen und die Datensätze ``lo … hi`` herausziehen -> [(Seq, Zeit, Werte)]."""
        lib, h = self.lib, ring.h_data
        self._ring_read(h)
        es, vs, dt = getattr(ring, "esize", ring.record_size), ring.value_size, ring.dtype
        out = []
        for seq in range(lo, hi + 1):
            off = (seq % ring.records) * es
            out.append((int(lib.get(h, "DINT", off)), int(lib.get(h, "DINT", off + 4)),
                        [lib.get(h, dt, off + RECORD_HEAD + i * vs) for i in range(ring.count)]))
        return out

    def _text(self, status):
        """Fehlertext; eine nach Ablauf der Wartezeit noch laufende Anfrage heißt 'keine Antwort'."""
        if status == PLCTAG_STATUS_PENDING:
            return tr("keine Antwort innerhalb von {0} ms").format(self.timeout_ms)
        return self.lib.decode(status)

    def _wait(self, entries):
        """Warten, bis kein Tag mehr 'in Arbeit' ist (höchstens timeout_ms); hängende Anfragen werden abgebrochen."""
        lib = self.lib
        end = time.perf_counter() + self.timeout_ms / 1000.0
        pending = [e for e in entries if e.handle is not None]
        while pending:
            pending = [e for e in pending if lib.status(e.handle) == PLCTAG_STATUS_PENDING]
            if not pending:
                break
            if time.perf_counter() >= end:
                for e in pending:
                    lib.abort(e.handle)
                break
            time.sleep(0.001)

    def _retry_failed(self):
        """Beim Verbinden gescheiterte Tags alle ``RETRY_S`` Sekunden neu anlegen (asynchron, hält den Zyklus nicht auf);
        sobald die Steuerung einen bestätigt, wird er wieder mitgelesen. Ein dauerhaft falscher Name kostet so eine
        Anfrage je RETRY_S."""
        lib, now = self.lib, time.monotonic()
        due = now >= self._retry_at
        if due:
            self._retry_at = now + RETRY_S
        for e in self.entries:
            if e.handle is not None:
                continue
            if e.retry_h is None and due:
                h = lib.create(tag_attrs(self.plc, e.name, e.count), 0)
                if h >= 0:
                    e.retry_h = h
            if e.retry_h is not None:
                st = lib.status(e.retry_h)
                if st == PLCTAG_STATUS_OK:          # Steuerung kennt den Tag (wieder)
                    e.handle, e.retry_h = e.retry_h, None
                    e.esize = lib.elem_size(e.handle, TYPES[e.dtype][0])
                elif st != PLCTAG_STATUS_PENDING:   # weiterhin Fehler: freigeben, später erneut
                    lib.destroy(e.retry_h)
                    e.retry_h, e.error = None, self._text(st)
                    self.errors[e.name] = e.error

    def read(self):
        """Ein Messzyklus: alle Tags zugleich lesen -> Liste der Werte (NaN = nicht lesbar)."""
        lib = self.lib
        if any(e.handle is None for e in self.entries):
            self._retry_failed()
        out = [math.nan] * len(self.vars)
        active = [e for e in self.entries if e.handle is not None]
        for e in active:
            rc = lib.read(e.handle, 0)                                  # 0 = asynchron anstoßen
            e.error = "" if rc in (PLCTAG_STATUS_OK, PLCTAG_STATUS_PENDING) else lib.decode(rc)
        self._wait(active)
        n_conn_err = 0
        for e in active:
            st = lib.status(e.handle)
            if st != PLCTAG_STATUS_OK:
                e.error = self._text(st)
                self.errors[e.name] = e.error
                if st in CONNECTION_ERRORS or st == PLCTAG_STATUS_PENDING:
                    n_conn_err += 1
                continue
            self.errors.pop(e.name, None)
            for pos, v in e.items:
                if e.bit:
                    out[pos] = lib.get_bit(e.handle, 0)
                elif v.dtype == "BOOL":
                    out[pos] = float(lib.get(e.handle, "BOOL", 0) != 0)
                else:
                    out[pos] = lib.get(e.handle, v.dtype, v.block_idx * e.esize if v.block else 0)
        if active and n_conn_err == len(active):
            raise ConnectionError(next(iter(self.errors.values()), tr("keine Antwort")))
        return out

    # ------------------------------------------------------------------ Schreiben (Steuertabelle, IO-Check)
    def write(self, address, dtype, value):
        """Einen Tag schreiben, z. B. ``Sollwert``, ``Program:Main.Hand``, ``Local:2:O.Data`` oder ein Bit
        ``Local:2:O.Data.3`` (Bit-Tag: libplctag schreibt es mit dem CIP-Dienst Read-Modify-Write, die übrigen Bits
        bleiben unberührt). Eigener Tag je Schreibvorgang (anlegen, lesen, ändern, schreiben, freigeben)."""
        lib = self.lib or get_lib()
        name, dtype = (address or "").strip(), (dtype or "").upper()
        if dtype != "BOOL" and dtype not in SETTERS:
            raise ValueError(tr("Typ {0} wird nicht unterstützt").format(dtype))
        if not check_tag_name(name):
            raise ValueError(tr("Ungültiger Tag-Name „{0}“").format(name))

        def check(rc, what):
            if rc in (PLCTAG_STATUS_OK, None):
                return
            text = tr("{0} {1}: {2}").format(what, name, lib.decode(rc))
            raise ConnectionError(text) if rc in CONNECTION_ERRORS else RuntimeError(text)
        h = lib.create(tag_attrs(self.plc, name, 1), self.timeout_ms)
        if h < 0:
            check(h, tr("Anlegen von"))
        try:
            check(lib.read(h, self.timeout_ms), tr("Lesen von"))
            if dtype == "BOOL":
                check(lib.set_bit(h, 0, value), tr("Schreiben von"))
            else:
                check(lib.set(h, dtype, 0, value), tr("Schreiben von"))
            check(lib.write(h, self.timeout_ms), tr("Schreiben von"))
        finally:
            lib.destroy(h)

    def close(self):
        """Alle Tags freigeben (die Verbindung schließt libplctag, sobald kein Tag sie mehr benutzt)."""
        if self.lib is None:
            return
        for e in self.entries:
            for attr in ("handle", "retry_h"):
                h = getattr(e, attr)
                if h is not None:
                    try:
                        self.lib.destroy(h)
                    except Exception:
                        pass
                    setattr(e, attr, None)
        for ring in self.rings:
            for attr in ("h_cnt", "h_data"):
                h = getattr(ring, attr, None)
                if h is not None:
                    try:
                        self.lib.destroy(h)
                    except Exception:
                        pass
                    setattr(ring, attr, None)


# ---------------------------------------------------------------------------------------
# Ersatz-Bibliothek für Tests (ohne Steuerung)
# ---------------------------------------------------------------------------------------
class FakeLib:
    """Verhält sich wie PlcTagLib, liefert aber simulierte Werte (Sinus, Rampen, Bits).

    ``missing``: Tag-Namen, die es "nicht gibt"; ``offline=True``: Steuerung nicht erreichbar."""

    def __init__(self, missing=(), offline=False):
        """Simulierte Bibliothek; ``missing`` = Tags, die es nicht gibt, ``offline`` = Steuerung nicht erreichbar."""
        self.missing, self.offline = set(missing), offline
        self.tags, self.next = {}, 1
        self.t0 = time.time()
        self.version = "fake"

    def create(self, attrs, timeout_ms):
        """Tag „anlegen“: Attribute merken, fortlaufende Handle-Nummer."""
        a = dict(p.split("=", 1) for p in attrs.split("&"))
        h, self.next = self.next, self.next + 1
        self.tags[h] = a
        return h

    def destroy(self, h):
        """Tag freigeben."""
        self.tags.pop(h, None)
        return 0

    def read(self, h, timeout_ms=0):
        """Lesen gelingt immer sofort (Werte entstehen in ``get``)."""
        return PLCTAG_STATUS_OK

    def status(self, h):
        """Zeitüberschreitung im Offline-Fall, „nicht gefunden“ für fehlende Tags, sonst OK."""
        if self.offline:
            return PLCTAG_ERR_TIMEOUT
        if self.tags[h]["name"].split("[")[0] in self.missing or self.tags[h]["name"] in self.missing:
            return -19
        return PLCTAG_STATUS_OK

    def abort(self, h):
        """Nichts abzubrechen."""
        return 0

    def decode(self, err):
        """Fehlertexte wie die echte Bibliothek."""
        return {-19: "PLCTAG_ERR_NOT_FOUND", -32: "PLCTAG_ERR_TIMEOUT"}.get(err, f"Fehler {err}")

    def elem_size(self, h, default):
        """Elementgröße wie vorgegeben."""
        return default

    def get(self, h, dtype, offset):
        """Simulierter Wert: BOOL wechselt jede Sekunde, REAL als Sinus, Ganzzahlen als Rampe."""
        t = time.time() - self.t0
        k = (hash(self.tags[h]["name"]) % 7) + offset
        if dtype == "BOOL":
            return float(int(t + k) % 2)
        if dtype in ("REAL", "LREAL"):
            return 50 + 40 * math.sin(t / 3 + k)
        return float(int(t * 10 + k) % 1000)

    def get_bit(self, h, bit):
        """Simuliertes Bit (wechselt jede Sekunde)."""
        return float(int(time.time() - self.t0) % 2)
