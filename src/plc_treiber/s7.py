# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Treiber „s7“: Siemens S7-300/400/1200/1500 über S7-Kommunikation (PUT/GET) mit python-snap7.

Adressen in Siemens-Schreibweise (deutsch oder englisch), der Datentyp kommt aus der Spalte „Typ“:

    DB10.DBX4.2   DB10.DBB4   DB10.DBW4   DB10.DBD4      Datenbaustein (Bit, Byte, Wort, Doppelwort)
    DB10.4        DB10.4.2                               Kurzform: DB-Nummer, Byte[, Bit]
    M5.0  MB5  MW10  MD20                                Merker
    E0.1  EB0  EW64  /  I0.1  IB0  IW64                  Eingänge
    A1.0  AB1  AW2   /  Q1.0  QB1  QW2                   Ausgänge

S7-1200/1500: PUT/GET muss in der CPU erlaubt sein, gelesen werden nur nicht optimierte Datenbausteine. Für
optimierte Bausteine den Treiber „tia“ verwenden. Blöcke (Startadresse + Anzahl) werden mit EINER Anfrage gelesen;
Einzelvariablen desselben Bereichs bzw. DBs, die höchstens ``GAP_BYTES`` auseinanderliegen, ebenfalls (Gruppe). Schlägt
eine Gruppe fehl, obwohl die Verbindung steht (z. B. Lücke über das DB-Ende hinaus), wird sie in Einzelanfragen zerlegt.
Ringpuffer (zyklussynchrone Aufzeichnung, siehe ringbuffer.py): Adresse des Zählers im nicht optimierten DB, z. B.
``DB100.DBX0.0``; die Datensätze folgen ab Byte +4.
Der Auswahldialog übernimmt Variablen aus importierten DB-Quellen (TIA Portal/STEP 7), da die SPS über
S7-Kommunikation keine Namen liefert.
"""
import re
import struct

from plc_common import s7_address
from plc_i18n import tr
from plc_treiber.base import NAN, BrowseResult, Driver, Param, Reader
from plc_treiber.ringbuffer import HEADER_BYTES, RING_TYPES, RingSupport

# Datentyp -> (Größe in Bytes, struct-Format; Big Endian wie in der S7)
S7_TYPES = {
    "BOOL": (1, None), "BYTE": (1, ">B"), "USINT": (1, ">B"), "SINT": (1, ">b"), "CHAR": (1, ">B"),
    "WORD": (2, ">H"), "UINT": (2, ">H"), "INT": (2, ">h"),
    "DWORD": (4, ">I"), "UDINT": (4, ">I"), "DINT": (4, ">i"), "REAL": (4, ">f"), "TIME": (4, ">i"),
    "LWORD": (8, ">Q"), "ULINT": (8, ">Q"), "LINT": (8, ">q"), "LREAL": (8, ">d"),
}

# Schreibweisen: DB10.DBD4 / DB10.DBX0.1 (Siemens), DB10.4 bzw. DB10.0.1 (kurz), M5.0 / MW10 / EW64 / IW64 / AB3 / QB3
# (deutsch und englisch). Die Größe (B/W/D/L) ergibt sich beim Lesen aus dem Typ, nicht aus dem Buchstaben
# Bitnummer nur 0 … 7 (DB10.DBX0.8 wäre sonst stillschweigend immer 0)
_RE_DB = re.compile(r"^DB(\d+)\.DB([XBWDL]?)(\d+)(?:\.([0-7]))?$", re.I)
_RE_DB_SHORT = re.compile(r"^DB(\d+)\.(\d+)(?:\.([0-7]))?$", re.I)
_RE_AREA = re.compile(r"^([MEAIQ])([XBWDL]?)(\d+)(?:\.([0-7]))?$", re.I)
# Bereichsbuchstabe -> snap7-Bereich: Merker, Prozessabbild Eingänge (E/I), Ausgänge (A/Q), Datenbaustein
_AREA_KEY = {"M": "MK", "E": "PE", "I": "PE", "A": "PA", "Q": "PA", "DB": "DB"}


def parse(address: str):
    """'DB10.DBD4' -> (Bereich, DB, Byte, Bit, Bereichsbuchstabe). ValueError bei ungültiger Adresse."""
    a = (address or "").strip().replace(" ", "")
    m = _RE_DB.match(a)
    if m:
        return "DB", int(m.group(1)), int(m.group(3)), int(m.group(4) or 0), "DB"
    m = _RE_DB_SHORT.match(a)
    if m:
        return "DB", int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), "DB"
    m = _RE_AREA.match(a)
    if m:
        letter = m.group(1).upper()
        return _AREA_KEY[letter], 0, int(m.group(3)), int(m.group(4) or 0), letter
    raise ValueError(tr("Ungültige S7-Adresse „{0}“ (z. B. DB10.DBD4, M5.0, EW64)").format(address))


def parse_ring(address: str):
    """Adresse eines Ringpuffers (Zähler am Anfang, im Datenbaustein) -> (DB, Byte). ValueError sonst."""
    area, db, byte, _bit, _letter = parse(address)
    if area != "DB":
        raise ValueError(tr("Ringpuffer müssen in einem Datenbaustein liegen (z. B. DB100.DBX0.0)"))
    if byte % 2:
        raise ValueError(tr("Ringpuffer: Startadresse muss gerade sein (Wortgrenze)"))
    return db, byte


def fmt(letter, db, byte, bit, dtype) -> str:
    """Adresse in einheitlicher deutscher Schreibweise (z. B. DB10.DBD4, MW10, E0.1) aus ihren Teilen."""
    return s7_address("DB" if letter == "DB" else letter, db, byte, bit, dtype)


def _areas():
    """snap7-Konstanten der Speicherbereiche (Name je nach python-snap7-Version unterschiedlich)."""
    try:
        from snap7.type import Area as A
    except ImportError:
        try:
            from snap7.type import Areas as A
        except ImportError:
            from snap7.types import Areas as A
    return {"DB": A.DB, "MK": A.MK, "PE": A.PE, "PA": A.PA}


def _block_db_type():
    """snap7-Konstante für den Bausteintyp DB (Name je nach python-snap7-Version) oder None."""
    for mod, attr in (("snap7.type", "Block"), ("snap7.types", "Block"), ("snap7.type", "Blocks"), ("snap7.types", "Blocks")):
        try:
            m = __import__(mod, fromlist=[attr])
            return getattr(getattr(m, attr), "DB")
        except Exception:
            continue
    return None


def list_plc_dbs(client) -> dict:
    """{DB-Nummer: Größe in Bytes oder None} der Datenbausteine in der SPS (für den Abgleich im Auswahldialog)."""
    db_type = _block_db_type()
    if db_type is None:
        raise RuntimeError(tr("Die installierte python-snap7-Version unterstützt keine Bausteinliste."))
    result = {}
    # Höchstens 2000 DBs abfragen; die Größe (MC7Size) dient im Auswahldialog dem Abgleich mit der importierten Quelle
    for n in [int(x) for x in client.list_blocks_of_type(db_type, 2000)]:
        try:
            result[n] = int(client.get_block_info(db_type, n).MC7Size)
        except Exception:
            result[n] = None
    return result


# Einzelvariablen zusammenfassen: höchstens so viele ungenutzte Bytes zwischen zwei Variablen, Gruppe höchstens so groß
GAP_BYTES, MAX_GROUP_BYTES = 16, 512


class _Item:
    """Eine zu lesende Variable mit zerlegter Adresse: Position in der Ergebnisliste, Bereich, DB, Byte, Bit, Typ."""
    __slots__ = ("pos", "area", "db", "byte", "bit", "dtype", "address")


def _size(it):
    """Belegte Bytes einer Variable (BOOL: das Byte mit dem Bit)."""
    return S7_TYPES[it.dtype][0]


def _group(singles):
    """Einzelvariablen zu Leseanfragen zusammenfassen -> Einträge des Leseplans: ("single", it) oder
    ("group", Bereich, DB, Start, Bytes, [items]) für benachbarte Variablen desselben Bereichs bzw. DBs."""
    groups = []
    for it in sorted(singles, key=lambda i: (i.area, i.db, i.byte)):
        g = groups[-1] if groups else None
        end = it.byte + _size(it)
        if (g and (g[0], g[1]) == (it.area, it.db) and it.byte <= g[3] + GAP_BYTES
                and max(g[3], end) - g[2] <= MAX_GROUP_BYTES):
            g[3] = max(g[3], end)
            g[4].append(it)
        else:
            groups.append([it.area, it.db, it.byte, end, [it]])
    return [("single", g[4][0]) if len(g[4]) == 1 else ("group", g[0], g[1], g[2], g[3] - g[2], g[4])
            for g in groups]


class S7Reader(Reader, RingSupport):
    """Liest mit snap7: Blöcke mit einer Anfrage je Block, Einzelvariablen einzeln; Ringpuffer mit ``read_rings``."""

    def __init__(self, driver, plc, variables):
        """Leseplan aufstellen: Variablen eines Blocks werden zu EINER Anfrage über den ganzen Bytebereich
        zusammengefasst, alle übrigen einzeln gelesen. Ungültige Adressen stehen gleich in ``errors``.
        """
        super().__init__(driver, plc, variables)
        self.client = None
        self.plan = []           # [("block"|"group", area, db, start, nbytes, [items]) | ("single", item)]
        self.bad = {}            # pos -> Fehlertext (ungültige Adresse)
        ring_pos = self._setup_rings(self.vars)
        for ring in self.rings:
            try:
                ring.db, ring.byte = parse_ring(ring.address)
            except ValueError as e:
                ring.error = str(e)
        blocks, singles = {}, []
        for pos, v in enumerate(self.vars):
            if pos in ring_pos:
                continue
            it = _Item()
            it.pos, it.dtype, it.address = pos, v.dtype, v.address
            try:
                it.area, it.db, it.byte, it.bit, _letter = parse(v.address)
                if v.dtype not in S7_TYPES:
                    raise ValueError(tr("Typ {0} wird nicht unterstützt").format(v.dtype))
            except ValueError as e:
                self.bad[pos] = str(e)
                self.errors[v.address] = str(e)
                continue
            if v.block:
                blocks.setdefault((v.block, it.area, it.db), []).append(it)
            else:
                singles.append(it)
        self.plan = _group(singles)
        # Ein Block = eine Anfrage über den ganzen Bytebereich vom ersten bis hinter das letzte Element
        for (_name, area, db), items in blocks.items():
            start = min(i.byte for i in items)
            end = max(i.byte + _size(i) for i in items)
            self.plan.append(("block", area, db, start, end - start, items))

    def connect(self):
        """Mit Rack/Slot verbinden und einmal lesen (erst ein erfolgreicher Lesezyklus beweist die Verbindung) -> Anzahl
        lesbarer Variablen.
        """
        from snap7.client import Client
        self.close()
        self.areas = _areas()
        c = Client()
        try:
            c.connect(self.plc.ip, int(self.plc.rack), int(self.plc.slot))
        except Exception as e:
            raise ConnectionError(f"{self.plc.ip}: {e}") from None
        self.client = c
        self.read()                      # erst ein Lesezyklus beweist die Verbindung
        self.check_rings()
        return max(0, len(self.vars) - len(self.errors))

    @staticmethod
    def _decode(raw, it, base):
        """Wert einer Variable aus den gelesenen Bytes (``base`` = erstes gelesenes Byte): BOOL als Bit, sonst struct
        (Big Endian).
        """
        off = it.byte - base
        if it.dtype == "BOOL":
            return float((raw[off] >> it.bit) & 1)
        # S7 speichert Big Endian (höchstwertiges Byte zuerst) – daher die Formate mit „>“
        return float(struct.unpack_from(S7_TYPES[it.dtype][1], raw, off)[0])

    def _failed(self, exc, addr):
        """Fehler einer Anfrage: Verbindung weg -> Ausnahme, sonst Fehler dieser Adresse merken."""
        try:
            # snap7 meldet „Adresse gibt es nicht“ und „Verbindung weg“ beide als Ausnahme – erst die Nachfrage
            # unterscheidet
            alive = bool(self.client.get_connected())
        except Exception:
            alive = False
        if not alive:
            raise ConnectionError(str(exc))
        self.errors[addr] = str(exc)

    def read(self):
        """Ein Messzyklus nach dem Leseplan. Fehler einer Anfrage betreffen nur ihre Variablen – außer die Verbindung
        ist weg (siehe ``_failed``).
        """
        out = [NAN] * len(self.vars)
        c = self.client
        split = []
        for k, entry in enumerate(self.plan):
            if entry[0] in ("block", "group"):
                kind, area, db, start, nbytes, items = entry
                label = items[0].address
                try:
                    raw = bytes(c.read_area(self.areas[area], db, start, nbytes))
                except Exception as e:
                    if kind == "group":
                        self._failed(e, label)          # Verbindung weg -> Ausnahme; sonst einzeln lesen:
                        self.errors.pop(label, None)
                        split.append(k)
                        for it in items:
                            out[it.pos] = self._read_single(c, it)
                    else:
                        self._failed(e, label)
                    continue
                self.errors.pop(label, None)
                for it in items:
                    out[it.pos] = self._decode(raw, it, start)
            else:
                out[entry[1].pos] = self._read_single(c, entry[1])
        for k in reversed(split):                       # zerlegte Gruppen künftig als Einzelanfragen
            self.plan[k:k + 1] = [("single", it) for it in self.plan[k][5]]
        return out

    def _read_single(self, c, it):
        """Eine Variable mit eigener Anfrage lesen -> Wert oder NaN (Fehler in ``errors``)."""
        try:
            raw = bytes(c.read_area(self.areas[it.area], it.db, it.byte, _size(it)))
        except Exception as e:
            self._failed(e, it.address)
            return NAN
        self.errors.pop(it.address, None)
        return self._decode(raw, it, it.byte)

    # ------------------------------------------------------------------ Ringpuffer (siehe ringbuffer.py)
    def _ring_is_connection_error(self, exc):
        """Verbindung weg? (snap7 meldet Fehler einer Anfrage und Verbindungsabbrüche gleichartig)"""
        try:
            return not bool(self.client.get_connected())
        except Exception:
            return True

    def _ring_counter(self, ring):
        """Zähler (DINT) am Anfang des Puffers."""
        raw = bytes(self.client.read_area(self.areas["DB"], ring.db, ring.byte, HEADER_BYTES))
        return struct.unpack(">i", raw[:4])[0]

    def _ring_bytes(self, ring, slot, n):
        """``n`` Datensätze ab Platz ``slot`` (snap7 teilt große Bereiche selbst in mehrere Anfragen auf)."""
        rs = ring.record_size
        return bytes(self.client.read_area(self.areas["DB"], ring.db, ring.byte + HEADER_BYTES + slot * rs, n * rs))

    def close(self):
        """Verbindung trennen."""
        if self.client is not None:
            try:
                self.client.disconnect()
            except Exception:
                pass
            self.client = None

    can_write = True

    def write(self, address, dtype, value):
        """Wert schreiben: BOOL als einzelnes Bit (Bit-Zugriff, die übrigen Bits des Bytes bleiben unberührt), sonst
        die Bytes des Typs (Big Endian). Merker, Datenbausteine, Ein- und Ausgänge (Prozessabbild)."""
        if self.client is None:
            raise ConnectionError(tr("Nicht verbunden"))
        if not hasattr(self, "areas"):
            self.areas = _areas()
        area, db, byte, bit, _letter = parse(address)
        dtype = (dtype or "").upper()
        if dtype not in S7_TYPES:
            raise ValueError(tr("Typ {0} wird nicht unterstützt").format(dtype))
        try:
            if dtype == "BOOL":
                try:
                    from snap7.type import WordLen
                except ImportError:
                    raise RuntimeError(tr("Bits schreiben braucht python-snap7 ab Version 3.")) from None
                self.client.write_area(self.areas[area], db, byte * 8 + bit, bytearray([1 if value else 0]),
                                       WordLen.Bit)
            else:
                v = float(value) if dtype in ("REAL", "LREAL") else int(value)
                self.client.write_area(self.areas[area], db, byte, bytearray(struct.pack(S7_TYPES[dtype][1], v)))
        except (ValueError, RuntimeError, struct.error) as e:
            if isinstance(e, struct.error):
                raise ValueError(str(e)) from None
            raise
        except Exception as e:
            self._failed(e, address)               # Verbindung weg -> ConnectionError
            self.errors.pop(address, None)
            raise RuntimeError(tr("Schreiben von {0} fehlgeschlagen: {1}").format(address, e)) from None


class S7Driver(Driver):
    """Treiber „s7“ (siehe Modulbeschreibung)."""
    id = "s7"
    can_write = True
    name = tr("Siemens S7 (PUT/GET, snap7)")
    description = tr("S7-300/400/1200/1500 über S7-Kommunikation; absolute Adressen, nicht optimierte Bausteine")
    params = [
        Param("ip", tr("IP-Adresse"), "text", "192.168.0.1"),
        Param("rack", tr("Rack"), "int", 0, minimum=0, maximum=7),
        Param("slot", tr("Slot"), "int", 1, minimum=0, maximum=31,
              tip=tr("S7-300: 2, S7-400: laut Hardware, S7-1200/1500: 1 (bzw. 0)")),
    ]
    types = list(S7_TYPES)
    address_label = tr("Adresse")
    address_hint = tr("Siemens-Adresse, z. B. DB10.DBD4, DB10.DBX0.3, M5.0, MW10, EW64, A1.0")
    block_hint = tr("Startadresse, z. B. DB10.DBD0 (Elemente folgen lückenlos)")
    block_uses_index = False
    browse_label = tr("Aus DB-Quelle wählen…")
    library = "python-snap7"
    ring_types = list(RING_TYPES)
    ring_hint = tr("Adresse des Zählers am Anfang des Ringpuffers im nicht optimierten DB, z. B. DB100.DBX0.0")

    def summary(self, plc):
        """„IP, Rack r/Slot s“."""
        return f"{plc.params.get('ip', '')}, Rack {plc.params.get('rack', 0)}/Slot {plc.params.get('slot', 1)}"

    def check_address(self, address, dtype):
        """Adresse zerlegbar und Datentyp bekannt? -> Fehlertext oder ""."""
        try:
            parse(address)
        except ValueError as e:
            return str(e)
        if dtype not in S7_TYPES:
            return tr("Typ {0} wird nicht unterstützt").format(dtype)
        return ""

    def normalize_address(self, address, dtype):
        """Einheitliche Schreibweise (englische Bereichsbuchstaben und Kurzformen werden umgesetzt)."""
        try:
            area, db, byte, bit, letter = parse(address)
        except ValueError:
            return address.strip()
        return fmt(letter, db, byte, bit, dtype)

    def block_element_address(self, block, i):
        """Adresse des i-ten Elements: BOOL zählt Bits weiter (über Bytegrenzen), sonst um die Typgröße in Bytes."""
        try:
            area, db, byte, bit, letter = parse(block.address)
        except ValueError:
            return f"{block.address}+{i}"
        if block.dtype == "BOOL":
            pos = bit + i
            return fmt(letter, db, byte + pos // 8, pos % 8, "BOOL")
        return fmt(letter, db, byte + i * S7_TYPES.get(block.dtype, (4,))[0], 0, block.dtype)

    def check_ring(self, block):
        """Ringpuffer: Adresse im Datenbaustein, Größe und Datentyp."""
        try:
            parse_ring(block.address)
        except ValueError as e:
            return str(e)
        return super().check_ring(block)

    def check_block(self, block):
        """Startadresse gültig und Format für Blöcke erlaubt?"""
        if block.ring:
            return self.check_ring(block)
        try:
            parse(block.address)
        except ValueError as e:
            return str(e)
        return super().check_block(block)

    def check_library(self):
        """python-snap7 vorhanden? (ImportError sonst)"""
        import snap7  # noqa: F401
        return True

    def create_reader(self, plc, variables):
        """Leser für eine Steuerung (siehe S7Reader)."""
        return S7Reader(self, plc, variables)

    clock_support = True

    def read_clock(self, plc):
        """Uhr der CPU (S7-Funktion „Uhrzeit lesen“) -> datetime ohne Zeitzone (so wie in der CPU eingestellt)."""
        from snap7.client import Client
        c = Client()
        try:
            c.connect(plc.ip, int(plc.rack), int(plc.slot))
            return c.get_plc_datetime()
        finally:
            try:
                c.disconnect()
            except Exception:
                pass

    # ------------------------------------------------------------------ Auswahldialog
    def browse(self, parent, ctx):
        """Auswahldialog aus importierten DB-Quellen (S7 liefert über PUT/GET keine Namen); bereits vorhandene Adressen
        werden markiert. Die Liste der Quellen wird in den Treiberdaten der Konfiguration gespeichert.
        """
        from plc_treiber.s7_browser import SymbolBrowser
        from plc_treiber.s7_symbols import config_type
        existing = set()
        for a in ctx.existing:
            try:
                area, db, byte, bit, _l = parse(a)
            except ValueError:
                continue
            if area == "DB":
                existing.add((db, byte, bit))
                existing.add((db, byte, 0))
        sources = [e for e in str(ctx.store.get("symbolquellen", "")).split("|") if e]
        p = ctx.plc.params
        dlg = SymbolBrowser(parent, lambda: {"ip": p.get("ip"), "rack": int(p.get("rack", 0)),
                                             "slot": int(p.get("slot", 1))},
                            sources, existing, ctx.target_labels, ctx.default_target)
        dlg.exec()
        res = BrowseResult(target_index=dlg.target_index, store={"symbolquellen": "|".join(dlg.entries())})
        for n in dlg.result_nodes:
            ct = config_type(n.dtype) or "REAL"
            res.variables.append((n.path, s7_address("DB", n.db, n.byte, n.bit, ct), ct))
        res.blocks = list(dlg.result_blocks)          # Arrays im Blocklesemodus (Startadresse, Anzahl)
        return res


DRIVER = S7Driver()
