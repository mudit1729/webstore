"""Owner's dashboard reports: the less-travelled paths. Each test starts from an empty shop."""
import csv
import io
import json
from datetime import datetime, timezone

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.settings import Settings
from app.models.stock import Exhibition, Piece, StockMove, SupplierBill
from app.services import stock_reports as reports
from app.services import stock_service as stock

BASE = "http://localhost:5000"
IST = stock.IST


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    config = type("ReportsCoverageConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'store.db'}",
        "APP_URL": BASE, "GEMINI_API_KEY": "",
    })
    monkeypatch.setitem(config_map, "reports-coverage", config)
    flask_app = create_app("reports-coverage")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()


def line(title="Salwar suit", quantity=1, price=3800, cost=2095):
    return {"title": title, "hsn": "6204", "quantity": quantity, "cost_inr": cost, "gst_rate": 5, "price_inr": price}


def save_bill(lines=None, **extra):
    return stock.save_bill({
        "supplier": "Manya Fashions", "bill_no": "411", "total_inr": 8798, "lines": lines or [line()], **extra,
    })


def op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


def apply(kind, **fields):
    result = stock.apply_op(op(kind, **fields))
    assert result["ok"], result
    return result


def rows(text):
    return list(csv.reader(io.StringIO(text.lstrip("﻿"))))


def test_no_month_means_this_month_in_india(ctx, monkeypatch):
    evening = datetime(2026, 11, 30, 19, 0, tzinfo=timezone.utc)  # 00:30 on 1 December in India
    monkeypatch.setattr(reports, "utcnow", lambda: evening)
    assert reports.parse_month(None) == reports.parse_month("") == (2026, 12)
    r = reports.month_report()
    assert (r["month"], r["label"], r["is_current"], r["as_of"]) == ("2026-12", "December 2026", True, evening.isoformat())
    assert r["months"] == [{"key": "2026-12", "label": "December 2026"}]


def test_unreadable_saved_costs_count_as_not_typed(ctx):
    Settings.set("stock_costs:2026-10", "{staff: 20000")
    assert reports.month_costs(2026, 10) == {"staff": None, "rent": None}
    assert reports.month_report("2026-10")["costs_complete"] is False

    r = reports.save_month_costs({"month": "2026-10", "rent_inr": "9,000"})
    assert r["costs"] == {"staff": None, "rent": 900_000}
    assert json.loads(Settings.get("stock_costs:2026-10")) == {"staff": None, "rent": 900_000}


@pytest.mark.parametrize("saved", ["null", "[]", "5", '"rent"'])
def test_saved_costs_that_are_json_but_not_an_object_count_as_not_typed(ctx, saved):
    Settings.set("stock_costs:2026-11", saved)
    assert reports.month_costs(2026, 11) == {"staff": None, "rent": None}
    assert reports.save_month_costs({"month": "2026-11", "staff_inr": "20,000"})["costs"] == {"staff": 2_000_000, "rent": None}


def test_a_piece_missed_twice_stays_out_from_the_first_time(ctx):
    [code] = save_bill(received_on="2026-09-01")["codes"]
    rack = Piece.query.filter_by(code=code).one().location_id

    def count(day, codes):
        at = f"2026-09-{day:02d}T10:00:00+05:30"
        return apply("count", location_id=rack, codes=codes, at=at, started_at=at)

    assert count(10, [])["missing"] == [code]
    # A phone that counted on 5 Sep, offline, sends its count late: the piece was there then.
    assert count(5, [code])["moved_here"] == [code]
    assert count(20, [])["missing"] == [code]

    piece_id = Piece.query.filter_by(code=code).one().id
    moves = StockMove.query.filter_by(piece_id=piece_id).order_by(StockMove.at).all()
    assert [m.reason for m in moves] == ["RECEIVED", "FOUND", "MISSING", "MISSING"]
    moments = [datetime(2026, 9, day, 12, 0, tzinfo=IST) for day in (8, 15, 25)]
    assert [s["pieces"] for s in reports._stock_at(moments)] == [1, 0, 0]


