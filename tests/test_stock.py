"""Tests for Rangoli Stock: bills → pieces, sales, moves, counts, shows, tags."""
import io
import time
from datetime import date

import pytest
from PIL import Image as PILImage

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.product import Product
from app.models.stock import Piece, Sale, StockLocation
from app.services import stock_service as stock
from app.services.bill_reader import normalise
from app.services.labels import code128_modules, format_inr, label_svg

PASSWORD = "shop-password-for-tests"
OWNER = "owner-password-for-tests"
BASE = "http://localhost:5000"


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("stock") / "store.db"

    class StockTestConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        REDIS_URL = ""
        APP_URL = BASE
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = OWNER
        GEMINI_API_KEY = ""

    config_map["stock-test"] = StockTestConfig
    flask_app = create_app("stock-test")
    with flask_app.app_context():
        db.create_all()
    yield flask_app
    config_map.pop("stock-test", None)


@pytest.fixture
def ctx(app):
    with app.app_context():
        yield


def make_bill(lines=None, **extra):
    data = {
        "supplier": "Manya Fashions",
        "bill_no": extra.pop("bill_no", None) or f"B-{stock.secrets.token_hex(3)}",
        "bill_date": "2026-08-03",
        "total_inr": 17598,
        "lines": lines or [{
            "title": "Salwar suit", "description": "SALWAR SUIT (5%) 2382", "hsn": "6204",
            "quantity": 4, "cost_inr": 2095, "gst_rate": 5, "price_inr": 3800,
            "sizes": {"S": 1, "M": 1, "L": 1, "XL": 1},
        }],
        **extra,
    }
    return stock.save_bill(data)


def test_new_stock_always_goes_to_the_shop(ctx):
    from app.models.stock import Exhibition

    show = stock.create_exhibition({"name": "Akriti Elite", "start": "2026-12-20"})
    rack = stock.default_location()
    saved = make_bill(exhibition_location_id=show["location_id"], location_id=rack.id)
    assert "placed_at" not in saved
    pieces = Piece.query.filter(Piece.code.in_(saved["codes"])).all()
    assert {p.status for p in pieces} == {"IN_STOCK"}
    assert {p.location_id for p in pieces} == {rack.id}
    assert show["location_id"] != rack.id
    summary = stock.exhibition_summary(db.session.get(Exhibition, show["id"]))
    assert summary["taken"] == 0

    # Even a show's own location sent as the rack puts the pieces in the shop.
    other = make_bill(location_id=show["location_id"], bill_no="SHOW-RACK-1")
    placed = {p.location_id for p in Piece.query.filter(Piece.code.in_(other["codes"]))}
    assert placed == {stock.default_location().id}


def test_sync_lists_suppliers_latest_bill_first(ctx):
    make_bill(supplier="Brinda Fashions", bill_date="2026-08-04")
    make_bill(supplier="Manya Fashions", bill_date="2026-08-05")
    names = stock.sync_payload(None)["suppliers"]
    assert names[:2] == ["Manya Fashions", "Brinda Fashions"]
    assert all(isinstance(n, str) for n in names) and len(names) <= 30


def test_picker_counts_bills_from_the_purchase_sheet(ctx):
    from app.models.stock import Supplier

    db.session.add_all([
        Supplier(name="K.C. Designer Suits", gstin="19AAHCA8312P1Z6", last_bill_date=date(2027, 1, 31)),
        Supplier(name="Durgeshwari", gstin="19AAQFD7159M1ZJ", last_bill_date=date(2027, 1, 30)),
        Supplier(name="Sneha Creation", gstin="19AEOPA6428E1ZI", last_bill_date=date(2026, 8, 21)),
    ])
    db.session.commit()
    names = stock.supplier_names()
    assert names[:2] == ["K.C. Designer Suits", "Durgeshwari"]  # the sheet's dates count before any bill here
    assert names.index("Sneha Creation") < names.index("Brinda Fashions")  # sheet 21 Aug beats a bill on 4 Aug
    make_bill(supplier="Durgeshwari", bill_date="2027-02-01")  # a bill saved here moves it up
    assert stock.supplier_names()[:2] == ["Durgeshwari", "K.C. Designer Suits"]


