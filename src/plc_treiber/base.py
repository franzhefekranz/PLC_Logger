# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Schnittstelle der Steuerungstreiber (ohne Oberfläche).

Jeder Treiber beschreibt eine Steuerungsfamilie bzw. ein Protokoll: welche Verbindungsparameter es gibt, wie
Variablen adressiert werden, welche Datentypen lesbar sind, und er liefert den Leser (``Reader``), der im Lese-Thread
des Loggers zyklisch alle Variablen einer Steuerung liest. Optional bietet er einen Auswahldialog für Variablen aus
der Steuerung (``browse``).

Eigener Treiber (Kurzfassung, ausführlich in der Bedienungsanleitung, Kapitel „Treiber entwickeln“):

    from plc_treiber.base import Driver, Param, Reader

    class MeinReader(Reader):
        def connect(self):              # Verbindung aufbauen -> Anzahl lesbarer Variablen
            ...
        def read(self):                 # ein Messzyklus -> Liste von float (NaN = kein Wert)
            ...
        def close(self):
            ...

    class MeinTreiber(Driver):
        id = "mein"                      # eindeutiges Kürzel (steht in der Konfigurationsdatei)
        name = "Meine Steuerung"
        params = [Param("ip", "IP-Adresse", "text", "192.168.0.10")]
        types = ["BOOL", "INT", "REAL"]
        def create_reader(self, plc, variables):
            return MeinReader(self, plc, variables)

    DRIVER = MeinTreiber()

