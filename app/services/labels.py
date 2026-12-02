"""50 × 25 mm piece tags with a Code 128 barcode, drawn as SVG.

The shop's label printer is 203 dpi (8 dots a millimetre), so each barcode
module is 0.25 mm: exactly 2 dots, which keeps bar widths even when printed.
"""
from __future__ import annotations

from html import escape

from barcode import Code128

LABEL_W_MM = 50
LABEL_H_MM = 25
MODULE_MM = 0.25
QUIET_MODULES = 10
BAR_TOP_MM = 5.6
BAR_HEIGHT_MM = 9.0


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
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    return ("-" if rupees < 0 else "") + "₹" + digits


def label_svg(label: dict, shop: str = "RANGOLI") -> str:
    code = label["code"]
    modules = code128_modules(code)
    bar_width = len(modules) * MODULE_MM
    if bar_width + 2 * QUIET_MODULES * MODULE_MM > LABEL_W_MM:
        raise ValueError(f"{code} is too long for a {LABEL_W_MM} mm tag")
    x0 = (LABEL_W_MM - bar_width) / 2
    title = label.get("title") or ""
    if len(title) > 26:
        title = title[:25].rstrip() + "…"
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
        f'<text x="2" y="23.2" font-size="2.5">{escape(title)}</text>'
        f'<text x="48" y="23.4" font-size="3.8" font-weight="700" text-anchor="end">{escape(format_inr(label["price_paise"]))}</text>'
        "</svg>"
    )
