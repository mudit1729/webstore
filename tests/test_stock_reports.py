"""Tests for the owner's dashboard: a month's profit, GST, stock and CSVs."""
import csv
import io
from datetime import datetime

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import Piece
from app.services import stock_reports as reports
from app.services import stock_service as stock

PASSWORD = "shop-password-for-report-tests"
OWNER = "owner-password-for-report-tests"
IST = stock.IST


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("reports") / "store.db"

    class ReportTestConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = OWNER
        GEMINI_API_KEY = ""

    config_map["report-test"] = ReportTestConfig
    flask_app = create_app("report-test")
    with flask_app.app_context():
        db.create_all()
        _october(flask_app)
    yield flask_app
    config_map.pop("report-test", None)


def _op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


def _october(flask_app):
    """One supplier bill, three sales and a show in October 2026."""
    saved = stock.save_bill({
        "supplier": "Manya Fashions", "supplier_gstin": "24ABCDE1234F1Z5", "bill_no": "405", "bill_date": "2026-10-03",
        "total_inr": 10269,
        "lines": [
            {"title": "Salwar suit", "hsn": "6204", "quantity": 4, "cost_inr": 2095, "gst_rate": 5, "price_inr": 3800,
             "sizes": {"S": 1, "M": 1, "L": 1, "XL": 1}},
            {"title": "Kurti", "hsn": "6206", "quantity": 2, "cost_inr": 900, "gst_rate": 5, "price_inr": 1800, "sizes": {}},
        ],
    })
    received = datetime(2026, 10, 3, 11, 0, tzinfo=IST)
    for piece in Piece.query.all():
        piece.received_at = received
    db.session.commit()
    suits, kurtis = saved["products"][0]["codes"], saved["products"][1]["codes"]

    show = stock.create_exhibition({"name": "Hilife", "start": "2026-10-09", "end": "2026-10-11", "stall_fee_inr": 10000})
    assert stock.apply_op(_op("move", to_location_id=show["location_id"], codes=[suits[2]], at="2026-10-08T18:00:00+05:30"))["ok"]

    assert stock.apply_op(_op("sale", payment="UPI", customer_phone="9876543210", at="2026-10-05T12:00:00+05:30",
                              items=[{"code": suits[0]}, {"code": kurtis[0]}]))["ok"]
    assert stock.apply_op(_op("sale", payment="CARD", location_id=show["location_id"], at="2026-10-10T16:00:00+05:30",
                              items=[{"code": suits[2], "price_paise": 350_000}]))["ok"]
    # A November sale, which October must not count
    assert stock.apply_op(_op("sale", payment="CASH", at="2026-11-02T12:00:00+05:30", items=[{"code": suits[1]}]))["ok"]


@pytest.fixture
def ctx(app):
    with app.app_context():
        yield


def test_month_bounds_are_india_time():
    start, end, first, last = reports.month_bounds(2026, 12)
    assert start.isoformat() == "2026-11-30T18:30:00+00:00"
    assert end.isoformat() == "2026-12-31T18:30:00+00:00"
    assert (first.isoformat(), last.isoformat()) == ("2026-12-01", "2026-12-31")
    with pytest.raises(stock.StockError):
        reports.parse_month("2026-13")
    with pytest.raises(stock.StockError):
        reports.parse_month("October")


def test_october_profit_and_gst(ctx):
    r = reports.month_report("2026-10")
    assert r["label"] == "October 2026" and not r["is_current"]
    assert (r["pieces_sold"], r["bills"]) == (3, 2)
    assert r["sales_paise"] == 380_000 + 180_000 + 350_000

    rates = {x["rate"]: x for x in r["by_rate"]}
    assert rates[18]["sales_paise"] == 730_000 and rates[18]["pieces"] == 2
    assert rates[5]["sales_paise"] == 180_000
    gst = sum(stock.split_gst(p, rate)[1] for p, rate in [(380_000, 18), (180_000, 5), (350_000, 18)])
    assert r["gst_paise"] == gst

    cost = 209_500 * 2 + 90_000
    assert r["cost_paise"] == cost
    assert r["margin_paise"] == r["sales_paise"] - cost
    assert r["stall_fees_paise"] == 1_000_000
    assert r["costs"] == {"staff": None, "rent": None} and not r["costs_complete"]
    assert r["profit_paise"] == r["margin_paise"] - 1_000_000

    where = {w["name"]: w for w in r["where"]}
    assert where["Home"]["pieces"] == 2 and where["Home"]["fee_paise"] is None
    assert where["Hilife"]["sales_paise"] == 350_000 and where["Hilife"]["fee_paise"] == 1_000_000

    # Credit: 5% GST on 4 suits at ₹2,095 and 2 kurtis at ₹900
    assert r["gst"]["credit_paise"] == round((4 * 209_500 + 2 * 90_000) * 5 / 100)
    assert r["gst"]["net_paise"] == gst - r["gst"]["credit_paise"]
    assert r["gst"]["due"] == "2026-11-20"
    assert r["bought"] == {"bills": 1, "pieces": 6, "cost_paise": 4 * 209_500 + 2 * 90_000}


def test_stock_on_a_past_day(ctx):
    r = reports.month_report("2026-10")
    assert r["stock_start"]["pieces"] == 0  # received on 3 Oct
    # 6 received, 3 sold in October; the November sale still counts as stock on 31 Oct
    assert r["stock_end"]["pieces"] == 3
    assert r["stock_end"]["cost_paise"] == 2 * 209_500 + 90_000
    nov = reports.month_report("2026-11")
    assert nov["stock_start"] == r["stock_end"]
    assert nov["pieces_sold"] == 1 and nov["stall_fees_paise"] == 0


