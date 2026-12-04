"""Rangoli Stock service: the less-travelled paths of bills, ops, shows and the home screen.

Some tests let another request land in the middle of an op (see `meanwhile`):
a second phone, or the laptop, saving while this request is still working.
"""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.stock import AppliedOp, Exhibition, Piece, Sale, StockLocation, StockMove, Supplier, SupplierBill
from app.models.variant import VariantOption
from app.services import stock_edits
from app.services import stock_service as stock

BASE = "http://localhost:5000"


def _config(db_url):
    return type("ServiceCoverageConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": db_url, "APP_URL": BASE, "GEMINI_API_KEY": "",
    })


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("service_coverage") / "store.db"
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(config_map, "service-coverage", _config(f"sqlite:///{db_path}"))
        flask_app = create_app("service-coverage")
    with flask_app.app_context():
        db.create_all()
        stock.ensure_default_locations()  # as the phone's first sync does
    return flask_app


@pytest.fixture
def ctx(app):
    with app.app_context():
        yield


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """An app with an empty database, for figures that count everything."""
    monkeypatch.setitem(config_map, "service-fresh", _config(f"sqlite:///{tmp_path / 'fresh.db'}"))
    flask_app = create_app("service-fresh")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()


def line(title="Salwar suit", quantity=1, price=3800, cost=2095, **extra):
    return {"title": title, "hsn": "6204", "quantity": quantity, "cost_inr": cost, "gst_rate": 5, "price_inr": price, **extra}


def bill_data(lines=None, **extra):
    return {
        "supplier": "Coverage Suppliers",
        "bill_no": f"C-{stock.secrets.token_hex(3)}",
        "bill_date": "2026-08-03",
        "total_inr": 0,
        "lines": lines or [line()],
        **extra,
    }


def bill(lines=None, **extra):
    return stock.save_bill(bill_data(lines, **extra))


def refused(data) -> str:
    """save_bill's message for a bill it won't save; nothing of it is kept."""
    with pytest.raises(stock.StockError) as err:
        stock.save_bill(data)
    db.session.rollback()
    return str(err.value)


def op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


def sell(*codes, **fields):
    result = stock.apply_op(op("sale", payment=fields.pop("payment", "CASH"), items=[{"code": c} for c in codes], **fields))
    assert result["ok"], result
    return result["sale"]


def meanwhile(monkeypatch, app, name, action) -> list:
    """The first call to stock.<name> waits while `action` runs in a request
    of its own (its own session, committed), as another phone or the laptop
    could at that moment. What `action` returned ends up in the list."""
    real = getattr(stock, name)
    ran = []

    def hooked(*args, **kwargs):
        if not ran:
            ran.append(True)
            with app.app_context():
                ran.append(action())
        return real(*args, **kwargs)

    monkeypatch.setattr(stock, name, hooked)
    return ran


# ── small helpers ──────────────────────────────────────────────────────
def test_unreadable_times_and_numbers_with_a_leading_zero():
    with pytest.raises(stock.StockError) as err:
        stock.parse_when("half past ten")
    assert str(err.value) == "Not a date and time: 'half past ten'"
    # 0 then ten digits is how many people write a mobile number
    assert stock.clean_phone("09876543210") == stock.clean_phone("0 98765 43210") == "919876543210"


# ── places ─────────────────────────────────────────────────────────────
def test_a_new_place_needs_a_new_name_in_the_shop_or_store(ctx):
    def why_not(*args):
        with pytest.raises(stock.StockError) as err:
            stock.add_location(*args)
        return str(err.value)

    assert why_not("   ") == "Give the rack or room a name."
    assert why_not("Stall 4", "EXHIBITION") == "A place is either in the shop or a store room."
    made = stock.add_location("  Window display ")
    assert (made["name"], made["kind"], made["active"]) == ("Window display", "SHOP", True)
    assert why_not("WINDOW DISPLAY", "STORE") == "There is already a place called WINDOW DISPLAY."
    assert StockLocation.query.filter(db.func.lower(StockLocation.name) == "window display").count() == 1


def test_a_move_or_count_needs_a_place(ctx):
    code = bill()["codes"][0]
    rack = Piece.query.filter_by(code=code).one().location_id
    for kind, fields in (
        ("move", {"codes": [code]}),
        ("move", {"to_location_id": "", "codes": [code]}),
        ("count", {"location_id": 0, "codes": [code]}),
    ):
        result = stock.apply_op(op(kind, **fields))
        assert result["ok"] is False and result["error"] == "That rack or place no longer exists.", (kind, fields)
    assert Piece.query.filter_by(code=code).one().location_id == rack