def test_supplier_key_sets_aside_bill_dressing():
    key = stock.supplier_key
    assert key("K.C. DESIGNER SUITS (A Unit of Abhilasha Creation Pvt. Ltd.)") == key("K.C. Designer Suits")
    assert key("M/S SHREE CREATION") == key("Shree Creations") == "shree creation"
    assert key("RAJSHREE CREATIONS PVT. LTD.") == key("Rajshree Creations")
    assert key("Rajshree Creations") != key("Shree Creation")
    assert key("") == ""


def test_bills_land_on_the_shops_supplier(ctx):
    from app.models.settings import Settings
    from app.models.stock import Supplier

    db.session.add_all([
        Supplier(name="Rajshree Creations", gstin="19AADCR4223Q1ZX"),
        Supplier(name="Shree Creation", gstin=""),
    ])
    db.session.commit()
    before = Supplier.query.count()

    # The printed name is no help, the GSTIN is.
    by_gstin = make_bill(supplier="R.C.P.L. KOLKATA", supplier_gstin="19AADCR4223Q1ZX", bill_no="RCP/1")
    # No name match and no GSTIN on file: the name without "M/S" matches, and the GSTIN is filled in.
    by_name = make_bill(supplier="M/S SHREE CREATION", supplier_gstin="19ABUPL9914D1Z4", bill_no="26/1")
    assert by_gstin["supplier"] == "Rajshree Creations" and by_name["supplier"] == "Shree Creation"
    assert Supplier.query.count() == before
    assert Supplier.query.filter_by(name="Shree Creation").one().gstin == "19ABUPL9914D1Z4"

    # The shop's own GSTIN read off a bill is not the supplier's.
    Settings.set("shop_gstin", "36AAAAA0000A1Z5")
    try:
        new = make_bill(supplier="Kolkata Kurti House", supplier_gstin="36AAAAA0000A1Z5", bill_no="KKH/1")
        assert new["supplier"] == "Kolkata Kurti House"
        assert Supplier.query.filter_by(name="Kolkata Kurti House").one().gstin == ""
    finally:
        Settings.set("shop_gstin", "")


def _migration(name):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _gstin_ok(gstin):
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    total = 0
    for i, c in enumerate(gstin[:14]):
        v = chars.index(c) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return len(gstin) == 15 and chars[(36 - total % 36) % 36] == gstin[-1]


def test_shop_supplier_list_is_clean():
    migration = _migration("e5f6a7b8c9d0_load_shop_suppliers.py")
    names = [name for name, _, _ in migration.SUPPLIERS]
    assert len(names) == 14 and len({stock.supplier_key(n) for n in names}) == 14
    for name, gstin, last in migration.SUPPLIERS:
        assert migration._key(name) == stock.supplier_key(name)
        assert not gstin or _gstin_ok(gstin), name
        assert date(2026, 4, 1) <= last <= date(2026, 10, 31)


def test_bill_photo_uses_the_shops_supplier_name(client, app, monkeypatch):
    from app.models.stock import Supplier

    with app.app_context():
        if not Supplier.query.filter_by(name="Amrit Studio").first():
            db.session.add(Supplier(name="Amrit Studio", gstin="19CFQPS9578J1Z2"))
            db.session.commit()
    login(client)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    _fake_gemini(monkeypatch, {"gemini-4-hydrogen": '{"supplier": "M/S AMRIT STUDIO", "supplier_gstin": "19CFQPS9578J1Z2", "bill_no": "88", "lines": []}'})
    read = client.post(
        "/team/api/bills/read", data={"photo": (io.BytesIO(_jpeg()), "bill.jpg")},
        headers={"X-Stock-App": "1"}, content_type="multipart/form-data",
    )
    assert read.status_code == 200, read.json
    assert read.json["supplier"] == "Amrit Studio"
    assert read.json["supplier_printed"] == "M/S AMRIT STUDIO"


def op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


# ── rules ──────────────────────────────────────────────────────────────
def test_gst_rules():
    assert stock.gst_rate_for(262_500) == 5     # ₹2,500 + 5% = ₹2,625 with GST
    assert stock.gst_rate_for(262_600) == 18
    assert stock.split_gst(380_000, 18) == (322_034, 57_966)
    assert stock.financial_year(date(2026, 3, 31)) == "25-26"
    assert stock.financial_year(date(2026, 4, 1)) == "26-27"
    assert stock.suggest_price(209_500) == 380_000
    assert stock.clean_phone("98765 43210") == "919876543210"
    with pytest.raises(stock.StockError):
        stock.clean_phone("12345")