def test_missing_piece_leaves_stock_when_marked(ctx):
    piece = Piece.query.filter_by(status="IN_STOCK").order_by(Piece.code).first()
    when = datetime(2026, 11, 15, 12, 0, tzinfo=IST)
    stock._move(piece, piece.location_id, "MISSING", None, when)
    piece.status = "MISSING"
    db.session.commit()
    try:
        before, after = reports._stock_at([datetime(2026, 11, 10, tzinfo=IST), datetime(2026, 11, 20, tzinfo=IST)])
        assert (before["pieces"], after["pieces"]) == (2, 1)
    finally:
        piece.status = "IN_STOCK"
        db.session.commit()


def test_month_costs_complete_the_profit(ctx):
    r = reports.save_month_costs({"month": "2026-10", "staff_inr": "20,000", "rent_inr": ""})
    assert r["costs"] == {"staff": 2_000_000, "rent": None} and not r["costs_complete"]
    r = reports.save_month_costs({"month": "2026-10", "rent_inr": "15000"})
    assert r["costs"] == {"staff": 2_000_000, "rent": 1_500_000} and r["costs_complete"]
    assert r["profit_paise"] == r["margin_paise"] - 1_000_000 - 2_000_000 - 1_500_000
    with pytest.raises(stock.StockError):
        reports.save_month_costs({"month": "2026-10", "staff_inr": "lots"})
    assert reports.month_report("2026-09")["costs"] == {"staff": None, "rent": None}


def test_future_month_is_refused(ctx):
    with pytest.raises(stock.StockError, match="not started"):
        reports.month_report("2099-01")
    keys = [m["key"] for m in reports.available_months()]
    assert keys[-1] == "2026-10" and keys == sorted(keys, reverse=True)


def test_suppliers_pieces_customers(ctx):
    [row] = reports.supplier_table()
    assert (row["name"], row["bought"], row["sold"], row["in_stock"]) == ("Manya Fashions", 6, 4, 2)
    assert row["sold_pct"] == 67 and row["margin_pct"] is not None

    listed = reports.pieces_list(q="kurti", status="IN_STOCK")
    assert listed["total"] == 1 and listed["pieces"][0]["title"] == "Kurti"
    assert reports.pieces_list(q="manya", status="SOLD")["total"] == 4
    assert reports.pieces_list(status="")["total"] == 6

    people = reports.customers()
    assert people["total"] == 1 and people["no_number"]["bills"] == 2
    assert people["customers"][0]["phone"] == "+91 98765 43210"
    assert people["customers"][0]["pieces"] == 2


def test_csv_files(ctx):
    rows = list(csv.reader(io.StringIO(reports.sales_csv("2026-10").lstrip("﻿"))))
    assert rows[0][0] == "Bill no" and len(rows) == 4  # header + 3 pieces
    assert {r[4] for r in rows[1:]} == {"Home", "Hilife"}
    assert sum(float(r[9]) for r in rows[1:]) == 9100.0
    purchases = list(csv.reader(io.StringIO(reports.purchases_csv("2026-10").lstrip("﻿"))))
    assert purchases[1][:4] == ["Manya Fashions", "405", "2026-10-03", "6"]
    assert reports._text("=HYPERLINK()") == "'=HYPERLINK()"


def test_dashboard_over_http(app):
    client = app.test_client()
    assert client.get("/master/dashboard").status_code == 302
    assert client.get("/team/api/reports/month").status_code == 401
    assert client.get("/master/reports/sales-2026-10.csv").status_code == 302
    assert client.post("/team/login", data={"password": PASSWORD}).status_code == 302
    # The shop password alone doesn't open the owner's figures.
    assert client.get("/master/dashboard").headers["Location"].startswith("/master/unlock")
    assert client.get("/team/api/reports/month").status_code == 403
    assert client.get("/master/reports/sales-2026-10.csv").status_code == 302
    assert client.post("/master/unlock", data={"password": PASSWORD, "next": "/master/dashboard"}).status_code == 401
    unlocked = client.post("/master/unlock", data={"password": OWNER, "next": "/master/dashboard"})
    assert unlocked.status_code == 302 and unlocked.headers["Location"] == "/master/dashboard"

    page = client.get("/master/dashboard")
    assert page.status_code == 200 and "dashboard.js" in page.text
    # The laptop has the phone Master's six sections, in the same order.
    sections = ["Inventory", "Suppliers", "Customers", "Exhibitions", "Business stats", "Settings"]
    at = [page.text.index(f'">{name}</a>') for name in sections]
    assert at == sorted(at)
    places = client.get("/team/api/locations")
    assert places.status_code == 200 and places.json["locations"]
    month = client.get("/team/api/reports/month?month=2026-10")
    assert month.status_code == 200 and month.json["pieces_sold"] == 3
    assert client.get("/team/api/reports/month?month=nope").status_code == 400
    assert client.post("/team/api/reports/costs", json={"month": "2026-10"}).status_code == 400  # no app header
    saved = client.post("/team/api/reports/costs", json={"month": "2026-09", "staff_inr": "100"}, headers={"X-Stock-App": "1"})
    assert saved.status_code == 200 and saved.json["costs"]["staff"] == 10_000
    for path in ("pieces?status=SOLD", "suppliers", "exhibitions", "customers"):
        assert client.get(f"/team/api/reports/{path}").status_code == 200, path

    sheet = client.get("/master/reports/sales-2026-10.csv")
    assert sheet.status_code == 200 and sheet.mimetype == "text/csv"
    assert 'filename="rangoli-sales-2026-10.csv"' in sheet.headers["Content-Disposition"]
    assert client.get("/master/reports/purchases-2026-10.csv").status_code == 200
    assert client.get("/master/reports/secrets-2026-10.csv").status_code == 404
    assert client.get("/master/reports/sales-2026-13.csv").status_code == 404