# ── designs on the website ─────────────────────────────────────────────
def test_new_sizes_leave_other_variants_alone(ctx):
    saved = bill([line("Anarkali", quantity=2, sizes={"S": 1, "M": 1})])
    dress_id = saved["products"][0]["dress_id"]
    product = Product.query.filter_by(dress_id=dress_id).one()
    db.session.add(VariantOption(product_id=product.id, type="Colour", value="Teal"))
    db.session.commit()
    small = saved["codes"][0]
    assert Piece.query.filter_by(code=small).one().size == "S"

    sell(small)  # only M is left on the website
    variants = Product.query.filter_by(dress_id=dress_id).one().variants
    assert sorted((v.type, v.value) for v in variants) == [("Colour", "Teal"), ("Size", "M")]


def test_a_new_photo_replaces_the_old_one(ctx):
    dress_id = bill()["products"][0]["dress_id"]
    product = Product.query.filter_by(dress_id=dress_id).one()
    first_id = stock.set_product_photo(product, b"first-jpeg").id
    second = stock.set_product_photo(product, b"second-jpeg")

    kept = Image.query.filter_by(product_id=product.id, type="ORIGINAL").all()
    assert [(i.id, i.version, i.image_data) for i in kept] == [(second.id, 2, b"second-jpeg")]
    assert db.session.get(Image, first_id) is None
    assert second.storage_key == f"stock/{dress_id}/original-v2.jpg" and second.url == f"/img/{second.id}"
    assert product.status == "DRAFT"  # no printed tag yet, so not on the website


# ── supplier bills ─────────────────────────────────────────────────────
def test_sizes_must_be_whole_numbers_of_pieces(ctx):
    bad = bill_data([line(quantity=2, sizes={"S": "two", "M": 1})], bill_no="SIZES-1")
    assert refused(bad) == "Size S: the number of pieces must be a whole number."
    assert refused(bill_data([line(quantity=2, sizes={"S": 3, "M": -1})])) == "Size M: the number of pieces can't be negative."
    assert SupplierBill.query.filter_by(bill_no="SIZES-1").count() == 0


def test_each_item_needs_1_to_200_pieces(ctx):
    for quantity, message in (
        ("two", "Item 2: the number of pieces must be a whole number."),
        (0, "Item 2: the number of pieces must be between 1 and 200."),
        (201, "Item 2: the number of pieces must be between 1 and 200."),
    ):
        assert refused(bill_data([line(), line("Kurti", quantity=quantity)])) == message


def test_a_bill_photo_is_used_once(ctx):
    draft = SupplierBill(status="DRAFT")  # what reading a bill photo leaves behind
    db.session.add(draft)
    db.session.commit()
    saved = bill(bill_id=draft.id, bill_no="PHOTO-1")
    assert saved["bill_id"] == draft.id
    assert (draft.status, draft.bill_no, draft.supplier.name) == ("SAVED", "PHOTO-1", "Coverage Suppliers")
    assert {p.bill_id for p in Piece.query.filter(Piece.code.in_(saved["codes"]))} == {draft.id}

    used = "That bill photo has already been used. Start again from Add stock."
    assert refused(bill_data(bill_id=draft.id, bill_no="PHOTO-2")) == used
    assert refused(bill_data(bill_id=2**31 - 1, bill_no="PHOTO-3")) == used  # no such photo
    assert SupplierBill.query.filter(SupplierBill.bill_no.in_(["PHOTO-2", "PHOTO-3"])).count() == 0


def test_a_bill_the_database_refuses_is_not_kept(ctx, monkeypatch):
    def refuse():
        raise stock.IntegrityError("COMMIT", {}, Exception("refused"))

    monkeypatch.setattr(db.session, "commit", refuse)
    with pytest.raises(stock.StockError) as err:
        bill(bill_no="REFUSED-1", supplier="Refused Traders")
    monkeypatch.undo()
    assert str(err.value) == "The bill could not be saved. Try again."
    assert SupplierBill.query.filter_by(bill_no="REFUSED-1").count() == 0
    assert Supplier.query.filter_by(name="Refused Traders").count() == 0


