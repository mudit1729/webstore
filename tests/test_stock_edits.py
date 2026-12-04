"""Owner edits on the laptop: change a piece, website on/off, fix or cancel a sale."""
import io
from datetime import timedelta

import pytest
from PIL import Image as PILImage

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.audit_log import AuditLog
from app.models.product import Product
from app.models.stock import Piece, Sale, SaleItem, StockEdit, StockLocation, StockMove, SupplierBill
from app.services import stock_edits as edits
from app.services import stock_service as stock
from app.services.stock_service import StockError

PASSWORD = "shop-password-for-edit-tests"
OWNER = "owner-password-for-edit-tests"
HEADERS = {"X-Stock-App": "1"}


@pytest.fixture
def app(tmp_path):
    class EditConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'store.db'}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = OWNER
        GEMINI_API_KEY = ""

    config_map["edit-test"] = EditConfig
    flask_app = create_app("edit-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("edit-test", None)


def pieces(quantity=4, price=3800, supplier="Manya Fashions", bill_date="2026-08-03", **extra):
    saved = stock.save_bill({
        "supplier": supplier, "bill_no": f"B-{stock.secrets.token_hex(3)}", "bill_date": bill_date,
        "total_inr": 9000,
        "lines": [{"title": "Salwar suit", "hsn": "6204", "quantity": quantity, "cost_inr": 2000, "gst_rate": 5,
                   "price_inr": price, "sizes": {"M": quantity}}],
        **extra,
    })
    return saved["codes"]


def op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


def sell(codes, **fields):
    result = stock.apply_op(op("sale", payment=fields.pop("payment", "CARD"),
                               items=[{"code": c} for c in codes], **fields))
    assert result["ok"], result
    return result["sale"]


def exchange(bill_no, returns, items, payment="UPI", **fields):
    return stock.apply_op(op("exchange", exchange_of=bill_no, returns=returns, items=items, payment=payment, **fields))


def piece(code):
    return Piece.query.filter_by(code=code).one()


def sale_of(bill):
    return Sale.query.filter_by(bill_no=bill["bill_no"]).one()


def jpeg():
    out = io.BytesIO()
    PILImage.new("RGB", (40, 40), "white").save(out, "JPEG")
    return out.getvalue()


def error(fn, *args):
    with pytest.raises(StockError) as caught:
        fn(*args)
    db.session.rollback()
    return str(caught.value)


def history(detail, kind=None):
    return [h for h in detail["history"] if kind is None or h["kind"] == kind]


def today():
    return stock.ist_day(stock.utcnow())


def rack(name):
    return stock.add_location(name)["id"]


# ── edit_piece ────────────────────────────────────────────────────────
def test_title_description_size_price(app):
    a, b = pieces(2)
    stale = stock.utcnow() - timedelta(days=3)
    Piece.query.update({Piece.updated_at: stale})
    db.session.commit()

    detail = edits.edit_piece(a, {"title": "  Cotton   kurti ", "description": "Soft cotton", "size": " xl ", "price_inr": "4,200"})
    assert detail["title"] == "Cotton kurti" and detail["size"] == "XL" and detail["price_paise"] == 420_000
    product = piece(a).product
    assert product.title == "Cotton kurti" and product.description == "Soft cotton"
    assert piece(b).updated_at.replace(tzinfo=None) > stale.replace(tzinfo=None) + timedelta(days=1)  # phones see the new name
    assert piece(b).size == "M" and piece(b).price_paise == 380_000  # sibling untouched

    piece_lines = [c for h in history(detail, "PIECE") for c in h["changes"]]
    design_lines = [c for h in history(detail, "DESIGN") for c in h["changes"]]
    assert "Size: M → XL" in piece_lines
    assert any(c.startswith("Selling price:") and "→" in c for c in piece_lines)
    assert any("Cotton kurti" in c and c.startswith("Name:") for c in design_lines)
    assert "Words on the website changed" in design_lines
    # the same design shows in the other piece's history too
    assert history(edits.piece_detail(b), "DESIGN") and not history(edits.piece_detail(b), "PIECE")


def test_blank_title_and_bad_price_refused(app):
    code = pieces(1)[0]
    assert "name" in error(edits.edit_piece, code, {"title": "  "})
    assert "selling price" in error(edits.edit_piece, code, {"price_inr": "abc"})
    assert "selling price" in error(edits.edit_piece, code, {"price_inr": 0})
    assert "10,00,000" in error(edits.edit_piece, code, {"price_inr": 2_000_000})
    assert "not in the stock list" in error(edits.edit_piece, "D-9999-9", {"size": "L"})
    assert "could not be read" in error(edits.edit_piece, code, ["x"])
    assert piece(code).price_paise == 380_000


def test_nothing_changed_note(app):
    code = pieces(1)[0]
    before = StockEdit.query.count()
    detail = edits.edit_piece(code, {"size": "M", "price_inr": 3800, "title": "Salwar suit", "status": "IN_STOCK"})
    assert detail["note"] == "Nothing was changed."
    assert StockEdit.query.count() == before
    assert "note" not in edits.piece_detail(code)


def test_cost_updates_bills_and_exchange_lines(app):
    a, b = pieces(2)
    bill = sell([a])
    swap = exchange(bill["bill_no"], [a], [{"code": b}])
    assert swap["ok"], swap
    items = {(i.sale_id, i.code): i for i in SaleItem.query.all()}
    original = items[(sale_of(bill).id, a)]
    assert original.cost_paise == 200_000
    returned = next(i for i in SaleItem.query.filter_by(code=a) if i.price_paise < 0)
    assert returned.cost_paise == -200_000

    edits.edit_piece(a, {"cost_inr": 2500})
    assert piece(a).cost_paise == 250_000
    assert original.cost_paise == 250_000
    assert returned.cost_paise == -250_000
    assert SaleItem.query.filter_by(code=b).one().cost_paise == 200_000  # another piece's lines untouched
    assert "Cost:" in history(edits.piece_detail(a), "PIECE")[0]["changes"][0]
    assert edits.edit_piece(a, {"cost_inr": 0})["cost_paise"] == 0  # free gift cost allowed
    assert "cost" in error(edits.edit_piece, a, {"cost_inr": -5}).lower()


def test_supplier_change_moves_the_whole_supplier_bill(app):
    a, b = pieces(2)
    other = pieces(1, supplier="Aarna Textiles")[0]
    detail = edits.edit_piece(a, {"supplier": "Shree Sarees"})
    assert detail["supplier"] == "Shree Sarees"
    assert piece(b).bill.supplier.name == "Shree Sarees"  # same supplier bill
    assert piece(other).bill.supplier.name == "Aarna Textiles"
    assert "all 2 pieces on that bill" in history(detail, "PIECE")[0]["changes"][0]
    assert edits.edit_piece(a, {"supplier": "shree sarees"}).get("note") == "Nothing was changed."
    assert "supplier" in error(edits.edit_piece, a, {"supplier": " "}).lower()
    lone = piece(other)
    lone.bill_id = None
    db.session.commit()
    assert "no supplier" in error(edits.edit_piece, other, {"supplier": "X Co"})


def test_received_on_rules(app):
    a, b = pieces(2, bill_date="2026-08-03")
    d = edits.edit_piece(a, {"received_on": "2026-08-10"})
    assert d["received"] == "2026-08-10"
    assert history(d, "PIECE")[0]["changes"][0].startswith("Came in:") and "10 Aug 2026" in history(d, "PIECE")[0]["changes"][0]
    assert edits.edit_piece(a, {"received_on": "2026-08-10"}).get("note") == "Nothing was changed."
    assert "future" in error(edits.edit_piece, a, {"received_on": (today() + timedelta(days=1)).isoformat()})
    assert "supplier's bill" in error(edits.edit_piece, a, {"received_on": "2026-08-02"})
    assert "too far back" in error(edits.edit_piece, a, {"received_on": "2025-12-31"})
    assert "Not a date" in error(edits.edit_piece, a, {"received_on": "yesterday"})
    # today is fine (and never later than now)
    d = edits.edit_piece(b, {"received_on": today().isoformat()})
    assert d["received"] == today().isoformat()
    assert piece(b).received_at.replace(tzinfo=None) <= stock.utcnow().replace(tzinfo=None) + timedelta(seconds=2)
    # a sold piece can't have come in after it was sold
    sold = sell([a], at="2026-09-01T10:00:00+05:30")
    assert sold
    assert "after the day it was sold" in error(edits.edit_piece, a, {"received_on": "2026-09-05"})
    assert edits.edit_piece(a, {"received_on": "2026-09-01"})["received"] == "2026-09-01"


def test_status_missing_found_and_sold_refused(app):
    a, b = pieces(2)
    d = edits.edit_piece(a, {"status": "MISSING"})
    assert d["status"] == "MISSING" and d["status_label"] == "Missing"
    assert history(d, "PIECE")[0]["changes"] == ["In stock → Missing"]
    assert StockMove.query.filter_by(piece_id=piece(a).id).order_by(StockMove.id.desc()).first().reason == "MISSING"
    d = edits.edit_piece(a, {"status": "in_stock"})
    assert d["status"] == "IN_STOCK" and history(d, "PIECE")[0]["changes"] == ["Missing → In stock"]
    assert StockMove.query.filter_by(piece_id=piece(a).id).order_by(StockMove.id.desc()).first().reason == "FOUND"
    assert "Choose In stock or Missing" in error(edits.edit_piece, a, {"status": "SOLD"})
    assert "Choose In stock or Missing" in error(edits.edit_piece, a, {"status": "gone"})
    sell([b])
    assert "is sold" in error(edits.edit_piece, b, {"status": "MISSING"})
    assert "is sold" in error(edits.edit_piece, b, {"location_id": rack("Rack Z")})
    assert piece(b).status == "SOLD"


def test_missing_pieces_leave_website_price_and_all_missing_sells_out(app):
    a, b = pieces(2)
    product = piece(a).product
    stock.set_product_photo(product, jpeg())
    edits.set_on_website(product.dress_id, True)
    edits.edit_piece(a, {"price_inr": 3000})
    assert product.price_inr == 300_000  # lowest in-stock
    edits.edit_piece(a, {"status": "MISSING"})
    assert product.price_inr == 380_000  # the missing one no longer counts
    edits.edit_piece(b, {"status": "MISSING"})
    assert product.status == "SOLD_OUT"
    edits.edit_piece(b, {"status": "IN_STOCK"})
    assert product.status == "PUBLISHED"


def test_location_moves_and_reasons(app):
    a = pieces(1)[0]
    rack2 = rack("Rack 2")
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01", "end": "2026-12-20"})
    reasons = lambda: [m.reason for m in StockMove.query.filter_by(piece_id=piece(a).id).order_by(StockMove.id)]

    d = edits.edit_piece(a, {"location_id": rack2})
    assert d["place"] == "Rack 2" and d["location_id"] == rack2
    assert history(d, "PIECE")[0]["changes"][0].endswith("→ Rack 2")
    assert reasons()[-1] == "MOVED"
    d = edits.edit_piece(a, {"location_id": show["location_id"]})
    assert reasons()[-1] == "EXHIBITION_OUT" and d["place"].startswith("Hilife")
    d = edits.edit_piece(a, {"location_id": rack2})
    assert reasons()[-1] == "EXHIBITION_IN"
    assert edits.edit_piece(a, {"location_id": rack2}).get("note") == "Nothing was changed."
    n = len(reasons())
    edits.edit_piece(a, {"location_id": show["location_id"]})
    stock.close_exhibition(stock.Exhibition.query.get(show["id"]))
    assert error(edits.edit_piece, a, {"location_id": show["location_id"]})
    assert "no longer exists" in error(edits.edit_piece, a, {"location_id": 99999})
    assert len(reasons()) > n
    # closed exhibitions are not offered as places
    assert show["location_id"] not in [p["id"] for p in edits.piece_detail(a)["places"]]
    assert rack2 in [p["id"] for p in edits.piece_detail(a)["places"]]


def test_closed_exhibition_refused(app):
    a, b = pieces(2)
    show = stock.create_exhibition({"name": "Kala", "start": "2026-12-01", "end": "2026-12-02"})
    stock.close_exhibition(stock.Exhibition.query.get(show["id"]))
    assert "closed" in error(edits.edit_piece, b, {"location_id": show["location_id"]})
    assert piece(b).location_id != show["location_id"]


def test_reprint_tag(app):
    a, b = pieces(2)
    piece(a).tag_printed_at = stock.utcnow()
    db.session.commit()
    d = edits.edit_piece(a, {"reprint_tag": True})
    assert d["tag_printed"] is False and piece(a).tag_printed_at is None
    assert "New tag asked for" in history(d, "PIECE")[0]["changes"][0]
    # nothing to do when the tag was never printed
    assert edits.edit_piece(b, {"reprint_tag": True}).get("note") == "Nothing was changed."
    assert edits.edit_piece(a, {"reprint_tag": True}).get("note") == "Nothing was changed."


def test_website_price_follows_lowest_in_stock(app):
    a, b, c = pieces(3)
    product = piece(a).product
    edits.edit_piece(b, {"price_inr": 3000})
    assert product.price_inr == 300_000
    edits.edit_piece(b, {"price_inr": 5000})
    assert product.price_inr == 380_000
    sell([a, c])
    edits.edit_piece(a, {"price_inr": 100})  # sold: doesn't count for the website
    assert product.price_inr == 500_000


def test_piece_detail_shape(app):
    a, b = pieces(2)
    d = edits.piece_detail(a.lower())
    assert d["code"] == a and d["supplier"] == "Manya Fashions" and d["design_pieces"] == 2
    assert d["supplier_bill"]["pieces"] == 2 and d["supplier_bill"]["date"] == "2026-08-03"
    assert d["can_remove"] is True and d["sale"] is None and d["sold"] is None
    assert d["website"]["status"] == "DRAFT" and d["website"]["label"] == "Not on the website yet"
    assert "Manya Fashions" in d["suppliers"] and d["places"]
    sell([a])
    d = edits.piece_detail(a)
    assert d["status"] == "SOLD" and d["can_remove"] is False and d["sale"]["bill_no"] and d["location_id"] is None
    assert d["place"] == "" and d["sold"] == today().isoformat()


# ── remove_piece ──────────────────────────────────────────────────────
def test_remove_piece(app):
    a, b = pieces(2)
    pid = piece(a).id
    edits.edit_piece(a, {"location_id": rack("Rack 2")})
    assert StockMove.query.filter_by(piece_id=pid).count() >= 2
    result = edits.remove_piece(a)
    assert result["removed"] == a
    assert Piece.query.filter_by(code=a).first() is None
    assert StockMove.query.filter_by(piece_id=pid).count() == 0
    row = StockEdit.query.filter_by(kind="PIECE_REMOVED").one()
    assert row.code == a and row.piece_id == pid and row.changes[0].startswith(f"Removed {a} (Salwar suit, size M")
    assert edits.removed_since(stock.utcnow() - timedelta(minutes=5)) == [a]
    assert edits.removed_since(stock.utcnow() + timedelta(minutes=5)) == []
    assert "not in the stock list" in error(edits.remove_piece, a)
    assert piece(b)  # the rest of the design stays


def test_remove_refused_when_on_a_bill_even_exchanged_back(app):
    a, b, c = pieces(3)
    sell([a])
    assert "can't be removed" in error(edits.remove_piece, a)
    bill = Sale.query.one()
    assert exchange(bill.bill_no, [a], [{"code": b}])["ok"]
    assert piece(a).status == "IN_STOCK"
    assert edits.piece_detail(a)["can_remove"] is False
    assert "can't be removed" in error(edits.remove_piece, a)
    assert "can't be removed" in error(edits.remove_piece, b)
    assert piece(a)


def test_remove_last_piece_hides_published_design(app):
    (a,) = pieces(1)
    product = piece(a).product
    stock.set_product_photo(product, jpeg())
    edits.set_on_website(product.dress_id, True)
    assert product.status == "PUBLISHED"
    edits.remove_piece(a)
    assert db.session.get(Product, product.id).status == "HIDDEN"
    assert AuditLog.query.filter_by(action="HIDE", product_id=product.id).count() >= 1


def test_remove_one_of_many_updates_website_price(app):
    a, b = pieces(2)
    edits.edit_piece(a, {"price_inr": 3000})
    product = piece(a).product
    assert product.price_inr == 300_000
    edits.remove_piece(a)
    assert product.price_inr == 380_000


# ── website ───────────────────────────────────────────────────────────
def test_website_needs_photo_and_publishes(app):
    a, b = pieces(2)
    product = piece(a).product
    did = product.dress_id
    assert "no photo" in error(edits.set_on_website, did, True)
    assert product.status != "PUBLISHED"
    stock.set_product_photo(product, jpeg())
    out = edits.set_on_website(did.lower(), True)
    assert out["website"]["status"] == "PUBLISHED" and out["website"]["on"] and out["website"]["page_url"].endswith(f"/d/{did}")
    assert out["website"]["has_photo"] and out["website"]["photo_url"].startswith(f"/team/api/products/{did}/photo?v=")
    assert out["website"]["in_stock"] == 2
    assert AuditLog.query.filter_by(action="PUBLISH", product_id=product.id).count() == 1
    assert history(edits.piece_detail(a), "DESIGN")[0]["changes"] == ["Put on the website"]
    assert edits.set_on_website(did, True)["note"] == "It is already on the website."
    assert AuditLog.query.filter_by(action="PUBLISH", product_id=product.id).count() == 1
    assert "No design called" in error(edits.set_on_website, "D-0000", True)


def test_website_sold_out_and_take_off(app):
    (a,) = pieces(1)
    product = piece(a).product
    did = product.dress_id
    stock.set_product_photo(product, jpeg())
    sell([a])
    out = edits.set_on_website(did, True)
    assert out["website"]["status"] == "SOLD_OUT" and out["website"]["on"]
    assert "none in stock" in history(edits.piece_detail(a), "DESIGN")[0]["changes"][0]
    off = edits.set_on_website(did, False)
    assert off["website"]["status"] == "HIDDEN" and off["website"]["page_url"] is None and not off["website"]["on"]
    assert AuditLog.query.filter_by(action="HIDE", product_id=product.id).count() == 1
    assert edits.set_on_website(did, False)["note"] == "It is not on the website."
    # a hidden design isn't re-published by a piece coming back into stock
    stock.refresh_product(product)
    assert product.status == "HIDDEN"
    again = edits.set_on_website(did, True)
    assert again["website"]["status"] == "SOLD_OUT"
    assert AuditLog.query.filter_by(action="UNHIDE", product_id=product.id).count() == 1


def test_hidden_design_stays_hidden_when_stock_returns(app):
    a, b = pieces(2)
    product = piece(a).product
    stock.set_product_photo(product, jpeg())
    edits.set_on_website(product.dress_id, True)
    edits.set_on_website(product.dress_id, False)
    edits.edit_piece(a, {"status": "MISSING"})
    edits.edit_piece(b, {"status": "MISSING"})
    edits.edit_piece(a, {"status": "IN_STOCK"})
    assert product.status == "HIDDEN"
    # draft designs also stay as they are
    c = pieces(1)[0]
    cp = piece(c).product
    edits.edit_piece(c, {"price_inr": 3900})
    assert cp.status not in ("PUBLISHED", "SOLD_OUT")


# ── fix_sale ──────────────────────────────────────────────────────────
def test_fix_name_phone_payment(app):
    a, b = pieces(2)
    bill = sell([a, b], customer_name="Priya", customer_phone="9876543210")
    sid = sale_of(bill).id
    d = edits.fix_sale(sid, {"customer_name": " Priya  Sharma ", "customer_phone": "+1 (415) 555-0123", "payment": "upi"})
    assert d["customer_name"] == "Priya Sharma" and d["customer_phone"] == "14155550123"
    assert d["payment"] == "UPI" and d["payment_label"] == "Google Pay"
    lines = history(d, "SALE")[0]["changes"]
    assert "Customer's name: Priya → Priya Sharma" in lines
    assert "Phone number: 919876543210 → 14155550123" in lines
    assert "Paid by: Card → Google Pay" in lines
    d = edits.fix_sale(sid, {"customer_phone": "", "customer_name": ""})
    assert d["customer_phone"] == "" and d["customer_name"] == ""
    assert edits.fix_sale(sid, {"customer_phone": "9876543210"})["customer_phone"] == "919876543210"
    assert "country code" in error(edits.fix_sale, sid, {"customer_phone": "+1 23"})
    assert "Choose how" in error(edits.fix_sale, sid, {"payment": "BARTER"})
    assert "Choose how" in error(edits.fix_sale, sid, {"payment": "EVEN"})
    assert edits.fix_sale(sid, {"payment": "UPI"}).get("note") == "Nothing was changed."
    assert "not found" in error(edits.fix_sale, 999999, {})
    assert "not found" in error(edits.fix_sale, "x", {})
    assert "could not be read" in error(edits.fix_sale, sid, "nope")


def test_fix_place_home_and_exhibition(app):
    (a,) = pieces(1)
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01", "end": "2026-12-20"})
    bill = sell([a])
    sale = sale_of(bill)
    assert edits.sale_detail(sale.id)["place"] == "Home"
    d = edits.fix_sale(sale.id, {"location_id": show["location_id"]})
    assert d["place"].startswith("Hilife") and d["location_id"] == show["location_id"]
    assert Sale.query.get(sale.id).exhibition_id == show["id"]
    assert history(d, "SALE")[0]["changes"][0] == f"Sold at: Home → {d['place']}"
    d = edits.fix_sale(sale.id, {"location_id": ""})
    assert d["place"] == "Home" and d["location_id"] == "" and Sale.query.get(sale.id).exhibition_id is None
    # a rack in the shop means Home
    d = edits.fix_sale(sale.id, {"location_id": rack("Rack 9")})
    assert d["place"] == "Home" and d.get("note") == "Nothing was changed."
    # a closed exhibition can still be chosen for a past sale
    stock.close_exhibition(stock.Exhibition.query.get(show["id"]))
    assert edits.fix_sale(sale.id, {"location_id": show["location_id"]})["place"].startswith("Hilife")
    assert [p["name"] for p in d["places"]][0] == "Home" and len(d["places"]) == 2


def test_fix_prices_recompute_totals(app):
    a, b = pieces(2)
    bill = sell([a, b])
    sale = sale_of(bill)
    d = edits.fix_sale(sale.id, {"prices": {a.lower(): "3,500", b: 7000}})
    sale = Sale.query.get(sale.id)
    assert sale.total_paise == 350_000 + 700_000 == d["total_paise"]
    items = {i.code: i for i in sale.items}
    assert items[a].price_paise == 350_000 and items[a].gst_rate == stock.gst_rate_for(350_000)
    assert items[b].gst_rate == stock.gst_rate_for(700_000)
    assert sale.taxable_paise == sum(i.taxable_paise for i in sale.items)
    assert sale.gst_paise == sum(i.gst_paise for i in sale.items)
    assert items[a].taxable_paise + items[a].gst_paise == 350_000
    assert sale.taxable_paise + sale.gst_paise == sale.total_paise
    assert piece(a).price_paise == 380_000  # the tag price doesn't change
    assert any(c.startswith(f"Price of {a}:") for c in history(d, "SALE")[0]["changes"])
    assert f"{b} is not on bill" not in error(edits.fix_sale, sale.id, {"prices": {"D-0000-1": 100}})
    assert "price" in error(edits.fix_sale, sale.id, {"prices": {a: 0}})
    assert "10,00,000" in error(edits.fix_sale, sale.id, {"prices": {a: 3_000_000}})
    assert "could not be read" in error(edits.fix_sale, sale.id, {"prices": [1]})
    assert Sale.query.get(sale.id).total_paise == 1_050_000


def test_take_a_piece_off_puts_it_back_on_its_rack(app):
    a, b = pieces(2)
    rack2 = rack("Rack 2")
    edits.edit_piece(a, {"location_id": rack2})
    bill = sell([a, b])
    sale = sale_of(bill)
    pid = piece(a).id
    assert StockMove.query.filter_by(piece_id=pid, reason="SOLD").count() == 1
    d = edits.fix_sale(sale.id, {"remove": [a.lower()]})
    p = piece(a)
    assert p.status == "IN_STOCK" and p.location_id == rack2 and p.sold_at is None and p.sale_id is None
    assert StockMove.query.filter_by(piece_id=pid, reason="SOLD").count() == 0
    assert [i["code"] for i in d["items"]] == [b] and d["total_paise"] == 380_000
    assert Sale.query.get(sale.id).taxable_paise + Sale.query.get(sale.id).gst_paise == 380_000
    assert f"Took off {a}" in history(d, "SALE")[0]["changes"][0] and "Rack 2" in history(d, "SALE")[0]["changes"][0]
    assert piece(b).status == "SOLD"
    assert "not on bill" in error(edits.fix_sale, sale.id, {"remove": [a]})
    assert "at least one piece" in error(edits.fix_sale, sale.id, {"remove": [b]})
    assert piece(b).status == "SOLD"
    assert "could not be read" in error(edits.fix_sale, sale.id, {"remove": "x"})


def test_take_off_after_exhibition_closed_goes_to_default_rack(app):
    a, b = pieces(2)
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01", "end": "2026-12-02"})
    edits.edit_piece(a, {"location_id": show["location_id"]})
    bill = sell([a, b], location_id=show["location_id"])
    stock.close_exhibition(stock.Exhibition.query.get(show["id"]))
    sale = sale_of(bill)
    d = edits.fix_sale(sale.id, {"remove": [a]})
    p = piece(a)
    assert p.status == "IN_STOCK" and p.location_id == stock.default_location().id
    assert StockMove.query.filter_by(piece_id=p.id, reason="SOLD").count() == 0
    assert StockMove.query.filter_by(piece_id=p.id, reason="MOVED").count() == 1
    assert stock.default_location().name in history(d, "SALE")[0]["changes"][0]


def test_add_a_piece_to_a_sale(app):
    a, b, c = pieces(3)
    bill = sell([a], customer_name="Anu")
    sale = sale_of(bill)
    sale_time = sale.sold_at
    d = edits.fix_sale(sale.id, {"add": [b.lower()], "prices": {}})
    p = piece(b)
    assert p.status == "SOLD" and p.sale_id == sale.id and p.sold_at == sale_time
    move = StockMove.query.filter_by(piece_id=p.id, reason="SOLD").one()
    assert move.client_ref == sale.client_ref
    assert [i["code"] for i in d["items"]] == [a, b] and d["total_paise"] == 760_000
    assert f"Added {b}" in history(d, "SALE")[0]["changes"][0]
    # and it can be taken off again like any other
    d = edits.fix_sale(sale.id, {"remove": [b]})
    assert piece(b).status == "IN_STOCK" and d["total_paise"] == 380_000
    # adding a piece marked missing sells it
    edits.edit_piece(c, {"status": "MISSING"})
    assert [i["code"] for i in edits.fix_sale(sale.id, {"add": [c]})["items"]] == [a, c]
    # adding a piece already on the bill changes nothing
    assert edits.fix_sale(sale.id, {"add": [a]}).get("note") == "Nothing was changed."
    other = pieces(1)[0]
    sell([other])
    assert "already sold" in error(edits.fix_sale, sale.id, {"add": [other]})
    assert "not in the stock list" in error(edits.fix_sale, sale.id, {"add": ["D-0000-1"]})
    assert "could not be read" in error(edits.fix_sale, sale.id, {"add": "x"})
    assert piece(other).sale_id != sale.id


def test_add_a_sold_piece_refused_and_nothing_half_done(app):
    a, b, c = pieces(3)
    first = sale_of(sell([a]))
    second = sale_of(sell([b]))
    msg = error(edits.fix_sale, first.id, {"customer_name": "Zed", "add": [c, b]})
    assert b in msg
    db.session.expire_all()
    assert Sale.query.get(first.id).customer_name == ""
    assert piece(c).status == "IN_STOCK" and piece(b).sale_id == second.id


def test_fix_refused_on_cancelled_and_exchange_bills(app):
    a, b, c = pieces(3)
    cancelled = sale_of(sell([a]))
    edits.cancel_sale(cancelled.id)
    assert "is cancelled" in error(edits.fix_sale, cancelled.id, {"customer_name": "X"})

    bill = sell([b])
    swap = exchange(bill["bill_no"], [b], [{"code": c}])
    assert swap["ok"], swap
    ex = sale_of(swap["sale"])
    assert edits.fix_sale(ex.id, {"customer_name": "Meera", "customer_phone": "9876543210"})["customer_name"] == "Meera"
    for fields in ({"payment": "CASH"}, {"prices": {c: 1000}}, {"remove": [c]}, {"add": [a]}, {"location_id": rack("Rack 3")}):
        assert "only the customer's name and number" in error(edits.fix_sale, ex.id, fields)
    # same place sent back with the name is fine
    assert edits.fix_sale(ex.id, {"location_id": "", "customer_name": "Meera K"})["customer_name"] == "Meera K"
    assert Sale.query.get(ex.id).payment == "EVEN" and piece(c).status == "SOLD"


def test_lines_exchanged_later_are_locked(app):
    a, b, c, d_ = pieces(4)
    bill = sell([a, b])
    sale = sale_of(bill)
    assert exchange(bill["bill_no"], [a], [{"code": c}])["ok"]
    detail = edits.sale_detail(sale.id)
    line = next(i for i in detail["items"] if i["code"] == a)
    assert line["locked"] and line["exchanged"]["bill_no"] and not next(i for i in detail["items"] if i["code"] == b)["locked"]
    assert "exchanged later" in error(edits.fix_sale, sale.id, {"prices": {a: 1000}})
    assert "exchanged later" in error(edits.fix_sale, sale.id, {"remove": [a]})
    # unchanged price for a locked line is a harmless no-op, other lines still editable
    assert edits.fix_sale(sale.id, {"prices": {a: 3800, b: 3000}})["total_paise"] == 380_000 + 300_000
    assert piece(a).status == "IN_STOCK" and not detail["can_cancel"]


# ── cancel_sale and the list ──────────────────────────────────────────
def test_cancel_sale(app):
    a, b = pieces(2)
    rack2 = rack("Rack 2")
    edits.edit_piece(a, {"location_id": rack2})
    bill = sell([a, b], customer_name="Meera", customer_phone="9876543210")
    sale = sale_of(bill)
    assert edits.sale_detail(sale.id)["can_cancel"] is True
    d = edits.cancel_sale(sale.id)
    assert d["cancelled"] and d["cancelled_at"] and d["bill_no"] == bill["bill_no"] and not d["can_cancel"]
    assert piece(a).status == "IN_STOCK" and piece(a).location_id == rack2 and piece(a).sale_id is None
    assert piece(b).status == "IN_STOCK" and piece(b).location_id == stock.default_location().id
    assert StockMove.query.filter_by(reason="SOLD").count() == 0
    row = history(d, "SALE_CANCELLED")[0]
    assert row["changes"][0].startswith(f"Cancelled bill {bill['bill_no']}") and len(row["changes"]) == 3
    assert "already cancelled" in error(edits.cancel_sale, sale.id)
    assert Sale.query.get(sale.id).cancelled_at is not None and Sale.query.count() == 1
    # the pieces can be sold again on a new bill
    again = sell([a])
    assert again["bill_no"] != bill["bill_no"]


def test_cancel_refused_for_exchange_and_exchanged_later(app):
    a, b, c = pieces(3)
    bill = sell([a, b])
    swap = exchange(bill["bill_no"], [a], [{"code": c}])["sale"]
    assert "exchanged later" in error(edits.cancel_sale, sale_of(bill).id)
    assert "An exchange can't be cancelled" in error(edits.cancel_sale, sale_of(swap).id)
    assert Sale.query.filter(Sale.cancelled_at.isnot(None)).count() == 0
    d = edits.sale_detail(sale_of(swap).id)
    assert d["exchange_of"] == bill["bill_no"] and d["why_not_cancel"]
    assert edits.sale_detail(sale_of(bill).id)["exchanges"][0]["bill_no"] == swap["bill_no"]
    # profit: an exchange bill's cost is the sum of its lines (return negative)
    assert d["cost_paise"] == 0


def test_sales_list_search(app):
    a, b, c = pieces(3)
    one = sell([a, b], customer_name="Meera Reddy", customer_phone="+1 (415) 555-0123")
    two = sell([c], customer_name="Anu", customer_phone="9876543210")
    n1 = int(one["bill_no"].rsplit("/", 1)[1])

    def bills(q=""):
        return [s["bill_no"] for s in edits.sales_list(q)["sales"]]

    assert bills() == [two["bill_no"], one["bill_no"]]  # newest first
    assert bills(one["bill_no"]) == [one["bill_no"]]
    assert bills(one["bill_no"].lower()) == [one["bill_no"]]
    assert bills(one["bill_no"].rsplit("/", 1)[1]) == [one["bill_no"]]  # "0001"
    assert bills(str(n1)) == [one["bill_no"]]
    assert bills(b.lower()) == [one["bill_no"]]
    assert bills("meera") == [one["bill_no"]]
    assert bills("415 555 0123") == [one["bill_no"]]
    assert bills("5550123") == [one["bill_no"]]
    assert bills("98765 43210") == [two["bill_no"]]
    assert bills("nobody") == []
    assert bills("%") == [] and bills("_") == []
    row = edits.sales_list()["sales"][1]
    assert row["codes"] == [a, b] and row["pieces"] == 2 and row["place"] == "Home" and row["cancelled"] is False
    assert row["payment_label"] == "Card" and row["total_paise"] == 760_000 and row["exchange_of"] is None
    edits.cancel_sale(sale_of(one).id)
    assert next(s for s in edits.sales_list("meera")["sales"])["cancelled"] is True
    assert edits.sales_list()["limit"] == edits.SALES_LIMIT


def test_sale_detail_shape(app):
    a, b = pieces(2)
    bill = sell([a, b])
    d = edits.sale_detail(sale_of(bill).id)
    assert d["bill_url"] == bill["bill_url"] and d["payments"] == [
        {"id": "CARD", "name": "Card"}, {"id": "UPI", "name": "Google Pay"}, {"id": "CASH", "name": "Cash"}]
    assert d["items"][0]["cost_paise"] == 200_000 and d["cost_paise"] == 400_000
    assert d["why_not_cancel"] == "" and d["history"] == [] and d["places"][0] == {"id": "", "name": "Home"}


# ── routes ────────────────────────────────────────────────────────────
def signed_in(app):
    client = app.test_client()
    assert client.post("/team/login", data={"password": PASSWORD}).status_code in (200, 302)
    return client


def unlock(client):
    response = client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS)
    assert response.status_code == 200, response.json


