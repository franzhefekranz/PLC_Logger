#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""Symbole der Anleitung, die die PDF-Schrift (DejaVu) nicht hat, als kleine Bilder erzeugen (doc/images/sym).

doc/conf.py setzt diese Bilder im PDF an Stelle der Zeichen in die Zeile (HTML und Wiki zeigen die Zeichen selbst).
Emoji kommen farbig aus *Noto Color Emoji* (wie die Oberfläche sie unter Windows/Linux zeigt), übrige Zeichen
dunkelgrau aus FreeSerif bzw. DejaVu Sans Mono/Noto Sans CJK. Neue Zeichen in SYMBOLS ergänzen und das Skript auf
einem Rechner mit diesen Schriften starten (Debian/Ubuntu: fonts-noto-color-emoji, fonts-freefont-ttf)::

    python tools/make_doc_symbols.py
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "doc", "images", "sym")
EMOJI = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"
TEXT_FONTS = ["/usr/share/fonts/truetype/freefont/FreeSerif.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
              "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]
# Zeichen: True = farbiges Emoji, False = Schriftzeichen (dunkelgrau)
SYMBOLS = {"✋": True, "⛔": True, "📝": True, "📱": True, "📷": True, "🔊": True, "🔔": True, "🔕": True,
           "🖼": True, "⏸": True, "⏺": True, "⌖": False, "⎋": False, "⏻": False, "＋": False}
GREY = (55, 71, 79, 255)


def name(ch):
    """Dateiname des Bildes zu einem Zeichen (auch von doc/conf.py benutzt)."""
    return f"u{ord(ch):04x}.png"


def has_glyph(path, ch):
    from fontTools.ttLib import TTFont, TTCollection
    fonts = TTCollection(path).fonts if path.endswith(".ttc") else [TTFont(path)]
    return any(ord(ch) in f.getBestCmap() for f in fonts)


def render(ch, emoji):
    if emoji:
        font = ImageFont.truetype(EMOJI, 109)            # Bitmap-Schrift: nur diese Größe
        im = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((10, 10), ch, font=font, embedded_color=True)
    else:
        path = next(p for p in TEXT_FONTS if os.path.exists(p) and has_glyph(p, ch))
        font = ImageFont.truetype(path, 120)
        im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((30, 10), ch, font=font, fill=GREY)
    box = im.getbbox()
    if box is None:
        raise ValueError(f"kein Zeichen für {ch!r}")
    im = im.crop(box)
    pad = round(im.height * 0.12)                       # etwas Luft links und rechts zum Text
    out = Image.new("RGBA", (im.width + 2 * pad, im.height), (0, 0, 0, 0))
    out.paste(im, (pad, 0))
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    for ch, emoji in SYMBOLS.items():
        im = render(ch, emoji)
        im.save(os.path.join(OUT, name(ch)))
        print(f"{ch}  {name(ch)}  {im.size[0]}x{im.size[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
