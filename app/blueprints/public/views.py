"""Public-facing catalog and product pages."""
import hashlib
import os
from functools import lru_cache
from urllib.parse import quote

from flask import render_template, request, abort, make_response, current_app, url_for
from sqlalchemy.orm import undefer

from app.blueprints.public import public_bp, seo
from app.blueprints.public.seo import INSTAGRAM_URL, KIND_LABELS
from app.services.product_service import (
    KINDS, OTHER_KIND, get_published_products, get_product_by_dress_id, kind_of_words, product_kind,
)
from app.models.settings import Settings
from app.services import site_stats
from app.extensions import db
from app.models.image import Image
from app.models.product import Product

PHONE_LIMIT = 300  # designs the phone viewer loads at once
NEW_COUNT = 3  # the newest designs carry a "New" badge


@lru_cache(maxsize=64)
def _asset_hash(path: str, mtime: float) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()[:10]


@public_bp.app_template_global()
def asset(filename: str) -> str:
    """A static file's URL with its content hash, so a changed file is never
    served from a year-long browser cache."""
    path = os.path.join(current_app.static_folder, filename)
    try:
        version = _asset_hash(path, os.path.getmtime(path))
    except OSError:
        return url_for("static", filename=filename)
    return url_for("static", filename=filename, v=version)


def _app_url() -> str:
    return current_app.config.get("APP_URL", "").rstrip("/") or request.host_url.rstrip("/")


def _on_sale(limit=PHONE_LIMIT):
    """Designs on sale, newest first, with their sizes and photos."""
    products = (
        Product.query.filter_by(status="PUBLISHED")
        .options(db.selectinload(Product.variants))
        .order_by(Product.created_at.desc())
        .limit(limit)
        .all()
    )
    Product.preload_photos(products)
    return products


def phone_catalog(usd_rate, whatsapp_number, products=None) -> dict:
    """Everything the phone viewer shows: each design once, newest first, and
    the kinds a shopper can pick from (only kinds that have designs)."""
    if products is None:
        products = _on_sale()
    app_url = _app_url()
    items = []
    for index, product in enumerate(products):
        image = product.ai_image or product.original_image
        sizes = [v.value for v in product.variants if v.type.lower() == "size"]
        items.append({
            "id": product.dress_id,
            "title": product.title,
            "kind": product_kind(product),
            "price": "\u20b9{:,.0f}".format(product.price_inr_display),
            "usd": product.price_usd_display(usd_rate),
            "img": image.url if image else "",
            "sizes": sizes,
            "new": index < NEW_COUNT,
            "url": f"/d/{product.dress_id}",
            "wa": build_whatsapp_link(
                phone=whatsapp_number,
                dress_id=product.dress_id,
                variant_text=f"[your size: {' / '.join(sizes)}]" if sizes else "[your size]",
                page_url=f"{app_url}/d/{product.dress_id}",
            ),
        })
    kinds = []
    for key, label, _ in (*KINDS, (*OTHER_KIND, ())):
        mine = [item for item in items if item["kind"] == key]
        if mine:
            kinds.append({"key": key, "label": label, "count": len(mine),
                          "img": next((item["img"] for item in mine if item["img"]), "")})
    return {
        "items": items,
        "kinds": kinds,
        "instagram": INSTAGRAM_URL,
        "whatsapp": f"https://wa.me/{whatsapp_number}?text="
                    + quote("Hi Poonam Jain, I am interested in Rangoli Boutique!"),
    }


@public_bp.route("/")
def catalog():
    """Catalog page — newest first, no filters for now."""
    page = request.args.get("page", 1, type=int)
    site_stats.record_page()
    Settings.preload()

    pagination = get_published_products(
        sort="newest",
        page=page,
        per_page=24,
    )
    Product.preload_photos(pagination.items)

    usd_rate = Settings.get_usd_rate()
    instagram_posts = Settings.get_instagram_posts()
    whatsapp_number = Settings.get_whatsapp_number()
    phone = phone_catalog(usd_rate, whatsapp_number)

    return render_template(
        "catalog.html",
        products=pagination.items,
        pagination=pagination,
        usd_rate=usd_rate,
        instagram_posts=instagram_posts,
        whatsapp_number=whatsapp_number,
        phone=phone,
        kinds=_kind_links(phone),
        seo=seo.home_meta(_app_url(), pagination.page, pagination.items, whatsapp_number),
    )


def _kind_links(phone) -> list:
    """The kinds that have their own page (/kurtis …) and designs to show."""
    return [kind for kind in phone["kinds"] if kind["key"] in KIND_LABELS]