Die Datei kommt in den Ordner ``treiber`` im Datenordner des Programms (oder in das Paket ``plc_treiber``); sie wird
beim Start automatisch geladen und erscheint in der Auswahl „Treiber“ der Steuerungen.
"""
import math
from dataclasses import dataclass, field

from plc_i18n import tr

NAN = float("nan")

# Alle Datentypen, die der Logger kennt (ein Treiber unterstützt eine Auswahl davon). Die Größe in Bytes dient nur
# Anzeigen (z. B. Blockgröße); gelesen und dekodiert wird im Treiber.
TYPE_SIZES = {
    "BOOL": 1, "BYTE": 1, "WORD": 2, "DWORD": 4, "LWORD": 8,
    "SINT": 1, "INT": 2, "DINT": 4, "LINT": 8,
    "USINT": 1, "UINT": 2, "UDINT": 4, "ULINT": 8,
    "REAL": 4, "LREAL": 8,
    "TIME": 4, "LTIME": 8, "S5TIME": 2, "CHAR": 1, "WCHAR": 2,
}
FLOAT_TYPES = ("REAL", "LREAL")


@dataclass
class Param:
    """Ein Verbindungsparameter einer Steuerung (wird im Konfigurationsprogramm als Eingabefeld gezeigt).

    kind: "text" | "int" | "float" | "choice" | "password" | "bool". choices: [(Wert, Anzeigetext)] bei "choice".
    advanced: nur im Bereich „Erweitert“ des Einstellungsdialogs zeigen."""
    key: str
    label: str
    kind: str = "text"
    default: object = ""
    choices: list = field(default_factory=list)
    tip: str = ""
    minimum: float = 0
    maximum: float = 1_000_000
    advanced: bool = False
    suffix: str = ""

    def convert(self, value):
        """Wert aus der Konfiguration (Text oder Zahl) in den passenden Typ umwandeln; ungültig (auch NaN, unendlich)
        -> Vorgabe. Zahlen werden auf minimum … maximum begrenzt; Auswahlwerte auch als Text erkannt („1“ = 1)."""
        try:
            if self.kind in ("int", "float"):
                x = float(value)
                if not math.isfinite(x):
                    return self.default
                x = min(max(x, self.minimum), self.maximum)
                return int(x) if self.kind == "int" else float(x)
            if self.kind == "bool":
                return str(value).strip().lower() in ("1", "true", "ja", "yes", "on")
            if self.kind == "choice":
                for k, _label in self.choices:
                    if value == k or str(value) == str(k):
                        return k
                return self.default
            return "" if value is None else str(value)
        except (TypeError, ValueError, OverflowError):
            return self.default

    def to_text(self, value):
        """Wert für die Konfigurationsdatei als Text (Wahrheitswerte als 1/0)."""
        if self.kind == "bool":
            return "1" if value else "0"
        return str(value)


class Reader:
    """Liest die Variablen EINER Steuerung (ein Objekt je Lese-Thread; muss nicht thread-sicher sein).

    variables: Liste von Variablen (ohne berechnete) mit ``address``, ``dtype``, ``block``, ``block_idx``, ``name``.
    ``read()`` liefert die Werte in derselben Reihenfolge (float, NaN = nicht lesbar). Fehler einzelner Variablen
    stehen in ``errors`` ({Adresse: Text}) und stören die übrigen nicht. Ist die Verbindung gestört, lösen
    ``connect()``/``read()`` eine Ausnahme aus (z. B. ConnectionError); der Lese-Thread verbindet dann neu.
    Einmalige Hinweise (z. B. „Leseplan neu gebildet“) legt ein Treiber in ``notes`` ab; der Lese-Thread holt sie mit
    ``take_notes()`` ab und zeigt sie als Meldung."""

    def __init__(self, driver, plc, variables):
        """Leser für die Steuerung ``plc`` und ihre Variablen anlegen (noch ohne Verbindung). ``errors`` sammelt Fehler
        einzelner Variablen, ``notes`` einmalige Hinweise.
        """
        self.driver, self.plc, self.vars = driver, plc, list(variables)
        self.errors = {}
        self.notes = []

    def take_notes(self):
        """Gesammelte Hinweise abholen (und löschen)."""
        notes, self.notes = getattr(self, "notes", []), []
        return notes

    def connect(self) -> int:
        """Verbindung aufbauen und prüfen. Rückgabe: Anzahl der lesbaren Variablen."""
        raise NotImplementedError

    def read(self) -> list:
        """Ein Messzyklus: alle Variablen lesen -> Liste von float in der Reihenfolge von ``self.vars`` (NaN = nicht
        lesbar). Bei gestörter Verbindung eine Ausnahme auslösen.
        """
        raise NotImplementedError

    def close(self):
        """Verbindung schließen (darf mehrfach und ohne Verbindung aufgerufen werden)."""
        pass

    # Schreiben (Steuertabelle, IO-Check „Ausgänge setzen“): nur Treiber mit can_write = True
    can_write = False

    def write(self, address, dtype, value):
        """Einen Wert in die verbundene Steuerung schreiben (``value``: Zahl bzw. 0/1, siehe ``parse_write_value``).
        Fehler als Ausnahme mit verständlichem Text."""
        raise NotImplementedError(tr("Der Treiber kann nicht schreiben."))


INT_RANGES = {"BYTE": (0, 255), "USINT": (0, 255), "CHAR": (0, 255), "SINT": (-128, 127),
              "WORD": (0, 65535), "UINT": (0, 65535), "INT": (-32768, 32767),
              "DWORD": (0, 2**32 - 1), "UDINT": (0, 2**32 - 1), "DINT": (-2**31, 2**31 - 1), "TIME": (-2**31, 2**31 - 1),
              "LWORD": (0, 2**64 - 1), "ULINT": (0, 2**64 - 1), "LINT": (-2**63, 2**63 - 1)}


def parse_write_value(text, dtype):
    """Eingegebenen Steuerwert prüfen und umwandeln -> int/float (BOOL: 0/1). Ganzzahlen auch als 16#FF, 0xFF, 2#1010;
    Kommazahlen mit Punkt oder Komma. ValueError mit verständlichem Text bei falscher Eingabe oder außerhalb des
    Wertebereichs des Typs."""
    t = str(text).strip()
    dtype = (dtype or "").upper()
    if not t:
        raise ValueError(tr("Kein Steuerwert eingetragen."))
    if dtype == "BOOL":
        low = t.lower()
        if low in ("1", "true", "wahr", "ein", "an", "on"):
            return 1
        if low in ("0", "false", "falsch", "aus", "off"):
            return 0
        raise ValueError(tr("BOOL: 0 oder 1 (bzw. TRUE/FALSE) eintragen."))
    if dtype in ("REAL", "LREAL"):
        try:
            v = float(t.replace(",", "."))
        except ValueError:
            raise ValueError(tr("„{0}“ ist keine Zahl.").format(t)) from None
        if math.isnan(v) or (dtype == "REAL" and abs(v) > 3.4028234663852886e38):
            raise ValueError(tr("„{0}“ liegt außerhalb des Wertebereichs von {1}.").format(t, dtype))
        return v
    low = t.lower().replace("_", "")
    try:
        if low.startswith(("16#", "2#", "8#")):
            base, digits = low.split("#", 1)
            v = int(digits, int(base))
        elif low.startswith(("0x", "-0x")):
            v = int(low, 16)
        else:
            v = int(low)
    except ValueError:
        raise ValueError(tr("„{0}“ ist keine ganze Zahl (auch 16#FF oder 2#1010).").format(t)) from None
    lo, hi = INT_RANGES.get(dtype, (-2**63, 2**64 - 1))
    if not lo <= v <= hi:
        raise ValueError(tr("{0}: Wert {1} liegt außerhalb von {2} … {3}.").format(dtype, v, lo, hi))
    return v


def close_quietly(reader):
    """Leser schließen; ein Fehler dabei (z. B. Socket schon weg) verdeckt nie das eigentliche Ergebnis bzw. den
    eigentlichen Fehler und beendet keinen Lese-Thread."""
    try:
        reader.close()
    except Exception:
        pass


class Driver:
    """Basisklasse aller Treiber. Unterklassen überschreiben die Attribute und mindestens ``create_reader``."""
    id = "basis"
    name = "Treiber"
    description = ""
    params = []                 # Liste von Param
    types = ["BOOL", "INT", "DINT", "REAL"]
    block_types = None          # Formate für Blöcke (None = wie types)
    default_type = "REAL"
    can_write = False           # Leser kann Werte schreiben (Steuertabelle, IO-Check „Ausgänge setzen“)
    address_label = "Adresse"   # Spaltenüberschrift für die Adresse (z. B. "Tag-Name")
    address_hint = ""           # Tooltip/Platzhalter für die Adresse einer Variable
    block_hint = ""             # Tooltip für die Startadresse eines Blocks
    block_uses_index = False    # True: Block = Array-Name + erster Index (sonst: Startadresse + Elementgröße)
    browse_label = ""           # Text des Knopfs „Aus Steuerung wählen …“ (leer = kein Auswahldialog)
    ring_types = None           # Datentypen der Werte im Ringpuffer (None = Treiber kann keine Ringpuffer lesen)
    ring_hint = ""              # Tooltip für die Adresse eines Ringpuffers
    library = ""                # benötigte Bibliothek (für Hinweise, z. B. "python-snap7")

    # ------------------------------------------------------------------ Parameter
    def default_params(self) -> dict:
        """Vorgabewerte aller Parameter (für eine neue Steuerung)."""
        return {p.key: p.default for p in self.params}

    def normalize_params(self, raw: dict) -> dict:
        """Parameter aus der Datei (Text) -> vollständiges Dict mit passenden Typen und Vorgaben."""
        out = self.default_params()
        for p in self.params:
            if p.key in raw and raw[p.key] is not None:
                out[p.key] = p.convert(raw[p.key])
        return out

    def summary(self, plc) -> str:
        """Kurzbeschreibung der Verbindung für Tabellen und Meldungen, z. B. "192.168.0.1, Rack 0/Slot 1"."""
        return str(plc.params.get("ip", "")) or self.name

    def check_params(self, params: dict) -> str:
        """Fehlertext für ungültige Parameter oder ""."""
        if "ip" in params and not str(params.get("ip", "")).strip():
            return tr("IP-Adresse fehlt")
        return ""

    # ------------------------------------------------------------------ Adressen
    def check_address(self, address: str, dtype: str) -> str:
        """Fehlertext für eine ungültige Adresse (formale Prüfung) oder ""."""
        return "" if address.strip() else tr("Adresse fehlt")

    def normalize_address(self, address: str, dtype: str) -> str:
        """Adresse in einheitlicher Schreibweise (Standard: unverändert ohne Leerzeichen am Rand)."""
        return address.strip()

    def block_element_address(self, block, i: int) -> str:
        """Adresse des i-ten Elements eines Blocks."""
        if self.block_uses_index:
            return f"{block.address}[{block.start + i}]"
        return f"{block.address}+{i}"

    def check_block(self, block) -> str:
        """Fehlertext für einen ungültigen Block oder "" (Ringpuffer: siehe ``check_ring``)."""
        if getattr(block, "ring", 0):
            return self.check_ring(block)
        if not block.address.strip():
            return tr("Startadresse fehlt")
        if block.dtype not in (self.block_types or self.types):
            return tr("Format {0} wird für Blöcke nicht unterstützt").format(block.dtype)
        return ""

    def check_ring(self, block) -> str:
        """Fehlertext für einen ungültigen Ringpuffer oder "" (Treiber mit Ringpuffern prüfen zusätzlich die Adresse)."""
        if not self.ring_types:
            return tr("Der Treiber {0} kann keine Ringpuffer lesen (nur s7, tia, clx).").format(self.name)
        if not block.address.strip():
            return tr("Adresse des Ringpuffers fehlt")
        from plc_treiber.ringbuffer import check_ring_block
        return check_ring_block(block, self.ring_types)

    def type_size(self, dtype: str) -> int:
        """Größe eines Datentyps in Bytes (nur für Anzeigen)."""
        return TYPE_SIZES.get(dtype, 4)

    # ------------------------------------------------------------------ Lesen
    def check_library(self):
        """Prüft, ob die benötigte Bibliothek vorhanden ist (löst sonst ImportError/OSError mit Hinweis aus)."""
        return True

    def create_reader(self, plc, variables) -> Reader:
        """Leser für die Steuerung ``plc`` und die Variablen ``variables`` anlegen – muss jeder Treiber umsetzen."""
        raise NotImplementedError

    def read_once(self, plc, variables):
        """Variablen einmal lesen (Verbindungstest). Rückgabe: (Werte, Fehler je Adresse).

        Löst eine Ausnahme aus, wenn die Steuerung nicht erreichbar ist."""
        r = self.create_reader(plc, variables)
        try:
            r.connect()
            values = r.read()
            return values, dict(r.errors)
        finally:
            close_quietly(r)

    # Uhrzeit der Steuerung lesen (Netzwerk-Panel: Uhr des Rechners nach der Steuerung stellen). Treiber, die das
    # können, setzen clock_support = True und liefern einen datetime: zeitzonenbehaftet, wenn die Steuerung die Zeitzone
    # kennt (z. B. UTC), sonst ohne Zeitzone (Ortszeit der Steuerung).
    clock_support = False

    def read_clock(self, plc):
        """Uhrzeit der Steuerung -> datetime. Löst eine Ausnahme aus, wenn sie nicht lesbar ist."""
        raise NotImplementedError(tr("Der Treiber {0} kann die Uhrzeit der Steuerung nicht lesen.").format(self.name))

    def read_ring_once(self, plc, variables):
        """Ringpuffer einmal abholen (Test im Blockeditor). Rückgabe: ([(Positionen, Zeit, Werte)], Fehler, Zähler je
        Ringpuffer {Name: Zählerstand}). Löst eine Ausnahme aus, wenn die Steuerung nicht erreichbar ist."""
        r = self.create_reader(plc, variables)
        try:
            r.connect()
            rows = r.read_rings()
            counters = {}
            for ring in getattr(r, "rings", []):
                try:
                    counters[ring.name] = r._ring_counter(ring)
                except Exception:
                    pass
            return rows, dict(r.errors), counters
        finally:
            close_quietly(r)

    # ------------------------------------------------------------------ Auswahldialog (optional, mit Qt)
    def browse(self, parent, ctx):
        """Variablen aus der Steuerung auswählen. ctx: BrowseContext. Rückgabe: BrowseResult oder None."""
        return None


@dataclass
class BrowseContext:
    """Angaben für den Auswahldialog eines Treibers."""
    plc: object                         # Steuerung (Plc)
    existing: set                       # bereits vorhandene Adressen (normalisiert) dieser Steuerung
    target_labels: list                 # Texte "Diagramm › Y-Achse"
    default_target: int = 0
    store: dict = field(default_factory=dict)   # treibereigene, in der Konfiguration gespeicherte Werte


@dataclass
class BrowseResult:
    """Ergebnis eines Auswahldialogs."""
    variables: list = field(default_factory=list)   # [(Namensvorschlag, Adresse, Typ)]
    blocks: list = field(default_factory=list)      # [(Namensvorschlag, Startadresse/Array, erster Index, Anzahl, Typ)]
    target_index: int = 0
    store: dict = field(default_factory=dict)       # geänderte treibereigene Werte


def to_number(value) -> float:
    """Gelesenen Wert in float umwandeln (bool -> 0/1; nicht darstellbar -> NaN)."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return NAN
