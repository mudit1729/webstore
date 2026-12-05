"""What Google and link previews see: titles, descriptions, full photo
addresses, schema.org data, the kind pages, the sitemap and robots.txt."""
import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from app import create_app
from app.blueprints.public import seo
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.settings import Settings
from app.models.variant import VariantOption
from app.services.product_service import kind_of_words

SITE = "https://shop.example.com"


@pytest.fixture
def app(tmp_path):
    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'seo.db'}"
        APP_URL = SITE + "/"
        GEMINI_API_KEY = ""
        GOOGLE_SITE_VERIFICATION = ""

    config_map["seo-test"] = Cfg
    flask_app = create_app("seo-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("seo-test", None)


@pytest.fixture
def client(app):
    return app.test_client()


def make(title, rupees=2500, status="PUBLISHED", sizes=(), photo=True, categories=(), description=""):
    n = Product.query.count()
    product = Product(dress_id=f"D-{1001 + n}", title=title, price_inr=rupees * 100, status=status,
                      categories=list(categories), tags=[], description=description)
    db.session.add(product)
    db.session.flush()
    if photo:
        image = Image(product_id=product.id, type="ORIGINAL", version=1, storage_key=f"o/{n}.jpg",
                      status="READY", image_data=b"jpeg")
        db.session.add(image)
        db.session.flush()
        image.url = f"/img/{image.id}"
    for index, size in enumerate(sizes):
        db.session.add(VariantOption(product_id=product.id, type="Size", value=size, sort_order=index))
    db.session.commit()
    return product


def head(page):
    """The <head> facts a crawler reads."""
    def meta(attr, name):
        found = re.search(rf'<meta {attr}="{re.escape(name)}" content="([^"]*)"', page)
        return found.group(1) if found else None
    canonical = re.search(r'<link rel="canonical" href="([^"]*)"', page)
    return {
        "title": re.search(r"<title>(.*?)</title>", page, re.S).group(1),
        "description": meta("name", "description"),
        "robots": meta("name", "robots"),
        "canonical": canonical.group(1) if canonical else None,
        "og_image": meta("property", "og:image"),
        "og_url": meta("property", "og:url"),
        "twitter": meta("name", "twitter:card"),
        "verify": meta("name", "google-site-verification"),
        "data": [json.loads(block) for block in
                 re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)],
    }


def get(client, url):
    response = client.get(url)
    assert response.status_code == 200, url
    return response.get_data(as_text=True)


def by_type(data, kind):
    return next(item for item in data if item["@type"] == kind)


# ── the home page ──────────────────────────────────────────────────────
def test_home_page_says_where_the_shop_is_and_shows_a_full_photo_address(client):
    make("Pink kurti with pant")
    Settings.set("whatsapp_number", "91 75691 78501")
    page = get(client, "/")
    h = head(page)
    assert h["title"] == "Rangoli Boutique Hyderabad | Kurtis, Suits &amp; Sarees"
    assert "Hyderabad" in h["description"] and len(h["description"]) <= 160
    assert h["canonical"] == h["og_url"] == SITE + "/"
    assert h["og_image"].startswith(SITE + "/img/")  # not just "/img/1": previews need the full address
    assert h["twitter"] == "summary_large_image"
    assert h["robots"] is None and h["verify"] is None
    shop = by_type(h["data"], "ClothingStore")
    assert shop["address"]["addressLocality"] == "Hyderabad"
    assert "streetAddress" not in shop["address"]  # the street is the owner's to publish
    assert shop["telephone"] == "+917569178501"
    assert shop["sameAs"] == [seo.INSTAGRAM_URL] and shop["image"] == h["og_image"]
    assert by_type(h["data"], "WebSite")["url"] == SITE + "/"
    assert "handpicked in Hyderabad" in page and "Hyderabad, India" in page


def test_an_empty_shop_has_no_preview_photo(client):
    h = head(get(client, "/"))
    assert h["og_image"] is None and h["twitter"] == "summary"
    assert "image" not in by_type(h["data"], "ClothingStore")


def test_later_home_pages_point_at_themselves_and_carry_no_shop_data(client):
    for n in range(30):
        make(f"Kurti {n}", photo=False)
    h = head(get(client, "/?page=2"))
    assert h["canonical"] == SITE + "/?page=2"
    assert h["title"].endswith("page 2") and h["data"] == []


