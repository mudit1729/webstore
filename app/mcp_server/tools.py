"""MCP tools: what an AI agent can do with the store's catalogue.

Every tool runs in a worker thread (the SDK runs plain functions that way)
inside a Flask app context, so it uses the same models and database session
as the website and the Telegram bot. Each change is written to the audit log
with admin_id 0 and the connecting app's name in the payload.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from app.extensions import db
from app.mcp_server.photos import PhotoError, decode_photo, fetch_photo
from app.models.audit_log import AuditLog
from app.models.image import Image
from app.models.product import Product
from app.models.settings import Settings
from app.models.variant import VariantOption
from app.services.product_service import generate_dress_id

MCP_ADMIN_ID = 0  # audit_log.admin_id for changes made through MCP
MAX_PRICE_INR = 10_000_000
MAX_LIST_ITEMS = 20
STATUSES = ("PUBLISHED", "DRAFT", "HIDDEN", "SOLD_OUT")
PUBLIC_STATUSES = ("PUBLISHED", "SOLD_OUT")

SERVER_INSTRUCTIONS = """\
This is the catalogue of Rangoli Boutique, a women's clothing boutique in Hyderabad run by Poonam Jain.
Every product has a code like D-1019 that is also its web page: https://www.rangoli-boutique.com/d/D-1019.
Prices are whole rupees (INR), as shown to customers.

Statuses: DRAFT (not on the website), PUBLISHED (on the website), HIDDEN (taken off the website),
SOLD_OUT (still on the website, marked sold out).

New products are always created as DRAFT. A product needs a photo before it can be PUBLISHED,
so add one with set_product_photo (a public https link or base64 JPEG/PNG/WebP).
Search before adding, so the same piece is not added twice. Ask the owner before publishing,
changing prices or discarding drafts unless they asked for it."""


class VariantIn(BaseModel):
    type: Annotated[str, Field(min_length=1, max_length=50, description='Option name, e.g. "Size" or "Colour"')]
    value: Annotated[str, Field(min_length=1, max_length=100, description='Option value, e.g. "M" or "Free Size"')]


DressId = Annotated[str, Field(description='Product code, e.g. "D-1019" (a bare "1019" also works)')]
Title = Annotated[str, Field(min_length=1, max_length=255, description='Short name shown on the website, e.g. "Pink kurti with pant"')]
PriceInr = Annotated[int, Field(ge=1, le=MAX_PRICE_INR, description="Selling price in whole rupees, as shown to customers")]


# ── helpers ────────────────────────────────────────────────────────────
def _actor() -> str:
    token = get_access_token()
    return token.client_id if token else "local"


def _audit(action: str, product: Product | None, **payload: Any) -> None:
    db.session.add(
        AuditLog(
            admin_id=MCP_ADMIN_ID,
            action=action,
            product_id=product.id if product else None,
            payload={"via": "mcp", "client": _actor(), **payload},
        )
    )


def _normalise_dress_id(dress_id: str) -> str:
    value = (dress_id or "").strip().upper()
    if re.fullmatch(r"\d{1,8}", value):
        value = f"D-{value}"
    if not re.fullmatch(r"D-\d{1,8}", value):
        raise ToolError(f'"{dress_id}" is not a product code. Codes look like D-1019.')
    return value


def _get_product(dress_id: str) -> Product:
    code = _normalise_dress_id(dress_id)
    product = Product.query.filter_by(dress_id=code).first()
    if not product:
        raise ToolError(f"No product with code {code}. Use search_products to find the right code.")
    return product


def _clean_words(values: list[str] | None, field: str) -> list[str]:
    seen: list[str] = []
    for value in values or []:
        word = re.sub(r"\s+", " ", str(value)).strip().lower()
        if not word:
            continue
        if len(word) > 40:
            raise ToolError(f'Each {field} entry must be 40 characters or fewer ("{word[:40]}…").')
        if word not in seen:
            seen.append(word)
    return seen[:MAX_LIST_ITEMS]


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _photo_ids(product_ids: list[int]) -> dict[int, int]:
    """Best photo per product, as the website picks it: newest AI photo, else the original."""
    if not product_ids:
        return {}
    rows = (
        db.session.query(Image.id, Image.product_id, Image.type, Image.version)
        .filter(Image.product_id.in_(product_ids), Image.status == "READY", Image.image_data.isnot(None))
        .all()
    )
    best: dict[int, tuple[int, int, int]] = {}
    for image_id, product_id, image_type, version in rows:
        rank = (1 if image_type == "AI_GENERATED" else 0, version or 0, image_id)
        if product_id not in best or rank > best[product_id]:
            best[product_id] = rank
    return {pid: rank[2] for pid, rank in best.items()}


def _summary(product: Product, photo_id: int | None, base_url: str) -> dict[str, Any]:
    public = product.status in PUBLIC_STATUSES
    return {
        "dress_id": product.dress_id,
        "title": product.title,
        "price_inr": product.price_inr // 100,
        "status": product.status,
        "categories": product.categories or [],
        "tags": product.tags or [],
        "has_photo": photo_id is not None,
        "photo_url": f"{base_url}/img/{photo_id}" if photo_id and public else None,
        "page_url": f"{base_url}/d/{product.dress_id}" if public else None,
        "updated_at": product.updated_at.isoformat() if product.updated_at else None,
    }


def _details(product: Product, base_url: str) -> dict[str, Any]:
    data = _summary(product, _photo_ids([product.id]).get(product.id), base_url)
    data["description"] = product.description or ""
    data["variants"] = [{"type": v.type, "value": v.value} for v in product.variants]
    data["created_at"] = product.created_at.isoformat() if product.created_at else None
    return data


def _load_photo(photo_url: str | None, photo_base64: str | None) -> bytes | None:
    if photo_url and photo_base64:
        raise ToolError("Give either photo_url or photo_base64, not both.")
    try:
        if photo_url:
            return fetch_photo(photo_url)
        if photo_base64:
            return decode_photo(photo_base64)
    except PhotoError as exc:
        raise ToolError(str(exc)) from exc
    return None


def _attach_photo(product: Product, jpeg: bytes) -> Image:
    """Replace the product's original photo with these JPEG bytes."""
    existing = Image.query.filter_by(product_id=product.id, type="ORIGINAL").all()
    version = max((img.version for img in existing), default=0) + 1
    for img in existing:
        db.session.delete(img)
    image = Image(
        product_id=product.id,
        type="ORIGINAL",
        version=version,
        storage_key=f"mcp/{product.dress_id}/original-v{version}.jpg",
        status="READY",
        image_data=jpeg,
    )
    db.session.add(image)
    db.session.flush()
    image.url = f"/img/{image.id}"
    return image