def test_barcode_and_label():
    modules = code128_modules("D-1020-3")
    assert modules.startswith("11010010000")  # Code 128 start B
    assert modules.endswith("1100011101011")  # stop pattern
    svg = label_svg({"code": "D-1020-3", "title": "Salwar suit", "size": "M", "price_paise": 380_000})
    assert "D-1020-3" in svg and "₹3,800" in svg and "Size M" in svg
    assert format_inr(1_860_000_00) == "₹18,60,000"


class _Refused(Exception):
    code = 404


def _fake_gemini(monkeypatch, answers):
    """Stand in for Gemini: each model name maps to JSON text or an exception."""
    import google.generativeai as genai

    asked = []

    class Model:
        def __init__(self, name):
            self.name = name

        def generate_content(self, *args, **kwargs):
            asked.append(self.name)
            answer = answers[self.name]
            if isinstance(answer, Exception):
                raise answer
            return type("Response", (), {"text": answer})()

    monkeypatch.setattr(genai, "configure", lambda **kwargs: None)
    monkeypatch.setattr(genai, "GenerativeModel", Model)
    return asked


BILL_JSON = '{"supplier": "Manya Fashions", "bill_no": "17", "lines": []}'


def test_bill_reader_uses_gemini_hydrogen(app, ctx, monkeypatch):
    from app.services.bill_reader import read_bill

    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    asked = _fake_gemini(monkeypatch, {"gemini-4-hydrogen": BILL_JSON})
    assert read_bill(b"jpeg")["supplier"] == "Manya Fashions"
    assert asked == ["gemini-4-hydrogen"]


def test_bill_reader_falls_back_when_the_model_is_refused(app, ctx, monkeypatch):
    from app.services.bill_reader import BillReadError, read_bill

    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    asked = _fake_gemini(monkeypatch, {"gemini-4-hydrogen": _Refused("no such model"), "gemini-2.5-flash": BILL_JSON})
    assert read_bill(b"jpeg")["bill_no"] == "17"
    assert asked == ["gemini-4-hydrogen", "gemini-2.5-flash"]

    # A bad answer is not a model problem: no second try.
    asked = _fake_gemini(monkeypatch, {"gemini-4-hydrogen": "not json", "gemini-2.5-flash": BILL_JSON})
    with pytest.raises(BillReadError):
        read_bill(b"jpeg")
    assert asked == ["gemini-4-hydrogen"]


def test_bill_reader_normalise():
    read = normalise({
        "supplier": " Manya  Fashions ", "bill_no": "405", "bill_date": "2026-08-03", "total_inr": "17,598",
        "lines": [
            {"description": "SALWAR SUIT (5%) 2382", "tag_name": "salwar suit", "hsn": "6204", "quantity": "8", "rate_inr": "2095", "gst_rate": 5},
            {"description": "Freight", "quantity": 0, "rate_inr": 200},
        ],
    })
    assert read["supplier"] == "Manya Fashions" and read["total_inr"] == 17598
    assert len(read["lines"]) == 1
    line = read["lines"][0]
    assert line["title"] == "Salwar suit" and line["quantity"] == 8 and line["price_inr"] == 3800


# ── bills ──────────────────────────────────────────────────────────────
def test_save_bill_makes_pieces(ctx):
    saved = make_bill()
    product = Product.query.filter_by(dress_id=saved["products"][0]["dress_id"]).one()
    pieces = product.pieces.order_by(Piece.code).all()
    assert [p.code for p in pieces] == [f"{product.dress_id}-{n}" for n in range(1, 5)]
    assert sorted(p.size for p in pieces) == ["L", "M", "S", "XL"]
    assert all(p.status == "IN_STOCK" and p.location_id and p.cost_paise == 209_500 for p in pieces)
    assert product.status == "DRAFT" and product.price_inr == 380_000
    assert sorted(v.value for v in product.variants) == ["L", "M", "S", "XL"]

    with pytest.raises(stock.StockError, match="already saved"):
        make_bill(bill_no=pieces[0].bill.bill_no)
    db.session.rollback()
    with pytest.raises(stock.StockError, match="sizes add up"):
        make_bill(lines=[{"title": "Kurti", "quantity": 3, "cost_inr": 900, "price_inr": 1800, "sizes": {"M": 2}}])
    db.session.rollback()


