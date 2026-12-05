"""Purchase → Return: goods going back to a supplier, and undoing a return."""
import csv
import io
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import Piece, Sale, StockMove, SupplierReturn, SupplierReturnItem
from app.services import stock_edits as edits
from app.services import stock_reports as reports
from app.services import stock_returns as returns
from app.services import stock_service as stock
from app.services.stock_service import StockError

PASSWORD = "shop-password-for-return-tests"
OWNER = "owner-password-for-return-tests"
HEADERS = {"X-Stock-App": "1"}


@pytest.fixture
def app(tmp_path):
    class ReturnConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'store.db'}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = OWNER
        GEMINI_API_KEY = ""

    config_map["return-test"] = ReturnConfig
    flask_app = create_app("return-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("return-test", None)


def today():
    return stock.ist_day(stock.utcnow())


def pieces(quantity=2, supplier="Manya Fashions", price=3800, cost=2000, bill_date="2026-08-03"):
    saved = stock.save_bill({
        "supplier": supplier, "bill_no": f"B-{stock.secrets.token_hex(3)}", "bill_date": bill_date,
        "total_inr": 9000,
        "lines": [{"title": "Salwar suit", "hsn": "6204", "quantity": quantity, "cost_inr": cost, "gst_rate": 5,
                   "price_inr": price, "sizes": {"M": quantity}}],
    })
    return saved["codes"]


def new_ref():
    return stock.secrets.token_hex(12)


def send(codes, **fields):
    return returns.save_return({"ref": fields.pop("ref", None) or new_ref(), "codes": codes, **fields})


def op(kind, **fields):
    return {"ref": new_ref(), "kind": kind, **fields}


def sell(codes):
    result = stock.apply_op(op("sale", payment="CARD", items=[{"code": c} for c in codes]))
    assert result["ok"], result
    return result["sale"]


def piece(code):
    return Piece.query.filter_by(code=code).one()


def rack(name):
    return stock.add_location(name)["id"]


def error(fn, *args):
    with pytest.raises(StockError) as caught:
        fn(*args)
    db.session.rollback()
    return str(caught.value)


def number(n):
    return f"RT/{stock.financial_year(today())}/{n:04d}"


def same(got, want):
    """Postgres hands times back in the server's time zone: compare the moment."""
    assert {k: v for k, v in got.items() if k != "at"} == {k: v for k, v in want.items() if k != "at"}
    assert datetime.fromisoformat(got["at"]) == datetime.fromisoformat(want["at"])
    return True


def no_bill(*codes):
    for code in codes:
        piece(code).bill_id = None
    db.session.commit()


# ── scanning a piece ──────────────────────────────────────────────────
def test_a_scanned_piece_shows_its_supplier_and_cost(app):
    a, b, c = pieces(3)
    shown = returns.return_piece(f" {a.lower()} ")
    assert shown["code"] == a and shown["title"] == "Salwar suit" and shown["size"] == "M"
    assert shown["cost_paise"] == 200_000 and shown["supplier"] == "Manya Fashions"
    assert shown["bill_no"].startswith("B-") and shown["bill_date"] == "2026-08-03" and shown["missing"] is False

    edits.edit_piece(b, {"status": "MISSING"})
    assert returns.return_piece(b)["missing"] is True  # a missing piece that turned up can still go back

    no_bill(c)
    alone = returns.return_piece(c)
    assert (alone["supplier"], alone["bill_no"], alone["bill_date"]) == ("", "", None)

    assert error(returns.return_piece, "D-0000-1") == "D-0000-1 is not in the stock list."
    assert error(returns.return_piece, "") == "That piece is not in the stock list."
    assert error(returns.return_piece, None) == "That piece is not in the stock list."
    sale = sell([a])
    assert error(returns.return_piece, a).startswith(f"{a} was already sold on") and sale["bill_no"] in error(
        returns.return_piece, a)
    ret = send([b])
    assert error(returns.return_piece, b) == f"{b} went back to the supplier on {today().strftime('%-d %b')} (return {ret['return_no']})."


# ── sending pieces back ───────────────────────────────────────────────
def test_pieces_sent_back_leave_the_stock_list_racks_shows_and_website(app):
    a, b = pieces(2)
    other = pieces(1, price=4200)[0]
    rack2 = rack("Rack 2")
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01", "end": "2026-12-20"})
    edits.edit_piece(a, {"location_id": rack2})
    edits.edit_piece(b, {"location_id": show["location_id"]})
    product = piece(a).product
    product.status = "PUBLISHED"
    db.session.commit()
    before = stock.utcnow()

    ref = new_ref()
    saved = send([a, b.lower(), a], ref=ref, note="  Colour   ran  ", supplier="manya fashions")
    assert saved["return_no"] == number(1) and saved["supplier"] == "Manya Fashions" and saved["note"] == "Colour ran"
    assert saved["pieces"] == 2 and saved["total_cost_paise"] == 400_000
    assert [i["code"] for i in saved["items"]] == [a, b] and saved["items"][0]["cost_paise"] == 200_000
    assert saved["can_undo"] is True and saved["cancelled"] is False and saved["cancelled_at"] is None

    for code, was in ((a, rack2), (b, show["location_id"])):
        p = piece(code)
        assert p.status == "RETURNED" and p.location_id is None
        move = StockMove.query.filter_by(piece_id=p.id).order_by(StockMove.id.desc()).first()
        assert (move.reason, move.from_location_id, move.to_location_id, move.client_ref) == ("TO_SUPPLIER", was, None, ref)
    assert product.status == "SOLD_OUT"  # the design's last pieces went back
    assert stock.exhibition_summary(db.session.get(stock.Exhibition, show["id"]))["still_out"] == 0

    # the phones see the new status on their next sync and drop the pieces
    synced = {p["c"]: p for p in stock.sync_payload(before.isoformat())["pieces"]}
    assert synced[a]["st"] == "RETURNED" and synced[b]["st"] == "RETURNED" and synced[a]["l"] is None
    assert stock.sync_payload(None)["pieces"][0]["st"] == "RETURNED"

    # a resend after a lost reply returns the first result
    assert same(send([other], ref=ref), saved)
    assert SupplierReturn.query.count() == 1 and piece(other).status == "IN_STOCK"
    assert send([other])["return_no"] == number(2)


def test_website_price_follows_what_is_left(app):
    a, b = pieces(2)
    edits.edit_piece(b, {"price_inr": 4500})
    product = piece(a).product
    assert product.price_inr == piece(a).price_paise
    product.status = "PUBLISHED"
    db.session.commit()
    send([a])
    assert product.price_inr == piece(b).price_paise and product.status == "PUBLISHED"


def refused(data):
    return error(returns.save_return, data)


def test_refusals_save_nothing(app):
    a, b, c, d = pieces(4)
    elsewhere = pieces(1, supplier="Kala Creations")[0]
    sell([b])
    send([c])
    before = SupplierReturn.query.count()

    no_ref = "This return has no valid reference and was not saved."
    assert refused({"codes": [a]}) == no_ref
    assert refused({"ref": "bad ref!", "codes": [a]}) == no_ref
    assert refused({"ref": 12345678, "codes": [a]}) == no_ref
    assert refused({"ref": new_ref(), "codes": a}) == "The pieces could not be read."
    assert refused({"ref": new_ref()}) == "The pieces could not be read."
    assert refused({"ref": new_ref(), "codes": []}) == "Scan the pieces going back."
    assert refused({"ref": new_ref(), "codes": ["", None, "  "]}) == "Scan the pieces going back."
    many = [f"D-9{n:04d}-1" for n in range(returns.MAX_RETURN_PIECES + 1)]
    assert refused({"ref": new_ref(), "codes": many}) == "At most 200 pieces in one return."

    problems = refused({"ref": new_ref(), "codes": [a, "D-0000-1", b, c]})
    assert "D-0000-1 is not in the stock list." in problems
    assert f"{b} was already sold on" in problems and f"{c} went back to the supplier on" in problems
    assert a not in problems

    mixed = refused({"ref": new_ref(), "codes": [a, elsewhere, d]})
    assert mixed == (
        f"One supplier per return: {a} is from Manya Fashions, {elsewhere} is from Kala Creations. "
        "Send each supplier's pieces back on their own."
    )
    assert refused({"ref": new_ref(), "codes": [a], "supplier": "Kala Creations"}) == (
        "These pieces came from Manya Fashions, not Kala Creations."
    )
    assert refused({"ref": new_ref(), "codes": [a], "supplier": "Nobody  Known"}) == (
        "These pieces came from Manya Fashions, not Nobody Known."
    )

    assert SupplierReturn.query.count() == before
    assert piece(a).status == "IN_STOCK" and piece(d).status == "IN_STOCK" and piece(elsewhere).status == "IN_STOCK"
    assert StockMove.query.filter_by(reason="TO_SUPPLIER").count() == 1  # only c's


def test_pieces_with_no_bill_need_a_supplier_picked(app):
    a, b = pieces(2)
    billed = pieces(1, supplier="Kala Creations")[0]
    no_bill(a, b)
    assert refused({"ref": new_ref(), "codes": [a]}) == "Which supplier are they going back to? Pick one from the list."
    assert refused({"ref": new_ref(), "codes": [a], "supplier": "Zed Traders"}) == (
        "Zed Traders is not on the shop's list of suppliers. Pick one from the list."
    )
    saved = send([a], supplier=" manya   fashions ")
    assert saved["supplier"] == "Manya Fashions"
    # with a billed piece in the return, its bill decides and no pick is needed
    assert send([b, billed])["supplier"] == "Kala Creations"


# ── what a returned piece can't do ────────────────────────────────────
def test_a_returned_piece_cant_be_sold_moved_counted_or_removed(app):
    a, b, c = pieces(3)
    rack2 = rack("Rack 2")
    first = sell([b])
    ret = send([a])
    note = f"{a} went back to the supplier on {today().strftime('%-d %b')} (return {ret['return_no']})."

    sale = stock.apply_op(op("sale", payment="CARD", items=[{"code": a}]))
    assert sale["ok"] is False and sale["error"] == note
    swap = stock.apply_op(op("exchange", exchange_of=first["bill_no"], returns=[b], items=[{"code": a}], payment="UPI"))
    assert note in swap.get("error", "") + " ".join(swap.get("problems", []))
    sale_id = Sale.query.filter_by(bill_no=first["bill_no"]).one().id
    assert error(edits.fix_sale, sale_id, {"add": [a]}) == note

    moved = stock.apply_op(op("move", codes=[a], to_location_id=rack2))
    assert moved["ok"] and moved["problems"] == [note] and moved["moved"] == []
    counted = stock.apply_op(op("count", location_id=rack2, codes=[a]))
    assert counted["ok"] and note + " It was found on the rack: check the return." in counted["problems"]

    assert error(edits.edit_piece, a, {"status": "IN_STOCK"}) == note
    assert error(edits.edit_piece, a, {"location_id": rack2}) == note[:-1] + ", so it isn't on a rack."
    assert error(edits.remove_piece, a) == note[:-1] + ", so it can't be removed."
    assert piece(a).status == "RETURNED" and piece(a).location_id is None

    detail = edits.piece_detail(a)
    assert same(detail["supplier_return"], {
        "id": ret["id"], "return_no": ret["return_no"], "at": ret["at"], "supplier": "Manya Fashions",
    })
    assert detail["can_remove"] is False and detail["why_not_remove"] == note[:-1] + ", so it can't be removed."
    assert edits.piece_detail(c)["supplier_return"] is None

    # the bill's supplier can't change while its pieces are on a return
    assert error(edits.edit_piece, c, {"supplier": "Kala Creations"}) == (
        f"Pieces of this supplier bill went back to Manya Fashions on return {ret['return_no']}, so its supplier can't change."
    )


def test_a_cost_fixed_later_fixes_the_return(app):
    a, b = pieces(2)
    ret = send([a, b])
    edits.edit_piece(a, {"cost_inr": 2500})
    saved = db.session.get(SupplierReturn, ret["id"])
    assert [i.cost_paise for i in saved.items] == [250_000, 200_000] and saved.total_cost_paise == 450_000


def test_a_note_without_a_return(app):
    a = pieces(1)[0]
    piece(a).status = "RETURNED"  # e.g. left over after the migration was undone
    db.session.commit()
    assert stock._returned_note(piece(a)) == f"{a} went back to the supplier."
    assert edits.piece_detail(a)["supplier_return"] is None


# ── undoing a return ──────────────────────────────────────────────────
def test_undo_puts_each_piece_back_where_it_was(app):
    a, b, c, d = pieces(4)
    rack2 = rack("Rack 2")
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01", "end": "2026-12-20"})
    closing = stock.create_exhibition({"name": "Kala Utsav", "start": "2026-12-01", "end": "2026-12-03"})
    edits.edit_piece(a, {"location_id": rack2})
    edits.edit_piece(b, {"location_id": show["location_id"]})
    edits.edit_piece(c, {"location_id": closing["location_id"]})
    product = piece(a).product
    product.status = "PUBLISHED"
    db.session.commit()
    ret = send([a, b, c, d])
    assert product.status == "SOLD_OUT"
    stock.close_exhibition(db.session.get(stock.Exhibition, closing["id"]))
    assert piece(c).status == "RETURNED"  # closing a show doesn't touch pieces that went back

    undone = returns.undo_return(ret["id"])
    assert undone["cancelled"] is True and undone["cancelled_at"] and undone["can_undo"] is False
    assert undone["return_no"] == ret["return_no"] and undone["pieces"] == 4
    assert piece(a).location_id == rack2 and piece(b).location_id == show["location_id"]
    assert piece(c).location_id == stock.default_location().id  # that show has closed
    assert all(piece(code).status == "IN_STOCK" for code in (a, b, c, d))
    assert StockMove.query.filter_by(reason="TO_SUPPLIER").count() == 0
    last = StockMove.query.filter_by(piece_id=piece(c).id).order_by(StockMove.id.desc()).first()
    assert last.reason == "MOVED" and last.to_location_id == stock.default_location().id
    assert product.status == "PUBLISHED"

    assert error(returns.undo_return, ret["id"]) == f"Return {ret['return_no']} is already undone."
    again = send([a])
    assert again["return_no"] == number(2)  # the undone return keeps its number
    listed = returns.recent_returns()
    assert listed["limit"] == returns.RETURNS_LIMIT
    assert [r["return_no"] for r in listed["returns"]] == [number(2), number(1)]
    assert listed["returns"][1]["cancelled"] is True

    # a piece removed after its return was undone leaves the line as it was
    edits.remove_piece(d)
    line = SupplierReturnItem.query.filter_by(code=d).one()
    assert line.piece_id is None and line.cost_paise == 200_000


def test_undo_only_on_the_day(app):
    a, b = pieces(2)
    ret = send([a])
    saved = db.session.get(SupplierReturn, ret["id"])
    saved.returned_at = stock.utcnow() - timedelta(days=2)
    db.session.commit()
    made = stock.ist_day(saved.returned_at).strftime("%-d %b")
    assert error(returns.undo_return, ret["id"]) == (
        f"Return {ret['return_no']} was made on {made}. A return can only be undone on the day it was made."
    )
    assert returns.recent_returns()["returns"][0]["can_undo"] is False
    assert piece(a).status == "RETURNED"

    later = send([b])
    piece(b).status = "IN_STOCK"  # changed some other way meanwhile
    db.session.commit()
    assert error(returns.undo_return, later["id"]) == f"{b} is not on return {later['return_no']} any more."
    assert db.session.get(SupplierReturn, later["id"]).cancelled_at is None

    for wrong in ("abc", None, 0, -1, 2**31, 99999, "1e9"):
        assert error(returns.undo_return, wrong) == "That return was not found.", wrong


# ── saving when the database refuses ──────────────────────────────────
def test_a_return_the_database_refuses_is_not_kept(app, monkeypatch):
    a = pieces(1)[0]

    def refuse():
        raise stock.IntegrityError("COMMIT", {}, Exception("refused"))

    monkeypatch.setattr(db.session, "commit", refuse)
    with pytest.raises(StockError) as err:
        send([a])
    monkeypatch.undo()
    assert str(err.value) == "The return could not be saved. Try again."
    assert SupplierReturn.query.count() == 0 and piece(a).status == "IN_STOCK"


def test_the_same_return_sent_twice_at_once(app, monkeypatch):
    a, b = pieces(2)
    ref = new_ref()
    winner = {}

    def racing():
        monkeypatch.undo()
        db.session.rollback()
        winner.update(send([b], ref=ref))  # the other copy got in first
        raise stock.IntegrityError("COMMIT", {}, Exception("duplicate client_ref"))

    monkeypatch.setattr(db.session, "commit", racing)
    result = send([a], ref=ref)
    assert same(result, winner) and [i["code"] for i in result["items"]] == [b]
    assert piece(a).status == "IN_STOCK" and piece(b).status == "RETURNED"
    assert SupplierReturn.query.count() == 1


def test_return_numbers_are_taken_one_at_a_time_on_postgres(app, monkeypatch):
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
    assert returns.next_return_no(date(2030, 5, 1)) == "RT/30-31/0001"
    assert locks == [{"key": returns.RETURN_NO_LOCK}]


# ── reports ───────────────────────────────────────────────────────────
def test_reports_take_returns_into_account(app):
    month = today().strftime("%Y-%m")
    # Steps back in time of up to an hour, kept inside today in India: just
    # after midnight, a whole hour back would be yesterday (or last month).
    since_midnight = stock.utcnow() - datetime.combine(today(), datetime.min.time(), tzinfo=stock.IST)
    step = min(timedelta(hours=1), since_midnight / 3)
    a, b, c = pieces(3, bill_date=today().isoformat())
    kept = pieces(1, supplier="Kala Creations")[0]
    for code in (a, b, c, kept):
        piece(code).received_at = stock.utcnow() - 2 * step
    db.session.commit()
    first = reports.month_report(month)
    assert first["returned"] == {"returns": 0, "pieces": 0, "cost_paise": 0}

    ret = send([a, b])
    gone = db.session.get(SupplierReturn, ret["id"])
    gone.returned_at = stock.utcnow() - step
    StockMove.query.filter_by(reason="TO_SUPPLIER").update({StockMove.at: gone.returned_at})
    db.session.commit()
    undone = send([c])
    returns.undo_return(undone["id"])

    after = reports.month_report(month)
    assert after["returned"] == {"returns": 1, "pieces": 2, "cost_paise": 400_000}
    assert after["gst"]["credit_paise"] == first["gst"]["credit_paise"] - 20_000  # 5% on ₹4,000 went back
    assert after["stock_end"]["pieces"] == first["stock_end"]["pieces"] - 2
    assert after["stock_end"]["cost_paise"] == first["stock_end"]["cost_paise"] - 400_000
    between, now = reports._stock_at([stock.utcnow() - step * 3 / 2, stock.utcnow()])
    assert between["pieces"] == now["pieces"] + 2  # in stock until the day they went back

    rows = {r["name"]: r for r in reports.supplier_table()}
    assert rows["Manya Fashions"]["returned"] == 2 and rows["Manya Fashions"]["returned_cost_paise"] == 400_000
    assert rows["Manya Fashions"]["in_stock"] == 1 and rows["Manya Fashions"]["bought"] == 3
    assert rows["Kala Creations"]["returned"] == 0 and rows["Kala Creations"]["returned_cost_paise"] == 0

    lines = list(csv.reader(io.StringIO(reports.purchases_csv(month).lstrip("﻿"))))
    back = [line for line in lines if line[1].startswith("Return ")]
    assert back == [
        ["Manya Fashions", f"Return {ret['return_no']}", today().isoformat(), "-2", "-4000.00", ""],
        ["Manya Fashions", f"Return {undone['return_no']} (undone)", today().isoformat(), "0", "0.00", ""],
    ]


# ── the API ───────────────────────────────────────────────────────────
def signed_in(app):
    client = app.test_client()
    assert client.post("/team/login", data={"password": PASSWORD}).status_code in (200, 302)
    return client


def test_routes(app):
    a, b = pieces(2)
    out = app.test_client()
    calls = [
        ("get", f"/team/api/returns/piece/{a}"), ("get", "/team/api/returns"),
        ("post", "/team/api/returns"), ("post", "/team/api/returns/1/undo"),
    ]
    for method, url in calls:
        assert getattr(out, method)(url, json={}, headers=HEADERS).status_code == 401, url

    client = signed_in(app)  # the shop password is enough: no owner unlock
    for method, url in calls[2:]:
        response = getattr(client, method)(url, json={})
        assert response.status_code == 400 and response.json["error"] == "Missing app header.", url

    shown = client.get(f"/team/api/returns/piece/{a.lower()}")
    assert shown.status_code == 200 and shown.json["code"] == a and shown.json["cost_paise"] == 200_000
    unknown = client.get("/team/api/returns/piece/D-0000-1")
    assert unknown.status_code == 400 and unknown.json["error"] == "D-0000-1 is not in the stock list."

    not_json = client.post("/team/api/returns", data="x", headers=HEADERS)
    assert not_json.status_code == 400 and not_json.json["error"] == "Send the details as JSON."
    saved = client.post("/team/api/returns", json={"ref": new_ref(), "codes": [a, b], "note": "torn"}, headers=HEADERS)
    assert saved.status_code == 200 and saved.json["pieces"] == 2 and saved.json["note"] == "torn"
    listed = client.get("/team/api/returns")
    assert listed.status_code == 200 and [r["id"] for r in listed.json["returns"]] == [saved.json["id"]]

    undone = client.post(f"/team/api/returns/{saved.json['id']}/undo", headers=HEADERS)
    assert undone.status_code == 200 and undone.json["cancelled"] is True
    again = client.post(f"/team/api/returns/{saved.json['id']}/undo", headers=HEADERS)
    assert again.status_code == 400 and "already undone" in again.json["error"]
    huge = client.post("/team/api/returns/99999999999/undo", headers=HEADERS)
    assert huge.status_code == 400 and huge.json["error"] == "That return was not found."
