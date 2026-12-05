"""What search engines and link previews read: page titles and descriptions,
the shop and design facts Google understands (schema.org JSON-LD), the
sitemap and robots.txt.

Every address handed out here is a full one (https://www.rangoli-boutique.com/…):
WhatsApp, Instagram and Google ignore a preview photo or canonical link
written as just "/img/3".
"""
from xml.sax.saxutils import escape

from app.services.product_service import KINDS, product_kind

SITE_NAME = "Rangoli Boutique"
OWNER = "Poonam Jain"
CITY = "Hyderabad"
INSTAGRAM_URL = "https://www.instagram.com/rangoli.poonam/"
KIND_LABELS = {key: label for key, label, _ in KINDS}

SHIPPING = "We ship across India and abroad."
HOME_TITLE = f"{SITE_NAME} {CITY} | Kurtis, Suits & Sarees"
HOME_DESCRIPTION = (f"Handpicked kurtis, suits, sarees and sets from {SITE_NAME}, {CITY}, "
                    f"curated by {OWNER}. Order on WhatsApp. {SHIPPING}")
# Only the city: the street address is the owner's to publish, not ours.
PLACE = {"@type": "PostalAddress", "addressLocality": CITY, "addressRegion": "Telangana", "addressCountry": "IN"}
SNIPPET = 160  # about what a search result shows of a description

# Shop-only parts of the site a search engine has no business reading.
PRIVATE_PATHS = ("/team", "/master", "/stock", "/mcp")


def absolute(app_url: str, url: str) -> str:
    """A full address: '/img/3' becomes 'https://…/img/3'."""
    if not url or url.startswith(("http://", "https://")):
        return url or ""
    return app_url + url


def clip(text: str, limit: int = SNIPPET) -> str:
    """Text cut at a word so it fits in a search result."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[:limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;:-—") + "…"


def sentence(text: str) -> str:
    text = " ".join(str(text or "").split()).rstrip(" ,;:-—")
    return text if not text or text[-1] in ".!?…" else text + "."


def design_name(product) -> str:
    """The design's name without stray punctuation ("Blue kurti with pant," → no comma)."""
    return " ".join((product.title or "").split()).rstrip(" ,;:-—") or product.dress_id


def photo(product):
    return product.ai_image or product.original_image


def rupees(product) -> str:
    return "₹{:,.0f}".format(product.price_inr_display)


def phone_number(whatsapp_number: str) -> str:
    digits = "".join(ch for ch in str(whatsapp_number or "") if ch.isdigit())
    return f"+{digits}" if digits else ""


def _context(item: dict) -> dict:
    return {"@context": "https://schema.org", **item}


def _crumbs(app_url: str, *steps) -> dict:
    """A BreadcrumbList: Collection › Kurtis › the design."""
    trail = [("Collection", app_url + "/"), *steps]
    return _context({"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": n, "name": name, "item": url}
        for n, (name, url) in enumerate(trail, start=1)
    ]})


def _preview(app_url: str, products) -> tuple[str, str]:
    """The first design with a photo: its full photo address and its name."""
    first = next((p for p in products if photo(p) and photo(p).url), None)
    if first is None:
        return "", ""
    return absolute(app_url, photo(first).url), design_name(first)


# ── page by page ───────────────────────────────────────────────────────
def home_meta(app_url: str, page: int, products, whatsapp_number: str) -> dict:
    image, image_alt = _preview(app_url, products)
    meta = {
        "title": HOME_TITLE if page <= 1 else f"{HOME_TITLE} — page {page}",
        "description": HOME_DESCRIPTION,
        "canonical": app_url + "/" + (f"?page={page}" if page > 1 else ""),
        "image": image,
        "image_alt": image_alt,
        "data": [],
    }
    if page <= 1:
        shop = {
            "@type": "ClothingStore",
            "@id": app_url + "/#shop",
            "name": SITE_NAME,
            "url": app_url + "/",
            "description": HOME_DESCRIPTION,
            "founder": {"@type": "Person", "name": OWNER},
            "address": PLACE,
            "sameAs": [INSTAGRAM_URL],
            "currenciesAccepted": "INR",
        }
        if phone_number(whatsapp_number):
            shop["telephone"] = phone_number(whatsapp_number)
        if image:
            shop["image"] = image
        meta["data"] = [
            _context({"@type": "WebSite", "name": SITE_NAME, "url": app_url + "/"}),
            _context(shop),
        ]
    return meta