def test_routes_need_sign_in_and_unlock(app):
    a, b = pieces(2)
    sid = sale_of(sell([b])).id
    did = piece(a).product.dress_id
    calls = [
        ("get", f"/team/api/pieces/{a}"), ("post", f"/team/api/pieces/{a}"),
        ("post", f"/team/api/pieces/{a}/remove"), ("post", f"/team/api/products/{did}/website"),
        ("get", f"/team/api/products/{did}/photo"), ("get", "/team/api/sales"),
        ("get", f"/team/api/sales/{sid}"), ("post", f"/team/api/sales/{sid}/fix"),
        ("post", f"/team/api/sales/{sid}/cancel"),
    ]
    out = app.test_client()
    for method, url in calls:
        assert getattr(out, method)(url, json={}, headers=HEADERS).status_code == 401, url
    client = signed_in(app)
    for method, url in calls:
        if url.endswith("/photo"):
            continue  # plain sign-in is enough for the photo
        response = getattr(client, method)(url, json={}, headers=HEADERS)
        assert response.status_code == 403 and response.json["error"] == "owner_locked", url
    assert client.get(f"/team/api/products/{did}/photo").status_code == 404
    unlock(client)
    for method, url in calls:
        if method == "post":
            assert getattr(client, method)(url, json={}).status_code == 400, url  # no app header
    assert client.get(f"/team/api/pieces/{a}").status_code == 200
    assert piece(a)


