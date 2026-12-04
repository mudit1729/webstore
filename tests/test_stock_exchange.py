"""Exchanges: pieces of an earlier bill come back, others go out instead."""
import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.stock import Piece, Sale, StockLocation
from app.services import stock_reports as reports
from app.services import stock_service as stock

PASSWORD = "shop-password-for-exchange-tests"


@pytest.fixture
def app(tmp_path):
    class ExchangeConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'store.db'}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = "owner-password-for-exchange-tests"
        GEMINI_API_KEY = ""

    config_map["exchange-test"] = ExchangeConfig
    flask_app = create_app("exchange-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("exchange-test", None)


def pieces(quantity=4, price=3800, **extra):
    saved = stock.save_bill({
        "supplier": "Manya Fashions", "bill_no": f"B-{stock.secrets.token_hex(3)}", "bill_date": "2026-08-03",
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


def test_exchange_for_a_dearer_piece(app):
    first, second = pieces(2)
    bill = sell([first], customer_name="Priya Sharma", customer_phone="9876543210")
    dearer = pieces(1, price=4500)[0]

    result = exchange(bill["bill_no"], [first], [{"code": dearer, "price_paise": 450_000}])
    assert result["ok"], result
    swap = result["sale"]
    assert swap["exchange_of"] == bill["bill_no"]
    assert swap["bill_no"] != bill["bill_no"]
    assert swap["total_paise"] == 70_000 and swap["payment"] == "UPI"
    assert [(i["code"], i["price_paise"], i["returned"]) for i in swap["items"]] == [
        (first, -380_000, True), (dearer, 450_000, False),
    ]
    # The customer's details carry over from the first bill
    assert swap["customer_name"] == "Priya Sharma" and swap["customer_phone"] == "919876543210"

    back, taken = piece(first), piece(dearer)
    assert back.status == "IN_STOCK" and back.sale_id is None and back.sold_at is None
    assert back.location_id == stock.default_location().id
    assert taken.status == "SOLD" and taken.sale_id == Sale.query.filter_by(bill_no=swap["bill_no"]).one().id

    # One piece is sold in the end: the first sale's piece came back
    month = reports.month_report(stock.ist_day(stock.utcnow()).strftime("%Y-%m"))
    assert month["pieces_sold"] == 1 and month["bills"] == 1 and month["exchanges"] == 1
    assert month["sales_paise"] == 450_000
    home = stock.home_stats()
    assert home["sold_today_pieces"] == 1 and home["bills_today"] == 1 and home["exchanges_today"] == 1
    assert home["sold_today_paise"] == 450_000
    customer = next(c for c in reports.customers()["customers"] if c["wa"] == "919876543210")
    assert customer["bills"] == 1 and customer["pieces"] == 1 and customer["spent_paise"] == 450_000

    client = app.test_client()
    page = client.get("/bill/" + swap["bill_url"].rsplit("/", 1)[1]).text
    assert "Exchange" in page and f"For bill {bill['bill_no']}" in page and "Brought back from bill" in page
    assert "Difference paid" in page
    first_page = client.get("/bill/" + bill["bill_url"].rsplit("/", 1)[1]).text
    assert f"(bill {swap['bill_no']})" in first_page and "Exchanged on" in first_page

    csv = reports.sales_csv(stock.ist_day(stock.utcnow()).strftime("%Y-%m"))
    assert f"Brought back from bill {bill['bill_no']}" in csv and "-3800.00" in csv
    assert second  # untouched


def test_money_given_back_or_even(app):
    codes = pieces(4)
    bill = sell(codes[:2])
    cheaper = pieces(1, price=2000)[0]

    back = exchange(bill["bill_no"], [codes[0]], [{"code": cheaper}], payment="CASH")
    assert back["ok"], back
    assert back["sale"]["total_paise"] == -180_000 and back["sale"]["payment_label"] == "Cash"
    assert not back["problems"]
    page = app.test_client().get("/bill/" + back["sale"]["bill_url"].rsplit("/", 1)[1]).text
    assert "Given back" in page

    even = exchange(bill["bill_no"], [codes[1]], [{"code": codes[2]}], payment="CARD")
    assert even["ok"], even
    assert even["sale"]["total_paise"] == 0 and even["sale"]["payment"] == "EVEN"
    assert even["sale"]["payment_label"] == "Even exchange"


def test_what_an_exchange_refuses(app):
    codes = pieces(4)
    bill = sell(codes[:2])
    other = sell([codes[2]])

    def error(*args, **kwargs):
        result = exchange(*args, **kwargs)
        assert not result["ok"], result
        return result["error"]

    assert "not found" in error("RB/26-27/9999", [codes[0]], [{"code": codes[3]}])
    assert "not on bill" in error(bill["bill_no"], [codes[2]], [{"code": codes[3]}])
    assert "brought back" in error(bill["bill_no"], [], [{"code": codes[3]}])
    assert "taking instead" in error(bill["bill_no"], [codes[0]], [])
    assert "same exchange" in error(bill["bill_no"], [codes[0]], [{"code": codes[0]}])
    assert piece(codes[0]).status == "SOLD"  # nothing half-done

    assert exchange(bill["bill_no"], [codes[0]], [{"code": codes[3]}])["ok"]
    assert "already exchanged" in error(bill["bill_no"], [codes[0]], [{"code": codes[1]}])
    # A piece sold on the exchange bill can itself come back later
    swap = Sale.query.filter_by(exchange_of_id=Sale.query.filter_by(bill_no=bill["bill_no"]).one().id).one()
    again = exchange(swap.bill_no, [codes[3]], [{"code": codes[0]}])
    assert again["ok"], again
    assert other["bill_no"]

    # A new piece someone else sold meanwhile is left out and the money flagged
    fresh = pieces(2)
    third = sell([fresh[0]])
    sell([fresh[1]])
    late = exchange(third["bill_no"], [fresh[0]], [{"code": fresh[1]}], payment="EVEN")
    assert late["ok"] and any("Check the money" in p for p in late["problems"])
    assert late["sale"]["total_paise"] == -380_000 and late["sale"]["payment"] == "CASH"


def test_exchange_at_an_exhibition_keeps_the_piece_there(app):
    codes = pieces(2)
    bill = sell([codes[0]])
    show = stock.create_exhibition({"name": "Hilife", "start": "2026-12-01", "end": "2026-12-20"})
    result = exchange(bill["bill_no"], [codes[0]], [{"code": codes[1]}], location_id=show["location_id"])
    assert result["ok"], result
    assert piece(codes[0]).location_id == show["location_id"]
    assert Sale.query.filter_by(bill_no=result["sale"]["bill_no"]).one().exhibition_id == show["id"]


def test_find_a_bill_by_tag_number_or_name(app):
    codes = pieces(3)
    bill = sell([codes[0], codes[1]], customer_name="Meera Reddy", customer_phone="+1 (415) 555-0123")
    assert bill["customer_phone"] == "14155550123"

    by_tag = stock.find_bills(codes[1].lower())
    assert by_tag[0]["bill_no"] == bill["bill_no"]
    assert [i["code"] for i in by_tag[0]["items"]] == codes[:2]
    assert "cost" not in str(by_tag)
    number = int(bill["bill_no"].rsplit("/", 1)[1])
    assert stock.find_bills(str(number))[0]["bill_no"] == bill["bill_no"]
    assert stock.find_bills(bill["bill_no"])[0]["bill_no"] == bill["bill_no"]
    assert stock.find_bills("415 555 0123")[0]["bill_no"] == bill["bill_no"]
    assert stock.find_bills("meera")[0]["bill_no"] == bill["bill_no"]
    assert stock.find_bills("%") == [] and stock.find_bills("") == []

    swap = exchange(bill["bill_no"], [codes[0]], [{"code": codes[2]}])["sale"]
    # The piece brought back still finds its first bill, marked exchanged
    found = stock.find_bills(codes[0])
    assert found[0]["bill_no"] == bill["bill_no"]
    assert found[0]["items"][0]["exchanged"]["bill_no"] == swap["bill_no"]
    # The new piece finds the exchange bill, which lists only what was taken
    on_swap = stock.find_bills(codes[2])[0]
    assert on_swap["bill_no"] == swap["bill_no"] and on_swap["exchange_of"] == bill["bill_no"]
    assert [i["code"] for i in on_swap["items"]] == [codes[2]]

    client = app.test_client()
    assert client.get("/stock/api/sales/find?q=meera").status_code == 401
    client.post("/stock/login", data={"password": PASSWORD})
    answer = client.get("/stock/api/sales/find?q=" + codes[1])
    assert answer.status_code == 200 and answer.json["bills"][0]["bill_no"] == bill["bill_no"]
    page = client.get("/bill/" + bill["bill_url"].rsplit("/", 1)[1]).text
    assert "+1 415 555 0123" in page


def test_stock_on_a_past_day_leaves_out_the_time_a_piece_was_sold(app):
    codes = pieces(2, received_on="2026-09-01")
    bill = stock.apply_op(op("sale", payment="CASH", at="2026-10-10T10:00:00+05:30", items=[{"code": codes[0]}]))
    assert bill["ok"], bill
    result = stock.apply_op(op("exchange", at="2026-11-10T10:00:00+05:30", exchange_of=bill["sale"]["bill_no"],
                               returns=[codes[0]], items=[{"code": codes[1]}], payment="CASH"))
    assert result["ok"], result
    assert reports.month_report("2026-09")["stock_end"]["pieces"] == 2
    assert reports.month_report("2026-10")["stock_end"]["pieces"] == 1  # one sold in October
    assert reports.month_report("2026-11")["stock_end"]["pieces"] == 1  # it came back, the other went
    assert reports.month_report("2026-11")["pieces_sold"] == 0  # one back, one out


def test_numbers_from_abroad():
    assert stock.clean_phone("9876543210") == "919876543210"
    assert stock.clean_phone("+91 98765 43210") == "919876543210"
    assert stock.clean_phone("+1 415 555 0123") == "14155550123"
    assert stock.clean_phone("+44 7700 900123") == "447700900123"
    assert stock.clean_phone("+65 9123 4567") == "6591234567"
    for bad in ("+91 98765", "+0 123 456 789", "+1 23", "12345"):
        with pytest.raises(stock.StockError):
            stock.clean_phone(bad)
    assert reports.format_phone("14155550123") == "+1 415 555 0123"
    assert reports.format_phone("447700900123") == "+447700900123"