# ── sales ──────────────────────────────────────────────────────────────
def test_sale_is_applied_once(ctx):
    saved = make_bill()
    codes = saved["codes"]
    product = Product.query.filter_by(dress_id=saved["products"][0]["dress_id"]).one()
    product.status = "PUBLISHED"
    db.session.commit()

    sale_op = op("sale", payment="UPI", customer_phone="9876543210",
                 items=[{"code": codes[0], "price_paise": 380_000}, {"code": codes[1], "price_paise": 250_000}])
    first = stock.apply_op(sale_op)
    assert first["ok"], first
    sale = first["sale"]
    assert sale["bill_no"].startswith("RB/") and sale["total_paise"] == 630_000
    assert "gst_rate" not in sale["items"][0] and "gst_paise" not in sale
    assert sale["bill_url"].startswith(f"{BASE}/bill/")

    again = stock.apply_op(sale_op)
    assert again == first
    assert Sale.query.filter_by(client_ref=sale_op["ref"]).count() == 1

    second = stock.apply_op(op("sale", payment="CASH", items=[{"code": codes[0], "price_paise": 380_000}]))
    assert not second["ok"] and "already sold" in second["error"]

    rest = stock.apply_op(op("sale", payment="CARD", items=[{"code": c} for c in codes[2:]]))
    assert rest["ok"]
    db.session.refresh(product)
    assert product.status == "SOLD_OUT"


def test_bill_numbers_count_up(ctx):
    saved = make_bill()
    numbers = []
    for code in saved["codes"][:2]:
        result = stock.apply_op(op("sale", payment="CASH", items=[{"code": code}]))
        numbers.append(int(result["sale"]["bill_no"].rsplit("/", 1)[1]))
    assert numbers[1] == numbers[0] + 1



def test_sale_keeps_the_customer_name(app, ctx):
    from app.services import stock_reports as reports

    codes = make_bill()["codes"]
    named = stock.apply_op(op("sale", payment="CASH", customer_phone="9876543210",
                              customer_name="  Priya \n  Sharma ", items=[{"code": codes[0]}]))
    assert named["ok"], named
    assert named["sale"]["customer_name"] == "Priya Sharma"
    assert Sale.query.filter_by(bill_no=named["sale"]["bill_no"]).one().customer_name == "Priya Sharma"

    page = app.test_client().get("/bill/" + named["sale"]["bill_url"].rsplit("/", 1)[1])
    assert "Priya Sharma" in page.text and "98765 43210" in page.text

    # An older phone that sends no name, and a name far too long
    unnamed = stock.apply_op(op("sale", payment="CARD", customer_phone="9876543210", items=[{"code": codes[1]}]))
    assert unnamed["ok"] and unnamed["sale"]["customer_name"] == ""
    long = stock.apply_op(op("sale", payment="CARD", customer_name="A" * 200, items=[{"code": codes[2]}]))
    assert long["ok"] and long["sale"]["customer_name"] == "A" * 80

    sold = {i["code"]: i["customer_name"] for i in stock.home_stats()["sold_today"]}
    assert sold[codes[0]] == "Priya Sharma" and sold[codes[1]] == ""
    # The number's latest sale had no name, so the list keeps the last name given
    row = next(c for c in reports.customers()["customers"] if c["wa"] == "919876543210")
    assert row["name"] == "Priya Sharma"

