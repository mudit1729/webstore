import re

from flask import current_app
from app.extensions import db
from app.models.product import Product
from app.models.variant import VariantOption
from app.models.audit_log import AuditLog


def generate_dress_id():
    """Generate next dress ID.

    Uses Postgres sequence in production, fallback to max(id) for SQLite.
    """

    db_uri = current_app.config["SQLALCHEMY_DATABASE_URI"]
    if "postgresql" in db_uri:
        result = db.session.execute(db.text("SELECT nextval('dress_id_seq')"))
        seq = result.scalar()
    else:
        # SQLite fallback: use max product id + 1001
        result = db.session.execute(
            db.text("SELECT COALESCE(MAX(id), 0) FROM products")
        )
        seq = result.scalar() + 1001
    return f"D-{seq}"


def discard_draft(product_id, admin_id):
    """Delete a DRAFT product and all associated images."""
    product = db.session.get(Product, product_id)
    if not product or product.status != "DRAFT":
        return False
    if product.pieces.count():
        return False  # stock from a supplier bill; deleting it would lose the pieces

    # Collect storage keys for cleanup
    storage_keys = [img.storage_key for img in product.images]

    db.session.add(
        AuditLog(
            admin_id=admin_id,
            action="DISCARD",
            product_id=product.id,
            payload={"dress_id": product.dress_id},
        )
    )

    db.session.delete(product)  # cascades to images + variants
    db.session.commit()
    return storage_keys


def get_published_products(
    category=None, min_price=None, max_price=None, color=None, size=None,
    sort="newest", page=1, per_page=24,
):
    """Fetch published products with filters for catalog."""
    query = Product.query.filter_by(status="PUBLISHED").options(db.selectinload(Product.variants))

    if category:
        query = query.filter(Product.categories.contains([category]))
    if min_price is not None:
        query = query.filter(Product.price_inr >= min_price * 100)
    if max_price is not None:
        query = query.filter(Product.price_inr <= max_price * 100)
    if color:
        query = query.filter(Product.tags.contains([color.lower()]))
    if size:
        # Check variant options for size
        query = query.filter(
            Product.id.in_(
                db.session.query(VariantOption.product_id).filter(
                    VariantOption.type.ilike("size"),
                    VariantOption.value.ilike(f"%{size}%"),
                )
            )
        )

    if sort == "newest":
        query = query.order_by(Product.created_at.desc())
    elif sort == "price_asc":
        query = query.order_by(Product.price_inr.asc())
    elif sort == "price_desc":
        query = query.order_by(Product.price_inr.desc())

    return query.paginate(page=page, per_page=per_page, error_out=False)


def get_product_by_dress_id(dress_id):
    """Get a single product by dress ID (for product page)."""
    return Product.query.filter_by(dress_id=dress_id.upper()).first()


def get_stats():
    """Product counts by status for /stats command."""
    rows = (
        db.session.query(Product.status, db.func.count(Product.id))
        .group_by(Product.status)
        .all()
    )
    return dict(rows)


# What a shopper can ask for on the phone site. A design's kind comes from its
# categories, else from words in its name ("Pink kurti with pant" is a kurti);
# the first kind that matches wins, so a "Salwar suit set" is a suit.
KINDS = (
    ("sarees", "Sarees", ("saree", "sari")),
    ("lehengas", "Lehengas", ("lehenga", "lehnga", "ghagra")),
    ("suits", "Suits", ("suit", "salwar", "anarkali", "sharara", "gharara")),
    ("kurtis", "Kurtis", ("kurti", "kurta", "tunic")),
    ("sets", "Sets", ("set", "co-ord", "coord", "cord", "piece")),
    ("dresses", "Dresses", ("dress", "gown", "maxi")),
    ("dupattas", "Dupattas", ("dupatta", "stole", "shawl")),
)
OTHER_KIND = ("other", "More pieces")
_KIND_WORDS = [(key, re.compile(r"\b(?:" + "|".join(map(re.escape, words)) + r")s?\b")) for key, _, words in KINDS]


def product_kind(product) -> str:
    """The key of the kind a shopper would look for this design under."""
    return kind_of_words(" ".join([*(product.categories or []), product.title or ""]))


def kind_of_words(text: str) -> str:
    """The kind some words name ("silk saree" is a saree), else "other"."""
    text = (text or "").lower()
    for key, pattern in _KIND_WORDS:
        if pattern.search(text):
            return key
    return OTHER_KIND[0]
