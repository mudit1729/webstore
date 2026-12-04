"""No GST in what people see, profit is price - cost, and cancelled sales count nowhere."""
import csv
import io
from datetime import timedelta

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import Exhibition, Piece, Sale
from app.services import stock_edits as edits
from app.services import stock_reports as reports
from app.services import stock_service as stock

PASSWORD = "shop-password-for-no-gst-tests"


@pytest.fixture
def app(tmp_path):
    class Config(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'store.db'}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = "owner-password-for-no-gst-tests"
        GEMINI_API_KEY = ""

    config_map["no-gst-test"] = Config
    flask_app = create_app("no-gst-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("no-gst-test", None)


def pieces(quantity=4, price=3800):
    saved = stock.save_bill({
        "supplier": "Manya Fashions", "bill_no": f"B-{stock.secrets.token_hex(3)}", "bill_date": "2026-08-03",
        "total_inr": 9000,
        "lines": [{"title": "Salwar suit", "hsn": "6204", "quantity": quantity, "cost_inr": 2000, "gst_rate": 5,
                   "price_inr": price, "sizes": {"M": quantity}}],
    })
    return saved["codes"]


def op(kind, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": kind, **fields}


def sell(codes, **fields):
    result = stock.apply_op(op("sale", payment=fields.pop("payment", "CARD"),
                               items=[{"code": c} for c in codes], **fields))
    assert result["ok"], result
    return result["sale"]


def this_month():
    now = stock.utcnow().astimezone(stock.IST)
    return f"{now.year}-{now.month:02d}"


def sale_id(bill):
    return Sale.query.filter_by(bill_no=bill["bill_no"]).one().id


def test_cancelled_sale_counts_nowhere(app):
    codes = pieces(4)
    kept = sell([codes[0]], customer_phone="9876543210")
    gone = sell([codes[1], codes[2]], customer_phone="9123456780")
    edits.cancel_sale(sale_id(gone))

    month = reports.month_report(this_month())
    assert (month["pieces_sold"], month["bills"], month["exchanges"]) == (1, 1, 0)
    assert month["sales_paise"] == 380_000 and month["cost_paise"] == 200_000
    assert month["margin_paise"] == 180_000  # price - cost, no GST taken off
    assert month["where"][0]["pieces"] == 1 and month["where"][0]["margin_paise"] == 180_000

    today = stock.home_stats()
    assert today["sold_today_paise"] == 380_000 and today["bills_today"] == 1
    assert today["margin_today_paise"] == 180_000
    assert {i["bill_no"] for i in today["sold_today"]} == {kept["bill_no"]}

    people = reports.customers()
    assert people["total"] == 1 and people["customers"][0]["wa"] == "919876543210"

    row = reports.supplier_table()[0]
    assert row["sold"] == 1 and row["sales_paise"] == 380_000
    assert row["margin_paise"] == 180_000 and row["margin_pct"] == round(180_000 * 100 / 380_000, 1)

    assert [b["bill_no"] for b in stock.find_bills("9123456780")] == []
    assert stock.find_bills(codes[1]) == []
    assert [b["bill_no"] for b in stock.find_bills("9876543210")] == [kept["bill_no"]]


def test_exhibition_summary_leaves_cancelled_out(app):
    codes = pieces(3)
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01", "end": "2026-12-20", "stall_fee_inr": 1000})
    place = show["location_id"]
    for code in codes[:2]:
        stock.apply_op(op("move", codes=[code], to_location_id=place))
    first = sell([codes[0]], location_id=place)
    second = sell([codes[1]], location_id=place)
    edits.cancel_sale(sale_id(second))
    summary = stock.exhibition_summary(db.session.get(Exhibition, show["id"]))
    assert summary["sold"] == 1 and summary["sales_paise"] == 380_000
    assert summary["cost_paise"] == 200_000 and summary["left_paise"] == 380_000 - 200_000 - 100_000
    assert first["bill_no"] != second["bill_no"]


def test_exchange_refuses_a_cancelled_bill(app):
    codes = pieces(3)
    bill = sell([codes[0]])
    edits.cancel_sale(sale_id(bill))
    result = stock.apply_op(op("exchange", exchange_of=bill["bill_no"], returns=[codes[0]],
                               items=[{"code": codes[1]}], payment="UPI"))
    assert not result["ok"]
    assert f"Bill {bill['bill_no']} was cancelled, so it can't be exchanged." in str(result)


def test_sales_csv_has_a_cancelled_row_and_no_gst(app):
    codes = pieces(3)
    kept = sell([codes[0]], customer_name="Asha", customer_phone="9876543210")
    gone = sell([codes[1]])
    edits.cancel_sale(sale_id(gone))
    text = reports.sales_csv(this_month())
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    header = rows[0]
    assert not any(w in " ".join(header).upper() for w in ("GST", "HSN", "TAXABLE", "VALUE BEFORE"))
    assert header[:2] == ["Bill no", "Date"] and "Profit (Rs)" in header
    by_bill = {r[0]: r for r in rows[1:]}
    assert set(by_bill) == {kept["bill_no"], gone["bill_no"]} and len(rows) == 3
    live = dict(zip(header, by_bill[kept["bill_no"]], strict=True))
    assert (live["Price (Rs)"], live["Cost (Rs)"], live["Profit (Rs)"]) == ("3800.00", "2000.00", "1800.00")
    assert live["Customer"] == "Asha" and live["Phone"] == "919876543210"
    dead = dict(zip(header, by_bill[gone["bill_no"]], strict=True))
    assert dead["Description"] == "Cancelled"
    assert dead["Price (Rs)"] == dead["Cost (Rs)"] == dead["Profit (Rs)"] == ""
    assert "GSTIN" not in text


def test_purchases_csv_has_no_gst(app):
    pieces(2)
    rows = list(csv.reader(io.StringIO(reports.purchases_csv(this_month()).lstrip("﻿"))))
    header = rows[0]
    assert not any(w in " ".join(header).upper() for w in ("GST", "HSN"))
    month = reports.purchases_csv("2026-08").lstrip("﻿")
    rows = list(csv.reader(io.StringIO(month)))
    assert rows[0][0] == "Supplier" and rows[1][0] == "Manya Fashions"


def test_bill_page_has_no_gst_and_shows_cancelled(app):
    stock.save_shop_details({"name": "Rangoli Boutique", "gstin": "36ABCDE1234F1Z5", "address": "Hyderabad"})
    codes = pieces(2)
    bill = sell([codes[0]])
    token = bill["bill_url"].rsplit("/", 1)[1]
    page = app.test_client().get(f"/bill/{token}")
    assert page.status_code == 200
    for word in ("GST", "HSN", "GSTIN", "CGST", "SGST", "36ABCDE1234F1Z5", "Cancelled"):
        assert word not in page.text, word
    edits.cancel_sale(sale_id(bill))
    page = app.test_client().get(f"/bill/{token}")
    assert page.status_code == 200
    assert "This bill was cancelled on" in page.text and bill["bill_no"] in page.text
    assert codes[0] in page.text  # the lines stay visible
    assert "GST" not in page.text


def test_clean_phone_messages_say_phone_number(app):
    for bad in ("+0123", "98765"):
        with pytest.raises(stock.StockError) as err:
            stock.clean_phone(bad)
        assert "WhatsApp" not in str(err.value) and "phone number" in str(err.value)


def test_pieces_list_names_the_design_and_website_state(app):
    codes = pieces(1)
    row = reports.pieces_list()["pieces"][0]
    assert row["dress_id"] and row["website"] == Piece.query.filter_by(code=codes[0]).one().product.status


def test_sync_payload_lists_removed_pieces(app):
    codes = pieces(2)
    before = (stock.utcnow() - timedelta(minutes=1)).isoformat()
    assert stock.sync_payload(None)["removed"] == []
    edits.remove_piece(codes[1])
    assert stock.sync_payload(before)["removed"] == [codes[1]]
    assert stock.sync_payload(None)["removed"] == []
