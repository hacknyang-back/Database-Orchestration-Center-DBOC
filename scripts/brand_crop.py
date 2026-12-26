#!/usr/bin/env python3
"""Make the Maestro pictures of DBOC from docs/brand/maestro-card.webp, the picture in Maestro's card on the HackNyang home page.

usage: python3 scripts/brand_crop.py        needs Pillow (system python3-pil is enough; not a runtime dependency of DBOC)
  dboc/static/brand/maestro-176.png          the card: Maestro with the database stack in a blue ring, for the menu, the sign-in form
                                             and the product page
  dboc/static/brand/maestro-tab.png          the same picture, closer to the face, for the browser tab
  dboc/static/brand/dboc-maestro-banner.webp the wide product card of the sign-in page and the README: docs/brand/banner-base.webp
                                             (that card without a mascot) with the round picture set where the mascot stands
The ring has the measures of the home page (css/site.css, .ring). Where the pictures come from: docs/brand/PROVENANCE.md.
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
RING, INK = "#1e90ff", "#3b2519"        # --c of .c-maestro and --ink of the home page
FACE = (59, 0, 263, 204)                # the whole head with both ears, centred, inside a circle
BIG = 1408                              # work size: every picture below is a downscale of it
PLACE, DIAMETER = (338, 172), 264       # centre and size of the picture on the wide card (1774×887)


def disc(margin):
    m = Image.new("L", (BIG, BIG), 0)
    ImageDraw.Draw(m).ellipse((margin, margin, BIG - 1 - margin, BIG - 1 - margin), fill=255)
    return m


def card(picture, ink=2.5 / 124, ring=.045):
    """The picture in a ring; ink and ring are widths as a share of the whole."""
    ink, edge = BIG * ink, BIG * (ink + ring)
    side = round(BIG - 2 * edge)
    c = Image.new("RGBA", (BIG, BIG), RING)
    c.paste(picture.resize((side, side), Image.LANCZOS), (round(edge), round(edge)), disc(edge).crop((round(edge), round(edge), round(edge) + side, round(edge) + side)))
    out = Image.new("RGBA", (BIG, BIG), INK)
    out.paste(c, (0, 0), disc(ink))
    out.putalpha(disc(0))
    return out


def main() -> None:
    picture = Image.open(ROOT / "docs/brand/maestro-card.webp").convert("RGB")
    whole, tab = card(picture), card(picture.crop(FACE), ink=0, ring=.06)
    static = ROOT / "dboc/static/brand"
    for im, size, path in ((whole, 176, static / "maestro-176.png"), (tab, 64, static / "maestro-tab.png")):
        im.resize((size, size), Image.LANCZOS).save(path, optimize=True)
        print(path.relative_to(ROOT), size)
    banner = Image.open(ROOT / "docs/brand/banner-base.webp").convert("RGBA")
    banner.alpha_composite(whole.resize((DIAMETER, DIAMETER), Image.LANCZOS), (PLACE[0] - DIAMETER // 2, PLACE[1] - DIAMETER // 2))
    banner.convert("RGB").save(static / "dboc-maestro-banner.webp", quality=92, method=6)
    print("dboc/static/brand/dboc-maestro-banner.webp", banner.size)


if __name__ == "__main__":
    main()