@public_bp.route("/<any(" + ", ".join(KIND_LABELS) + "):kind>")
def kind_page(kind):
    """One kind's designs (/kurtis, /sarees …): a page someone searching for
    "kurtis in Hyderabad" can land on. On a phone it opens on that kind's cards."""
    site_stats.record_page()
    Settings.preload()
    usd_rate = Settings.get_usd_rate()
    whatsapp_number = Settings.get_whatsapp_number()
    products = _on_sale()
    phone = phone_catalog(usd_rate, whatsapp_number, products)
    phone["start"] = kind
    mine = [product for product in products if product_kind(product) == kind]

    return render_template(
        "catalog.html",
        products=mine,
        pagination=None,
        usd_rate=usd_rate,
        instagram_posts=[],
        whatsapp_number=whatsapp_number,
        phone=phone,
        kinds=_kind_links(phone),
        kind={"key": kind, "label": KIND_LABELS[kind]},
        seo=seo.kind_meta(_app_url(), kind, mine),
    )


@public_bp.route("/robots.txt")
def robots_txt():
    response = make_response(seo.robots_txt(_app_url()))
    response.headers["Content-Type"] = "text/plain; charset=utf-8"
    return response


@public_bp.route("/sitemap.xml")
def sitemap_xml():
    """Every page Google should know about, built fresh from what is on sale."""
    products = (
        Product.query.filter_by(status="PUBLISHED")
        .order_by(Product.created_at.desc())
        .all()
    )
    Product.preload_photos(products)
    response = make_response(seo.sitemap_xml(_app_url(), products))
    response.headers["Content-Type"] = "application/xml; charset=utf-8"
    response.headers["Cache-Control"] = "public, max-age=3600"
    return response


@public_bp.route("/d/<dress_id>")
def product_detail(dress_id):
    """Product detail page."""
    product = get_product_by_dress_id(dress_id)

    if not product or product.status not in ("PUBLISHED", "SOLD_OUT"):
        abort(404)
    site_stats.record_page(product.dress_id)
    Settings.preload()
    Product.preload_photos([product])

    usd_rate = Settings.get_usd_rate()
    whatsapp_number = Settings.get_whatsapp_number()
    app_url = _app_url()

    # Build WhatsApp link
    page_url = f"{app_url}/d/{product.dress_id}"
    whatsapp_link = build_whatsapp_link(
        phone=whatsapp_number,
        dress_id=product.dress_id,
        variant_text="[selected variant]",
        page_url=page_url,
    )

    kind = product_kind(product)
    return render_template(
        "product.html",
        product=product,
        usd_rate=usd_rate,
        whatsapp_number=whatsapp_number,
        whatsapp_link=whatsapp_link,
        page_url=page_url,
        kind={"key": kind, "label": KIND_LABELS[kind]} if kind in KIND_LABELS else None,
        category_links=[(category, kind_of_words(category)) for category in product.categories or []],
        kind_labels=KIND_LABELS,
        seo=seo.product_meta(app_url, product, page_url),
    )


@public_bp.route("/e", methods=["POST"])
def site_event():
    """A tap on the website (js/track.js) for Master's Website stats. Always
    204, so a page learns nothing from it."""
    site_stats.record_event(request.get_data(cache=False)[:2048])
    return "", 204


@public_bp.route("/img/<int:image_id>")
def serve_image(image_id):
    """Serve image bytes from PostgreSQL, in one query."""
    row = (
        db.session.query(Image, Product.status)
        .join(Product, Product.id == Image.product_id)
        .options(undefer(Image.image_data))
        .filter(Image.id == image_id)
        .first()
    )
    if row is None:
        abort(404)
    image, status = row
    if not image.image_data or image.status != "READY" or status not in ("PUBLISHED", "SOLD_OUT"):
        abort(404)

    response = make_response(image.image_data)
    response.headers["Content-Type"] = "image/jpeg"
    # A new photo is saved under a new number, so a photo's bytes never change.
    response.headers["Cache-Control"] = "public, max-age=2592000, immutable"  # 30 days
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def build_whatsapp_link(phone, dress_id, variant_text, page_url):
    """Build WhatsApp deep link with pre-filled message."""
    message = (
        f"Hi Poonam Jain, I want Dress {dress_id} from Rangoli Boutique.\n"
        f"Variant: {variant_text}\n"
        f"Ship to: [your city, country]\n"
        f"Link: {page_url}"
    )
    return f"https://wa.me/{phone}?text={quote(message)}"
