"""Tests for the Rangoli Stock bug fixes: once-only bills, GST, bad input, counts, ops."""
from datetime import date, datetime, timedelta, timezone

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import AppliedOp, Piece, Sale, StockLocation, StockMove, SupplierBill
from app.services import stock_service as stock

PASSWORD = "shop-password-for-tests"
OWNER = "owner-password-for-tests"
BASE = "http://localhost:5000"


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("stock_fixes") / "store.db"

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


def op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


def fresh_rack():
    rack = StockLocation(name=f"Rack {stock.secrets.token_hex(3)}", kind="SHOP")
    db.session.add(rack)
    db.session.commit()
    return rack


def bill_data(**extra):
    return {
        "supplier": "Fix Supplier", "bill_no": f"F-{stock.secrets.token_hex(3)}", "bill_date": "2026-08-03",
        "total_inr": 1000,
        "lines": [{"title": "Kurti", "quantity": 2, "cost_inr": 500, "price_inr": 900, "sizes": {"S": 1, "M": 1}}],
        **extra,
    }


def line(**extra):
    return {"title": "Kurti", "quantity": 1, "cost_inr": 500, "price_inr": 900, **extra}


# 1. once-only bills
def test_same_ref_returns_same_codes_and_makes_no_new_pieces(ctx):
    data = bill_data(ref="bill-ref-" + stock.secrets.token_hex(4))
    first = stock.save_bill(dict(data))
    count = Piece.query.count()
    again = stock.save_bill(dict(data))
    assert again == first and Piece.query.count() == count
    assert db.session.get(AppliedOp, data["ref"]).kind == "bill"


def test_typed_bill_with_no_number_and_same_ref_saves_once(ctx):
    data = bill_data(ref="bill-ref-" + stock.secrets.token_hex(4), bill_no="")
    first = stock.save_bill(dict(data))
    count = Piece.query.count()
    assert stock.save_bill(dict(data))["codes"] == first["codes"]
    assert Piece.query.count() == count


def test_bill_without_ref_still_saves(ctx):
    saved = stock.save_bill(bill_data())
    assert len(saved["codes"]) == 2


def test_bill_commit_clash_returns_stored_result(ctx, monkeypatch):
    data = bill_data(ref="bill-ref-" + stock.secrets.token_hex(4))
    winner = {"bill_id": 1, "supplier": "x", "products": [], "codes": ["D-1-1"]}
    real_commit = db.session.commit

    def clash():
        db.session.rollback()
        db.session.add(AppliedOp(client_ref=data["ref"], kind="bill", result=winner))
        real_commit()
        raise stock.IntegrityError("x", {}, Exception("dup"))

    monkeypatch.setattr(db.session, "commit", clash)
    assert stock.save_bill(dict(data)) == winner


# 2. financial year
def test_same_bill_number_in_a_new_financial_year_is_not_a_duplicate(ctx):
    name = f"Year Supplier {stock.secrets.token_hex(2)}"
    stock.save_bill(bill_data(supplier=name, bill_no="45", bill_date="2026-08-03"))
    stock.save_bill(bill_data(supplier=name, bill_no="45", bill_date="2027-04-02"))
    with pytest.raises(stock.StockError, match="already saved"):
        stock.save_bill(bill_data(supplier=name, bill_no="45", bill_date="2027-01-10"))
    with pytest.raises(stock.StockError, match="already saved"):
        stock.save_bill(bill_data(supplier=name, bill_no="45", bill_date=""))


# 3. GST
def test_cost_gst_default_uses_cost_threshold_and_rates_are_checked(ctx):
    saved = stock.save_bill(bill_data(lines=[line(cost_inr=2600), line(cost_inr=2500), line(cost_inr=2600, gst_rate=12)]))
    rates = [Piece.query.filter_by(code=c).one().cost_gst_rate for c in saved["codes"]]
    assert rates == [18, 5, 12]
    for bad in (5000, -5, 7, "x"):
        with pytest.raises(stock.StockError, match=r"Item 2: GST on the bill should be 0, 5, 12, 18 or 28\."):
            stock.save_bill(bill_data(lines=[line(), line(gst_rate=bad)]))


