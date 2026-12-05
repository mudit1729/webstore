"""Regression tests for dashboard report fixes: missing periods, search and place filters."""
from datetime import datetime

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import Piece
from app.services import stock_reports as reports
from app.services import stock_service as stock

IST = stock.IST


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("reports_fixes") / "store.db"

    class FixTestConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = "shop-password-for-fix-tests"
        STOCK_OWNER_PASSWORD = "owner-password-for-fix-tests"
        GEMINI_API_KEY = ""

    config_map["fix-test"] = FixTestConfig
    flask_app = create_app("fix-test")
    with flask_app.app_context():
        db.create_all()
        _september(flask_app)
    yield flask_app
    config_map.pop("fix-test", None)


def _at(month, day):
    return datetime(2026, month, day, 12, 0, tzinfo=IST)


def _september(flask_app):
    """One bill of 3 pieces at Rs 1,000 on 10 Jun: A found, B sold after going missing, C stays."""
    saved = stock.save_bill({
        "supplier": "Fix Fashions", "supplier_gstin": "24ABCDE1234F1Z5", "bill_no": "F1", "bill_date": "2026-06-10",
        "total_inr": 3150,
        "lines": [{"title": "Ab Kurti", "hsn": "6206", "quantity": 3, "cost_inr": 1000, "gst_rate": 5, "price_inr": 2000, "sizes": {}}],
    })
    pieces = {p.code: p for p in Piece.query.all()}
    a, b, c = (pieces[code] for code in saved["products"][0]["codes"])
    from app.models.stock import StockMove

    for piece in (a, b, c):
        piece.received_at = _at(6, 10)
        # The bill wrote its RECEIVED moves at today's time; back-date them too,
        # or on some days one lands inside a test's missing period and ends it.
        StockMove.query.filter_by(piece_id=piece.id, reason="RECEIVED").update({"at": _at(6, 10)})
    for piece in (a, b):
        stock._move(piece, piece.location_id, "MISSING", None, _at(10, 5))
    stock._move(a, a.location_id, "FOUND", None, _at(11, 10))
    stock._move(b, b.location_id, "SOLD", None, _at(11, 10))
    b.status, b.sold_at = "SOLD", _at(11, 10)
    db.session.commit()


@pytest.fixture
def ctx(app):
    with app.app_context():
        yield


def test_piece_found_or_sold_later_was_still_out_of_stock_while_missing(ctx):
    october = reports.month_report("2026-10")
    assert (october["stock_end"]["pieces"], october["stock_end"]["cost_paise"]) == (1, 100_000)
    november = reports.month_report("2026-11")
    assert (november["stock_start"]["pieces"], november["stock_start"]["cost_paise"]) == (1, 100_000)
    # Piece A is back from 10 Nov; B was sold that day
    assert november["stock_end"]["pieces"] == 2


def test_old_pieces_follow_the_missing_periods(ctx):
    october = reports.month_report("2026-10")
    assert october["stock_end"]["old_pieces"] == 1  # only C, received 10 Jun, is on the shelf


def test_still_missing_piece_stops_counting_from_that_day(ctx):
    c = Piece.query.filter_by(status="IN_STOCK").first()
    stock._move(c, c.location_id, "MISSING", None, _at(11, 20))
    c.status = "MISSING"
    db.session.commit()
    try:
        before, after = reports._stock_at([datetime(2026, 11, 15, tzinfo=IST), datetime(2026, 11, 25, tzinfo=IST)])
        assert (before["pieces"], after["pieces"]) == (2, 1)
    finally:
        c.status = "IN_STOCK"
        from app.models.stock import StockMove
        StockMove.query.filter_by(piece_id=c.id, reason="MISSING").delete()
        db.session.commit()


def test_missing_and_found_in_the_same_month_counts_at_both_ends(ctx):
    from app.models.stock import StockMove

    c = Piece.query.filter_by(status="IN_STOCK").first()
    stock._move(c, c.location_id, "MISSING", None, _at(12, 5))
    stock._move(c, c.location_id, "FOUND", None, _at(12, 20))
    db.session.commit()
    try:
        start, during, end = reports._stock_at([_at(12, 1), _at(12, 10), _at(12, 31)])
        assert (start["pieces"], during["pieces"], end["pieces"]) == (2, 1, 2)
    finally:
        StockMove.query.filter_by(piece_id=c.id).filter(StockMove.at > _at(12, 1)).delete()
        db.session.commit()


def test_backslash_in_search_is_ignored(ctx):
    assert reports.pieces_list(q="50\\")["pieces"] == []
    assert reports.pieces_list(q="\\")["total"] == reports.pieces_list()["total"]
    # "a\b" becomes "ab", which matches the title "Ab Kurti"
    assert reports.pieces_list(q="a\\b")["total"] == 3


@pytest.mark.parametrize("place", ["0", "-1", "99999999999", "2147483648"])
def test_place_out_of_range_is_refused(ctx, place):
    with pytest.raises(stock.StockError, match="Choose a place"):
        reports.pieces_list(place=place)


def test_place_at_the_top_of_the_range_is_accepted(ctx):
    assert reports.pieces_list(place="2147483647")["total"] == 0