# ── ops from the phone ─────────────────────────────────────────────────
def test_repeated_and_blank_codes_count_once(ctx):
    first, second = bill([line(quantity=2, sizes={"M": 1, "L": 1})])["codes"]
    tags = stock.apply_op(op("tags", codes=[first, first.lower(), "", None, f" {first} "]))
    assert tags["ok"] and tags["printed"] == 1 and tags["problems"] == []
    assert Piece.query.filter_by(code=first).one().tag_printed_at is not None

    sale = sell(second, f" {second.lower()} ", "")
    assert [item["code"] for item in sale["items"]] == [second] and sale["total_paise"] == 380_000


def test_tags_are_printed_1_to_500_at_a_time(ctx):
    nothing = stock.apply_op(op("tags", codes=["", None]))
    assert nothing["ok"] is False and nothing["error"] == "No tags were listed."
    too_many = stock.apply_op(op("tags", codes=[f"D-9{n:04d}-1" for n in range(501)]))
    assert too_many["ok"] is False and too_many["error"] == "At most 500 tags at a time."


def test_bill_numbers_are_taken_one_at_a_time_on_postgres(ctx, monkeypatch):
    on_postgres = db.session.get_bind().dialect.name == "postgresql"
    real_execute = db.session.execute
    locks = []

    def execute(statement, params=None, *args, **kwargs):
        if "pg_advisory_xact_lock" in str(statement):
            locks.append(params)
            if not on_postgres:
                return None  # SQLite has no advisory locks: only the asking is checked here
        return real_execute(statement, params, *args, **kwargs)

    monkeypatch.setattr(db.session, "execute", execute)
    if not on_postgres:
        postgres = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
        monkeypatch.setattr(db.session, "get_bind", lambda *args, **kwargs: postgres)
    assert stock.next_bill_no(date(2030, 5, 1)) == "RB/30-31/0001"
    assert locks == [{"key": stock.BILL_NO_LOCK}]


def test_a_sale_needs_card_upi_or_cash(ctx):
    code = bill()["codes"][0]
    for payment in ("EVEN", "CHEQUE", ""):  # "Even exchange" is only for exchanges
        result = stock.apply_op(op("sale", payment=payment, items=[{"code": code}]))
        assert result["ok"] is False and result["error"] == "Choose how the customer paid.", payment
    assert Piece.query.filter_by(code=code).one().status == "IN_STOCK"


def test_exchange_payment_and_money_given_back_by_card(ctx):
    suit, kurti = bill([line(), line("Kurti", price=1800, cost=900)])["codes"]
    sale = sell(suit)
    swap = {"exchange_of": sale["bill_no"], "returns": [suit], "items": [{"code": kurti}]}

    cheque = stock.apply_op(op("exchange", payment="CHEQUE", **swap))
    assert cheque["ok"] is False and cheque["error"] == "Choose how the difference was paid."
    assert Piece.query.filter_by(code=kurti).one().status == "IN_STOCK"

    # The shop gives money back in cash or Google Pay; a card refund is saved but flagged.
    card = stock.apply_op(op("exchange", payment="CARD", **swap))
    assert card["ok"] and card["problems"] == ["Check the money: the shop gives back ₹2,000."]
    assert (card["sale"]["payment"], card["sale"]["total_paise"]) == ("CARD", -200_000)


def test_exchange_stops_if_the_laptop_cancels_the_bill_meanwhile(app, ctx, monkeypatch):
    suit, kurti = bill([line(), line("Kurti", price=1800, cost=900)])["codes"]
    sale = sell(suit, customer_phone="9876500011")
    sale_id = Sale.query.filter_by(bill_no=sale["bill_no"]).one().id
    meanwhile(monkeypatch, app, "_pieces_by_code", lambda: stock_edits.cancel_sale(sale_id))

    result = stock.apply_op(op("exchange", exchange_of=sale["bill_no"], returns=[suit], items=[{"code": kurti}], payment="CASH"))
    assert result["ok"] is False
    assert result["error"] == f"{suit} is not sold on bill {sale['bill_no']} any more."
    assert db.session.get(Sale, sale_id).cancelled_at is not None  # the laptop's cancel stands
    assert Sale.query.filter_by(exchange_of_id=sale_id).count() == 0
    assert {p.code: p.status for p in Piece.query.filter(Piece.code.in_([suit, kurti]))} == {suit: "IN_STOCK", kurti: "IN_STOCK"}