def test_home_page_links_to_each_kind_that_has_designs(client):
    make("Pink kurti")
    make("Banarasi saree")
    make("Embroidered handbag")  # "More pieces" has no page of its own
    page = get(client, "/")
    nav = re.search(r'<nav class="kind-nav".*?</nav>', page, re.S).group(0)
    assert re.findall(r'href="([^"]+)"', nav) == ["/", "/sarees", "/kurtis"]
    assert 'href="/" class="kind-link" aria-current="page"' in nav


def test_no_whatsapp_number_means_no_telephone(app, client):
    with app.test_request_context():
        meta = seo.home_meta(SITE, 1, [], "")
    assert "telephone" not in by_type(meta["data"], "ClothingStore")


def test_search_console_code_shows_when_set(app, client):
    app.config["GOOGLE_SITE_VERIFICATION"] = "abc123"
    assert head(get(client, "/"))["verify"] == "abc123"


# ── kind pages ─────────────────────────────────────────────────────────
def test_a_kind_page_shows_only_that_kind(client):
    kurti = make("Blue Aline kurti with pant,")
    make("Silk saree")
    page = get(client, "/kurtis")
    h = head(page)
    assert h["title"] == "Kurtis in Hyderabad | Rangoli Boutique"
    assert h["canonical"] == SITE + "/kurtis" and h["robots"] is None
    assert f"/d/{kurti.dress_id}" in page and "Silk saree" not in page.split('id="phone-data"')[0]
    assert '<h1 class="catalog-title">Kurtis</h1>' in page and "1 piece, each" in page
    assert 'href="/kurtis" class="kind-link" aria-current="page"' in page
    assert "We ship across India and abroad." in page
    crumbs = by_type(h["data"], "BreadcrumbList")["itemListElement"]
    assert [c["item"] for c in crumbs] == [SITE + "/", SITE + "/kurtis"]
    phone = json.loads(re.search(r'id="phone-data">(.*?)</script>', page, re.S).group(1))
    assert phone["start"] == "kurtis" and len(phone["items"]) == 2  # the phone can still show the rest


def test_a_kind_with_nothing_on_sale_asks_google_not_to_list_it(client):
    make("Silk saree")
    page = get(client, "/lehengas")
    assert head(page)["robots"] == "noindex"
    assert "No lehengas right now" in page and '<a href="/">See everything</a>' in page


def test_only_real_kinds_have_pages(client):
    assert client.get("/shoes").status_code == 404
    assert client.get("/other").status_code == 404


# ── a design's page ────────────────────────────────────────────────────
def test_a_design_page_has_price_sizes_and_product_data(client):
    product = make("Blue Aline kurti with pant,", rupees=4500, sizes=("M", "L"),
                   description="Soft cotton with block print")
    h = head(get(client, f"/d/{product.dress_id}"))
    assert h["title"] == "Blue Aline kurti with pant — ₹4,500 | Rangoli Boutique, Hyderabad"
    assert h["description"].startswith("Blue Aline kurti with pant for ₹4,500, sizes M, L. Soft cotton")
    assert h["canonical"] == SITE + f"/d/{product.dress_id}"
    item = by_type(h["data"], "Product")
    assert item["sku"] == product.dress_id and item["category"] == "Kurtis"
    assert item["offers"]["price"] == "4500" and item["offers"]["priceCurrency"] == "INR"
    assert item["offers"]["availability"] == "https://schema.org/InStock"
    assert item["image"] == [h["og_image"]] and item["description"] == "Soft cotton with block print"
    crumbs = by_type(h["data"], "BreadcrumbList")["itemListElement"]
    assert [c["name"] for c in crumbs] == ["Collection", "Kurtis", "Blue Aline kurti with pant"]


def test_a_sold_design_says_so(client):
    product = make("Silk saree", status="SOLD_OUT", sizes=("Free size",))
    h = head(get(client, f"/d/{product.dress_id}"))
    assert h["description"].startswith("Sold: Silk saree.")
    assert by_type(h["data"], "Product")["offers"]["availability"] == "https://schema.org/SoldOut"