def test_routes_piece_and_website(app):
    a, b = pieces(2)
    product = piece(a).product
    did = product.dress_id
    client = signed_in(app)
    unlock(client)
    d = client.get(f"/team/api/pieces/{a}").json
    assert d["code"] == a and d["dress_id"] == did and d["history"] == []
    d = client.post(f"/team/api/pieces/{a}", json={"size": "l", "price_inr": 4000}, headers=HEADERS).json
    assert d["size"] == "L" and d["price_paise"] == 400_000 and d["history"]
    r = client.post(f"/team/api/pieces/{a}", json={"price_inr": "free"}, headers=HEADERS)
    assert r.status_code == 400 and "selling price must be a number" in r.json["error"]
    r = client.post(f"/team/api/pieces/{a}", data="not json", headers=HEADERS)
    assert r.status_code == 400 and "JSON" in r.json["error"]
    assert client.get("/team/api/pieces/D-0000-1").status_code == 400
    # website
    r = client.post(f"/team/api/products/{did}/website", json={"on": True}, headers=HEADERS)
    assert r.status_code == 400 and "no photo" in r.json["error"]
    stock.set_product_photo(product, jpeg())
    db.session.commit()
    photo = client.get(f"/team/api/products/{did}/photo")
    assert photo.status_code == 200 and photo.mimetype == "image/jpeg" and photo.data[:2] == b"\xff\xd8"
    assert photo.headers["X-Content-Type-Options"] == "nosniff"
    assert client.get("/team/api/products/D-0000/photo").status_code == 404
    r = client.post(f"/team/api/products/{did}/website", json={"on": True}, headers=HEADERS)
    assert r.status_code == 200 and r.json["website"]["status"] == "PUBLISHED" and r.json["dress_id"] == did
    r = client.post(f"/team/api/products/{did}/website", json={"on": False}, headers=HEADERS)
    assert r.json["website"]["status"] == "HIDDEN"
    # remove
    r = client.post(f"/team/api/pieces/{b}/remove", headers=HEADERS)
    assert r.status_code == 200 and r.json == {"removed": b, "dress_id": did}
    assert client.get(f"/team/api/pieces/{b}").status_code == 400


