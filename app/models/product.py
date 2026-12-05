from datetime import datetime, timezone

from flask import g, has_request_context

from app.extensions import db


def _photos_seen(product):
    """The photos preload_photos found for this design in this request, if any."""
    if not has_request_context():
        return None
    return g.get("_photos", {}).get(product.id)


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)
    dress_id = db.Column(db.String(10), unique=True, nullable=False, index=True)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, default="")
    categories = db.Column(db.JSON, default=list)  # ["saree", "silk"]
    tags = db.Column(db.JSON, default=list)  # ["wedding", "red"]
    price_inr = db.Column(db.Integer, nullable=False)  # in paise
    status = db.Column(
        db.String(20), nullable=False, default="DRAFT", index=True
    )
    telegram_chat_id = db.Column(db.BigInteger)
    telegram_message_id = db.Column(db.Integer)
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    images = db.relationship(
        "Image", backref="product", lazy="dynamic", cascade="all, delete-orphan"
    )
    variants = db.relationship(
        "VariantOption",
        backref="product",
        lazy="select",
        cascade="all, delete-orphan",
        order_by="VariantOption.sort_order",
    )

    VALID_STATUSES = {"DRAFT", "PUBLISHED", "HIDDEN", "SOLD_OUT"}

    @property
    def price_inr_display(self):
        """Price in rupees as a float for display."""
        return self.price_inr / 100

    def price_usd_display(self, fx_rate):
        """Approximate USD price, rounded to whole dollars."""
        if not fx_rate or fx_rate == 0:
            return 0
        return round(self.price_inr_display / fx_rate)

    @property
    def is_visible(self):
        return self.status == "PUBLISHED"

    @property
    def original_image(self):
        seen = _photos_seen(self)
        if seen is not None:
            return seen["ORIGINAL"]
        return self.images.filter_by(type="ORIGINAL", status="READY").order_by("id").first()

    @property
    def ai_image(self):
        seen = _photos_seen(self)
        if seen is not None:
            return seen["AI_GENERATED"]
        return (
            self.images.filter_by(type="AI_GENERATED", status="READY")
            .order_by(db.desc("version"))
            .first()
        )

    @staticmethod
    def preload_photos(products) -> None:
        """Find the photos of many designs in one query (without their bytes),
        so a page of designs doesn't ask the database about each one in turn.
        Kept for the rest of the request only."""
        if not has_request_context():
            return
        from app.models.image import Image

        known = g.setdefault("_photos", {})
        ids = [p.id for p in products if p.id not in known]
        if not ids:
            return
        found = {i: {"ORIGINAL": None, "AI_GENERATED": None} for i in ids}
        rows = (
            Image.query.filter(Image.product_id.in_(ids), Image.status == "READY",
                               Image.type.in_(("ORIGINAL", "AI_GENERATED")))
            .order_by(Image.id)
            .all()
        )
        for image in rows:
            mine = found[image.product_id]
            if image.type == "ORIGINAL":
                mine["ORIGINAL"] = mine["ORIGINAL"] or image  # the first one
            elif mine["AI_GENERATED"] is None or image.version > mine["AI_GENERATED"].version:
                mine["AI_GENERATED"] = image  # the latest version
        known.update(found)

    def __repr__(self):
        return f"<Product {self.dress_id}: {self.title}>"
