# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Lesen von Variablen aus S7-1200/S7-1500 (TIA Portal) über S7CommPlus mit der Bibliothek ``s7commplus``.

S7CommPlus ist das Protokoll, mit dem auch TIA Portal und Siemens-HMIs mit der Steuerung sprechen. Anders als das
klassische S7-Protokoll (PUT/GET, snap7) adressiert es Variablen **symbolisch**: Jede Variable hat in der Steuerung
eine feste Kennung (Bereich + LID-Pfad). Dadurch funktionieren auch Datenbausteine mit "Optimiertem Bausteinzugriff",
und PUT/GET muss nicht freigegeben werden.

Ablauf je Steuerung (Klasse ``TagReader``, ein Objekt je Lese-Thread)
--------------------------------------------------------------------
1. ``connect()``: Verbindung aufbauen (TLS automatisch/aus/an, optional Passwort der Zugriffsstufe).
2. Variablenkatalog: Namen -> Kennungen. Er stammt aus der zwischengespeicherten Variablenliste (siehe tia_taglist);
   fehlen Namen darin, wird die Liste einmal neu aus der Steuerung gelesen (``browse``, dauert einige Sekunden).
3. ``read()``: alle Variablen mit möglichst wenigen Anfragen lesen (GetMultiVariables, je Anfrage höchstens
   ``Plc.tags_je_anfrage`` Variablen) und nach dem von der Steuerung gemeldeten Datentyp dekodieren.

Fehler einzelner Variablen (z. B. nach einer Programmänderung gelöschte Variable) stehen in ``errors`` und stören die
übrigen nicht: lehnt die Steuerung eine Sammelanfrage ab, wird einmal einzeln nachgelesen; nicht lesbare Variablen
bleiben danach aus den Sammelanfragen heraus und werden nur alle ``RETRY_BAD_S`` Sekunden einzeln probiert. Nach jeder
Neuverbindung darf die Variablenliste wieder einmal neu gelesen werden, falls Namen fehlen (z. B. Programm geändert). Ist die Verbindung gestört, löst ``read()`` ConnectionError aus; der Lese-Thread verbindet neu.

Blöcke (Ausschnitte eines Arrays) brauchen keine Sonderbehandlung: Ihre Elemente sind gewöhnliche Variablen, die mit
den übrigen in derselben Anfrage gelesen werden.

Ringpuffer (zyklussynchrone Aufzeichnung, siehe ringbuffer.py), beides ohne PUT/GET:

* **absolute Adresse** wie beim Treiber s7, z. B. ``DB100.DBX0.0``: Puffer in einem *nicht optimierten* Datenbaustein,
  byteweise gelesen (``db_read``) – wenige, große Anfragen.
* **symbolischer Name** des Puffers, z. B. ``PLC_Ringpuffer`` (globaler DB), ``Cycl_Rec_DB`` (Instanz-DB) oder
  ``Anlage_DB.Puffer`` (Struktur): auch in *optimierten* Bausteinen. Gelesen werden die Variablen ``<Name>.Zaehler``
  und je Datensatz ``<Name>.Daten[i].Seq``, ``.Zeit`` und ``.Werte[0..M-1]`` (2 + M Variablen je Datensatz, mit den
  übrigen Anfragen gebündelt). Die Untergrenzen der Arrays (0 oder 1) erkennt der Treiber selbst.
"""
import re
import contextlib
import datetime
import math
import struct
import threading
import time

from plc_treiber.tia_common import Plc
from plc_treiber.ringbuffer import HEADER_BYTES, RingSupport
from plc_i18n import tr

RETRY_BAD_S = 30.0                               # nicht lesbare Variablen so oft einzeln neu probieren
RING_CHUNK = 4000                                # höchstens so viele Bytes je db_read beim Abholen eines Ringpuffers
ABSOLUTE_RING = re.compile(r"^\s*DB\d+\.DB[XBWD]", re.IGNORECASE)   # absolute Adresse (sonst symbolischer Name)


def ring_is_symbolic(address: str) -> bool:
    """True, wenn die Adresse eines Ringpuffers ein symbolischer Name ist (nicht ``DB100.DBX0.0``)."""
    return not ABSOLUTE_RING.match(address or "")

# Werte, die als Zahl aufgezeichnet werden können: Wahrheitswerte, Ganz- und Gleitkommazahlen, Zeitdauern (in ms),
# einzelne Zeichen (Zeichencode). Alles andere (Texte, Datum …) wird NaN.


def to_number(value):
    """Von s7commplus dekodierten Wert in eine Zahl (float) umwandeln; nicht darstellbare Werte -> NaN."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime.timedelta):
        return value.total_seconds() * 1000.0
    if isinstance(value, str) and len(value) == 1:
        return float(ord(value))
    return math.nan


