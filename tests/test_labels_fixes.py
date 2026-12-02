import xml.etree.ElementTree as ET

from app.services.labels import fit_title, format_inr, label_svg, title_room_mm

NS = {"s": "http://www.w3.org/2000/svg"}


def _title(price_paise=1234500, title="x", code="D-1020-3"):
    svg = label_svg({"code": code, "title": title, "size": "M", "price_paise": price_paise})
    root = ET.fromstring(svg)
    return root, [t for t in root.findall("s:text", NS) if t.get("clip-path")][0]


def test_long_capital_title_is_shortened():
    _, text = _title(title="EMBROIDERED ANARKALI SUIT")
    assert text.text.endswith("…")
    assert len(text.text) < len("EMBROIDERED ANARKALI SUIT")


def test_short_title_unchanged():
    _, text = _title(price_paise=95000, title="Salwar suit")
    assert text.text == "Salwar suit"


def test_bigger_price_leaves_less_room():
    assert title_room_mm(format_inr(12345600)) < title_room_mm(format_inr(95000))
    title = "Cotton printed kurta set"
    assert len(fit_title(title, title_room_mm("₹1,23,456"))) <= len(fit_title(title, title_room_mm("₹950")))


def test_svg_is_well_formed_and_escaped():
    root, text = _title(title="Tom & <Jerry>")
    assert text.text == "Tom & <Jerry>"
    clip = root.find("s:clipPath", NS)
    assert clip is not None and text.get("clip-path") == f"url(#{clip.get('id')})"


def test_clip_id_unique_per_code_and_safe():
    a, _ = _title(code="D-1-1")
    b, _ = _title(code="D-2-1")
    assert a.find("s:clipPath", NS).get("id") != b.find("s:clipPath", NS).get("id")