def test_routes_sales(app):
    a, b, c = pieces(3)
    bill = sell([a, b], customer_name="Meera")
    sid = sale_of(bill).id
    client = signed_in(app)
    unlock(client)
    listing = client.get("/team/api/sales?q=meera").json
    assert [s["id"] for s in listing["sales"]] == [sid] and listing["limit"] == edits.SALES_LIMIT
    assert client.get("/team/api/sales?q=zzz").json["sales"] == []
    d = client.get(f"/team/api/sales/{sid}").json
    assert d["bill_no"] == bill["bill_no"] and len(d["items"]) == 2 and d["can_cancel"]
    d = client.post(f"/team/api/sales/{sid}/fix", json={"customer_name": "Meera R", "add": [c], "remove": [a]}, headers=HEADERS).json
    assert d["customer_name"] == "Meera R" and [i["code"] for i in d["items"]] == [b, c]
    r = client.post(f"/team/api/sales/{sid}/fix", json={"remove": [b, c]}, headers=HEADERS)
    assert r.status_code == 400 and "at least one piece" in r.json["error"]
    r = client.post(f"/team/api/sales/{sid}/fix", json={"payment": "BARTER"}, headers=HEADERS)
    assert r.status_code == 400 and "Choose how" in r.json["error"]
    assert client.get("/team/api/sales/999999").status_code == 400
    assert client.get("/team/api/sales/99999999999999").status_code in (400, 404)
    assert client.post("/team/api/sales/99999999999999/fix", json={}, headers=HEADERS).status_code in (400, 404)
    r = client.post(f"/team/api/sales/{sid}/cancel", headers=HEADERS)
    assert r.status_code == 200 and r.json["cancelled"] is True
    assert piece(b).status == "IN_STOCK"
    r = client.post(f"/team/api/sales/{sid}/cancel", headers=HEADERS)
    assert r.status_code == 400 and "already cancelled" in r.json["error"]
    r = client.post(f"/team/api/sales/{sid}/fix", json={"customer_name": "x"}, headers=HEADERS)
    assert r.status_code == 400 and "cancelled" in r.json["error"]


