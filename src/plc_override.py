"""Ausgänge setzen im IO-Check: direkt oder über einen Override-Datenbaustein.

Ein laufendes SPS-Programm überschreibt das Prozessabbild der Ausgänge in jedem Zyklus – ein von außen (PUT/GET)
geschriebener Ausgang hält dann nur bis zum nächsten Zyklus. Der Override-Weg umgeht das: Ein Datenbaustein enthält je
Ausgang ein Freigabebit (``…_EN``) und einen Wert (``…_VAL``); ein kleiner Baustein, am Ende von OB1 aufgerufen,
überschreibt die freigegebenen Ausgänge mit ihrem Wert. Der IO-Check schreibt dann Wert und Freigabe in den DB.

Dieses Modul (ohne Qt) erzeugt aus der IO-Liste Aufbau (absolute Adressen im DB) und Quelle (SCL für TIA Portal,
SCL oder AWL für Step 7) und berechnet die Schreibschritte. Der Aufbau ergibt sich aus der geordneten Liste der
Ausgangsadressen und der DB-Nummer; beides wird beim Erzeugen im Prüfstand gespeichert, damit später genau in den
erzeugten DB geschrieben wird (ändert sich die IO-Liste, muss der Baustein neu erzeugt und geladen werden).
"""
from dataclasses import dataclass
from datetime import datetime

import plc_iocheck as io
from plc_i18n import N_

FORMATS = {"tia_scl": N_("SCL-Quelle für TIA Portal"), "s7_scl": N_("SCL-Quelle für Step 7"),
           "s7_awl": N_("AWL-Quelle für Step 7")}
EXTENSIONS = {"tia_scl": ".scl", "s7_scl": ".scl", "s7_awl": ".awl"}
WIDTH_TYPE = {"B": "BYTE", "W": "WORD", "D": "DWORD"}
WIDTH_SIZE = {"B": 1, "W": 2, "D": 4}
TYPE_SIZE = {"BYTE": 1, "SINT": 1, "USINT": 1, "CHAR": 1, "WORD": 2, "INT": 2, "UINT": 2, "DWORD": 4, "DINT": 4,
             "UDINT": 4, "REAL": 4}


@dataclass
class Entry:
    """Ein Ausgang im Override-DB: Ausgangsadresse (Bereich A, Breite X/B/W/D), Name im DB und Lage von Freigabe und
    Wert (Byte, Bit)."""
    address: str            # kanonische Ausgangsadresse, z. B. A4.0 / AW256
    width: str              # X, B, W, D
    byte: int               # Byte im Prozessabbild
    bit: int
    name: str               # Name im DB ohne Endung: Q4_0, QW256
    en: tuple               # (Byte, Bit) der Freigabe im DB
    val: tuple              # (Byte, Bit) des Werts im DB (Bit nur bei X)
    comment: str = ""

    @property
    def val_type(self) -> str:
        """Datentyp des Werts im DB: BOOL bzw. BYTE/WORD/DWORD (passend zum Ausgang)."""
        return "BOOL" if self.width == "X" else WIDTH_TYPE[self.width]

    def en_address(self, db: int) -> str:
        return f"DB{db}.DBX{self.en[0]}.{self.en[1]}"

    def val_address(self, db: int) -> str:
        if self.width == "X":
            return f"DB{db}.DBX{self.val[0]}.{self.val[1]}"
        return f"DB{db}.DB{self.width}{self.val[0]}"


def output_parts(address):
    """(Breite, Byte, Bit) eines Ausgangs (A/Q, PA/PQ, %Q …) oder None."""
    parts = io.s7_parts(address or "")
    if not parts or parts[0] != "A":
        return None
    return parts[1], parts[2], parts[3]


def canon(width, byte, bit) -> str:
    """Kanonische Schreibweise (deutsche Mnemonik, ohne P und %): A4.0, AW256."""
    return f"A{byte}.{bit}" if width == "X" else f"A{width}{byte}"


