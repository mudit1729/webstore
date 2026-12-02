"""Old supplier bills added after the shop began using the app."""
import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.services import stock_reports as reports
from app.services import stock_service as stock


@pytest.fixture
def ctx(tmp_path):
    class BackfillConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'store.db'}"
        REDIS_URL = ""
        APP_URL = "http://localhost:5000"
        STOCK_PASSWORD = "shop-password-for-backfill-tests"
        STOCK_OWNER_PASSWORD = "owner-password-for-backfill-tests"
        GEMINI_API_KEY = ""

    config_map["backfill-test"] = BackfillConfig
    flask_app = create_app("backfill-test")
    with flask_app.app_context():
        db.create_all()
        yield
        db.session.remove()
    config_map.pop("backfill-test", None)


def bill(**extra):
    return {
        "supplier": "Backfill Fashions", "bill_no": f"BF-{stock.secrets.token_hex(3)}", "bill_date": "2026-10-05",
        "total_inr": 4200,
        "lines": [{"title": "Kurti", "quantity": 4, "cost_inr": 1000, "gst_rate": 5, "price_inr": 1800}],
        **extra,
    }


def month_keys():
    return [m["key"] for m in reports.available_months()]


def test_month_list_goes_back_to_the_first_bill(ctx):
    this_month = month_keys()[0]
    assert month_keys() == [this_month]  # nothing saved yet
    stock.save_bill(bill())  # dated October, stock added today
    assert month_keys()[-1] == "2026-10"
    assert month_keys()[0] == this_month
    october = reports.month_report("2026-10")
    assert october["bought"]["pieces"] == 4
    assert october["gst"]["credit_paise"] == 20_000  # 5% of 4 x Rs 1,000
    assert october["stock_end"]["pieces"] == 0  # the stock itself arrived today


def test_a_mistyped_bill_year_does_not_stretch_the_month_list(ctx):
    this_month = month_keys()[0]
    stock.save_bill(bill(bill_date="2016-10-05"))
    keys = month_keys()
    assert keys[0] == this_month
    assert "2016-10" not in keys


def test_stock_counts_from_the_day_it_arrived(ctx):
    stock.save_bill(bill(received_on="2026-10-07"))
    october = reports.month_report("2026-10")
    assert october["stock_start"]["pieces"] == 0
    assert october["stock_end"]["pieces"] == 4
    assert october["stock_end"]["cost_paise"] == 400_000
    november = reports.month_report("2026-11")
    assert november["stock_start"]["pieces"] == 4
    assert november["bought"]["pieces"] == 0
    oldest = reports.oldest_pieces()
    assert oldest and all(row["days"] >= 30 for row in oldest)