def test_a_bill_without_a_date_counts_on_the_day_it_was_saved(ctx):
    saved = save_bill([line(quantity=2)], received_on="2026-10-01")
    bill = db.session.get(SupplierBill, saved["bill_id"])
    assert bill.bill_date is None
    bill.saved_at = datetime(2026, 9, 30, 20, 0, tzinfo=timezone.utc)  # 1:30 am on 1 October in India
    db.session.commit()

    assert rows(reports.purchases_csv("2026-10"))[1:] == [["Manya Fashions", "411", "2026-10-01", "2", "4190.00", "8798.00"]]
    assert rows(reports.purchases_csv("2026-09"))[1:] == []
    october = reports.month_report("2026-10")
    assert october["bought"] == {"bills": 1, "pieces": 2, "cost_paise": 419_000}
    assert october["gst"]["credit_paise"] == round(419_000 * 5 / 100)
    assert reports.month_report("2026-09")["bought"]["bills"] == 0


def test_a_show_without_dates_charges_its_fee_in_the_month_it_was_made(ctx):
    [code] = save_bill(received_on="2026-10-01")["codes"]
    show = stock.create_exhibition({"name": "Pop-up", "stall_fee_inr": 2000})
    db.session.get(Exhibition, show["id"]).created_at = datetime(2026, 9, 30, 19, 0, tzinfo=timezone.utc)  # 1 Oct in India
    db.session.commit()
    apply("sale", payment="CASH", location_id=show["location_id"], at="2026-11-05T12:00:00+05:30", items=[{"code": code}])

    october = reports.month_report("2026-10")
    popup = {w["name"]: w for w in october["where"]}["Pop-up"]
    assert october["stall_fees_paise"] == 200_000
    assert (popup["start"], popup["pieces"], popup["fee_paise"], popup["fee_month"]) == (None, 0, 200_000, None)

    september = reports.month_report("2026-09")
    assert september["stall_fees_paise"] == 0 and [w["name"] for w in september["where"]] == ["Home"]

    november = reports.month_report("2026-11")
    popup = {w["name"]: w for w in november["where"]}["Pop-up"]
    assert november["stall_fees_paise"] == 0
    assert (popup["pieces"], popup["sales_paise"], popup["fee_paise"], popup["fee_month"]) == (1, 380_000, None, "Oct 2026")


def test_pieces_place_must_be_a_number(ctx):
    for place in ("Rack 1", "1.5"):
        with pytest.raises(stock.StockError) as err:
            reports.pieces_list(place=place)
        assert str(err.value) == "Choose a place from the list."


def test_customers_when_every_sale_was_a_walk_in(ctx):
    [code] = save_bill()["codes"]
    apply("sale", payment="CASH", items=[{"code": code}])
    assert reports.customers() == {
        "total": 0, "limit": reports.CUSTOMER_LIMIT, "no_number": {"bills": 1, "sales_paise": 380_000}, "customers": [],
    }


def test_money_given_back_on_an_exchange_in_the_sales_csv(ctx):
    suit, kurti = save_bill([line(), line("Kurti", price=1800, cost=900)], received_on="2026-10-01")["codes"]
    sale = apply("sale", payment="UPI", customer_phone="9876543210", customer_name="Asha",
                 at="2026-10-05T12:00:00+05:30", items=[{"code": suit}])["sale"]
    swap = apply("exchange", exchange_of=sale["bill_no"], returns=[suit], items=[{"code": kurti}], payment="CASH",
                 at="2026-10-07T12:00:00+05:30")
    assert swap["problems"] == [] and swap["sale"]["total_paise"] == -200_000

    header, bought, *exchanged = rows(reports.sales_csv("2026-10"))
    assert header[5] == "Paid by" and bought[5] == "Google Pay"
    assert [r[5] for r in exchanged] == ["Given back by Cash", "Given back by Cash"]
    assert [(r[0], r[2], r[3]) for r in exchanged] == [(swap["sale"]["bill_no"], "Asha", "919876543210")] * 2
    assert [(r[6], r[7], r[9]) for r in exchanged] == [
        (suit, f"Brought back from bill {sale['bill_no']}: Salwar suit", "-3800.00"),
        (kurti, "Kurti", "1800.00"),
    ]