# ── review follow-ups ─────────────────────────────────────────────────
def test_exchange_bill_accepts_unchanged_values_with_a_new_name(app):
    a, b = pieces(2)
    bill = sell([a])
    swap = exchange(bill["bill_no"], [a], [{"code": b}])
    assert swap["ok"], swap
    ex = sale_of(swap["sale"])
    line = next(i for i in ex.items if i.code == b)
    same = {"payment": ex.payment.lower(), "prices": {b: line.price_paise / 100}, "location_id": "", "remove": [], "add": []}
    d = edits.fix_sale(ex.id, {"customer_name": "Meera", **same})
    assert d["customer_name"] == "Meera"
    assert Sale.query.get(ex.id).payment == ex.payment and line.price_paise == 380_000
    assert "only the customer's name and number" in error(edits.fix_sale, ex.id, {"prices": {b: 3000}})


def test_price_under_one_rupee_refused(app):
    a, b = pieces(2)
    sale = sale_of(sell([a, b]))
    assert "between ₹1 and ₹10,00,000" in error(edits.fix_sale, sale.id, {"prices": {a: "0.50"}})
    assert edits.fix_sale(sale.id, {"prices": {a: 1}})["total_paise"] == 100 + 380_000


def test_adding_a_missing_piece_is_noted(app):
    a, b = pieces(2)
    sale = sale_of(sell([a]))
    edits.edit_piece(b, {"status": "MISSING"})
    d = edits.fix_sale(sale.id, {"add": [b]})
    assert piece(b).status == "SOLD"
    assert history(d, "SALE")[0]["changes"][0].endswith("it had been marked missing")