def _connect_args(plc: Plc):
    """Argumente für s7commplus.Client.connect aus den Einstellungen der Steuerung."""
    args = {"port": int(plc.port),
            "use_tls": {"auto": "auto", "an": True, "aus": False}.get(plc.tls, "auto"),
            "connection_type": plc.rolle or "hmi"}
    if plc.passwort:
        args["password"] = plc.passwort
    return args


_KEYLOG = threading.local()                      # je Thread: TLS-Schlüsseldatei beim Verbindungsaufbau weglassen?


def _install_keylog_switch():
    """TLS-Schlüsseldatei von s7commplus abschaltbar machen (je Thread über ``_KEYLOG.skip``).

    s7commplus lässt sich beim TLS-Aufbau die Sitzungsschlüssel in eine Datei schreiben (``keylog_filename``), weil es
    daraus das Geheimnis für die Anmeldung mit Passwort ableitet. Python übergibt dafür ein Datei-Handle an OpenSSL –
    unter Windows bricht OpenSSL dabei je nach Python-Build bzw. geladener OpenSSL-DLL mit „OPENSSL_Uplink: no
    OPENSSL_Applink“ ab und beendet das Programm (z. B. in lokal gebauten .exe-Dateien). Ohne Passwort wird das
    Geheimnis nicht gebraucht: Dann wird keine Datei geschrieben."""
    try:
        from s7commplus import connection as c
    except ImportError:
        return
    if getattr(c, "_plc_keylog_switch", False) or not hasattr(c, "_tls_key_log"):
        return
    orig_log, orig_derive = c._tls_key_log, getattr(c, "_derive_oms_secret", None)

    @contextlib.contextmanager
    def key_log(ctx):
        """Schlüsselprotokoll nur schreiben, wenn es nicht für diesen Thread abgeschaltet ist."""
        if getattr(_KEYLOG, "skip", False):
            yield ""
        else:
            with orig_log(ctx) as path:
                yield path

    def derive(ssl_object, path):
        """Wie das Original, aber abschaltbar je Thread."""
        if getattr(_KEYLOG, "skip", False) or orig_derive is None:
            return None
        return orig_derive(ssl_object, path)
    c._tls_key_log, c._derive_oms_secret = key_log, derive
    c._plc_keylog_switch = True


def connect_client(client, plc: Plc):
    """s7commplus-Client mit den Einstellungen der Steuerung verbinden (ohne Passwort ohne TLS-Schlüsseldatei)."""
    _install_keylog_switch()
    _KEYLOG.skip = not plc.passwort
    try:
        client.connect(plc.ip, **_connect_args(plc))
    finally:
        _KEYLOG.skip = False


def _is_connection_error(exc):
    """True für Fehler, nach denen die Verbindung neu aufgebaut werden muss."""
    try:
        from s7commplus.error import S7ConnectionError, S7ProtocolError, S7ReturnValueError, S7TimeoutError
        if isinstance(exc, S7ReturnValueError):
            return False                          # Steuerung hat geantwortet, nur die Anfrage abgelehnt
        if isinstance(exc, (S7ConnectionError, S7TimeoutError, S7ProtocolError)):
            return True
    except ImportError:
        pass
    return isinstance(exc, (OSError, ConnectionError, TimeoutError))