# ── moves, exhibitions, counts ─────────────────────────────────────────
def test_exhibition_out_sell_back_and_close(ctx):
    codes = make_bill()["codes"]
    show = stock.create_exhibition({"name": "Hilife Exhibition", "start": "2026-12-12", "end": "2026-12-14", "stall_fee_inr": 5000})
    loc_id = show["location_id"]

    out = stock.apply_op(op("move", to_location_id=loc_id, codes=codes))
    assert out["ok"] and len(out["moved"]) == 4
    sold = stock.apply_op(op("sale", payment="CARD", location_id=loc_id, items=[{"code": codes[0]}]))
    assert sold["ok"]
    shelf = stock.default_location()
    back = stock.apply_op(op("move", to_location_id=shelf.id, codes=[codes[1]]))
    assert back["ok"] and back["moved"] == [codes[1]]

    from app.models.stock import Exhibition
    ex = db.session.get(Exhibition, show["id"])
    summary = stock.exhibition_summary(ex)
    assert (summary["taken"], summary["sold"], summary["still_out"]) == (4, 1, 2)
    assert summary["sales_paise"] == 380_000 and summary["cost_paise"] == 209_500
    assert summary["left_paise"] == 380_000 - 209_500 - 500_000

    closed = stock.close_exhibition(ex)
    assert closed["status"] == "CLOSED" and sorted(closed["missing_codes"]) == sorted(codes[2:])
    late = stock.apply_op(op("move", to_location_id=loc_id, codes=[codes[1]]))
    assert not late["ok"] and "closed" in late["error"]


def test_count_marks_missing_and_finds(ctx):
    codes = make_bill()["codes"]
    rack = StockLocation(name=f"Rack test {stock.secrets.token_hex(2)}", kind="SHOP")
    db.session.add(rack)
    db.session.commit()
    stock.apply_op(op("move", to_location_id=rack.id, codes=codes[:3]))

    # codes[3] is on another rack but turns up here; codes[2] is not found.
    result = stock.apply_op(op("count", location_id=rack.id, codes=[codes[0], codes[1], codes[3], "D-0000-9"]))
    assert result["ok"]
    assert result["missing"] == [codes[2]]
    assert result["moved_here"] == [codes[3]]
    assert any("not in the stock list" in p for p in result["problems"])
    assert Piece.query.filter_by(code=codes[2]).one().status == "MISSING"

    found = stock.apply_op(op("move", to_location_id=rack.id, codes=[codes[2]]))
    assert found["ok"] and Piece.query.filter_by(code=codes[2]).one().status == "IN_STOCK"


# ── tags and the website ───────────────────────────────────────────────
def _jpeg():
    buf = io.BytesIO()
    PILImage.new("RGB", (40, 60), (200, 120, 140)).save(buf, format="JPEG")
    return buf.getvalue()


def test_tags_and_photo_publish(ctx):
    saved = make_bill()
    product = Product.query.filter_by(dress_id=saved["products"][0]["dress_id"]).one()
    stock.set_product_photo(product, _jpeg())
    assert product.status == "DRAFT"  # no printed tag yet
    stock.mark_tags_printed(product.pieces.all(), stock.utcnow())
    db.session.commit()
    db.session.refresh(product)
    assert product.status == "PUBLISHED"
    assert all(p.tag_printed_at for p in product.pieces)


def test_home_stats(ctx):
    make_bill()
    home = stock.home_stats()
    assert home["in_stock"] > 0 and home["stock_cost_paise"] > 0 and "margin_today_paise" in home
    assert {a["kind"] for a in home["attention"]} >= {"tags", "photo"}
    worker = stock.home_stats(owner=False)
    assert "stock_cost_paise" not in worker and "margin_today_paise" not in worker
    assert {a["kind"] for a in worker["attention"]} <= stock.WORKER_ATTENTION


def test_phone_stock_list_has_no_costs(ctx):
    make_bill()
    payload = stock.sync_payload(None)
    assert payload["pieces"] and all("k" not in p for p in payload["pieces"])
    assert all("stall_fee_paise" not in e for e in payload["exhibitions"])


def test_tags_op_marks_tags_printed(ctx):
    saved = make_bill()
    result = stock.apply_op({"ref": "tags-op-" + stock.secrets.token_hex(4), "kind": "tags", "codes": saved["codes"] + ["D-99999-1"]})
    assert result["ok"] and result["printed"] == len(saved["codes"])
    assert result["problems"] == ["D-99999-1 is not in the stock list."]
    assert all(p.tag_printed_at for p in Piece.query.filter(Piece.code.in_(saved["codes"])))