def outputs(signals):
    """Geordnete Liste der Ausgangsadressen (ohne doppelte), Bits vor Bytes/Worten, je nach Byte und Bit."""
    seen = {}
    for s in signals:
        p = output_parts(s.address)
        if p:
            seen.setdefault(canon(*p), p)
    return [a for a, _p in sorted(seen.items(), key=lambda x: (x[1][0] != "X", x[1][1], x[1][2], x[1][0]))]


def layout(addresses, comments=None):
    """Aufbau des DB wie bei einem nicht optimierten Baustein: zuerst alle BOOL (je Digitalausgang Freigabe und Wert,
    dann die Freigaben der übrigen Ausgänge) dicht in Bits gepackt, danach die Werte (BYTE ab Bytegrenze, WORD/DWORD
    ab gerader Adresse). Liste von :class:`Entry` in der Reihenfolge der Adressen."""
    comments = comments or {}
    parsed = []
    for a in addresses:
        p = output_parts(a)
        if p:
            parsed.append((canon(*p), p))
    entries, pos = [], 0
    for a, (w, byte, bit) in parsed:
        if w == "X":
            entries.append(Entry(a, w, byte, bit, f"Q{byte}_{bit}", divmod(pos, 8), divmod(pos + 1, 8),
                                 comments.get(a, "")))
            pos += 2
    words = []
    for a, (w, byte, bit) in parsed:
        if w != "X":
            words.append(Entry(a, w, byte, bit, f"Q{w}{byte}", divmod(pos, 8), (0, 0), comments.get(a, "")))
            pos += 1
    off = (pos + 7) // 8
    off += off % 2
    for e in words:
        size = WIDTH_SIZE[e.width]
        if size > 1 and off % 2:
            off += 1
        e.val = (off, 0)
        off += size
    return entries + words


def db_size(entries) -> int:
    """Länge des DB in Byte (gerade)."""
    end = 0
    for e in entries:
        end = max(end, e.en[0] + 1, e.val[0] + (1 if e.width == "X" else WIDTH_SIZE[e.width]))
    return end + end % 2


def find(entries, address):
    """Eintrag zu einer Ausgangsadresse (beliebige Schreibweise) oder None."""
    p = output_parts(address)
    if not p:
        return None
    a = canon(*p)
    return next((e for e in entries if e.address == a), None)


def german(addresses) -> bool:
    """True, wenn die IO-Liste deutsche Mnemonik verwendet (A4.0, PAW256, %A …); Vorgabe deutsch."""
    for a in addresses:
        t = io.norm_address(a).lstrip("%")
        if t[:1] == "Q" or t[:2] == "PQ":
            return False
    return True


def _plc_addr(e: Entry, de: bool, fmt: str) -> str:
    """Ausgangsadresse im Programmcode: TIA mit %, Step 7 ohne; AWL mit Leerzeichen (A 4.0, AW 256)."""
    letter = "A" if de else "Q"
    w = "" if e.width == "X" else e.width
    num = f"{e.byte}.{e.bit}" if e.width == "X" else str(e.byte)
    if fmt == "tia_scl":
        return f"%{letter}{w}{num}"
    if fmt == "s7_awl":
        return f"{letter}{w} {num}"
    return f"{letter}{w}{num}"


def _clean(text: str) -> str:
    """Kommentar einzeilig und ohne Zeichen, die eine Quelle stören."""
    return " ".join(str(text or "").replace("*)", "").replace("(*", "").replace("'", "").split())[:120]