def test_a_design_of_no_known_kind_without_photo(client):
    product = make("Embroidered handbag", sizes=("M",), photo=False)
    page = get(client, f"/d/{product.dress_id}")
    h = head(page)
    assert "size M." in h["description"]
    item = by_type(h["data"], "Product")
    assert "category" not in item and "image" not in item and "description" not in item
    assert h["og_image"] is None
    crumbs = by_type(h["data"], "BreadcrumbList")["itemListElement"]
    assert [c["name"] for c in crumbs] == ["Collection", "Embroidered handbag"]
    assert '<a href="/">Collection</a>\n        \n        <span' in page  # no kind step


def test_categories_link_to_their_kind_page(client):
    product = make("Red thing", categories=["saree", "silk"])
    page = get(client, f"/d/{product.dress_id}")
    assert '<a href="/sarees" class="ptag ptag--cat">saree</a>' in page
    assert '<span class="ptag ptag--cat">silk</span>' in page
    assert "?category=" not in page
    assert '<a href="/sarees">Sarees</a>' in page  # breadcrumb


# ── crawlers ───────────────────────────────────────────────────────────
def test_robots_keeps_the_shop_app_out_and_names_the_sitemap(client):
    response = client.get("/robots.txt")
    assert response.status_code == 200 and response.mimetype == "text/plain"
    text = response.get_data(as_text=True)
    for path in ("/team", "/master", "/stock", "/mcp"):
        assert f"Disallow: {path}\n" in text
    assert "Disallow: /\n" not in text
    assert text.endswith(f"Sitemap: {SITE}/sitemap.xml\n")


def test_sitemap_lists_what_is_on_sale_with_photos(client):
    kurti = make("Pink kurti")
    saree = make("Silk saree", photo=False)
    make("Draft kurti", status="DRAFT")
    make("Sold kurti", status="SOLD_OUT")
    response = client.get("/sitemap.xml")
    assert response.status_code == 200 and response.mimetype == "application/xml"
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9", "i": "http://www.google.com/schemas/sitemap-image/1.1"}
    root = ElementTree.fromstring(response.data)
    urls = {u.find("s:loc", ns).text: u for u in root.findall("s:url", ns)}
    assert set(urls) == {SITE + "/", SITE + "/kurtis", SITE + "/sarees",
                         SITE + f"/d/{kurti.dress_id}", SITE + f"/d/{saree.dress_id}"}
    photos = [i.text for i in urls[SITE + f"/d/{kurti.dress_id}"].findall("i:image/i:loc", ns)]
    assert len(photos) == 1 and photos[0].startswith(SITE + "/img/")
    assert urls[SITE + f"/d/{saree.dress_id}"].find("i:image", ns) is None
    today = datetime.now(timezone.utc).date().isoformat()
    assert urls[SITE + "/"].find("s:lastmod", ns).text == today


def test_sitemap_of_an_empty_shop_is_just_the_home_page(client):
    root = ElementTree.fromstring(client.get("/sitemap.xml").data)
    locs = [el.text for el in root.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    assert locs == [SITE + "/"]
    assert b"<lastmod>" not in client.get("/sitemap.xml").data


# ── the small helpers ──────────────────────────────────────────────────
def test_helpers():
    assert seo.absolute(SITE, "/img/1") == SITE + "/img/1"
    assert seo.absolute(SITE, "https://cdn.example.com/a.jpg") == "https://cdn.example.com/a.jpg"
    assert seo.absolute(SITE, "") == "" and seo.absolute(SITE, None) == ""
    assert seo.clip("short") == "short"
    long = seo.clip("word " * 60)
    assert len(long) <= 160 and long.endswith("word…")
    assert seo.sentence("") == "" and seo.sentence("Done.") == "Done." and seo.sentence("Soft cotton,") == "Soft cotton."
    assert seo.design_name(SimpleNamespace(title="  ", dress_id="D-1")) == "D-1"
    assert seo.phone_number(None) == "" and seo.phone_number("+91 98765") == "+9198765"
    assert seo._day(SimpleNamespace(updated_at=None, created_at=None)) == ""
    assert kind_of_words("Silk SAREE") == "sarees" and kind_of_words(None) == "other"