def test_seed_demo_keeps_stock(app):
    with app.app_context():
        saved = make_bill()
        product = Product.query.filter_by(dress_id=saved["products"][0]["dress_id"]).one()
        product.status = "PUBLISHED"  # published, no photo: seed-demo used to delete these
        db.session.commit()
        dress_id = product.dress_id
    result = app.test_cli_runner().invoke(args=["seed-demo"])
    assert result.exit_code == 0, result.output
    with app.app_context():
        assert Product.query.filter_by(dress_id=dress_id).first() is not None


# ── HTTP ───────────────────────────────────────────────────────────────
@pytest.fixture
def client(app):
    return app.test_client()


def login(client):
    response = client.post("/team/login", data={"password": PASSWORD})
    assert response.status_code == 302


def unlock(client):
    response = client.post("/team/api/owner/unlock", json={"password": OWNER}, headers={"X-Stock-App": "1"})
    assert response.status_code == 200, response.json
    return response.json


def test_pages_need_sign_in(client):
    assert client.get("/team").status_code == 302
    assert client.get("/team/api/home").status_code == 401
    assert client.post("/team/login", data={"password": "nope"}).status_code == 401
    assert client.get("/team/sw.js").status_code == 200
    assert client.get("/team/manifest.webmanifest").json["start_url"] == "/team"


def test_api_flow_over_http(client, app):
    login(client)
    assert client.get("/team").status_code == 200
    headers = {"X-Stock-App": "1"}
    assert client.post("/team/api/bills", json={}).status_code == 400  # missing header

    bill = {
        "supplier": "Brinda Fashions", "bill_no": "BF-77", "bill_date": "2026-09-01", "total_inr": 9000,
        "lines": [{"title": "Cord set", "quantity": 2, "cost_inr": 1895, "price_inr": 3600, "sizes": {}}],
    }
    saved = client.post("/team/api/bills", json=bill, headers=headers)
    assert saved.status_code == 200, saved.json
    codes = saved.json["codes"]

    sync = client.get("/team/api/sync").json
    assert {p["c"] for p in sync["pieces"]} >= set(codes)
    assert sync["locations"]

    tag = client.get(f"/team/tag/{codes[0]}.svg")
    assert tag.status_code == 200 and tag.mimetype == "image/svg+xml"

    ops = client.post("/team/api/ops", headers=headers, json={"ops": [
        {"ref": "phone-sale-0001", "kind": "sale", "payment": "CASH", "customer_phone": "", "items": [{"code": codes[0]}]},
    ]})
    result = ops.json["results"][0]
    assert result["ok"], result

    shop = {"name": "Rangoli Boutique", "gstin": "36ABCDE1234F1Z5", "address": "Hyderabad"}
    assert client.post("/team/api/shop", headers=headers, json=shop).status_code == 403  # owner only
    unlock(client)
    assert client.post("/team/api/shop", headers=headers, json=shop).status_code == 200
    token = result["sale"]["bill_url"].rsplit("/", 1)[1]
    page = app.test_client().get(f"/bill/{token}")  # public, no sign-in
    assert page.status_code == 200
    assert "36ABCDE1234F1Z5" not in page.text and "GST" not in page.text and result["sale"]["bill_no"] in page.text
    assert app.test_client().get("/bill/not-a-real-token").status_code == 404


    bad_photo = client.post(f"/team/api/products/{saved.json['products'][0]['dress_id']}/photo", headers=headers,
                            data={"photo": (io.BytesIO(b"not a photo"), "x.jpg")}, content_type="multipart/form-data")
    assert bad_photo.status_code == 400


# ── the owner's lock on Master ─────────────────────────────────────────
def test_master_needs_the_owner_password(app):
    client = app.test_client()
    login(client)
    headers = {"X-Stock-App": "1"}
    status = client.get("/team/api/owner").json
    assert status == {"setup": "ready", "unlocked": False, "idle_minutes": 10, "faceid": False}
    for path in ("/team/api/master", "/team/api/exhibitions", "/team/api/reports/pieces"):
        locked = client.get(path)
        assert locked.status_code == 403 and locked.json["error"] == "owner_locked", path
    assert client.post("/team/api/locations", headers=headers, json={"name": "Rack 9"}).status_code == 403
    assert client.get("/team/api/home").status_code == 200  # workers' figures stay open
    assert "stock_cost_paise" not in client.get("/team/api/home").json

    wrong = client.post("/team/api/owner/unlock", headers=headers, json={"password": PASSWORD})
    assert wrong.status_code == 400  # the shop password is not the owner's
    info = unlock(client)
    assert info["unlocked"] and info["grant"]
    master = client.get("/team/api/master")
    assert master.status_code == 200 and "stock_cost_paise" in master.json and "margin_today_paise" in master.json
    assert client.get("/team/api/exhibitions").status_code == 200

    client.post("/team/api/owner/lock", headers=headers, json={})
    assert client.get("/team/api/master").status_code == 403