def test_a_move_lists_unknown_and_sold_pieces(ctx):
    kept, gone = bill([line(quantity=2, sizes={"M": 1, "L": 1})])["codes"]
    sale = sell(gone)
    room = stock.add_location("Back room", kind="STORE")

    result = stock.apply_op(op("move", to_location_id=room["id"], codes=["D-0000-0", gone, kept]))
    assert result["ok"] and result["moved"] == [kept] and result["to"] == "Back room"
    unknown, sold = result["problems"]
    assert unknown == "D-0000-0 is not in the stock list."
    assert sold.startswith(f"{gone} was already sold on ") and sold.endswith(f"(bill {sale['bill_no']}).")
    assert Piece.query.filter_by(code=kept).one().location_id == room["id"]
    assert Piece.query.filter_by(code=gone).one().status == "SOLD"


def test_a_count_finds_a_missing_piece_and_flags_a_sold_one(ctx):
    saved = bill([line("Lehenga", price=9800, cost=5200), line("Dupatta", price=1200, cost=500)])
    lehenga, dupatta = saved["codes"]
    sale = sell(dupatta)
    shelf = stock.add_location("Count shelf")
    assert stock.apply_op(op("move", to_location_id=shelf["id"], codes=[lehenga]))["moved"] == [lehenga]
    design = Product.query.filter_by(dress_id=saved["products"][0]["dress_id"]).one()
    design.status = "PUBLISHED"  # on the website
    db.session.commit()

    empty = stock.apply_op(op("count", location_id=shelf["id"], codes=[]))
    assert empty["ok"] and empty["missing"] == [lehenga]
    assert design.status == "SOLD_OUT"  # its only piece is missing

    found = stock.apply_op(op("count", location_id=shelf["id"], codes=[lehenga, dupatta]))
    assert found["ok"] and found["moved_here"] == [lehenga] and found["missing"] == []
    [problem] = found["problems"]
    assert problem.startswith(f"{dupatta} was already sold on ")
    assert problem.endswith(f"(bill {sale['bill_no']}). It was found on the rack: check the bill.")
    piece = Piece.query.filter_by(code=lehenga).one()
    assert (piece.status, piece.location_id) == ("IN_STOCK", shelf["id"])
    assert StockMove.query.filter_by(piece_id=piece.id).order_by(StockMove.id.desc()).first().reason == "FOUND"
    assert design.status == "PUBLISHED"  # back on the website
    assert Piece.query.filter_by(code=dupatta).one().status == "SOLD"


def test_a_change_without_a_good_reference_is_not_saved(ctx):
    before = AppliedOp.query.count()
    for ref in ("", "short", "has spaces in it", "x" * 41):
        assert stock.apply_op({"ref": ref, "kind": "sale"}) == {
            "ref": ref, "ok": False, "error": "This change has no valid reference and was not saved.",
        }
    assert stock.apply_op({"kind": "sale"})["ref"] == ""
    assert AppliedOp.query.count() == before


def test_a_reference_saved_meanwhile_gets_the_saved_answer(app, ctx, monkeypatch):
    first, second = bill([line(quantity=2, sizes={"M": 1, "L": 1})])["codes"]
    ref = stock.secrets.token_hex(12)
    other = {"ref": ref, "kind": "sale", "payment": "UPI", "items": [{"code": second}]}
    landed = meanwhile(monkeypatch, app, "next_bill_no", lambda: stock.apply_op(other))

    # This sale's bill clashes on its reference with the one saved meanwhile.
    result = stock.apply_op({"ref": ref, "kind": "sale", "payment": "CASH", "items": [{"code": first}]})
    assert landed[1]["ok"] and result == landed[1]
    assert Sale.query.filter_by(client_ref=ref).count() == 1
    assert Piece.query.filter_by(code=first).one().status == "IN_STOCK"
    assert Piece.query.filter_by(code=second).one().status == "SOLD"


def test_the_same_sale_sent_twice_at_once_is_saved_once(app, ctx, monkeypatch):
    code = bill()["codes"][0]
    the_op = op("sale", payment="CARD", items=[{"code": code}])
    landed = meanwhile(monkeypatch, app, "_pieces_by_code", lambda: stock.apply_op(dict(the_op)))

    # The resend finds the piece sold; storing its refusal clashes with the
    # first one's answer, and that answer is what the phone gets.
    result = stock.apply_op(the_op)
    assert landed[1]["ok"] and result == landed[1]
    assert Sale.query.filter_by(client_ref=the_op["ref"]).count() == 1
    assert db.session.get(AppliedOp, the_op["ref"]).result["ok"] is True