def test_remove_piece_clears_it_from_waiting_print_jobs(app):
    a, b, c = pieces(3)
    shared = stock.create_print_job([a, b])["id"]
    alone = stock.create_print_job([a])["id"]
    printed = stock.create_print_job([a, c])["id"]
    stock.PrintJob.query.get(printed).status = "PRINTED"
    db.session.commit()
    edits.remove_piece(a)
    db.session.expire_all()
    assert stock.PrintJob.query.get(shared).codes == [b]
    assert stock.PrintJob.query.get(alone) is None
    assert stock.PrintJob.query.get(printed).codes == [a, c]  # already printed: left as it was


def test_remove_after_the_bill_was_cancelled(app):
    a, b, c = pieces(3)
    bill = sell([a, b], customer_name="Test")
    sale = sale_of(bill)
    d = edits.piece_detail(a)
    assert d["can_remove"] is False and "is sold on bill" in d["why_not_remove"]
    edits.cancel_sale(sale.id)
    d = edits.piece_detail(a)
    assert d["can_remove"] is True and d["why_not_remove"] == ""
    result = edits.remove_piece(a)
    assert result["removed"] == a
    assert Piece.query.filter_by(code=a).first() is None
    # the cancelled bill keeps its lines, without the piece
    db.session.expire_all()
    lines = SaleItem.query.filter_by(sale_id=sale.id).order_by(SaleItem.id).all()
    assert [(i.code, i.piece_id is None) for i in lines] == [(a, True), (b, False)]
    detail = edits.sale_detail(sale.id)
    assert detail["cancelled"] and [i["code"] for i in detail["items"]] == [a, b]
    page = app.test_client().get(f"/bill/{Sale.query.get(sale.id).view_token}")
    assert page.status_code == 200 and a in page.get_data(as_text=True)
    # a piece on a bill that stands still can't go
    sell([c])
    assert "is sold on bill" in error(edits.remove_piece, c)