def test_master_locks_after_ten_idle_minutes(app):
    client = app.test_client()
    login(client)
    unlock(client)
    with client.session_transaction() as sess:
        sess["stock_owner_until"] = sess["stock_owner_until"] - 11 * 60
    assert client.get("/team/api/master").status_code == 403
    assert client.get("/team/api/owner").json["unlocked"] is False

    unlock(client)
    with client.session_transaction() as sess:
        before = sess["stock_owner_until"] = sess["stock_owner_until"] - 5 * 60
    client.get("/team/api/master", headers={"X-Stock-Background": "1"})  # a refresh doesn't keep it open
    with client.session_transaction() as sess:
        assert sess["stock_owner_until"] == before
    client.get("/team/api/master")  # using it does
    with client.session_transaction() as sess:
        assert sess["stock_owner_until"] > before + 4 * 60


def test_a_stale_cookie_cannot_undo_a_lock(app):
    """A sync already on its way when Master locks sends back the old cookie."""
    client = app.test_client()
    login(client)
    unlock(client)
    stale = client.get_cookie("session").value
    assert client.post("/team/api/owner/lock", headers={"X-Stock-App": "1"}).status_code == 200
    client.set_cookie("session", stale)  # the late reply overwrites the lock
    assert client.get("/team/api/master").status_code == 403
    assert client.get("/team/api/owner").json["unlocked"] is False

    unlock(client)  # the password still opens it again
    assert client.get("/team/api/master").status_code == 200


def test_answers_that_change_nothing_send_no_cookie(app):
    """A sync that left before Master was unlocked must not put back the
    locked cookie: only answers that change the session send it."""
    client = app.test_client()
    login(client)
    for path in ("/team/api/home", "/team/api/owner", "/team"):
        response = client.get(path)
        assert response.status_code == 200 and "Set-Cookie" not in response.headers, path
    unlock(client)
    # Using Master keeps it open (that changes the session); a background refresh doesn't.
    assert "Set-Cookie" in client.get("/team/api/master").headers
    assert "Set-Cookie" not in client.get("/team/api/master", headers={"X-Stock-Background": "1"}).headers


