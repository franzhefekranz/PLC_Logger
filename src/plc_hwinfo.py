# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Hardware-Aufbau einer S7-300/400 und PROFINET-Teilnehmer im Netz (ohne Oberfläche).

**Aus der CPU** (python-snap7, Systemzustandslisten SZL – nur S7-300/400; S7-1200/1500 liefern sie über PUT/GET nicht):

* CPU: Baugruppe, Bestellnummer, Firmware, Name der Station (SZL 0x001C/0x0011)
* zentrale Baugruppenträger: alle Baugruppen je Rack (SZL 0x0D91, INDEX = Rack-Nummer)
* DP-Mastersysteme (ID 1–32) und PROFINET-IO-Systeme (ID 100–115): Soll- und Istzustand der Stationen
  (SZL 0x0094 projektiert, 0x0294 vorhanden, 0x0194 deaktiviert, 0x0694/0x0794 gestört bzw. Wartung; INDEX = System-ID)
  und die Baugruppen jeder projektierten Station (SZL 0x0D91; DP: INDEX = ID·256 + Station, PROFINET: Bit 15 = 1,
  Bit 11–14 = ID − 100, Bit 0–10 = Station)

Ein Datensatz der Baugruppenzustandsinformation (xy91) hat 16 Byte: adr1, adr2, logische Basisadresse, Soll-/Isttyp
(PROFINET), res, Zustand (Bit 0 gestört, 1 vorhanden, 2 nicht verfügbar, 3 deaktiviert, 4 Stationsausfall; Bit 8–15
Kennung B4 = Eingang, B5 = Ausgang) und Bereich/Breite. Die Stationslisten (xy94) haben 2 Byte INDEX und 2048 Bit
(``status_0`` = Sammelbit, ``status_n`` = Station n; Bit 0 eines Bytes zuerst).