def test_remove_refused_when_a_real_bill_had_it(app):
    a, b = pieces(2)
    first = sell([a])
    assert exchange(first["bill_no"], [a], [{"code": b}])["ok"]
    d = edits.piece_detail(a)
    assert d["status"] == "IN_STOCK" and d["can_remove"] is False
    assert d["why_not_remove"] == f"{a} has been on bill {first['bill_no']}, so it can't be removed. Mark it missing instead."


def test_removing_the_last_piece_of_a_supplier_bill_keeps_the_bill_and_its_photo(app):
    a, b = pieces(2)
    bill_id = piece(a).bill_id
    db.session.get(SupplierBill, bill_id).photo = b"the scanned bill"
    db.session.commit()
    result = edits.remove_piece(a)
    assert result["removed"] == a and "bill_removed" not in result
    assert len(StockEdit.query.filter_by(kind="PIECE_REMOVED", code=a).one().changes) == 1
    edits.remove_piece(b)
    db.session.expire_all()
    bill = db.session.get(SupplierBill, bill_id)
    assert bill is not None and bill.photo == b"the scanned bill"
    assert Piece.query.filter_by(bill_id=bill_id).count() == 0
    row = StockEdit.query.filter_by(kind="PIECE_REMOVED", code=b).one()
    assert row.changes[1].startswith("Supplier bill B-") and row.changes[1].endswith("has no pieces left; the bill is kept")
    assert "Manya Fashions" in row.changes[1]
