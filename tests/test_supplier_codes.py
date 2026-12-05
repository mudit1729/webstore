"""Supplier codes on the tags (Mangalam M, Manya Fashions MF) and the owner changing them."""
from datetime import timedelta

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import Piece, Supplier
from app.services import stock_reports as reports
from app.services import stock_service as stock
from app.services.stock_service import StockError

PASSWORD = "shop-password-for-code-tests"
OWNER = "owner-password-for-code-tests"
HEADERS = {"X-Stock-App": "1"}


@pytest.fixture
def app(tmp_path):
    class CodeConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'store.db'}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = OWNER
        GEMINI_API_KEY = ""

    config_map["code-test"] = CodeConfig
    flask_app = create_app("code-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("code-test", None)


def bill(supplier, quantity=2):
    saved = stock.save_bill({
        "supplier": supplier, "bill_no": f"B-{stock.secrets.token_hex(3)}", "bill_date": "2026-11-03",
        "total_inr": 9000,
        "lines": [{"title": "Salwar suit", "quantity": quantity, "cost_inr": 2000, "gst_rate": 5,
                   "price_inr": 3800, "sizes": {"M": quantity}}],
    })
    return saved["codes"]


def supplier(name):
    return Supplier.query.filter_by(name=name).one()


def error(fn, *args):
    with pytest.raises(StockError) as caught:
        fn(*args)
    db.session.rollback()
    return str(caught.value)


# ── the code a new supplier gets ──────────────────────────────────────
@pytest.mark.parametrize("name, taken, code", [
    ("Mangalam", set(), "M"),
    ("Manya Fashions", set(), "MF"),
    ("Divya Fashion", set(), "DF"),
    ("K.C. Designer Suits", set(), "KCDS"),
    ("K.C. DESIGNER SUITS (A Unit of Abhilasha Creation Pvt. Ltd.)", set(), "KCDS"),
    ("M/S SHREE GANESH TEXTILES PVT. LTD.", set(), "SGT"),
    ("Sneha Creation", {"SC"}, "SNC"),          # Shree Creation has SC: more of the first word
    ("Sneha Creation", {"SC", "SNC"}, "SNEC"),
    ("Meena", {"M"}, "ME"),
    ("M", {"M"}, "M2"),                         # nothing more to take from the name: a number
    ("M", {"M", "M2", "M3"}, "M4"),
    ("A B C D E", {"ABCD"}, "ABC2"),
    ("(only brackets)", set(), "S"),
    ("", {"S"}, "S2"),
])
def test_suggested_codes(name, taken, code):
    assert stock.suggest_code(name, taken) == code


def test_a_new_supplier_on_a_bill_gets_a_code_no_one_else_has(app):
    bill("Shree Creation")
    bill("Sneha Creation")
    bill("Mangalam")
    assert [(s.name, s.code) for s in Supplier.query.order_by(Supplier.id)] == [
        ("Shree Creation", "SC"), ("Sneha Creation", "SNC"), ("Mangalam", "M"),
    ]
    db.session.add(Supplier(name="Old supplier"))  # one with no code yet
    db.session.commit()
    assert stock.supplier_codes() == [
        {"id": supplier("Mangalam").id, "name": "Mangalam", "code": "M"},
        {"id": supplier("Old supplier").id, "name": "Old supplier", "code": ""},
        {"id": supplier("Shree Creation").id, "name": "Shree Creation", "code": "SC"},
        {"id": supplier("Sneha Creation").id, "name": "Sneha Creation", "code": "SNC"},
    ]
    bill("Meena Sarees")  # a supplier with no code takes nothing away from the others
    assert supplier("Meena Sarees").code == "MS"


def test_pieces_carry_their_suppliers_code_to_the_phone(app):
    a, b = bill("Manya Fashions")
    c, = bill("Mangalam", quantity=1)
    piece = Piece.query.filter_by(code=b).one()
    piece.bill_id = None  # a piece from before the app: no bill, no code
    db.session.commit()
    rows = {p["c"]: p for p in stock.sync_payload(None)["pieces"]}
    assert (rows[a]["sc"], rows[b]["sc"], rows[c]["sc"]) == ("MF", "", "M")


def test_the_owner_changes_a_code(app):
    a, b = bill("Manya Fashions")
    c, = bill("Mangalam", quantity=1)
    manya, mangalam = supplier("Manya Fashions"), supplier("Mangalam")
    # The phones last updated an hour after these pieces last changed.
    old = stock.utcnow() - timedelta(hours=2)
    Piece.query.update({Piece.updated_at: old})
    db.session.commit()
    since = (old + timedelta(hours=1)).isoformat()
    assert stock.sync_payload(since)["pieces"] == []

    result = stock.set_supplier_code(manya.id, " m f2 ")
    assert result["supplier"] == {"id": manya.id, "name": "Manya Fashions", "code": "MF2"}
    assert [s["code"] for s in result["suppliers"]] == ["M", "MF2"]
    # Manya's pieces go to the phones again with the new code; Mangalam's don't.
    assert {p["c"]: p["sc"] for p in stock.sync_payload(since)["pieces"]} == {a: "MF2", b: "MF2"}

    assert stock.set_supplier_code(mangalam.id, "m")["supplier"]["code"] == "M"  # the same code: nothing changes
    assert {p["c"] for p in stock.sync_payload(since)["pieces"]} == {a, b}  # Mangalam's piece c isn't sent again
    assert {r["name"]: r["code"] for r in reports.supplier_table()} == {"Manya Fashions": "MF2", "Mangalam": "M"}


@pytest.mark.parametrize("code", ["", "  ", "ABCDE", "M-F", "म"])
def test_a_code_is_one_to_four_letters_or_numbers(app, code):
    bill("Mangalam", quantity=1)
    assert error(stock.set_supplier_code, supplier("Mangalam").id, code) == "A code is 1 to 4 letters or numbers, like M or MF."


def test_two_suppliers_cant_share_a_code(app):
    bill("Mangalam", quantity=1)
    bill("Manya Fashions", quantity=1)
    assert error(stock.set_supplier_code, supplier("Manya Fashions").id, "m") == "Mangalam already has M. Pick another code."
    assert supplier("Manya Fashions").code == "MF"
    assert error(stock.set_supplier_code, 999, "X") == "That supplier no longer exists."


# ── the owner's API ───────────────────────────────────────────────────
def signed_in(app):
    client = app.test_client()
    assert client.post("/team/login", data={"password": PASSWORD}).status_code in (200, 302)
    return client


def test_routes(app):
    bill("Mangalam", quantity=1)
    mangalam = supplier("Mangalam").id
    url = f"/team/api/suppliers/{mangalam}/code"
    assert app.test_client().post(url, json={"code": "X"}, headers=HEADERS).status_code == 401
    client = signed_in(app)
    assert client.post(url, json={"code": "X"}, headers=HEADERS).status_code == 403  # Master is locked
    assert client.get("/team/api/reports/suppliers").status_code == 403
    assert client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS).status_code == 200

    report = client.get("/team/api/reports/suppliers").json
    assert report["suppliers"][0]["code"] == "M"
    assert report["codes"] == [{"id": mangalam, "name": "Mangalam", "code": "M"}]
    assert client.post(url, json={"code": "X"}).status_code == 400  # no app header
    changed = client.post(url, json={"code": "mg"}, headers=HEADERS)
    assert changed.status_code == 200 and changed.json["supplier"]["code"] == "MG"
    bad = client.post(url, json={"code": "too long"}, headers=HEADERS)
    assert bad.status_code == 400 and bad.json["error"] == "A code is 1 to 4 letters or numbers, like M or MF."
    assert client.post("/team/api/suppliers/999/code", json={"code": "Z"}, headers=HEADERS).status_code == 400
    assert client.post(f"/team/api/suppliers/{2**70}/code", json={"code": "Z"}, headers=HEADERS).status_code in (400, 404)