# 4. wording
def test_item_wording(ctx):
    with pytest.raises(stock.StockError, match="The bill has no items to save."):
        stock.save_bill(bill_data(lines=[]))
    with pytest.raises(stock.StockError, match="Item 2: add the name"):
        stock.save_bill(bill_data(lines=[line(), line(title="")]))
    with pytest.raises(stock.StockError, match="but the item has 3"):
        stock.save_bill(bill_data(lines=[line(quantity=3, sizes={"S": 1})]))


# 5. bad input
def test_bad_input_gives_a_stock_error(ctx):
    for bad in ("inf", "1e999", float("nan"), "-inf"):
        with pytest.raises(stock.StockError):
            stock.rupees_to_paise(bad, "Price")
    for patch in (
        {"lines": "abc"}, {"lines": 5}, {"lines": [1]}, {"lines": [line(sizes=["S"])]},
        {"lines": [line(sizes="S")]}, {"bill_id": "abc"}, {"bill_id": 10 ** 25},
        {"supplier": 5}, {"supplier": ["x"]}, {"supplier_gstin": 5},
        {"lines": [line(sizes={"S": 20000000}, quantity=1)]},
    ):
        with pytest.raises(stock.StockError):
            stock.save_bill(bill_data(**patch))
    for bad in ("abc", [1], {"a": 1}, 10 ** 25):
        with pytest.raises(stock.StockError, match="no longer exists"):
            stock._location(bad)
    assert stock.clean_phone(9876543210) == "919876543210"
    with pytest.raises(stock.StockError):
        stock.add_location(["x"])
    with pytest.raises(stock.StockError):
        stock.add_location(5)
    assert stock.sync_payload("0001-01-01T00:00:00")["full"] is True


def test_huge_size_count_is_refused_before_building_the_list(ctx):
    with pytest.raises(stock.StockError, match="at most"):
        stock._clean_sizes({"S": 20_000_000}, 1)


# 6. counts
def test_count_leaves_alone_pieces_that_arrived_after_it_began(ctx):
    rack = fresh_rack()
    old = stock.save_bill(bill_data(lines=[line(quantity=2)]))["codes"]
    stock.apply_op(op("move", to_location_id=rack.id, codes=old))
    long_ago = datetime.now(timezone.utc) - timedelta(hours=3)
    for code in old:
        piece = Piece.query.filter_by(code=code).one()
        piece.received_at = long_ago
        StockMove.query.filter_by(piece_id=piece.id).update({"at": long_ago})
    db.session.commit()
    # A bill saved at 11:00 lands on the first rack; here we put a new piece on this rack the same way.
    late = stock.save_bill(bill_data())["codes"][0]
    stock.apply_op(op("move", to_location_id=rack.id, codes=[late]))

    started = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    result = stock.apply_op(op("count", location_id=rack.id, codes=[old[0]], started_at=started))
    assert result["ok"]
    assert result["missing"] == [old[1]]  # on the rack before the count and not scanned
    assert Piece.query.filter_by(code=late).one().status == "IN_STOCK"
    from app.models.stock import StockCount
    assert StockCount.query.filter_by(location_id=rack.id).one().expected_count == 2


# 7. ops never fail the batch
def test_bill_number_clash_retries_and_saves(ctx, monkeypatch):
    first, second = make_two_codes()
    a = stock.apply_op(op("sale", payment="CASH", items=[{"code": first}]))
    taken = a["sale"]["bill_no"]
    real = stock.next_bill_no
    calls = []

    def clash(day):
        calls.append(1)
        return taken if len(calls) == 1 else real(day)

    monkeypatch.setattr(stock, "next_bill_no", clash)
    b = stock.apply_op(op("sale", payment="CASH", items=[{"code": second}]))
    assert b["ok"] and len(calls) == 2
    assert int(b["sale"]["bill_no"].rsplit("/", 1)[1]) == int(taken.rsplit("/", 1)[1]) + 1


def make_two_codes():
    return stock.save_bill(bill_data())["codes"]


def test_badly_typed_ops_fail_alone(ctx):
    code = make_two_codes()[0]
    for fields in (
        {"items": [1]}, {"items": "D-1"}, {"items": [{"code": code, "price_paise": float("inf")}]},
    ):
        result = stock.apply_op(op("sale", payment="CASH", **fields))
        assert result["ok"] is False and result["error"]
    assert "could not be read" in stock.apply_op(op("sale", payment="CASH", items=[1]))["error"]
    assert "could not be read" in stock.apply_op(op("move", to_location_id=stock.default_location().id, codes=5))["error"]
    assert "Unknown kind" in stock.apply_op({"ref": "abcdefgh12", "kind": ["sale"]})["error"]
    assert Piece.query.filter_by(code=code).one().status == "IN_STOCK"


