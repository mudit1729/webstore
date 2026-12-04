"""The owner's changes on the laptop: the less-travelled paths of stock_edits.

Some tests let another request land in the middle of a change (see
`meanwhile`): a second tab of the dashboard, or a phone, saving at that moment.
"""
from datetime import date, timedelta

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import Exhibition, Piece, Sale, StockEdit, StockMove
from app.services import stock_edits as edits
from app.services import stock_service as stock

BASE = "http://localhost:5000"


@pytest.fixture
def app(tmp_path, monkeypatch):
    config = type("EditsCoverageConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'store.db'}", "APP_URL": BASE, "GEMINI_API_KEY": "",
    })
    monkeypatch.setitem(config_map, "edits-coverage", config)
    flask_app = create_app("edits-coverage")
    with flask_app.app_context():
        db.create_all()
        stock.ensure_default_locations()  # as the phone's first sync does
        yield flask_app
        db.session.remove()


def pieces(quantity=1, **extra):
    return stock.save_bill({
        "supplier": "Edit Coverage Suppliers", "bill_no": f"E-{stock.secrets.token_hex(3)}", "bill_date": "2026-08-03",
        "total_inr": 0,
        "lines": [{"title": "Salwar suit", "hsn": "6204", "quantity": quantity, "cost_inr": 2000, "gst_rate": 5,
                   "price_inr": 3800, "sizes": {"M": quantity}}],
        **extra,
    })["codes"]


def op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


def sell(codes, **fields):
    result = stock.apply_op(op("sale", payment=fields.pop("payment", "CARD"), items=[{"code": c} for c in codes], **fields))
    assert result["ok"], result
    return Sale.query.filter_by(bill_no=result["sale"]["bill_no"]).one()


def piece(code):
    return Piece.query.filter_by(code=code).one()


def refused(fn, *args) -> str:
    """The message for a change that is not made; nothing of it is kept."""
    with pytest.raises(stock.StockError) as err:
        fn(*args)
    db.session.rollback()
    return str(err.value)


def meanwhile(monkeypatch, app, name, action) -> list:
    """The first call to stock_edits.<name> waits while `action` runs in a
    request of its own (its own session, committed), as another tab or a phone
    could at that moment. What `action` returned ends up in the list."""
    real = getattr(edits, name)
    ran = []

    def hooked(*args, **kwargs):
        if not ran:
            ran.append(True)
            with app.app_context():
                ran.append(action())
        return real(*args, **kwargs)

    monkeypatch.setattr(edits, name, hooked)
    return ran


# ── pieces ─────────────────────────────────────────────────────────────
def test_values_sent_back_unchanged_are_not_changes(app):
    [code] = pieces()
    edits.edit_piece(code, {"description": "Soft cotton"})
    sale = sell([code], customer_name="Priya", customer_phone="9876543210")
    before = StockEdit.query.count()

    same_piece = edits.edit_piece(code, {"description": " Soft cotton ", "cost_inr": "2,000"})
    assert same_piece["note"] == "Nothing was changed."
    assert (piece(code).cost_paise, piece(code).product.description) == (200_000, "Soft cotton")
    same_sale = edits.fix_sale(sale.id, {"customer_name": "  Priya ", "customer_phone": "+91 98765 43210"})
    assert same_sale["note"] == "Nothing was changed."
    assert (same_sale["customer_name"], same_sale["customer_phone"]) == ("Priya", "919876543210")
    assert StockEdit.query.count() == before


def test_a_new_name_alone_changes_the_design_not_the_piece(app):
    first, second = pieces(2)
    dress_id = piece(first).product.dress_id
    detail = edits.edit_piece(first, {"title": "Cotton kurti"})
    assert [(e.kind, e.code, e.piece_id, e.changes) for e in StockEdit.query.all()] == [
        ("DESIGN", dress_id, None, ["Name: Salwar suit → Cotton kurti"]),
    ]
    assert detail["title"] == "Cotton kurti" and [h["kind"] for h in detail["history"]] == ["DESIGN"]
    assert edits.piece_detail(second)["title"] == "Cotton kurti"  # every piece of the design


def test_a_show_closed_while_the_places_are_read_is_not_offered(app, monkeypatch):
    [code] = pieces()
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01"})
    assert show["location_id"] in [p["id"] for p in edits.piece_detail(code)["places"]]
    db.session.remove()  # the page is opened again, in a request of its own

    # The places are read with the show still on; the phone closes it before
    # the show itself is looked at.
    closed = []

    class ShowLookup:
        """Stands in for the Exhibition model in stock_edits."""

        def __getattr__(self, name):
            return getattr(Exhibition, name)

        @property
        def query(self):
            if not closed:
                closed.append(True)
                with app.app_context():
                    closed.append(stock.close_exhibition(db.session.get(Exhibition, show["id"]))["status"])
            return Exhibition.query

    monkeypatch.setattr(edits, "Exhibition", ShowLookup())
    places = [p["id"] for p in edits.piece_detail(code)["places"]]
    assert closed[1] == "CLOSED"
    assert show["location_id"] not in places and stock.default_location().id in places


