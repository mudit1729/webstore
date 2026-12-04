"""50 × 25 mm piece tags with a Code 128 barcode, drawn as SVG.

The shop's label printer is 203 dpi (8 dots a millimetre), so each barcode
module is 0.25 mm: exactly 2 dots, which keeps bar widths even when printed.
"""
from __future__ import annotations

import re
from html import escape

from barcode import Code128

LABEL_W_MM = 50
LABEL_H_MM = 25
MODULE_MM = 0.25
QUIET_MODULES = 10
BAR_TOP_MM = 5.6
BAR_HEIGHT_MM = 9.0
TITLE_X_MM = 2.0
PRICE_RIGHT_MM = 48.0
TITLE_GAP_MM = 1.5
PRICE_CHAR_MM = 2.2  # bold 3.8 price, per character


def code128_modules(text: str) -> str:
    """'1' for a dark module, '0' for a light one, start to stop."""
    return Code128(text).build()[0]


def _bars(modules: str, x0: float) -> str:
    rects, run_start = [], None
    for index, bit in enumerate(modules + "0"):
        if bit == "1" and run_start is None:
            run_start = index
        elif bit != "1" and run_start is not None:
            width = (index - run_start) * MODULE_MM
            rects.append(f'<rect x="{x0 + run_start * MODULE_MM:.3f}" y="{BAR_TOP_MM}" width="{width:.3f}" height="{BAR_HEIGHT_MM}"/>')
            run_start = None
    return "".join(rects)


def format_inr(paise: int, exact: bool = False) -> str:
    """₹18,60,000 (Indian grouping). exact=True keeps paise: ₹5,696.53."""
    if exact:
        whole, cents = divmod(abs(paise), 100)
        return ("-" if paise < 0 else "") + format_inr(whole * 100) + f".{cents:02d}"
    rupees = round(paise / 100)
    digits = str(abs(rupees))
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        groups.insert(0, head)  # one or two digits are always left
        digits = ",".join(groups + [tail])
    return ("-" if rupees < 0 else "") + "₹" + digits


def _title_char_mm(ch: str) -> float:
    """Rough width of one character at font-size 2.5 (Arial)."""
    if ch == "…":
        return 2.5
    if ch.isupper() or ch in "mwMW":
        return 1.75
    if ch.isalnum() and ch not in "iltfjr":
        return 1.3
    return 0.7


def _title_mm(text: str) -> float:
    return sum(_title_char_mm(c) for c in text)


def title_room_mm(price_text: str) -> float:
    """Width the title may use: from its left edge to the price minus a gap."""
    return PRICE_RIGHT_MM - len(price_text) * PRICE_CHAR_MM - TITLE_GAP_MM - TITLE_X_MM


def fit_title(title: str, room: float) -> str:
    """Shorten the title with an ellipsis until its estimated width fits."""
    title = title.strip()
    if _title_mm(title) <= room:
        return title
    while title and _title_mm(title + "…") > room:
        title = title[:-1].rstrip()
    return title + "…"


def label_svg(label: dict, shop: str = "RANGOLI") -> str:
    code = label["code"]
    modules = code128_modules(code)
    bar_width = len(modules) * MODULE_MM
    if bar_width + 2 * QUIET_MODULES * MODULE_MM > LABEL_W_MM:
        raise ValueError(f"{code} is too long for a {LABEL_W_MM} mm tag")
    x0 = (LABEL_W_MM - bar_width) / 2
    price_text = format_inr(label["price_paise"])
    room = title_room_mm(price_text)
    title = fit_title(label.get("title") or "", room)
    # One clip box per tag: many tags share a page, so the id must be unique.
    clip_id = "tt-" + re.sub(r"[^A-Za-z0-9_-]", "", code)
    size = label.get("size") or ""
    size_text = f"Size {size}" if size else ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {LABEL_W_MM} {LABEL_H_MM}" '
        f'width="{LABEL_W_MM}mm" height="{LABEL_H_MM}mm" role="img" aria-label="Tag {escape(code)}" '
        'shape-rendering="crispEdges" font-family="Arial, Helvetica, sans-serif">'
        f'<rect width="{LABEL_W_MM}" height="{LABEL_H_MM}" fill="#fff"/>'
        f'<text x="2" y="4.2" font-size="2.6" font-weight="700" letter-spacing="0.5">{escape(shop)}</text>'
        f'<text x="48" y="4.4" font-size="3.2" font-weight="700" text-anchor="end">{escape(size_text)}</text>'
        f'<g fill="#000">{_bars(modules, x0)}</g>'
        f'<text x="25" y="18.4" font-size="3.1" font-weight="700" text-anchor="middle" '
        f'font-family="Menlo, Consolas, monospace" letter-spacing="0.2">{escape(code)}</text>'
        f'<clipPath id="{clip_id}"><rect x="{TITLE_X_MM}" y="20" width="{room:.2f}" height="5"/></clipPath>'
        f'<text x="{TITLE_X_MM}" y="23.2" font-size="2.5" clip-path="url(#{clip_id})">{escape(title)}</text>'
        f'<text x="48" y="23.4" font-size="3.8" font-weight="700" text-anchor="end">{escape(price_text)}</text>'
        "</svg>"
    )