def test_giving_up_says_retry_and_is_not_stored(ctx, monkeypatch):
    code = make_two_codes()[0]
    real = db.session.commit

    def boom():
        db.session.rollback()
        raise stock.IntegrityError("x", {}, Exception("busy"))

    monkeypatch.setattr(db.session, "commit", boom)
    the_op = op("sale", payment="CASH", items=[{"code": code}])
    result = stock.apply_op(the_op)
    monkeypatch.setattr(db.session, "commit", real)
    assert result["retry"] is True and not result["ok"]
    assert db.session.get(AppliedOp, the_op["ref"]) is None


# 8. sale prices and locking
def test_sale_price_zero_is_refused_and_junk_is_not_the_tag_price(ctx):
    code = make_two_codes()[0]
    zero = stock.apply_op(op("sale", payment="CASH", items=[{"code": code, "price_paise": 0}]))
    assert not zero["ok"] and "price" in zero["error"]
    junk = stock.apply_op(op("sale", payment="CASH", items=[{"code": code, "price_paise": "abc"}]))
    assert not junk["ok"] and "the price must be a number" in junk["error"]
    ok = stock.apply_op(op("sale", payment="CASH", items=[{"code": code, "price_paise": None}]))
    assert ok["ok"] and ok["sale"]["total_paise"] == 90_000


def test_pieces_by_code_can_lock(ctx):
    code = make_two_codes()[0]
    assert stock._pieces_by_code([code], lock=True)[code].code == code


# 9. a wrong phone clock
def test_very_old_op_time_is_taken_as_now(ctx):
    code = make_two_codes()[0]
    result = stock.apply_op(op("sale", payment="CASH", items=[{"code": code}], at="1999-12-31T00:00:00Z"))
    assert result["ok"] and "/99-00/" not in result["sale"]["bill_no"]
    assert result["sale"]["at"][:4] == str(datetime.now(timezone.utc).year)


# 13. old bills added later keep the day the stock arrived
def test_bill_can_carry_the_day_its_stock_arrived(ctx):
    saved = stock.save_bill(bill_data(bill_date="2026-10-05", received_on="2026-10-05"))
    pieces = Piece.query.filter(Piece.code.in_(saved["codes"])).all()
    assert len(pieces) == 2
    for piece in pieces:
        arrived = stock.aware(piece.received_at)
        assert stock.ist_day(arrived) == date(2026, 10, 5)
        assert arrived.astimezone(stock.IST).hour == 12
        move = StockMove.query.filter_by(piece_id=piece.id, reason="RECEIVED").one()
        assert stock.aware(move.at) == arrived
    bill = db.session.get(SupplierBill, saved["bill_id"])
    assert stock.ist_day(stock.aware(bill.saved_at)) == stock.ist_day(stock.utcnow())  # saved today


def test_bill_without_a_received_day_arrives_now(ctx):
    before = stock.utcnow() - timedelta(seconds=5)
    saved = stock.save_bill(bill_data(bill_date="2026-10-05"))
    today = stock.ist_day(stock.utcnow()).isoformat()
    again = stock.save_bill(bill_data(bill_date="2026-10-05", received_on=today))
    for code in saved["codes"] + again["codes"]:
        assert stock.aware(Piece.query.filter_by(code=code).one().received_at) >= before


def test_received_day_is_checked(ctx):
    tomorrow = (stock.ist_day(stock.utcnow()) + timedelta(days=1)).isoformat()
    with pytest.raises(stock.StockError, match="future"):
        stock.save_bill(bill_data(bill_date="2026-10-05", received_on=tomorrow))
    with pytest.raises(stock.StockError, match="before the date on the bill"):
        stock.save_bill(bill_data(bill_date="2026-10-05", received_on="2026-10-04"))
    with pytest.raises(stock.StockError, match="too far back"):
        stock.save_bill(bill_data(bill_date="", received_on="2025-12-31"))
    with pytest.raises(stock.StockError, match="Not a date"):
        stock.save_bill(bill_data(bill_date="2026-10-05", received_on="last week"))