# ── sales ──────────────────────────────────────────────────────────────
def test_a_sale_at_an_old_show_still_offers_that_show(app):
    old = stock.create_exhibition({"name": "Summer mela", "start": "2026-04-10"})
    for n in range(40):
        stock.create_exhibition({"name": f"Show {n}", "start": (date(2026, 6, 1) + timedelta(days=n)).isoformat()})
    at_show, at_home = pieces(2)
    show_sale = sell([at_show], location_id=old["location_id"])
    home_sale = sell([at_home])

    detail = edits.sale_detail(show_sale.id)
    assert detail["location_id"] == old["location_id"] and detail["place"] == "Summer mela · Apr 2026"
    names = [p["name"] for p in detail["places"]]
    assert names == ["Home"] + [f"Show {n}" for n in reversed(range(40))] + ["Summer mela"]  # the latest 40, then its own
    assert detail["places"][-1] == {"id": old["location_id"], "name": "Summer mela"}
    assert "Summer mela" not in [p["name"] for p in edits.sale_detail(home_sale.id)["places"]]


def test_a_piece_with_no_record_of_its_rack_goes_to_the_first_rack(app):
    """The app always records where a sold piece was taken from. If that record
    is missing, or names no place, the piece still comes off the bill: it goes
    to the shop's first rack, and the move is written down."""
    lost, unplaced, kept = codes = pieces(3)
    room = stock.add_location("Back room", kind="STORE")
    assert stock.apply_op(op("move", to_location_id=room["id"], codes=codes))["moved"] == codes
    sale = sell(codes)
    first_rack = stock.default_location()
    StockMove.query.filter_by(piece_id=piece(lost).id, reason="SOLD").delete()
    StockMove.query.filter_by(piece_id=piece(unplaced).id, reason="SOLD").update({"from_location_id": None})
    db.session.commit()

    def moves(code):
        return [(m.reason, m.to_location_id) for m in StockMove.query.filter_by(piece_id=piece(code).id).order_by(StockMove.id)]

    fixed = edits.fix_sale(sale.id, {"remove": [lost]})
    assert fixed["history"][0]["changes"] == [f"Took off {lost} (₹3,800); it is back in stock at {first_rack.name}"]
    assert (piece(lost).status, piece(lost).location_id, piece(lost).sale_id) == ("IN_STOCK", first_rack.id, None)
    assert moves(lost)[-1] == ("MOVED", first_rack.id)

    cancelled = edits.cancel_sale(sale.id)
    assert cancelled["history"][0]["changes"][1:] == [
        f"{unplaced} is back in stock at {first_rack.name}", f"{kept} is back in stock at Back room",
    ]
    assert {c: (piece(c).status, piece(c).location_id) for c in (unplaced, kept)} == {
        unplaced: ("IN_STOCK", first_rack.id), kept: ("IN_STOCK", room["id"]),
    }
    assert moves(unplaced)[-2:] == [("MOVED", room["id"]), ("MOVED", first_rack.id)]  # its sale move is gone
    assert moves(kept)[-1] == ("MOVED", room["id"])


def test_a_piece_is_not_taken_off_a_bill_cancelled_meanwhile(app, monkeypatch):
    first, second = pieces(2)
    sale = sell([first, second])
    sale_id, bill_no = sale.id, sale.bill_no
    db.session.remove()  # the laptop's change, in a request of its own
    landed = meanwhile(monkeypatch, app, "utcnow", lambda: edits.cancel_sale(sale_id)["cancelled"])

    assert refused(edits.fix_sale, sale_id, {"remove": [first]}) == f"{first} is not sold on bill {bill_no} any more."
    assert landed[1] is True
    sale = db.session.get(Sale, sale_id)
    assert sale.cancelled_at is not None and sale.total_paise == 760_000
    assert [item.code for item in sale.items] == [first, second]  # a cancelled bill keeps its lines
    assert [e.kind for e in StockEdit.query.filter_by(sale_id=sale_id)] == ["SALE_CANCELLED"]
    assert {piece(c).status for c in (first, second)} == {"IN_STOCK"}


def test_a_bill_is_not_cancelled_once_a_piece_of_it_is_exchanged_meanwhile(app, monkeypatch):
    first, second, other = pieces(3)
    sale = sell([first, second])
    sale_id, bill_no = sale.id, sale.bill_no
    db.session.remove()
    swap = op("exchange", exchange_of=bill_no, returns=[first], items=[{"code": other}], payment="CASH")
    landed = meanwhile(monkeypatch, app, "utcnow", lambda: stock.apply_op(swap))

    assert refused(edits.cancel_sale, sale_id) == f"{first} is not sold on bill {bill_no} any more."
    assert landed[1]["ok"], landed[1]
    exchange = Sale.query.filter_by(exchange_of_id=sale_id).one()
    assert db.session.get(Sale, sale_id).cancelled_at is None
    assert {c: (piece(c).status, piece(c).sale_id) for c in (first, second, other)} == {
        first: ("IN_STOCK", None), second: ("SOLD", sale_id), other: ("SOLD", exchange.id),
    }
    assert StockEdit.query.filter_by(sale_id=sale_id).count() == 0
    detail = edits.sale_detail(sale_id)
    assert detail["can_cancel"] is False
    assert detail["why_not_cancel"] == f"{first} on this bill was exchanged later, so it can't be cancelled."


def test_a_bill_cancelled_meanwhile_is_not_cancelled_twice(app, monkeypatch):
    [code] = pieces()
    sale = sell([code])
    sale_id, bill_no = sale.id, sale.bill_no
    db.session.remove()
    landed = meanwhile(monkeypatch, app, "utcnow", lambda: edits.cancel_sale(sale_id)["cancelled"])

    assert refused(edits.cancel_sale, sale_id) == f"{code} is not sold on bill {bill_no} any more."
    assert landed[1] is True
    assert db.session.get(Sale, sale_id).cancelled_at is not None
    assert [e.kind for e in StockEdit.query.filter_by(sale_id=sale_id)] == ["SALE_CANCELLED"]
    assert piece(code).status == "IN_STOCK"
