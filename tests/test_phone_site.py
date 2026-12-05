"""The phone version of the catalogue: kinds, the data phone.js shows, and asset URLs."""
import json
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from app import create_app
from app.blueprints.public import views
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.variant import VariantOption
from app.services.product_service import product_kind


@pytest.fixture
def app(tmp_path):
    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'phone.db'}"
        APP_URL = "https://shop.example.com/"
        GEMINI_API_KEY = ""

    config_map["phone-test"] = Cfg
    flask_app = create_app("phone-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("phone-test", None)


def make(title, rupees=2500, status="PUBLISHED", sizes=(), photo=True, categories=()):
    n = Product.query.count()
    product = Product(dress_id=f"D-{1001 + n}", title=title, price_inr=rupees * 100, status=status,
                      categories=list(categories), tags=[])
    db.session.add(product)
    db.session.flush()
    if photo:
        image = Image(product_id=product.id, type="ORIGINAL", version=1, storage_key=f"o/{n}.jpg",
                      status="READY", image_data=b"jpeg", url=f"/img/{n + 1}")
        db.session.add(image)
    for index, size in enumerate(sizes):
        db.session.add(VariantOption(product_id=product.id, type="Size", value=size, sort_order=index))
    db.session.commit()
    return product


def phone_data(client):
    page = client.get("/").get_data(as_text=True)
    match = re.search(r'<script type="application/json" id="phone-data">(.*?)</script>', page, re.S)
    assert match, "the catalogue page carries the phone data"
    return json.loads(match.group(1)), page


@pytest.mark.parametrize("title,categories,kind", [
    ("Three piece set", [], "sets"),
    ("Blue Aline kurti with pant,", [], "kurtis"),
    ("Cord set", [], "sets"),
    ("Co-ord sets", [], "sets"),
    ("Salwar suit set", [], "suits"),  # the first kind that matches wins
    ("Banarasi Saree", [], "sarees"),
    ("Lehenga choli", [], "lehengas"),
    ("Sunset gown", [], "dresses"),
    ("Silk dupatta", [], "dupattas"),
    ("Address book", [], "other"),  # "dress" only as a whole word
    ("Closet find", [], "other"),  # "set" only as a whole word
    ("Red thing", ["saree"], "sarees"),  # categories count too
    ("", None, "other"),
])
def test_product_kind(title, categories, kind):
    assert product_kind(SimpleNamespace(title=title, categories=categories)) == kind


def test_phone_data_has_each_published_design_newest_first(app):
    client = app.test_client()
    make("White kurti", sizes=["M", "L"])
    make("Cord set", 4500, sizes=["Free size"])
    make("Hidden kurti", status="HIDDEN")
    make("Draft saree", status="DRAFT")
    make("Pink kurti", 5000, photo=False)
    make("Plain thing")

    data, page = phone_data(client)
    assert [i["title"] for i in data["items"]] == ["Plain thing", "Pink kurti", "Cord set", "White kurti"]
    assert [i["new"] for i in data["items"]] == [True, True, True, False]
    white = data["items"][-1]
    assert white == {
        "id": "D-1001", "title": "White kurti", "kind": "kurtis", "price": "₹2,500", "usd": 30,
        "img": "/img/1", "sizes": ["M", "L"], "new": False, "url": "/d/D-1001", "wa": white["wa"],
    }
    wa = urlparse(white["wa"])
    message = parse_qs(wa.query)["text"][0]
    assert wa.netloc == "wa.me" and wa.path == "/919876543210"
    assert "Dress D-1001" in message and "[your size: M / L]" in message
    assert "Link: https://shop.example.com/d/D-1001" in message
    assert "[your size]" in parse_qs(urlparse(data["items"][0]["wa"]).query)["text"][0]  # no sizes known
    assert data["items"][1]["img"] == ""  # no photo yet

    # Only kinds with designs, in the shop's order, "More pieces" last, each with a photo if one has it.
    assert data["kinds"] == [
        {"key": "kurtis", "label": "Kurtis", "count": 2, "img": "/img/1"},
        {"key": "sets", "label": "Sets", "count": 1, "img": "/img/2"},
        {"key": "other", "label": "More pieces", "count": 1, "img": "/img/6"},
    ]
    assert data["instagram"] == "https://www.instagram.com/rangoli.poonam/"
    assert data["whatsapp"].startswith("https://wa.me/919876543210?text=Hi%20Poonam")
    assert re.search(r'<script src="/static/js/phone\.js\?v=[0-9a-f]{10}" defer>', page)
    assert re.search(r'href="/static/css/phone\.css\?v=[0-9a-f]{10}" media="\(max-width: 767px\)"', page)


def test_a_kind_with_no_photo_has_none(app):
    make("Pink kurti", photo=False)
    data, _ = phone_data(app.test_client())
    assert data["kinds"] == [{"key": "kurtis", "label": "Kurtis", "count": 1, "img": ""}]


def test_phone_data_cannot_break_out_of_its_script_tag(app):
    make("Kurti </script><script>alert(1)</script>")
    _, page = phone_data(app.test_client())
    assert "</script><script>alert(1)" not in page


def test_empty_shop_sends_no_designs(app):
    data, _ = phone_data(app.test_client())
    assert data["items"] == [] and data["kinds"] == []


def test_asset_url_follows_the_file_content(app, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "static_folder", str(tmp_path))
    (tmp_path / "a.css").write_text("one")
    with app.test_request_context():
        first = views.asset("a.css")
        assert first == views.asset("a.css")  # same file, same address
        assert re.fullmatch(r"/static/a\.css\?v=[0-9a-f]{10}", first)
        (tmp_path / "a.css").write_text("two, and longer")
        assert views.asset("a.css") != first  # changed file, new address
        assert views.asset("missing.css") == "/static/missing.css"  # no file: plain address