**Im Netz** (PROFINET DCP, Bibliothek pnio-dcp): alle PROFINET-Geräte des eigenen Segments mit Gerätename, IP und MAC
– auch Geräte, deren Adresse nicht ins eigene Netz passt. Windows braucht dafür Npcap, Linux Administratorrechte
(Rohdaten-Socket).
"""
import struct
from dataclasses import dataclass, field

from plc_i18n import tr

DP_IDS = range(1, 33)
PN_IDS = range(100, 116)
MAX_RACKS = 22                       # S7-400: Racks 0–21, S7-300: 0–3


@dataclass
class Module:
    """Eine Baugruppe (ein Datensatz der SZL xy91)."""
    slot: int
    subslot: int = 0
    address: int = 0                # logische Basisadresse
    io: str = ""                     # "E" (Eingang), "A" (Ausgang) oder ""
    present: bool = True
    faulty: bool = False
    unavailable: bool = False
    deactivated: bool = False
    wrong_type: bool = False         # PROFINET: Isttyp ≠ Solltyp
    kind: str = ""                   # "CPU", "PS", "Rack" oder ""
    raw: bytes = b""

    @property
    def ok(self):
        """Baugruppe in Ordnung (vorhanden, nicht gestört, richtiger Typ)."""
        return self.present and not (self.faulty or self.unavailable or self.wrong_type)

    def status_text(self):
        """Zustand als kurzer Text."""
        if self.deactivated:
            return tr("deaktiviert")
        if self.unavailable or not self.present:
            return tr("nicht verfügbar")
        if self.wrong_type:
            return tr("falscher Typ")
        if self.faulty:
            return tr("gestört")
        return tr("OK")

    def address_text(self):
        """Adresse wie im Programm (z. B. „E 0“, „A 4“, „E 256“); CPU/Netzteil/Rack: ""."""
        if self.kind or not self.io:
            return ""
        return f"{self.io} {self.address}"


@dataclass
class Station:
    """Ein Baugruppenträger (zentral) oder eine Station eines DP-/PROFINET-Systems."""
    number: int
    configured: bool = True
    present: bool = True
    deactivated: bool = False
    disturbed: bool = False          # mindestens eine Baugruppe gestört bzw. Wartungsbedarf
    modules: list = field(default_factory=list)

    def status_text(self):
        """Zustand als kurzer Text."""
        if self.deactivated:
            return tr("deaktiviert")
        if not self.present:
            return tr("ausgefallen")
        if self.disturbed or any(not m.ok for m in self.modules if not m.deactivated):
            return tr("gestört")
        return tr("OK")

    @property
    def ok(self):
        """Station vorhanden und ohne Störung."""
        return self.present and not self.deactivated and self.status_text() == tr("OK")


@dataclass
class IoSystem:
    """Ein DP-Mastersystem oder PROFINET-IO-System."""
    sys_id: int
    stations: list = field(default_factory=list)

    @property
    def kind(self):
        """„PROFINET“ oder „PROFIBUS DP“."""
        return "PROFINET" if self.sys_id >= 100 else "PROFIBUS DP"

    def title(self):
        """Überschrift, z. B. „PROFINET-IO-System 100“."""
        return (tr("PROFINET-IO-System {0}") if self.sys_id >= 100 else tr("DP-Mastersystem {0}")).format(self.sys_id)


@dataclass
class HwInfo:
    """Ergebnis von ``read_hw``."""
    cpu: dict = field(default_factory=dict)          # module, order, version, station, serial
    racks: list = field(default_factory=list)        # Station (number = Rack)
    systems: list = field(default_factory=list)      # IoSystem
    notes: list = field(default_factory=list)        # Hinweise (z. B. nicht lesbare Listen)

    def failed(self):
        """[(System, Station)] aller ausgefallenen oder gestörten Stationen."""
        return [(s, st) for s in self.systems for st in s.stations if not st.ok and not st.deactivated]


# ---------------------------------------------------------------------------------------
# SZL auswerten
# ---------------------------------------------------------------------------------------
def szl_payload(szl):
    """Daten einer gelesenen SZL -> (LENTHDR, N_DR, Datensätze als Bytes).

    python-snap7 ab 3.0 liefert die Teilliste ab LENTHDR (Kopf ``LengthDR`` = Gesamtlänge), ältere Versionen
    (C-Bibliothek) LENTHDR/N_DR im Kopf und nur die Datensätze."""
    if isinstance(szl, (bytes, bytearray)):
        data, legacy = bytes(szl), False
    else:
        n = int(szl.Header.LengthDR)
        legacy = int(szl.Header.NDR) > 1 or _legacy_snap7()
        if legacy:
            n = int(szl.Header.LengthDR) * int(szl.Header.NDR)
        data = bytes(b & 0xFF for b in szl.Data[:n])
        if legacy:
            return int(szl.Header.LengthDR), int(szl.Header.NDR), data
    if len(data) < 4:
        return 0, 0, b""
    lenthdr, ndr = struct.unpack(">HH", data[:4])
    return lenthdr, ndr, data[4:4 + lenthdr * ndr]


def _legacy_snap7():
    """python-snap7 vor 3.0 (C-Bibliothek)?"""
    try:
        from importlib.metadata import version
        return int(version("python-snap7").split(".")[0]) < 3
    except Exception:
        return False


def parse_modules(lenthdr, ndr, data, pn=False):
    """Datensätze der Baugruppenzustandsinformation (xy91, je 16 Byte) -> [Module]. adr2: zentral und DP Steckplatz
    (High-Byte) und Submodul (Low-Byte), PROFINET (``pn``) nur der Steckplatz."""
    out = []
    size = lenthdr or 16
    for k in range(ndr):
        rec = data[k * size:k * size + 16]
        if len(rec) < 16:
            break
        _adr1, adr2, logadr, settype, acttype, _res, iostat, _area = struct.unpack(">8H", rec)
        kind = ""
        if adr2 == 0x00FF:
            kind = "Rack"
        elif adr2 == 0x01FF:
            kind = "PS"
        elif logadr == 0x7FFF or settype in (0x00C0, 0x0081, 0x0082):
            kind = "CPU"
        ident = iostat >> 8
        out.append(Module(
            slot=adr2 if pn and not kind else adr2 >> 8, subslot=0 if pn or kind else adr2 & 0xFF,
            address=logadr & 0x7FFF, io="E" if ident == 0xB4 else "A" if ident == 0xB5 else "",
            present=bool(iostat & 0x02) or kind in ("Rack", "PS"), faulty=bool(iostat & 0x01),
            unavailable=bool(iostat & 0x04), deactivated=bool(iostat & 0x08),
            wrong_type=acttype == 0x8102, kind=kind, raw=bytes(rec)))
    return [m for m in out if m.kind != "Rack"]


def parse_station_bits(lenthdr, ndr, data):
    """Datensatz einer Stationsliste (xy94) -> Menge der Stationsnummern mit gesetztem Bit (ohne Sammelbit 0)."""
    if not ndr or len(data) < 3:
        return set()
    bits = data[2:lenthdr or len(data)]
    return {i * 8 + b for i, byte in enumerate(bits) for b in range(8) if byte >> b & 1} - {0}


def pn_index(sys_id, station):
    """INDEX der SZL 0x0D91 für eine PROFINET-Station."""
    return 0x8000 | ((sys_id - 100) & 0x0F) << 11 | (station & 0x07FF)


def dp_index(sys_id, station):
    """INDEX der SZL 0x0D91 für eine DP-Station."""
    return (sys_id & 0xFF) << 8 | (station & 0xFF)


# ---------------------------------------------------------------------------------------
# Lesen
# ---------------------------------------------------------------------------------------
def _szl(client, szl_id, index):
    """SZL lesen -> (LENTHDR, N_DR, Datensätze) oder None (nicht vorhanden/nicht unterstützt)."""
    try:
        return szl_payload(client.read_szl(szl_id, index))
    except Exception:
        return None


def _txt(v):
    """Text aus einem Bytes-/Textfeld der Bibliothek."""
    return (v.decode("ascii", "replace") if isinstance(v, bytes) else str(v or "")).strip("\x00 ")


def read_cpu(client):
    """Kennung der CPU -> {"module", "order", "version", "station", "serial"} (fehlende Felder leer)."""
    out = {}
    try:
        info = client.get_cpu_info()
        out.update(module=_txt(getattr(info, "ModuleTypeName", "")), station=_txt(getattr(info, "ASName", "")),
                   serial=_txt(getattr(info, "SerialNumber", "")), name=_txt(getattr(info, "ModuleName", "")))
    except Exception:
        pass
    try:
        oc = client.get_order_code()
        out["order"] = _txt(getattr(oc, "OrderCode", ""))
        v = (getattr(oc, "V1", 0), getattr(oc, "V2", 0), getattr(oc, "V3", 0))
        if any(v):
            out["version"] = "V%d.%d.%d" % v
    except Exception:
        pass
    return out


def read_hw(client, progress=None, cancel=None, layout=None):
    """Hardware-Aufbau aus einer verbundenen S7-300/400 lesen (``client``: snap7.client.Client o. ä. mit
    ``read_szl``). ``progress(text)`` meldet den Fortschritt, ``cancel()`` -> True bricht ab. ``layout``: ein früheres
    Ergebnis – dann werden nur dessen Racks und Systeme gelesen (Überwachung; ohne Suche über alle IDs). -> HwInfo"""
    hw = HwInfo(cpu=layout.cpu if layout is not None else read_cpu(client))
    racks = [r.number for r in layout.racks] if layout is not None else range(MAX_RACKS)
    sys_ids = [x.sys_id for x in layout.systems] if layout is not None else list(DP_IDS) + list(PN_IDS)

    def say(text):
        if progress:
            progress(text)

    def stop():
        return bool(cancel and cancel())

    say(tr("Zentrale Baugruppenträger …"))
    for rack in racks:
        if stop():
            return hw
        res = _szl(client, 0x0D91, rack)
        if (res is None or not res[1]) and layout is not None:      # Überwachung: kurz nicht lesbar -> alter Stand
            hw.racks.append(next(r for r in layout.racks if r.number == rack))
            continue
        if res is None or not res[1]:
            if rack == 0:
                hw.notes.append(tr("Die CPU liefert keine Baugruppenliste (SZL 0x0D91) – S7-1200/1500 über PUT/GET "
                                   "unterstützen sie nicht."))
                break
            continue
        hw.racks.append(Station(number=rack, modules=parse_modules(*res)))
    for sys_id in sys_ids:
        if stop():
            return hw
        say(tr("Systeme suchen … {0}").format(sys_id))
        conf = _szl(client, 0x0094, sys_id)
        if (conf is None or not conf[1]) and layout is not None:
            hw.systems.append(next(x for x in layout.systems if x.sys_id == sys_id))
            continue
        if conf is None or not conf[1]:
            continue
        numbers = sorted(parse_station_bits(*conf))
        if not numbers:
            continue
        present = parse_station_bits(*(_szl(client, 0x0294, sys_id) or (0, 0, b"")))
        deact = parse_station_bits(*(_szl(client, 0x0194, sys_id) or (0, 0, b"")))
        diag = parse_station_bits(*(_szl(client, 0x0694, sys_id) or (0, 0, b"")))
        diag |= parse_station_bits(*(_szl(client, 0x0794, sys_id) or (0, 0, b"")))
        system = IoSystem(sys_id)
        for n in numbers:
            if stop():
                return hw
            say(tr("{0}, Station {1} …").format(system.title(), n))
            idx = pn_index(sys_id, n) if sys_id >= 100 else dp_index(sys_id, n)
            res = _szl(client, 0x0D91, idx)
            system.stations.append(Station(number=n, present=n in present, deactivated=n in deact,
                                           disturbed=n in diag,
                                           modules=parse_modules(*res, pn=sys_id >= 100) if res else []))
        hw.systems.append(system)
    return hw


# ---------------------------------------------------------------------------------------
# Signale den Baugruppen zuordnen (IO-Check)
# ---------------------------------------------------------------------------------------
MAX_SPAN = 64                        # höchstens so viele Byte gehören zu einer Baugruppe (bis zur nächsten Adresse)


@dataclass
class Place:
    """Adressbereich einer Baugruppe: Bereich (E/A), Byte von … bis (ausschließlich), Ort und Störung ("" = OK)."""
    io: str
    start: int
    end: int
    where: str
    fault: str = ""


def places(hw):
    """Adressbereiche aller Baugruppen mit Ein-/Ausgangsadresse -> [Place].

    Die Systemzustandsliste nennt nur die Anfangsadresse; eine Baugruppe reicht bis zur nächsten Anfangsadresse desselben
    Bereichs (höchstens MAX_SPAN Byte). Störung: Station ausgefallen/deaktiviert oder Baugruppe gestört."""
    items = []
    for r in hw.racks:
        for m in r.modules:
            if m.io and not m.kind:
                where = tr("Baugruppenträger {0}, Steckplatz {1}").format(r.number, m.slot)
                fault = "" if m.ok or m.deactivated else tr("Steckplatz {0}: {1}").format(m.slot, m.status_text())
                items.append((m, where, fault))
    for sysm in hw.systems:
        short = ("PN {0}" if sysm.sys_id >= 100 else "DP {0}").format(sysm.sys_id)
        for st in sysm.stations:
            for m in st.modules:
                if not m.io or m.kind:
                    continue
                where = tr("{0}, Station {1}, Steckplatz {2}").format(short, st.number, m.slot)
                if st.deactivated or not st.present:
                    fault = tr("Station {0} ({1}) {2}").format(st.number, short, st.status_text())
                elif not m.ok and not m.deactivated:
                    fault = tr("Station {0} ({1}), Steckplatz {2}: {3}").format(st.number, short, m.slot,
                                                                              m.status_text())
                else:
                    fault = ""
                items.append((m, where, fault))
    out = []
    for io in ("E", "A"):
        mods = sorted((x for x in items if x[0].io == io), key=lambda x: x[0].address)
        for k, (m, where, fault) in enumerate(mods):
            nxt = next((n[0].address for n in mods[k + 1:] if n[0].address > m.address), m.address + MAX_SPAN)
            out.append(Place(io, m.address, min(nxt, m.address + MAX_SPAN), where, fault))
    return out


def locate(plist, area, byte):
    """Baugruppe zu einer Adresse (Bereich „E“/„A“, Byte) -> Place oder None."""
    for p in plist:
        if p.io == area and p.start <= byte < p.end:
            return p
    return None


class HwMonitor:
    """Hardware-Zustand von S7-300/400 im Hintergrund lesen (IO-Check): je Steuerung zuerst der ganze Aufbau, danach
    alle ``interval_s`` nur dessen Racks und Systeme. Steuerungen ohne Baugruppenlisten (S7-1200/1500) werden nach dem
    ersten Versuch nicht mehr gefragt. Ergebnis in ``results`` {Schlüssel: HwInfo}; ``version`` zählt die
    Aktualisierungen. ``reader(ip, rack, slot, layout)`` ersetzt in Tests das Lesen."""

    def __init__(self, targets, interval_s=15.0, reader=None):
        """``targets``: {Schlüssel: (ip, rack, slot)}."""
        import threading
        self.targets = dict(targets)
        self.interval_s = interval_s
        self.reader = reader or (lambda ip, rack, slot, layout: _read_layout(ip, rack, slot, layout))
        self.results, self.errors = {}, {}
        self.version = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="hw-monitor", daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set() and self.targets:
            for key, (ip, rack, slot) in list(self.targets.items()):
                if self._stop.is_set():
                    return
                try:
                    hw = self.reader(ip, rack, slot, self.results.get(key))
                    self.errors.pop(key, None)
                except Exception as e:
                    self.errors[key] = str(e) or type(e).__name__
                    continue
                if not hw.racks and not hw.systems:          # keine Listen (S7-1200/1500): nicht weiter fragen
                    self.targets.pop(key, None)
                    continue
                self.results[key] = hw
                self.version += 1
            self._stop.wait(self.interval_s)


def _read_layout(ip, rack, slot, layout):
    """Für HwMonitor: verbinden, lesen (mit bekanntem Aufbau nur dessen Teile), trennen."""
    c = connect(ip, rack, slot)
    try:
        return read_hw(c, layout=layout)
    finally:
        try:
            c.disconnect()
        except Exception:
            pass


def connect(ip, rack=0, slot=2, timeout=3.0):
    """snap7-Client verbinden (Rack/Steckplatz der CPU; S7-300 meist 0/2, S7-400 0/3) -> Client."""
    from snap7.client import Client
    c = Client()
    try:
        c.set_param(4, int(timeout * 1000))
    except Exception:
        pass
    c.connect(ip, int(rack), int(slot))
    return c


def read_hw_ip(ip, rack=0, slot=2, progress=None, cancel=None):
    """Verbinden, ``read_hw`` und trennen -> HwInfo."""
    c = connect(ip, rack, slot)
    try:
        return read_hw(c, progress, cancel)
    finally:
        try:
            c.disconnect()
        except Exception:
            pass


# ---------------------------------------------------------------------------------------
# PROFINET DCP
# ---------------------------------------------------------------------------------------
@dataclass
class DcpDevice:
    """Ein PROFINET-Gerät aus der DCP-Suche."""
    name: str
    ip: str
    mac: str
    netmask: str = ""
    gateway: str = ""
    family: str = ""


def dcp_scan(local_ip, timeout=3.0):
    """PROFINET-Geräte im Segment der Schnittstelle ``local_ip`` suchen (DCP „Identify All“) -> [DcpDevice].

    Fehler mit verständlicher Meldung (RuntimeError): Bibliothek fehlt, Npcap fehlt (Windows), keine Rechte (Linux)."""
    try:
        from pnio_dcp import DCP
    except ImportError:
        raise RuntimeError(tr("Für die PROFINET-Suche fehlt die Bibliothek pnio-dcp (pip install pnio-dcp).")) from None
    try:
        dcp = DCP(local_ip)
        raw = dcp.identify_all(timeout=max(1, int(round(timeout))))
    except PermissionError:
        raise RuntimeError(tr("Keine Berechtigung für Rohdaten im Netzwerk: unter Linux als Administrator starten "
                              "(oder dem Programm die Fähigkeit CAP_NET_RAW geben).")) from None
    except NotImplementedError:
        raise RuntimeError(tr("Die PROFINET-Suche wird auf diesem Betriebssystem nicht unterstützt.")) from None
    except OSError as e:
        hint = tr(" Unter Windows muss Npcap installiert sein (https://npcap.com).") if _windows() else ""
        raise RuntimeError(tr("PROFINET-Suche nicht möglich: {0}").format(e) + hint) from None
    except Exception as e:
        hint = tr(" Unter Windows muss Npcap installiert sein (https://npcap.com).") if _windows() else ""
        raise RuntimeError(tr("PROFINET-Suche nicht möglich: {0}").format(e) + hint) from None
    out = [DcpDevice(name=str(getattr(d, "name_of_station", "") or ""), ip=str(getattr(d, "IP", "") or ""),
                     mac=str(getattr(d, "MAC", "") or ""), netmask=str(getattr(d, "netmask", "") or ""),
                     gateway=str(getattr(d, "gateway", "") or ""), family=str(getattr(d, "family", "") or ""))
           for d in raw]
    return sorted(out, key=lambda d: (_ip_key(d.ip), d.name))


def _windows():
    import sys
    return sys.platform.startswith("win")


def _ip_key(ip):
    """Sortierschlüssel einer IP-Adresse (ungültige zuletzt)."""
    try:
        return tuple(int(x) for x in ip.split(".")), ""
    except ValueError:
        return (999,), ip


# ---------------------------------------------------------------------------------------
# Text (Zwischenablage, Datei)
# ---------------------------------------------------------------------------------------
def module_line(m):
    """Eine Baugruppe als Textzeile."""
    slot = f"{m.slot}.{m.subslot}" if m.subslot else str(m.slot)
    what = {"CPU": "CPU", "PS": tr("Stromversorgung")}.get(m.kind, m.address_text() or "–")
    return f"{tr('Steckplatz')} {slot}: {what} – {m.status_text()}"


def as_text(hw, dcp=()):
    """Hardware-Aufbau (und DCP-Liste) als eingerückter Text."""
    lines = []
    cpu = hw.cpu
    if cpu:
        lines.append(" ".join(x for x in (cpu.get("module") or cpu.get("name", ""), cpu.get("order", ""),
                                          cpu.get("version", "")) if x))
        if cpu.get("station"):
            lines.append("  " + tr("Station: {0}").format(cpu["station"]))
    for r in hw.racks:
        lines.append(tr("Baugruppenträger {0}").format(r.number))
        lines += ["  " + module_line(m) for m in r.modules]
    for s in hw.systems:
        lines.append(s.title())
        for st in s.stations:
            lines.append("  " + tr("Station {0}: {1}").format(st.number, st.status_text()))
            lines += ["    " + module_line(m) for m in st.modules]
    lines += hw.notes
    if dcp:
        lines.append(tr("PROFINET-Teilnehmer im Netz (DCP)"))
        lines += [f"  {d.name or '–'}  {d.ip}  {d.mac}  {d.family}".rstrip() for d in dcp]
    return "\n".join(lines) + "\n"


def demo_client():
    """Nachgebildeter snap7-Client mit den Systemzustandslisten einer S7-300 (Tests, Bilder der Anleitung): Rack 0
    (PS, CPU, DI, DO gestört), PROFINET-IO-System 100 mit Stationen 1 (OK), 2 (ausgefallen), 3 (deaktiviert),
    DP-Mastersystem 1 mit Station 5."""
    def rec(adr1, adr2, log, st=0, at=0, io=0x02, ident=0):
        return struct.pack(">8H", adr1, adr2, log, st, at, 0, ident << 8 | io, 0x0011)

    def lst(*recs):
        return struct.pack(">HH", 16, len(recs)) + b"".join(recs)

    def bits(index, stations, collect=True):
        b = bytearray(256)
        for n in list(stations) + ([0] if collect and stations else []):
            b[n // 8] |= 1 << (n % 8)
        return struct.pack(">HHH", 258, 1, index) + bytes(b)
    szl = {
        (0x0D91, 0): lst(rec(0, 0x01FF, 0, io=0), rec(0, 0x0200, 0x7FFF, st=0x00C0), rec(0, 0x0400, 0, ident=0xB4),
                         rec(0, 0x0500, 4, io=0x03, ident=0xB5)),
        (0x0094, 100): bits(100, [1, 2, 3]), (0x0294, 100): bits(100, [1]), (0x0194, 100): bits(100, [3]),
        (0x0694, 100): bits(100, []), (0x0794, 100): bits(100, []),
        (0x0D91, pn_index(100, 1)): lst(rec(0x8001, 1, 256, 0x8101, 0x8101, ident=0xB4),
                                          rec(0x8001, 2, 260, 0x8101, 0x8102, ident=0xB5)),
        (0x0D91, pn_index(100, 2)): lst(rec(0x8002, 1, 270, io=0x04, ident=0xB4)),
        (0x0094, 1): bits(1, [5]), (0x0294, 1): bits(1, [5]), (0x0694, 1): bits(1, [5]),
        (0x0D91, dp_index(1, 5)): lst(rec(0x0105, 0x0400, 512, ident=0xB4)),
    }

    class Order:
        OrderCode, V1, V2, V3 = b"6ES7 315-2EH14-0AB0", 3, 2, 8

    class Info:
        ModuleTypeName, ASName, SerialNumber, ModuleName = b"CPU 315-2 PN/DP", b"Anlage", b"S C-123", b"CPU"

    class Client:
        calls = []

        def read_szl(self, szl_id, index=0):
            self.calls.append((szl_id, index))
            if (szl_id, index) not in szl:
                raise RuntimeError("Read SZL failed (0x05)")
            return szl[(szl_id, index)]

        def get_cpu_info(self):
            return Info()

        def get_order_code(self):
            return Order()
    return Client()