# ── bills for the Exchange screen ──────────────────────────────────────
def test_bill_search_skips_a_bill_cancelled_while_searching(app, ctx):
    code = bill()["codes"][0]
    sale = sell(code, customer_phone="9876500022")
    assert [b["bill_no"] for b in stock.find_bills(code)] == [sale["bill_no"]]
    db.session.remove()  # a new search, in a request of its own

    # The search has read the piece (still on the bill) when the laptop cancels the bill.
    piece = Piece.query.filter_by(code=code).one()
    assert piece.sale_id is not None
    with app.app_context():
        stock_edits.cancel_sale(Sale.query.filter_by(bill_no=sale["bill_no"]).one().id)
    assert stock.find_bills(code) == []
    assert stock.find_bills(sale["bill_no"]) == []


# ── shop details ───────────────────────────────────────────────────────
def test_shop_gstin_must_look_like_one(ctx):
    with pytest.raises(stock.StockError) as err:
        stock.save_shop_details({"gstin": "36-ABC"})
    assert str(err.value) == "A GSTIN has 15 letters and numbers, starting with the 2-digit state code."
    try:
        assert stock.save_shop_details({"gstin": " 36aaaaa0000a1z5 "})["gstin"] == "36AAAAA0000A1Z5"
    finally:
        assert stock.save_shop_details({"gstin": ""})["gstin"] == ""


# ── exhibitions ────────────────────────────────────────────────────────
def test_exhibition_names_dates_and_closing_twice(ctx):
    for data, message in (
        ({"name": "  "}, "Give the exhibition a name."),
        ({"name": "Dastkar", "start": "2026-12-20", "end": "2026-12-18"}, "The last day is before the first day."),
    ):
        with pytest.raises(stock.StockError) as err:
            stock.create_exhibition(data)
        assert str(err.value) == message

    undated = stock.create_exhibition({"name": "Garden mela"})
    assert undated["start"] is None and db.session.get(StockLocation, undated["location_id"]).name == "Garden mela"
    shows = [stock.create_exhibition({"name": "Dastkar", "start": "2026-12-20"}) for _ in range(3)]
    names = [db.session.get(StockLocation, show["location_id"]).name for show in shows]
    assert names == ["Dastkar · Dec 2026", "Dastkar · Dec 2026 (2)", "Dastkar · Dec 2026 (3)"]
    assert {show["name"] for show in shows} == {"Dastkar"}

    ex = db.session.get(Exhibition, undated["id"])
    assert stock.close_exhibition(ex)["status"] == "CLOSED"
    with pytest.raises(stock.StockError) as err:
        stock.close_exhibition(ex)
    assert str(err.value) == "Garden mela is already closed."


# ── home screen ────────────────────────────────────────────────────────
def test_home_screen_once_tags_and_photos_are_done(fresh):
    today = stock.ist_day(stock.utcnow())
    long_ago = (today - timedelta(days=stock.UNSOLD_DAYS + 10)).isoformat()
    saved = bill([line(quantity=2, sizes={"M": 1, "L": 1})], bill_date=None, received_on=long_ago)
    codes = saved["codes"]
    assert stock.apply_op(op("tags", codes=codes))["printed"] == 2
    product = Product.query.filter_by(dress_id=saved["products"][0]["dress_id"]).one()
    stock.set_product_photo(product, b"jpeg")
    assert product.status == "PUBLISHED"  # photo and tag: on the website
    show = stock.create_exhibition({"name": "Hilife", "start": today.isoformat()})
    assert stock.apply_op(op("move", to_location_id=show["location_id"], codes=codes[:1]))["moved"] == codes[:1]

    stats = stock.home_stats()
    assert [a["kind"] for a in stats["attention"]] == ["exhibition", "old"]  # nothing about tags or photos
    out, old = stats["attention"]
    assert (out["title"], out["exhibition_id"]) == ("1 piece still at Hilife", show["id"])
    assert old["title"] == f"2 pieces unsold for {stock.UNSOLD_DAYS}+ days"
    assert stats["in_stock"] == 2 and stats["stock_cost_paise"] == 2 * 209_500

    worker = stock.home_stats(owner=False)
    assert worker["attention"] == [] and "stock_cost_paise" not in worker