def _set_variants(product: Product, variants: list[VariantIn]) -> None:
    for existing in list(product.variants):
        db.session.delete(existing)
    db.session.flush()
    seen = set()
    for index, variant in enumerate(variants[:MAX_LIST_ITEMS]):
        key = (variant.type.strip(), variant.value.strip())
        if key in seen:
            continue
        seen.add(key)
        db.session.add(VariantOption(product_id=product.id, type=key[0], value=key[1], sort_order=index))


def _touch(product: Product) -> None:
    product.updated_at = datetime.now(timezone.utc)


# ── tools ──────────────────────────────────────────────────────────────
def register_tools(mcp: MCPServer, flask_app) -> None:
    base_url = flask_app.config["APP_URL"].rstrip("/")

    def in_app(fn):
        with flask_app.app_context():
            try:
                return fn()
            except Exception:
                db.session.rollback()
                raise

    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    @mcp.tool(title="Search products", annotations=read_only)
    def search_products(
        query: Annotated[str, Field(description="Words to look for in the code, title, description, categories and tags. Leave empty to list everything.")] = "",
        status: Annotated[Literal["ANY", "PUBLISHED", "DRAFT", "HIDDEN", "SOLD_OUT"], Field(description="Only products with this status")] = "ANY",
        category: Annotated[str | None, Field(description='Only products in this category, e.g. "kurti"')] = None,
        min_price_inr: Annotated[int | None, Field(ge=0, description="Lowest price in rupees")] = None,
        max_price_inr: Annotated[int | None, Field(ge=0, description="Highest price in rupees")] = None,
        limit: Annotated[int, Field(ge=1, le=50, description="How many products to return, newest first")] = 20,
    ) -> dict[str, Any]:
        """Search the catalogue. Every word in the query must match somewhere in a product."""

        def run():
            q = Product.query
            if status != "ANY":
                q = q.filter(Product.status == status)
            for word in query.split()[:8]:
                like = f"%{_escape_like(word)}%"
                q = q.filter(
                    db.or_(
                        Product.dress_id.ilike(like, escape="\\"),
                        Product.title.ilike(like, escape="\\"),
                        Product.description.ilike(like, escape="\\"),
                        db.cast(Product.categories, db.String).ilike(like, escape="\\"),
                        db.cast(Product.tags, db.String).ilike(like, escape="\\"),
                    )
                )
            if category:
                like = f'%"{_escape_like(category.strip().lower())}"%'
                q = q.filter(db.cast(Product.categories, db.String).ilike(like, escape="\\"))
            if min_price_inr is not None:
                q = q.filter(Product.price_inr >= min_price_inr * 100)
            if max_price_inr is not None:
                q = q.filter(Product.price_inr <= max_price_inr * 100)
            total = q.count()
            products = q.order_by(Product.created_at.desc(), Product.id.desc()).limit(limit).all()
            photos = _photo_ids([p.id for p in products])
            return {
                "total": total,
                "returned": len(products),
                "products": [_summary(p, photos.get(p.id), base_url) for p in products],
            }

        return in_app(run)

    @mcp.tool(title="Get a product", annotations=read_only)
    def get_product(dress_id: DressId) -> dict[str, Any]:
        """Everything about one product: description, sizes and other options, photo and web page."""
        return in_app(lambda: _details(_get_product(dress_id), base_url))

    @mcp.tool(
        title="Add a product",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    )
    def add_product(
        title: Title,
        price_inr: PriceInr,
        description: Annotated[str, Field(max_length=5000, description="Fabric, work, fit, what it comes with")] = "",
        categories: Annotated[list[str] | None, Field(max_length=MAX_LIST_ITEMS, description='e.g. ["kurti", "salwar suit"]')] = None,
        tags: Annotated[list[str] | None, Field(max_length=MAX_LIST_ITEMS, description='e.g. ["cotton", "pink", "festive"]')] = None,
        variants: Annotated[list[VariantIn] | None, Field(max_length=MAX_LIST_ITEMS, description="Sizes or other options a customer can pick")] = None,
        photo_url: Annotated[str | None, Field(description="Public https link to a JPEG, PNG or WebP photo")] = None,
        photo_base64: Annotated[str | None, Field(description="The photo as base64, if there is no link")] = None,
    ) -> dict[str, Any]:
        """Add a new product as a DRAFT and give it the next code (D-xxxx). It is not on the website until published."""
        jpeg = _load_photo(photo_url, photo_base64)  # download before touching the database

        def run():
            product = Product(
                dress_id=generate_dress_id(),
                title=title.strip(),
                description=description.strip(),
                categories=_clean_words(categories, "category"),
                tags=_clean_words(tags, "tag"),
                price_inr=price_inr * 100,
                status="DRAFT",
            )
            db.session.add(product)
            db.session.flush()
            if variants:
                _set_variants(product, variants)
            if jpeg:
                _attach_photo(product, jpeg)
            _audit("CREATE_DRAFT", product, dress_id=product.dress_id, title=product.title)
            db.session.commit()
            result = _details(product, base_url)
            result["next_step"] = (
                "Draft saved. Publish it with set_product_status when the owner is happy."
                if jpeg
                else "Draft saved without a photo. Add one with set_product_photo before publishing."
            )
            return result

        return in_app(run)

    @mcp.tool(
        title="Edit a product",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    )
    def update_product(
        dress_id: DressId,
        title: Annotated[str | None, Field(min_length=1, max_length=255, description="New title")] = None,
        price_inr: Annotated[int | None, Field(ge=1, le=MAX_PRICE_INR, description="New price in whole rupees, as shown to customers")] = None,
        description: Annotated[str | None, Field(max_length=5000, description="New description (replaces the old one)")] = None,
        categories: Annotated[list[str] | None, Field(max_length=MAX_LIST_ITEMS, description="New categories (replace the old list)")] = None,
        tags: Annotated[list[str] | None, Field(max_length=MAX_LIST_ITEMS, description="New tags (replace the old list)")] = None,
        variants: Annotated[list[VariantIn] | None, Field(max_length=MAX_LIST_ITEMS, description="New options (replace the old list)")] = None,
    ) -> dict[str, Any]:
        """Change a product's details. Only the fields you pass change; lists replace the old list."""

        def run():
            product = _get_product(dress_id)
            changed: dict[str, Any] = {}
            if title is not None and title.strip() != product.title:
                changed["title"] = [product.title, title.strip()]
                product.title = title.strip()
            if description is not None and description.strip() != (product.description or ""):
                changed["description"] = True
                product.description = description.strip()
            if categories is not None:
                changed["categories"] = [product.categories, _clean_words(categories, "category")]
                product.categories = changed["categories"][1]
            if tags is not None:
                changed["tags"] = [product.tags, _clean_words(tags, "tag")]
                product.tags = changed["tags"][1]
            if variants is not None:
                _set_variants(product, variants)
                changed["variants"] = [f"{v.type}: {v.value}" for v in variants]
            if price_inr is not None and price_inr * 100 != product.price_inr:
                _audit("EDIT_PRICE", product, old_paise=product.price_inr, new_paise=price_inr * 100)
                product.price_inr = price_inr * 100
                changed["price_inr"] = True
            if not changed:
                raise ToolError("Nothing to change: pass at least one new value.")
            other = {k: v for k, v in changed.items() if k != "price_inr"}
            if other:
                _audit("EDIT_METADATA", product, changes=other)
            _touch(product)
            db.session.commit()
            return _details(product, base_url)

        return in_app(run)

    @mcp.tool(
        title="Set a product's photo",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True),
    )
    def set_product_photo(
        dress_id: DressId,
        photo_url: Annotated[str | None, Field(description="Public https link to a JPEG, PNG or WebP photo")] = None,
        photo_base64: Annotated[str | None, Field(description="The photo as base64, if there is no link")] = None,
    ) -> dict[str, Any]:
        """Replace the product's own photo (the one from the shop). The website shows an AI model photo first if the product has one."""
        if not photo_url and not photo_base64:
            raise ToolError("Give photo_url or photo_base64.")
        jpeg = _load_photo(photo_url, photo_base64)

        def run():
            product = _get_product(dress_id)
            _attach_photo(product, jpeg)
            _audit("EDIT_METADATA", product, changes={"photo": "replaced"})
            _touch(product)
            db.session.commit()
            return _details(product, base_url)

        return in_app(run)

    @mcp.tool(
        title="Publish, hide or mark sold out",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True),
    )
    def set_product_status(
        dress_id: DressId,
        status: Annotated[
            Literal["PUBLISHED", "HIDDEN", "SOLD_OUT"],
            Field(description="PUBLISHED puts it on the website, HIDDEN takes it off, SOLD_OUT keeps it on show marked sold out"),
        ],
    ) -> dict[str, Any]:
        """Change whether a product shows on the website. Publishing needs a photo."""

        def run():
            product = _get_product(dress_id)
            old = product.status
            if old == status:
                return {**_details(product, base_url), "note": f"Already {status}; nothing changed."}
            if status == "PUBLISHED":
                if not _photo_ids([product.id]):
                    raise ToolError(f"{product.dress_id} has no photo yet. Add one with set_product_photo, then publish.")
                action = {"DRAFT": "PUBLISH", "HIDDEN": "UNHIDE"}.get(old, "PUBLISH")
            elif status == "HIDDEN":
                if old == "DRAFT":
                    raise ToolError(f"{product.dress_id} is a draft, so it is already off the website.")
                action = "HIDE"
            else:  # SOLD_OUT
                if old == "DRAFT":
                    raise ToolError(f"{product.dress_id} is a draft. Publish it first, or discard it.")
                action = "MARK_SOLD_OUT"
            product.status = status
            _touch(product)
            _audit(action, product, old_status=old, new_status=status)
            db.session.commit()
            return _details(product, base_url)

        return in_app(run)

    @mcp.tool(
        title="Discard a draft",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False),
    )
    def discard_draft(dress_id: DressId) -> dict[str, Any]:
        """Delete a DRAFT product and its photos for good. Published products cannot be deleted; hide them instead."""

        def run():
            product = _get_product(dress_id)
            if product.status != "DRAFT":
                raise ToolError(f"{product.dress_id} is {product.status}, not a draft. Hide it with set_product_status instead.")
            if product.pieces.count():
                raise ToolError(f"{product.dress_id} has stock pieces from a supplier bill, so it can't be deleted.")
            code, title = product.dress_id, product.title
            _audit("DISCARD", product, dress_id=code, title=title)
            db.session.delete(product)
            db.session.commit()
            return {"discarded": code, "title": title}

        return in_app(run)

    @mcp.tool(title="Store overview", annotations=read_only)
    def store_overview() -> dict[str, Any]:
        """Counts by status, the most used categories and tags, the newest products, and store settings."""

        def run():
            counts = dict(db.session.query(Product.status, db.func.count(Product.id)).group_by(Product.status).all())
            categories: Counter[str] = Counter()
            tags: Counter[str] = Counter()
            for cats, tgs in db.session.query(Product.categories, Product.tags).all():
                categories.update(cats or [])
                tags.update(tgs or [])
            newest = Product.query.order_by(Product.created_at.desc(), Product.id.desc()).limit(5).all()
            photos = _photo_ids([p.id for p in newest])
            return {
                "products_by_status": {s: counts.get(s, 0) for s in STATUSES},
                "total_products": sum(counts.values()),
                "top_categories": [c for c, _ in categories.most_common(15)],
                "top_tags": [t for t, _ in tags.most_common(15)],
                "newest": [_summary(p, photos.get(p.id), base_url) for p in newest],
                "website": base_url,
                "usd_rate_inr": Settings.get_usd_rate(),
            }

        return in_app(run)