def source(entries, fmt="tia_scl", db=100, fc=100, de=True, name="IO_Override", stamp=None, symbolic=False) -> str:
    """Quelltext von Override-DB und -Baustein. ``fmt``: tia_scl, s7_scl, s7_awl; ``de``: deutsche Mnemonik;
    ``symbolic`` (nur TIA): der IO-Check schreibt über den Treiber tia symbolisch, der DB darf optimiert sein."""
    stamp = stamp or datetime.now().strftime("%Y-%m-%d %H:%M")
    if fmt not in FORMATS:
        raise ValueError(fmt)
    head = [f"Override der Ausgaenge fuer den IO-Check (PLC Datenlogger, erzeugt {stamp})",
            f"DB{db}: je Ausgang Freigabe _EN und Wert _VAL; Baustein am ENDE von OB1 aufrufen (nach dem Anwenderprogramm).",
            "Wirkt nur, wenn OB1 das gesamte Prozessabbild der Ausgaenge schreibt (keine Teilprozessabbilder in "
            "anderen OBs, keine Peripheriezugriffe).",
            "Nur zur Inbetriebnahme! Nach Aenderungen der IO-Liste neu erzeugen und laden."]
    if fmt == "tia_scl" and symbolic:
        head.append(f"TIA Portal: Zugriff symbolisch ueber den Treiber tia ({name}_DB), DB darf optimiert sein.")
    elif fmt == "tia_scl":
        head.append(f"TIA Portal: DB nicht optimiert, Nummer {db} (Eigenschaften > Allgemein), PUT/GET erlauben.")
    lines = [f"// {h}" for h in head] + [""]
    if fmt == "tia_scl":
        opt = "TRUE" if symbolic else "FALSE"
        lines += [f'DATA_BLOCK "{name}_DB"', "{ S7_Optimized_Access := '%s' }" % opt, "VERSION : 0.1", "NON_RETAIN",
                  "   STRUCT"]
    elif fmt == "s7_scl":
        lines += [f"DATA_BLOCK DB{db}", "   STRUCT"]
    else:
        lines += [f"DATA_BLOCK DB {db}", f"TITLE ={name}", "VERSION : 0.1", "", "   STRUCT"]
    bools = [e for e in entries if e.width == "X"]
    words = [e for e in entries if e.width != "X"]
    t_bool = "Bool" if fmt == "tia_scl" else "BOOL"

    def decl(n, t, c=""):
        return f"      {n} : {t};" + (f"   // {_clean(c)}" if c else "")
    for e in bools:
        lines.append(decl(f"{e.name}_EN", t_bool, f"{e.address} {e.comment}".strip()))
        lines.append(decl(f"{e.name}_VAL", t_bool))
    for e in words:
        lines.append(decl(f"{e.name}_EN", t_bool, f"{e.address} {e.comment}".strip()))
    for e in words:
        t = e.val_type if fmt != "tia_scl" else e.val_type.capitalize().replace("Dword", "DWord")
        lines.append(decl(f"{e.name}_VAL", t))
    if not entries:
        lines.append(decl("DUMMY", t_bool))
    # Step-7-SCL ohne Semikolon nach END_STRUCT (AWL-Quelle und TIA mit)
    lines += ["   END_STRUCT" + ("" if fmt == "s7_scl" else ";"), "", "BEGIN", "", "END_DATA_BLOCK", "", ""]
    if fmt == "s7_awl":
        lines += [f"FUNCTION FC {fc} : VOID", f"TITLE ={name}", "VERSION : 0.1", "", "BEGIN"]
        op_and, op_jump, op_set = ("U", "SPBN", "=") if de else ("A", "JCN", "=")
        if not entries:
            lines += ["NETWORK", "TITLE =", "      NOP   0;"]
        for k, e in enumerate(entries, 1):
            label = "XYZW"[min(3, k // 1000)] + f"{k % 1000:03d}"
            lines += ["NETWORK", f"TITLE ={e.address} {_clean(e.comment)}".rstrip()]
            lines.append(f"      {op_and:<5} DB{db}.DBX {e.en[0]}.{e.en[1]};")
            lines.append(f"      {op_jump:<5} {label};")
            if e.width == "X":
                lines.append(f"      {op_and:<5} DB{db}.DBX {e.val[0]}.{e.val[1]};")
                lines.append(f"      {op_set:<5} {_plc_addr(e, de, fmt)};")
            else:
                lines.append(f"      L     DB{db}.DB{e.width} {e.val[0]};")
                lines.append(f"      T     {_plc_addr(e, de, fmt)};")
            lines.append(f"{label}: NOP   0;")
        lines.append("END_FUNCTION")
    else:
        dbref = f'"{name}_DB"' if fmt == "tia_scl" else f"DB{db}"
        if fmt == "tia_scl":
            lines += [f'FUNCTION "{name}" : Void', "{ S7_Optimized_Access := 'TRUE' }", "VERSION : 0.1", "BEGIN"]
        else:
            lines += [f"FUNCTION FC{fc} : VOID", "BEGIN"]
        for e in entries:
            lines.append(f"    IF {dbref}.{e.name}_EN THEN   // {_clean(e.comment) or e.address}")
            lines.append(f"        {_plc_addr(e, de, fmt)} := {dbref}.{e.name}_VAL;")
            lines.append("    END_IF;")
        if not entries:
            lines.append("    ;")
        lines.append("END_FUNCTION")
    return "\n".join(lines) + "\n"


def value_type(sig, entry: Entry) -> str:
    """Datentyp, mit dem der Wert in den DB geschrieben wird: der Typ des Signals, wenn er zur Breite passt (INT in
    ein WORD, REAL in ein DWORD), sonst der Typ der Breite."""
    if entry.width == "X":
        return "BOOL"
    t = (sig.dtype or "").upper()
    return t if TYPE_SIZE.get(t) == WIDTH_SIZE[entry.width] else WIDTH_TYPE[entry.width]


def direct_steps(sig, value, driver_id="s7"):
    """Schreibschritte für das direkte Setzen eines Ausgangs (Prozessabbild): [(Adresse, Typ, Wert)]. Treiber tia:
    symbolisch über QArea.<Symbol>, ohne Symbol absolut."""
    return [(io.driver_address(sig.address, driver_id, sig.symbol), "BOOL" if sig.binary else sig.dtype, value)]


def _addresses(e, db, dbname):
    """(Adresse Freigabe, Adresse Wert): symbolisch im DB ``dbname`` (Treiber tia) oder absolut im DB ``db``."""
    if dbname:
        return f"{dbname}.{e.name}_EN", f"{dbname}.{e.name}_VAL"
    return e.en_address(db), e.val_address(db)


def override_steps(sig, value, entries, db, dbname=""):
    """Schreibschritte über den Override-DB: erst der Wert, dann die Freigabe. None, wenn der Ausgang nicht im DB ist.
    ``dbname``: symbolischer Name des DB (Treiber tia), sonst absolute Adressen im DB ``db``."""
    e = find(entries, sig.address)
    if e is None:
        return None
    en, val = _addresses(e, db, dbname)
    return [(val, value_type(sig, e), value), (en, "BOOL", 1)]


def release_steps(sig, entries, db, dbname=""):
    """Schreibschritt zum Aufheben des Overrides (Freigabe 0) oder None."""
    e = find(entries, sig.address)
    return None if e is None else [(_addresses(e, db, dbname)[0], "BOOL", 0)]


# ---------------------------------------------------------------------------------------------------------------------
# Allen-Bradley Logix (Treiber clx): Override-Tags und Routine in Structured Text (L5X-Import für Studio 5000)
# ---------------------------------------------------------------------------------------------------------------------
# Ausgang Nummer k (Reihenfolge der gespeicherten Adressliste):
#   Freigabe  <Name>_EN[k // 32].(k % 32)     DINT-Array, je Bit ein Ausgang
#   Wert      <Name>_DO[k // 32].(k % 32)     digital (DINT-Array, Bit)
#             <Name>_AV[k]                    analog (REAL-Array; Structured Text wandelt beim Zuweisen in INT/DINT)
LOGIX_FORMATS = {"logix_l5x": N_("L5X-Routine für Studio 5000"), "logix_st": N_("Structured Text für Studio 5000")}
LOGIX_EXTENSIONS = {"logix_l5x": ".L5X", "logix_st": ".st"}
LOGIX_NAME = "IO_Override"


def logix_outputs(signals):
    """Geordnete Liste der Ausgangs-Tags (Signale der Art DO/AO, ohne doppelte) in der Reihenfolge der IO-Liste."""
    out = []
    for s in signals:
        a = (s.address or "").strip()
        if s.kind in ("DO", "AO") and a and a not in out:
            out.append(a)
    return out


def _logix_refs(k, name):
    """(Freigabe, Digitalwert, Analogwert) des Ausgangs Nummer ``k``."""
    return f"{name}_EN[{k // 32}].{k % 32}", f"{name}_DO[{k // 32}].{k % 32}", f"{name}_AV[{k}]"


def logix_steps(sig, value, addresses, name=LOGIX_NAME):
    """Schreibschritte über die Override-Tags: erst der Wert, dann die Freigabe. None, wenn der Ausgang fehlt."""
    a = (sig.address or "").strip()
    if a not in addresses:
        return None
    en, do, av = _logix_refs(addresses.index(a), name)
    val = (do, "BOOL", 1 if value else 0) if sig.binary else (av, "REAL", float(value))
    return [val, (en, "BOOL", 1)]


def logix_release_steps(sig, addresses, name=LOGIX_NAME):
    """Schreibschritt zum Aufheben des Overrides (Freigabe 0) oder None."""
    a = (sig.address or "").strip()
    return None if a not in addresses else [(_logix_refs(addresses.index(a), name)[0], "BOOL", 0)]


def _st_comment(text):
    return " ".join(str(text or "").replace("*)", "").replace("(*", "").split())[:120]


def logix_st_lines(signals_by_address, addresses, name=LOGIX_NAME):
    """Zeilen der Routine: je Ausgang ``IF <Name>_EN[..].b THEN <Ausgang> := <Wert>; END_IF;``."""
    lines = [f"// Override der Ausgaenge fuer den IO-Check (PLC Datenlogger): {len(addresses)} Ausgaenge.",
             "// Als LETZTE Routine der Haupt-Task aufrufen (JSR am Ende der MainRoutine).",
             "// Nur zur Inbetriebnahme! Nach Aenderungen der IO-Liste neu erzeugen und importieren."]
    for k, a in enumerate(addresses):
        sig = signals_by_address.get(a)
        en, do, av = _logix_refs(k, name)
        src = do if (sig is None or sig.binary) else av
        note = _st_comment(" ".join(x for x in ((sig.symbol, sig.comment) if sig else ()) if x))
        lines.append(f"IF {en} THEN {a} := {src}; END_IF;" + (f"   // {note}" if note else ""))
    if not addresses:
        lines.append(";")
    return lines


def logix_tags(n, name=LOGIX_NAME):
    """Tags der Override-Daten: [(Name, Datentyp, Dimension, Beschreibung)]."""
    words = max(1, (n + 31) // 32)
    return [(f"{name}_EN", "DINT", words, "IO-Check: Freigabe je Ausgang (Bit)"),
            (f"{name}_DO", "DINT", words, "IO-Check: Wert der Digitalausgaenge (Bit)"),
            (f"{name}_AV", "REAL", max(1, n), "IO-Check: Wert der Analogausgaenge")]


def logix_source(signals, addresses, fmt="logix_l5x", name=LOGIX_NAME, stamp=None) -> str:
    """Override für Logix: L5X-Datei (Routine mit den Tags als Kontext, Import in Studio 5000) oder Text der Routine
    mit den anzulegenden Tags als Kommentar."""
    if fmt not in LOGIX_FORMATS:
        raise ValueError(fmt)
    by_addr = {}
    for s in signals:
        by_addr.setdefault((s.address or "").strip(), s)
    lines = logix_st_lines(by_addr, addresses, name)
    tags = logix_tags(len(addresses), name)
    if fmt == "logix_st":
        head = ["// Zuerst diese Controller-Tags anlegen:"]
        head += [f"//   {t}  :  {d}[{dim}]   ({c})" for t, d, dim, c in tags]
        return "\n".join(head + [""] + lines) + "\n"
    stamp = stamp or datetime.now()
    when = stamp.strftime("%a %b %d %H:%M:%S %Y") if isinstance(stamp, datetime) else str(stamp)

    def cdata(t):
        return "<![CDATA[" + str(t).replace("]]>", "]] >") + "]]>"
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           f'<RSLogix5000Content SchemaRevision="1.0" SoftwareRevision="32.00" TargetName="{name}" '
           f'TargetType="Routine" TargetSubType="ST" ContainsContext="true" ExportDate="{when}" '
           'ExportOptions="References NoRawData L5KData Context Dependencies">',
           '<Controller Use="Context" Name="IO_Check">',
           '<DataTypes Use="Context">', "</DataTypes>",
           '<Tags Use="Context">']
    for t, d, dim, c in tags:
        zeros = ",".join(["0"] * dim) if d == "DINT" else ",".join(["0.00000000e+000"] * dim)
        out += [f'<Tag Name="{t}" TagType="Base" DataType="{d}" Dimensions="{dim}" Radix="'
                f'{"Float" if d == "REAL" else "Decimal"}" Constant="false" ExternalAccess="Read/Write">',
                f"<Description>{cdata(c)}</Description>",
                f'<Data Format="L5K">{cdata("[" + zeros + "]")}</Data>',
                "</Tag>"]
    out += ["</Tags>",
            '<Programs Use="Context">',
            '<Program Use="Context" Name="MainProgram">',
            '<Routines Use="Context">',
            f'<Routine Use="Target" Name="{name}" Type="ST">',
            f"<Description>{cdata('Override der Ausgaenge fuer den IO-Check (PLC Datenlogger)')}</Description>",
            "<STContent>"]
    out += [f'<Line Number="{i}">{cdata(t)}</Line>' for i, t in enumerate(lines)]
    out += ["</STContent>", "</Routine>", "</Routines>", "</Program>", "</Programs>", "</Controller>",
            "</RSLogix5000Content>", ""]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------------------------------
# Beckhoff TwinCAT (Treiber ads): globale Variablenliste und Programm in Structured Text
# ---------------------------------------------------------------------------------------------------------------------
# Ausgang Nummer k:  Freigabe GVL_IoOverride.aEn[k] (BOOL), Wert aDO[k] (BOOL) bzw. aAV[k] (LREAL, beim Zuweisen in den
# Typ des Ausgangs gewandelt). Das Programm P_IoOverride am Ende der Task aufrufen (nach MAIN).
TC_FORMATS = {"tc3_files": N_("TwinCAT 3: GVL und Programm (TcGVL/TcPOU)"), "tc_st": N_("Structured Text für TwinCAT")}
TC_EXTENSIONS = {"tc3_files": ".TcPOU", "tc_st": ".st"}
TC_GVL, TC_PRG = "GVL_IoOverride", "P_IoOverride"
_TC_REAL = ("REAL", "LREAL")


def _tc_refs(k, gvl=TC_GVL):
    return f"{gvl}.aEn[{k}]", f"{gvl}.aDO[{k}]", f"{gvl}.aAV[{k}]"


def tc_steps(sig, value, addresses, gvl=TC_GVL):
    """Schreibschritte über die Override-Variablen: erst der Wert, dann die Freigabe. None, wenn der Ausgang fehlt."""
    a = (sig.address or "").strip()
    if a not in addresses:
        return None
    en, do, av = _tc_refs(addresses.index(a), gvl)
    val = (do, "BOOL", 1 if value else 0) if sig.binary else (av, "LREAL", float(value))
    return [val, (en, "BOOL", 1)]


def tc_release_steps(sig, addresses, gvl=TC_GVL):
    """Schreibschritt zum Aufheben des Overrides (Freigabe FALSE) oder None."""
    a = (sig.address or "").strip()
    return None if a not in addresses else [(_tc_refs(addresses.index(a), gvl)[0], "BOOL", 0)]


def _tc_value(sig, av):
    """Analogwert (LREAL) in den Typ des Ausgangs wandeln: LREAL_TO_INT(...) usw."""
    t = (getattr(sig, "dtype", "") or "INT").upper()
    if t == "LREAL":
        return av
    return f"LREAL_TO_{t}({av})" if t in TYPE_SIZE or t == "REAL" else f"LREAL_TO_INT({av})"


def tc_parts(signals, addresses):
    """(Deklaration der GVL, Deklaration des Programms, Rumpf des Programms) als Text."""
    by_addr = {}
    for s in signals:
        by_addr.setdefault((s.address or "").strip(), s)
    n = max(1, len(addresses))
    gvl = "\n".join([
        "{attribute 'qualified_only'}",
        "// Override der Ausgaenge fuer den IO-Check (PLC Datenlogger): je Ausgang Freigabe und Wert",
        "VAR_GLOBAL",
        f"    aEn : ARRAY[0..{n - 1}] OF BOOL;     // Freigabe je Ausgang",
        f"    aDO : ARRAY[0..{n - 1}] OF BOOL;     // Wert der Digitalausgaenge",
        f"    aAV : ARRAY[0..{n - 1}] OF LREAL;    // Wert der Analogausgaenge",
        "END_VAR"])
    decl = "\n".join([
        f"PROGRAM {TC_PRG}",
        "// Am ENDE der Task aufrufen (nach MAIN), damit die freigegebenen Ausgaenge ueberschrieben werden.",
        "// Nur zur Inbetriebnahme! Nach Aenderungen der IO-Liste neu erzeugen.",
        "VAR", "END_VAR"])
    body = []
    for k, a in enumerate(addresses):
        sig = by_addr.get(a)
        en, do, av = _tc_refs(k)
        src = do if (sig is None or sig.binary) else _tc_value(sig, av)
        note = _st_comment(" ".join(x for x in ((sig.symbol, sig.comment) if sig else ()) if x))
        target = io.driver_address(a, "ads")            # absolute Adressen als %QX4.0 / %QW4
        body.append(f"IF {en} THEN {target} := {src}; END_IF" + (f"   // {note}" if note else ""))
    if not addresses:
        body.append(";")
    return gvl, decl, "\n".join(body)


def tc_source(signals, addresses, fmt="tc3_files", guid=None):
    """TwinCAT-Override: für ``tc3_files`` {Dateiname: Inhalt} mit P_IoOverride.TcPOU und GVL_IoOverride.TcGVL (in
    TwinCAT 3 mit *Hinzufügen › Vorhandenes Element* aufnehmen), für ``tc_st`` {Name.st: Text} zum Einfügen."""
    import uuid
    if fmt not in TC_FORMATS:
        raise ValueError(fmt)
    gvl, decl, body = tc_parts(signals, addresses)
    if fmt == "tc_st":
        return {f"{TC_PRG}.st": f"(* {TC_GVL}: globale Variablenliste *)\n{gvl}\n\n(* {TC_PRG} *)\n{decl}\n\n"
                                f"(* Rumpf *)\n{body}\n"}
    guid = guid or (lambda: "{" + str(uuid.uuid4()) + "}")

    def cdata(t):
        return "<![CDATA[" + t.replace("]]>", "]] >") + "]]>"
    head = '<?xml version="1.0" encoding="utf-8"?>\n<TcPlcObject Version="1.1.0.1" ProductVersion="3.1.4024.12">\n'
    gvl_xml = (head + f'  <GVL Name="{TC_GVL}" Id="{guid()}">\n    <Declaration>{cdata(gvl)}</Declaration>\n'
               "  </GVL>\n</TcPlcObject>\n")
    pou_xml = (head + f'  <POU Name="{TC_PRG}" Id="{guid()}" SpecialFunc="None">\n'
               f"    <Declaration>{cdata(decl)}</Declaration>\n    <Implementation>\n"
               f"      <ST>{cdata(body)}</ST>\n    </Implementation>\n  </POU>\n</TcPlcObject>\n")
    return {f"{TC_PRG}.TcPOU": pou_xml, f"{TC_GVL}.TcGVL": gvl_xml}
