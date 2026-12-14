"""TrueType-Schriften für die PDF-Berichte – ohne Zusatzbibliothek.

Liest eine TrueType-Datei (Tabellen ``cmap``, ``hmtx``, ``glyf`` …), liefert Glyphnummern und Zeichenbreiten und
erzeugt eine **Teilmenge** der Schrift mit nur den benutzten Glyphen (die übrigen bleiben als leere Einträge stehen,
damit die Glyphnummern gleich bleiben). So kann ``plc_report.PdfWriter`` beliebige Unicode-Zeichen (✓, Ω, Δ, polnische
oder tschechische Namen …) mit eingebetteter Schrift schreiben, und das PDF bleibt klein (einige 10 KB statt der
ganzen Schriftdatei).

Eingebettet werden nur die Tabellen, die ein PDF-Betrachter für eine CIDFontType2-Schrift braucht (``head``, ``hhea``,
``maxp``, ``hmtx``, ``loca``, ``glyf``); Hinting, Kerning und Namen entfallen.
"""
import struct

# Tabellen der eingebetteten Teilmenge
_KEEP = (b"glyf", b"head", b"hhea", b"hmtx", b"loca", b"maxp")


def _checksum(data):
    """TrueType-Prüfsumme (Summe der 32-Bit-Wörter, mit Nullen auf volle Wörter aufgefüllt)."""
    data += b"\0" * (-len(data) % 4)
    return sum(struct.unpack(">%dI" % (len(data) // 4), data)) & 0xFFFFFFFF


class TrueTypeFont:
    """Eine TrueType-Schrift (nur Umrisse im Format ``glyf``)."""

    def __init__(self, path, name=None):
        """Datei lesen und die benötigten Tabellen auswerten; ValueError bei einer ungeeigneten Datei."""
        with open(path, "rb") as f:
            self.data = data = f.read()
        if data[:4] not in (b"\0\1\0\0", b"true"):
            raise ValueError("keine TrueType-Schrift (glyf): " + str(path))
        n = struct.unpack(">H", data[4:6])[0]
        self.tables = {}
        for k in range(n):
            tag, _cs, off, length = struct.unpack(">4sIII", data[12 + 16 * k:28 + 16 * k])
            self.tables[tag] = (off, length)
        for tag in _KEEP:
            if tag not in self.tables:
                raise ValueError("Tabelle %s fehlt: %s" % (tag.decode(), path))
        head = self.table(b"head")
        self.units = struct.unpack(">H", head[18:20])[0]
        self.bbox = struct.unpack(">4h", head[36:44])
        self.long_loca = struct.unpack(">h", head[50:52])[0] == 1
        hhea = self.table(b"hhea")
        self.ascent, self.descent = struct.unpack(">hh", hhea[4:8])
        n_hmetrics = struct.unpack(">H", hhea[34:36])[0]
        self.num_glyphs = struct.unpack(">H", self.table(b"maxp")[4:6])[0]
        hmtx = self.table(b"hmtx")
        adv = [struct.unpack(">H", hmtx[4 * i:4 * i + 2])[0] for i in range(n_hmetrics)]
        self.advance = adv + [adv[-1]] * (self.num_glyphs - n_hmetrics)
        self.cap_height = self.ascent
        if b"OS/2" in self.tables:
            os2 = self.table(b"OS/2")
            if struct.unpack(">H", os2[:2])[0] >= 2 and len(os2) >= 90:
                self.cap_height = struct.unpack(">h", os2[88:90])[0]
        loca = self.table(b"loca")
        if self.long_loca:
            self.loca = struct.unpack(">%dI" % (self.num_glyphs + 1), loca[:4 * (self.num_glyphs + 1)])
        else:
            self.loca = [2 * v for v in struct.unpack(">%dH" % (self.num_glyphs + 1), loca[:2 * (self.num_glyphs + 1)])]
        self.cmap = self._read_cmap() if b"cmap" in self.tables else {}      # Teilmenge: ohne Zeichentabelle
        self.name = name or "Font"

    def table(self, tag):
        """Rohdaten einer Tabelle."""
        off, length = self.tables[tag]
        return self.data[off:off + length]

    # ------------------------------------------------------------------ Zeichen -> Glyph
    def _read_cmap(self):
        """Unicode -> Glyphnummer aus der Tabelle ``cmap`` (Format 12 bevorzugt, sonst Format 4)."""
        cmap = self.table(b"cmap")
        n = struct.unpack(">H", cmap[2:4])[0]
        subs = {}
        for k in range(n):
            pid, eid, off = struct.unpack(">HHI", cmap[4 + 8 * k:12 + 8 * k])
            fmt = struct.unpack(">H", cmap[off:off + 2])[0]
            if (pid == 3 and eid in (1, 10)) or pid == 0:
                subs.setdefault(fmt, off)
        out = {}
        if 12 in subs:
            off = subs[12]
            groups = struct.unpack(">I", cmap[off + 12:off + 16])[0]
            for g in range(groups):
                start, end, gid = struct.unpack(">III", cmap[off + 16 + 12 * g:off + 28 + 12 * g])
                for c in range(start, end + 1):
                    out[c] = gid + c - start
            return out
        if 4 not in subs:
            raise ValueError("keine Unicode-Zeichentabelle (cmap Format 4/12)")
        off = subs[4]
        seg2 = struct.unpack(">H", cmap[off + 6:off + 8])[0]
        seg = seg2 // 2
        ends = struct.unpack(">%dH" % seg, cmap[off + 14:off + 14 + seg2])
        starts = struct.unpack(">%dH" % seg, cmap[off + 16 + seg2:off + 16 + 2 * seg2])
        deltas = struct.unpack(">%dh" % seg, cmap[off + 16 + 2 * seg2:off + 16 + 3 * seg2])
        ro_pos = off + 16 + 3 * seg2
        ranges = struct.unpack(">%dH" % seg, cmap[ro_pos:ro_pos + seg2])
        for i in range(seg):
            for c in range(starts[i], ends[i] + 1):
                if c == 0xFFFF:
                    continue
                if ranges[i] == 0:
                    gid = (c + deltas[i]) & 0xFFFF
                else:
                    p = ro_pos + 2 * i + ranges[i] + 2 * (c - starts[i])
                    gid = struct.unpack(">H", cmap[p:p + 2])[0]
                    if gid:
                        gid = (gid + deltas[i]) & 0xFFFF
                if gid:
                    out[c] = gid
        return out

    def glyph(self, ch):
        """Glyphnummer eines Zeichens (0 = nicht in der Schrift)."""
        return self.cmap.get(ord(ch), 0)

    def width(self, gid):
        """Vorschub einer Glyphe in 1/1000 der Schriftgröße."""
        return self.advance[gid] * 1000.0 / self.units

    # ------------------------------------------------------------------ Teilmenge
    def _components(self, gid):
        """Glyphnummern der Bestandteile einer zusammengesetzten Glyphe (sonst leer)."""
        glyf_off = self.tables[b"glyf"][0]
        a, b = self.loca[gid], self.loca[gid + 1]
        if b - a < 10 or struct.unpack(">h", self.data[glyf_off + a:glyf_off + a + 2])[0] >= 0:
            return []
        p, out = glyf_off + a + 10, []
        while True:
            flags, comp = struct.unpack(">HH", self.data[p:p + 4])
            out.append(comp)
            p += 4 + (4 if flags & 0x0001 else 2)
            p += 2 if flags & 0x0008 else 4 if flags & 0x0040 else 8 if flags & 0x0080 else 0
            if not flags & 0x0020:
                return out

    def subset(self, gids):
        """Schriftdatei (Bytes) mit nur den Glyphen ``gids`` (und deren Bestandteilen, Glyphe 0 immer); die
        Glyphnummern bleiben gleich, ``loca`` wird im langen Format geschrieben."""
        keep, todo = set(), {0, *gids}
        while todo:
            g = todo.pop()
            if g in keep or not 0 <= g < self.num_glyphs:
                continue
            keep.add(g)
            todo.update(self._components(g))
        glyf = self.table(b"glyf")
        new_glyf, loca = bytearray(), []
        for g in range(self.num_glyphs):
            loca.append(len(new_glyf))
            if g in keep:
                new_glyf += glyf[self.loca[g]:self.loca[g + 1]]
                new_glyf += b"\0" * (-len(new_glyf) % 4)
        loca.append(len(new_glyf))
        head = bytearray(self.table(b"head"))
        head[8:12] = b"\0\0\0\0"                              # checkSumAdjustment, unten gesetzt
        head[50:52] = struct.pack(">h", 1)                   # loca im langen Format
        tables = {b"glyf": bytes(new_glyf), b"head": bytes(head), b"hhea": self.table(b"hhea"),
                  b"hmtx": self.table(b"hmtx"), b"loca": struct.pack(">%dI" % len(loca), *loca),
                  b"maxp": self.table(b"maxp")}
        tags = sorted(tables)
        n = len(tags)
        es = max(k for k in range(8) if 2 ** k <= n)
        out = bytearray(struct.pack(">IHHHH", 0x00010000, n, 16 * 2 ** es, es, 16 * n - 16 * 2 ** es))
        off = 12 + 16 * n
        body = bytearray()
        for tag in tags:
            data = tables[tag]
            out += struct.pack(">4sIII", tag, _checksum(data), off + len(body), len(data))
            body += data + b"\0" * (-len(data) % 4)
        out += body
        head_pos = off + sum(len(tables[t]) + (-len(tables[t]) % 4) for t in tags[:tags.index(b"head")])
        out[head_pos + 8:head_pos + 12] = struct.pack(">I", (0xB1B0AFBA - _checksum(bytes(out))) & 0xFFFFFFFF)
        return bytes(out)