def kind_meta(app_url: str, kind: str, products) -> dict:
    label = KIND_LABELS[kind]
    url = f"{app_url}/{kind}"
    image, image_alt = _preview(app_url, products)
    meta = {
        "title": f"{label} in {CITY} | {SITE_NAME}",
        "description": clip(f"Handpicked {label.lower()} at {SITE_NAME}, {CITY}, curated by {OWNER}. "
                            f"See prices and sizes, and order on WhatsApp. {SHIPPING}"),
        "canonical": url,
        "image": image,
        "image_alt": image_alt,
        "data": [_crumbs(app_url, (label, url))],
    }
    if not products:
        meta["robots"] = "noindex"  # an empty page shouldn't stand in for the kind on Google
    return meta


def product_meta(app_url: str, product, page_url: str) -> dict:
    name = design_name(product)
    kind = product_kind(product)
    price = rupees(product)
    sold = product.status == "SOLD_OUT"
    sizes = [v.value for v in product.variants if v.type.lower() == "size"]

    lead = f"Sold: {name}." if sold else sentence(
        f"{name} for {price}" + (f", size{'s' if len(sizes) > 1 else ''} {', '.join(sizes)}" if sizes else ""))
    description = clip(" ".join(filter(None, [
        lead, sentence(product.description), f"From {SITE_NAME}, {CITY}. Order on WhatsApp; {SHIPPING[0].lower()}{SHIPPING[1:]}",
    ])))

    images = [absolute(app_url, image.url) for image in (product.ai_image, product.original_image)
              if image and image.url]
    item = {
        "@type": "Product",
        "name": name,
        "sku": product.dress_id,
        "url": page_url,
        "brand": {"@type": "Brand", "name": SITE_NAME},
        "offers": {
            "@type": "Offer",
            "url": page_url,
            "price": "{:.0f}".format(product.price_inr_display),
            "priceCurrency": "INR",
            "availability": "https://schema.org/" + ("SoldOut" if sold else "InStock"),
            "itemCondition": "https://schema.org/NewCondition",
            "seller": {"@type": "Organization", "name": SITE_NAME},
        },
    }
    if images:
        item["image"] = images
    if product.description:
        item["description"] = clip(product.description, 500)
    steps = []
    if kind in KIND_LABELS:
        item["category"] = KIND_LABELS[kind]
        steps.append((KIND_LABELS[kind], f"{app_url}/{kind}"))
    steps.append((name, page_url))

    return {
        "title": f"{name} — {price} | {SITE_NAME}, {CITY}",
        "description": description,
        "canonical": page_url,
        "image": images[0] if images else "",
        "image_alt": name,
        "data": [_context(item), _crumbs(app_url, *steps)],
    }


# ── for crawlers ───────────────────────────────────────────────────────
def robots_txt(app_url: str) -> str:
    lines = ["User-agent: *", *(f"Disallow: {path}" for path in PRIVATE_PATHS), "Allow: /", "",
             f"Sitemap: {app_url}/sitemap.xml", ""]
    return "\n".join(lines)


def _day(product) -> str:
    when = product.updated_at or product.created_at
    return when.date().isoformat() if when else ""


def sitemap_xml(app_url: str, products) -> str:
    """The home page, each kind that has designs, and every design on sale,
    with their photos so they can turn up in Google Images."""
    entries = []

    def add(url, days, images=()):
        entries.append((url, max(filter(None, days), default=""), images))

    add(app_url + "/", [_day(p) for p in products])
    for kind in KIND_LABELS:
        mine = [p for p in products if product_kind(p) == kind]
        if mine:
            add(f"{app_url}/{kind}", [_day(p) for p in mine])
    for product in products:
        images = [absolute(app_url, image.url) for image in (product.ai_image, product.original_image)
                  if image and image.url]
        add(f"{app_url}/d/{product.dress_id}", [_day(product)], images)

    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
           'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">']
    for url, day, images in entries:
        out.append("<url>")
        out.append(f"<loc>{escape(url)}</loc>")
        if day:
            out.append(f"<lastmod>{day}</lastmod>")
        out.extend(f"<image:image><image:loc>{escape(image)}</image:loc></image:image>" for image in images)
        out.append("</url>")
    out.append("</urlset>")
    return "\n".join(out) + "\n"