class TagReader(RingSupport):
    """Liest die Variablen EINER Steuerung. Nicht thread-sicher: jeder Lese-Thread hat seinen eigenen Reader.

    variables: Liste von Variable (ohne berechnete); ``read()`` liefert die Werte in derselben Reihenfolge,
    nicht lesbare Werte sind NaN. ``client_factory`` (Tests) erzeugt statt s7commplus.Client ein Ersatzobjekt;
    ``catalog_items`` (Tests) ersetzt die Variablenliste."""

    def __init__(self, plc: Plc, variables, client_factory=None, catalog_items=None):
        """Reader anlegen (noch ohne Verbindung); die Kennungen werden erst in ``connect`` aufgelöst."""
        self.plc, self.vars = plc, list(variables)
        self.client_factory = client_factory
        self.catalog_items = catalog_items
        self.client = None
        self.tags = [None] * len(self.vars)      # aufgelöste Kennungen (SymbolicTag) je Variable
        self.errors = {}                         # Variablenname (Tag) -> Fehlertext
        self.catalog_refreshed = False           # Variablenliste seit dem Verbinden schon neu gelesen?
        self.bad = set()                         # Indizes nicht lesbarer Variablen (außerhalb der Sammelanfragen)
        self._retry_bad = 0.0                    # nächster Einzelversuch für ``bad`` (time.monotonic)
        self.ring_pos = self._setup_rings(self.vars)  # Elemente von Ringpuffern (werden nicht symbolisch gelesen)
        from plc_treiber.s7 import parse_ring
        from plc_treiber.tia_common import check_tag_name
        for ring in self.rings:
            ring.symbolic = ring_is_symbolic(ring.address)
            if ring.symbolic:
                ring.base = ring.address.strip()
                if not check_tag_name(ring.base) or ring.base.endswith("]"):
                    ring.error = tr("Ungültiger Variablenname „{0}“").format(ring.address)
                continue
            try:
                ring.db, ring.byte = parse_ring(ring.address)
            except ValueError as e:
                ring.error = str(e)

    # ------------------------------------------------------------------ Verbindung
    def _new_client(self):
        """s7commplus-Client erzeugen (in Tests das Ersatzobjekt aus ``client_factory``)."""
        if self.client_factory:
            return self.client_factory()
        from s7commplus import Client             # erst hier importieren: Demo und Tests brauchen s7commplus nicht
        return Client()

    def connect(self):
        """Verbinden, Variablen auflösen und einmal lesen. Rückgabe: Anzahl der lesbaren Variablen.

        Löst ConnectionError aus, wenn die Steuerung nicht erreichbar ist oder die Anmeldung scheitert."""
        self.close()
        client = self._new_client()
        try:
            connect_client(client, self.plc)
        except Exception as e:
            raise ConnectionError(f"{self.plc.ip}: {e}") from None
        self.client = client
        self.errors, self.bad = {}, set()
        # nach einer Neuverbindung (z. B. Programm geladen) die Variablenliste wieder einmal neu lesen dürfen
        self.catalog_refreshed = False
        if len(self.ring_pos) < len(self.vars) or any(getattr(r, "symbolic", False) for r in self.rings):
            self._resolve()
        n_ok = sum(1 for t in self.tags if t is not None)
        if n_ok:
            self.read()                           # erst ein erfolgreicher Lesezyklus beweist die Verbindung
        n_ring = 0
        if self.rings:
            self.check_rings()                    # Zähler einmal lesen (prüft auch die Verbindung)
            n_ring = sum(len(r.positions) for r in self.rings if r.label not in self.errors)
        return n_ring + n_ok - sum(1 for i, t in enumerate(self.tags)
                                   if t is not None and self.vars[i].tag in self.errors)

    def _catalog(self, refresh=False):
        """Variablenkatalog (s7commplus.SymbolCatalog): aus dem Zwischenspeicher oder neu aus der Steuerung."""
        from s7commplus import SymbolCatalog
        from plc_treiber import tia_taglist
        items = self.catalog_items
        if items is None and not refresh:
            items = tia_taglist.load_cache_items(self.plc)
        if items is None or refresh:
            if self.catalog_items is not None:
                items = self.catalog_items
            else:
                items = self.client.browse()
                tia_taglist.save_cache_items(self.plc, items)
            self.catalog_refreshed = True
        # Doppelte Namen (sollte nicht vorkommen) überspringen statt abzubrechen.
        seen, unique = set(), []
        for it in items:
            if it.get("name") not in seen:
                seen.add(it.get("name"))
                unique.append(it)
        tags = []
        from s7commplus import SymbolicTag
        for it in unique:
            try:
                tags.append(SymbolicTag.from_browse(it))
            except ValueError:
                continue                          # Einträge ohne lesbare Kennung (z. B. unbekannter Typ)
        return SymbolCatalog(tags)

    def _resolve(self):
        """Namen der Variablen (und symbolischer Ringpuffer) in Kennungen übersetzen; fehlen Namen, die Liste einmal
        neu aus der Steuerung lesen."""
        catalog = self._catalog()
        missing = self._apply(catalog)
        ring_missing = self._apply_rings(catalog)
        if (missing or ring_missing) and not self.catalog_refreshed:
            catalog = self._catalog(refresh=True)
            missing = self._apply(catalog)
            self._apply_rings(catalog)
        for i in missing:
            self.errors[self.vars[i].tag] = tr("Variable in der Steuerung nicht gefunden")

    def _apply_rings(self, catalog):
        """Symbolische Ringpuffer im Katalog nachschlagen: Zähler und für jeden Platz Seq, Zeit, Werte -> True, wenn
        bei einem Puffer etwas fehlt (der Fehler steht dann in ``ring.error``)."""
        failed = False
        for ring in self.rings:
            if not getattr(ring, "symbolic", False) or (ring.error and not getattr(ring, "resolve_error", False)):
                continue
            ring.error, ring.resolve_error = "", False
            try:
                ring.tags = self._ring_tags(catalog, ring)
            except KeyError as e:
                ring.error, ring.resolve_error, ring.tags = str(e.args[0] if e.args else e), True, None
                failed = True
        return failed

    @staticmethod
    def _ring_tags(catalog, ring):
        """Kennungen eines symbolischen Puffers -> {"zaehler": Tag, "slots": [[Seq, Zeit, Wert0 …] je Platz]}.

        KeyError mit verständlichem Text, wenn eine Variable fehlt oder der Puffer kleiner ist als eingestellt."""
        b = ring.base

        def get(name):
            """Variable des Ringpuffers im Katalog suchen oder None."""
            try:
                return catalog.resolve(name)
            except KeyError:
                return None

        def need(name):
            """Variable des Ringpuffers, die es geben muss (sonst KeyError mit Hinweis auf den erwarteten Aufbau)."""
            tag = get(name)
            if tag is None:
                raise KeyError(tr("Ringpuffer {0}: Variable „{1}“ nicht gefunden (Aufbau: Zaehler, "
                                  "Daten[0..N-1] mit Seq, Zeit und Werte[0..M-1])").format(ring.name, name))
            return tag
        counter = need(f"{b}.Zaehler")
        lo = 0 if get(f"{b}.Daten[0].Seq") is not None else 1          # Array[0..N-1] oder Array[1..N]
        need(f"{b}.Daten[{lo}].Seq")
        wlo = 0 if get(f"{b}.Daten[{lo}].Werte[0]") is not None else 1
        last = f"{b}.Daten[{lo + ring.records - 1}].Seq"
        if get(last) is None:
            raise KeyError(tr("Ringpuffer {0}: „{1}“ fehlt – hat der Puffer in der Steuerung weniger als {2} "
                              "Datensätze?").format(ring.name, last, ring.records))
        if get(f"{b}.Daten[{lo}].Werte[{wlo + ring.count - 1}]") is None:
            raise KeyError(tr("Ringpuffer {0}: „Werte“ hat in der Steuerung weniger als {1} Elemente").format(
                ring.name, ring.count))
        slots = []
        for k in range(ring.records):
            d = f"{b}.Daten[{lo + k}]"
            slots.append([need(d + ".Seq"), need(d + ".Zeit")]
                         + [need(f"{d}.Werte[{wlo + j}]") for j in range(ring.count)])
        return {"zaehler": counter, "slots": slots}

    def _apply(self, catalog):
        """Jede Variable im Katalog nachschlagen und die Kennung merken -> Indizes der nicht gefundenen Variablen."""
        missing = []
        for i, v in enumerate(self.vars):
            if i in self.ring_pos:
                continue
            try:
                self.tags[i] = catalog.resolve(v.tag)
            except KeyError:
                self.tags[i] = None
                missing.append(i)
        return missing

    # ------------------------------------------------------------------ Lesen
    def read(self):
        """Ein Messzyklus -> Liste der Werte (NaN = nicht lesbar)."""
        out = [math.nan] * len(self.vars)
        idx = [i for i, t in enumerate(self.tags) if t is not None and i not in self.bad]
        size = max(1, int(self.plc.tags_je_anfrage))
        for k in range(0, len(idx), size):
            part = idx[k:k + size]
            try:
                raws = self._read_items(part)
            except Exception as e:
                if _is_connection_error(e):
                    raise ConnectionError(str(e)) from None
                # Die Steuerung hat nicht alle Variablen beantwortet: einzeln lesen, um die fehlerhafte zu finden;
                # sie bleibt danach aus den Sammelanfragen heraus (siehe ``bad``).
                raws = [self._read_single(i) for i in part]
                self.bad.update(i for i, raw in zip(part, raws) if raw is None)
                self._retry_bad = time.monotonic() + RETRY_BAD_S
            self._store(part, raws, out)
        if self.bad and time.monotonic() >= self._retry_bad:   # gesperrte Variablen gelegentlich einzeln probieren
            self._retry_bad = time.monotonic() + RETRY_BAD_S
            part = sorted(self.bad)
            raws = [self._read_single(i) for i in part]
            self.bad.difference_update(i for i, raw in zip(part, raws) if raw is not None)
            self._store(part, raws, out)
        return out

    def _read_single(self, i):
        """Eine Variable einzeln lesen -> Rohwert oder None (Fehler); Verbindung weg -> ConnectionError."""
        try:
            return self._read_items([i])[0]
        except Exception as e:
            if _is_connection_error(e):
                raise ConnectionError(str(e)) from None
            return None

    def _store(self, part, raws, out):
        """Rohwerte der Variablen ``part`` dekodieren und in ``out`` eintragen; None -> Fehler in ``errors``."""
        for i, raw in zip(part, raws):
            name = self.vars[i].tag
            if raw is None:
                self.errors[name] = tr("Lesefehler (Variable nicht lesbar oder geändert)")
                continue
            self.errors.pop(name, None)
            try:
                out[i] = to_number(self.tags[i].decode_value(raw))
            except Exception:
                out[i] = math.nan

    # ------------------------------------------------------------------ Ringpuffer (siehe ringbuffer.py)
    def _ring_is_connection_error(self, exc):
        """Verbindung neu aufbauen? (wie beim symbolischen Lesen)"""
        return _is_connection_error(exc)

    def _ring_counter(self, ring):
        """Zähler (DINT) am Anfang des Puffers."""
        if getattr(ring, "symbolic", False):
            tag = ring.tags["zaehler"]
            raw = self.client.read_symbolic_multi([(tag.access_area, list(tag.lids), 0)])[0]
            if raw is None:
                raise RuntimeError(tr("Ringpuffer {0}: Zähler nicht lesbar").format(ring.name))
            return int(to_number(tag.decode_value(raw)))
        return struct.unpack(">i", bytes(self.client.db_read(ring.db, ring.byte, HEADER_BYTES))[:4])[0]

    def _ring_fetch(self, ring, lo, hi):
        """Datensätze ``lo … hi`` lesen; symbolisch: alle Variablen der Plätze, gebündelt zu Anfragen mit höchstens
        ``tags_je_anfrage`` Variablen. Nicht lesbare Datensätze bekommen Seq -1 (zählen als verloren)."""
        if not getattr(ring, "symbolic", False):
            return super()._ring_fetch(ring, lo, hi)
        tags = []
        for seq in range(lo, hi + 1):
            tags.extend(ring.tags["slots"][seq % ring.records])
        raws = []
        size = max(1, int(self.plc.tags_je_anfrage))
        for k in range(0, len(tags), size):
            part = tags[k:k + size]
            raws.extend(self.client.read_symbolic_multi([(t.access_area, list(t.lids), 0) for t in part]))
        per = 2 + ring.count
        out = []
        for i in range(hi - lo + 1):
            chunk, raw = tags[i * per:(i + 1) * per], raws[i * per:(i + 1) * per]
            try:
                vals = [to_number(t.decode_value(r)) if r is not None else math.nan for t, r in zip(chunk, raw)]
                if math.isnan(vals[0]) or math.isnan(vals[1]):
                    raise ValueError
                out.append((int(vals[0]), int(vals[1]), vals[2:]))
            except (ValueError, TypeError):
                out.append((-1, 0, [math.nan] * ring.count))
        return out

    def _ring_bytes(self, ring, slot, n):
        """``n`` Datensätze ab Platz ``slot`` – in Stücken von höchstens ``RING_CHUNK`` Bytes (ganze Datensätze)."""
        rs = ring.record_size
        per = max(1, RING_CHUNK // rs)
        out = bytearray()
        for k in range(0, n, per):
            m = min(per, n - k)
            out += bytes(self.client.db_read(ring.db, ring.byte + HEADER_BYTES + (slot + k) * rs, m * rs))
        return bytes(out)

    # ------------------------------------------------------------------ Schreiben (Steuertabelle, IO-Check)
    def write(self, address, dtype, value):
        """Wert schreiben. Symbolischer Name (``Anlage_DB.Sollwert``, ``QArea.Lampe``, auch in optimierten
        Bausteinen): Kodierung nach dem Typ der Variable in der Steuerung. Absolute Adresse (``A4.0``, ``QW256``,
        ``MW10``, ``DB100.DBW4`` – Datenbausteine nur nicht optimiert): Bytes des angegebenen Typs; ein Bit wird per
        Lesen-Ändern-Schreiben seines Bytes gesetzt."""
        if self.client is None:
            raise ConnectionError(tr("Nicht verbunden"))
        from plc_treiber import s7
        try:
            parts = s7.parse(address)
        except ValueError:
            parts = None
        try:
            if parts:
                self._write_absolute(parts, (dtype or "").upper(), value)
            else:
                self._write_symbolic(address.strip(), (dtype or "").upper(), value)
        except (ValueError, TypeError, KeyError) as e:
            raise ValueError(tr("Schreiben von {0} fehlgeschlagen: {1}").format(address, e)) from None
        except Exception as e:
            if _is_connection_error(e):
                raise ConnectionError(str(e)) from None
            raise RuntimeError(tr("Schreiben von {0} fehlgeschlagen: {1}").format(address, e)) from None

    def _tag(self, name):
        """Kennung einer Variable: aus den gelesenen Variablen, sonst aus dem Katalog (fehlt sie, einmal neu lesen)."""
        for i, v in enumerate(self.vars):
            if v.tag == name and self.tags[i] is not None:
                return self.tags[i]
        try:
            return self._catalog().resolve(name)
        except KeyError:
            if self.catalog_refreshed:
                raise
        return self._catalog(refresh=True).resolve(name)

    def _write_symbolic(self, name, dtype, value):
        """Symbolisch schreiben (SetMultiVariables über die LID-Kette der Variable)."""
        tag = self._tag(name)
        if dtype == "BOOL" or "BOOL" in str(getattr(tag, "softdatatype", "")).upper():
            py = bool(value)
        elif dtype in ("REAL", "LREAL") or "REAL" in str(getattr(tag, "softdatatype", "")).upper():
            py = float(value)
        else:
            py = int(value)
        data = tag.encode_value(py)
        try:
            from s7commplus.catalog import _write_type      # Datentyp auf dem Draht (CHAR/STRING abweichend)
            wire = _write_type(tag)
        except ImportError:
            wire = tag.datatype
        if wire is None:
            raise ValueError(tr("Typ der Variable kann nicht geschrieben werden"))
        self.client.write_symbolic(tag.access_area, list(tag.lids), data, 0, datatype=wire)

    def _write_absolute(self, parts, dtype, value):
        """Absolut schreiben: Ein-/Ausgänge und Merker über den Bereich, Datenbausteine über db_write."""
        from s7commplus.protocol import DataType, Ids
        from plc_treiber.s7 import S7_TYPES
        area, db, byte, bit, _letter = parts
        if dtype not in S7_TYPES:
            raise ValueError(tr("Typ {0} wird nicht unterstützt").format(dtype))
        rid = {"PE": Ids.NATIVE_THE_I_AREA_RID, "PA": Ids.NATIVE_THE_Q_AREA_RID,
               "MK": Ids.NATIVE_THE_M_AREA_RID}.get(area)

        def read(n):
            return bytes(self.client.db_read(db, byte, n) if area == "DB" else self.client.read_area(rid, byte, n))

        def put(data, wire):
            if area == "DB":
                self.client.db_write(db, byte, data, wire)
            else:
                self.client.write_area(rid, byte, data, datatype=wire)
        if dtype == "BOOL":
            old = read(1)[0]
            new = (old | (1 << bit)) if value else (old & ~(1 << bit) & 0xFF)
            put(bytes([new]), DataType.BYTE)
            return
        v = float(value) if dtype in ("REAL", "LREAL") else int(value)
        try:
            data = struct.pack(S7_TYPES[dtype][1], v)
        except struct.error as e:
            raise ValueError(str(e)) from None
        wire = getattr(DataType, dtype, None) or {1: DataType.BYTE, 2: DataType.WORD, 4: DataType.DWORD,
                                                   8: DataType.LWORD}[len(data)]
        put(data, wire)

    def _read_items(self, indices):
        """Eine GetMultiVariables-Anfrage für die Variablen mit diesen Indizes -> Rohwerte (None = Fehler)."""
        items = [(self.tags[i].access_area, list(self.tags[i].lids), 0) for i in indices]
        return self.client.read_symbolic_multi(items)

    def close(self):
        """Verbindung trennen (Fehler beim Trennen werden ignoriert)."""
        if self.client is not None:
            try:
                self.client.disconnect()
            except Exception:
                pass
            self.client = None


def check_library():
    """Prüft, ob s7commplus installiert ist (Fehlermeldung sonst als ImportError)."""
    import s7commplus  # noqa: F401
    return True