def test_the_sign_in_is_renewed_once_a_day(app):
    """With the cookie only sent on a change, the 120 days would run from the
    sign-in. A new day changes the session once, so they run from the last use."""
    client = app.test_client()
    login(client)
    for path in ("/team/api/home", "/team"):  # the app's API and its pages
        with client.session_transaction() as sess:
            sess["stock_day"] -= 1  # yesterday
        renewed = client.get(path)
        assert "Set-Cookie" in renewed.headers and "Expires=" in renewed.headers["Set-Cookie"], path
        with client.session_transaction() as sess:
            assert sess["stock_day"] == int(time.time() // 86400)
        assert "Set-Cookie" not in client.get(path).headers, path  # once a day


def test_counts_and_moves_need_the_owner(app):
    with app.app_context():
        saved = make_bill()
        rack = StockLocation.query.filter(StockLocation.kind != "EXHIBITION").first().id
    client = app.test_client()
    login(client)
    headers = {"X-Stock-App": "1"}

    def send(op):
        return client.post("/team/api/ops", headers=headers, json={"ops": [op]}).json["results"][0]

    move = {"ref": "move-" + stock.secrets.token_hex(6), "kind": "move", "to_location_id": rack, "codes": saved["codes"][:1]}
    refused = send(move)
    assert not refused["ok"] and "owner" in refused["error"]
    assert send({**move, "grant": "123.abc"})["ok"] is False  # a made-up grant

    grant = unlock(client)["grant"]
    client.post("/team/api/owner/lock", headers=headers, json={})
    # Queued while Master was open, sent after it locked: still saved.
    assert send({**move, "grant": grant})["ok"] is True

    old = f"{int(grant.split('.')[0]) - 8 * 24 * 3600}"
    with app.test_request_context():
        from app.blueprints.stock.views import _grant_for, grant_ok
        assert grant_ok(_grant_for(int(old))) is False  # more than a week old

    sale = {"ref": "sale-" + stock.secrets.token_hex(6), "kind": "sale", "payment": "CASH", "items": [{"code": saved["codes"][1]}]}
    assert send(sale)["ok"] is True  # workers sell without the owner


def test_master_stays_shut_without_an_owner_password(app):
    app.config["STOCK_OWNER_PASSWORD"] = ""
    try:
        client = app.test_client()
        login(client)
        assert client.get("/team/api/owner").json["setup"] == "missing"
        refused = client.post("/team/api/owner/unlock", headers={"X-Stock-App": "1"}, json={"password": ""})
        assert refused.status_code == 409
        assert client.get("/team/api/master").status_code == 403
        app.config["STOCK_OWNER_PASSWORD"] = PASSWORD  # the same as the shop password: refused too
        assert client.get("/team/api/owner").json["setup"] == "same"
        assert client.post("/team/api/owner/unlock", headers={"X-Stock-App": "1"}, json={"password": PASSWORD}).status_code == 409
    finally:
        app.config["STOCK_OWNER_PASSWORD"] = OWNER


def test_team_and_master_are_separate_apps(client):
    login(client)
    team = client.get("/team")
    master = client.get("/master")
    assert team.status_code == 200 and master.status_code == 200
    assert b'data-app="team"' in team.data and b"<title>Rangoli Team</title>" in team.data
    assert b'data-app="master"' in master.data and b"<title>Rangoli Master</title>" in master.data
    assert b'href="/master/manifest.webmanifest"' in master.data
    team_app = client.get("/team/manifest.webmanifest").json
    master_app = client.get("/master/manifest.webmanifest").json
    assert (team_app["name"], team_app["start_url"], team_app["scope"]) == ("Rangoli Team", "/team", "/team")
    assert (master_app["name"], master_app["start_url"], master_app["scope"]) == ("Rangoli Master", "/master", "/master")
    team_sw = client.get("/team/sw.js").get_data(as_text=True)
    master_sw = client.get("/master/sw.js").get_data(as_text=True)
    assert "const BASE = '/team'" in team_sw and "rangoli-team-" in team_sw
    assert "const BASE = '/master'" in master_sw and "rangoli-master-" in master_sw


def test_old_stock_links_still_work(client):
    login(client)
    for old, new in [
        ("/stock", "/team"),
        ("/stock/", "/team"),
        ("/stock/login?next=/stock", "/team/login?next=/stock"),
        ("/stock/tag/D-1001-1.svg", "/team/tag/D-1001-1.svg"),
        ("/stock/api/home", "/team/api/home"),
        ("/stock/dashboard", "/master/dashboard"),
        ("/stock/unlock?next=/stock/dashboard", "/master/unlock?next=/stock/dashboard"),
        ("/stock/reports/sales-2026-10.csv", "/master/reports/sales-2026-10.csv"),
    ]:
        response = client.get(old)
        assert response.status_code == 308, old
        assert response.headers["Location"] == new, old
    # A phone with the old app sends its waiting changes to the old address:
    # 308 keeps the POST and its body.
    assert client.post("/stock/api/ops", json={"ops": []}).status_code == 308
    # The old offline copy switches itself off.
    old_sw = client.get("/stock/sw.js")
    assert old_sw.status_code == 200 and "unregister" in old_sw.get_data(as_text=True)


def test_sign_in_only_returns_to_our_own_pages(client):
    for bad in ("https://evil.example/", "//evil.example/team", "/admin", "/teamx"):
        response = client.post("/team/login", data={"password": PASSWORD, "next": bad})
        assert response.status_code == 302 and response.headers["Location"] == "/team", bad
    response = client.post("/team/login", data={"password": PASSWORD, "next": "/master/dashboard"})
    assert response.headers["Location"] == "/master/dashboard"
