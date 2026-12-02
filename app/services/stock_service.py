"""Stock logic for the Rangoli Stock phone app.

Everything the phone does while it may be offline (sell, move pieces, count a
rack) arrives as an "op" with a client reference. apply_ops() applies each op
once, in its own transaction, and stores the result so a resend gets the same
answer instead of a second sale.
"""
from __future__ import annotations

import math
import re
import secrets
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.audit_log import AuditLog
from app.models.image import Image
from app.models.product import Product
from app.models.settings import Settings
from app.models.stock import (
    AppliedOp,
    Exhibition,
    Piece,
    PrintJob,
    Sale,
    SaleItem,
    StockCount,
    StockLocation,
    StockMove,
    Supplier,
    SupplierBill,
)
from app.models.variant import VariantOption

IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving
STOCK_ADMIN_ID = 0  # audit_log.admin_id for changes made from the phone app

# GST on clothing: 5% when the value of a piece before GST is ₹2,500 or less,
# 18% above that.
GST_THRESHOLD_PAISE = 250_000
GST_LOW, GST_HIGH = 5, 18
BILL_PREFIX = "RB"

DEFAULT_LOCATIONS = [
    ("Rack 1 · Suits", "SHOP"),
    ("Rack 2 · Sets", "SHOP"),
    ("Rack 3 · Kurtis", "SHOP"),
    ("Storeroom", "STORE"),
]
SIZE_ORDER = ["XS", "S", "M", "L", "XL", "XXL", "3XL", "4XL", "5XL", "FREE SIZE"]
PAYMENTS = Sale.PAYMENTS
MAX_PRICE_PAISE = 10_00_000 * 100  # ₹10 lakh; anything above is a typing slip
MAX_PIECES_PER_LINE = 200
UNSOLD_DAYS = 90
PRINTER_FRESH_SECONDS = 120


class StockError(ValueError):
    """A problem to show to the person using the app."""


# ── small helpers ──────────────────────────────────────────────────────
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; they were stored as UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str | None:
    dt = aware(dt)
    return dt.isoformat() if dt else None


def parse_when(value, default: datetime | None = None) -> datetime:
    """A time sent by the phone. Future times (a wrong phone clock) become now."""
    now = utcnow()
    if not value:
        return default or now
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise StockError(f"Not a date and time: {value!r}")
    dt = aware(dt)
    return min(dt, now)


def parse_day(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise StockError(f"Not a date: {value!r}")


def rupees_to_paise(value, field: str, allow_zero: bool = False) -> int:
    try:
        paise = round(float(str(value).replace(",", "").replace("₹", "").strip()) * 100)
    except (TypeError, ValueError):
        raise StockError(f"{field} must be a number of rupees.")
    if paise < 0 or (paise == 0 and not allow_zero) or paise > MAX_PRICE_PAISE:
        raise StockError(f"{field} must be between ₹1 and ₹10,00,000.")
    return paise


def gst_rate_for(price_with_gst_paise: int) -> int:
    """GST rate for a piece sold at this price (GST included)."""
    if price_with_gst_paise * 100 <= GST_THRESHOLD_PAISE * (100 + GST_LOW):
        return GST_LOW
    return GST_HIGH


def split_gst(price_with_gst_paise: int, rate: int) -> tuple[int, int]:
    """(value before GST, GST) for a GST-inclusive price."""
    taxable = round(price_with_gst_paise * 100 / (100 + rate))
    return taxable, price_with_gst_paise - taxable


def suggest_price(cost_paise: int) -> int:
    """A starting selling price: about 1.8 × cost, rounded up to ₹100."""
    return int(math.ceil(cost_paise * 1.8 / 10_000) * 10_000)


def financial_year(day: date) -> str:
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start % 100:02d}-{(start + 1) % 100:02d}"


def ist_day(dt: datetime) -> date:
    return aware(dt).astimezone(IST).date()


def size_key(size: str):
    upper = (size or "").upper()
    return (SIZE_ORDER.index(upper) if upper in SIZE_ORDER else len(SIZE_ORDER), upper)


def clean_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 10:
        digits = "91" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        digits = "91" + digits[1:]
    if digits and not (11 <= len(digits) <= 13):
        raise StockError("The WhatsApp number should have 10 digits.")
    return digits


def _audit(action: str, product: Product | None, **payload) -> None:
    db.session.add(
        AuditLog(
            admin_id=STOCK_ADMIN_ID,
            action=action,
            product_id=product.id if product else None,
            payload={"via": "stock-app", **payload},
        )
    )


def _move(piece: Piece, to_location_id, reason: str, ref: str | None, at: datetime) -> None:
    db.session.add(
        StockMove(
            piece_id=piece.id,
            from_location_id=piece.location_id,
            to_location_id=to_location_id,
            reason=reason,
            client_ref=ref,
            at=at,
        )
    )


# ── locations ──────────────────────────────────────────────────────────
def ensure_default_locations() -> None:
    # Racks and rooms only: an exhibition made first must not stop the shop's own places.
    if StockLocation.query.filter(StockLocation.kind.in_(["SHOP", "STORE"])).first():
        return
    for index, (name, kind) in enumerate(DEFAULT_LOCATIONS):
        db.session.add(StockLocation(name=name, kind=kind, sort_order=index))
    db.session.commit()


def location_dict(loc: StockLocation) -> dict:
    return {"id": loc.id, "name": loc.name, "kind": loc.kind, "active": loc.active}


def list_locations() -> list[dict]:
    ensure_default_locations()
    rows = StockLocation.query.order_by(StockLocation.sort_order, StockLocation.id).all()
    return [location_dict(loc) for loc in rows]


def add_location(name: str, kind: str = "SHOP") -> dict:
    name = (name or "").strip()[:80]
    if not name:
        raise StockError("Give the rack or room a name.")
    if kind not in ("SHOP", "STORE"):
        raise StockError("A place is either in the shop or a store room.")
    if StockLocation.query.filter(func.lower(StockLocation.name) == name.lower()).first():
        raise StockError(f"There is already a place called {name}.")
    top = db.session.query(func.max(StockLocation.sort_order)).scalar() or 0
    loc = StockLocation(name=name, kind=kind, sort_order=top + 1)
    db.session.add(loc)
    db.session.commit()
    return location_dict(loc)


def default_location() -> StockLocation:
    ensure_default_locations()
    return (
        StockLocation.query.filter(StockLocation.kind.in_(["SHOP", "STORE"]), StockLocation.active.is_(True))
        .order_by(StockLocation.sort_order, StockLocation.id)
        .first()
    )


def _location(location_id, allow_closed_exhibition: bool = False) -> StockLocation:
    loc = db.session.get(StockLocation, int(location_id)) if location_id else None
    if not loc:
        raise StockError("That rack or place no longer exists.")
    if loc.kind == "EXHIBITION" and not allow_closed_exhibition:
        ex = Exhibition.query.filter_by(location_id=loc.id).first()
        if ex and ex.status != "OPEN":
            raise StockError(f"{ex.name} is closed.")
    return loc


# ── pieces for the phone ───────────────────────────────────────────────
def piece_dict(piece: Piece) -> dict:
    """A piece as the phone keeps it. No cost: workers' phones get this list,
    and cost and margin are for the owner (Master view and dashboard)."""
    return {
        "c": piece.code,
        "d": piece.product.dress_id,
        "t": piece.product.title,
        "s": piece.size,
        "p": piece.price_paise,
        "st": piece.status,
        "l": piece.location_id,
        "tag": piece.tag_printed_at is not None,
    }


def supplier_names(limit: int = 30) -> list[str]:
    """Supplier names for the Stock in picker, latest bill first. A bill saved
    here counts, and so does a supplier's last bill from the purchase sheet
    (Supplier.last_bill_date). Suppliers with neither come last, A-Z."""
    suppliers = Supplier.query.all()
    # Latest bill per supplier = highest (bill date, id); undated bills rank last.
    best = {s.id: (s.last_bill_date or date.min, 0) for s in suppliers}
    for row in db.session.query(SupplierBill.supplier_id, SupplierBill.bill_date, SupplierBill.id).filter(
        SupplierBill.status == "SAVED", SupplierBill.supplier_id.isnot(None)
    ):
        key = (row.bill_date or date.min, row.id)
        if row.supplier_id in best and key > best[row.supplier_id]:
            best[row.supplier_id] = key
    suppliers.sort(key=lambda s: s.name.lower())
    suppliers.sort(key=lambda s: best[s.id], reverse=True)
    return [s.name for s in suppliers][:limit]


def sync_payload(since: str | None) -> dict:
    """Pieces changed since the phone last asked, plus places, exhibitions
    and supplier names (no costs; workers see this)."""
    now = utcnow()
    query = Piece.query.options(db.joinedload(Piece.product))
    full = True
    if since:
        try:
            cutoff = parse_when(since) - timedelta(seconds=5)
            query = query.filter(Piece.updated_at >= cutoff)
            full = False
        except StockError:
            pass
    return {
        "now": now.isoformat(),
        "full": full,
        "pieces": [piece_dict(p) for p in query.order_by(Piece.id).all()],
        "locations": list_locations(),
        "exhibitions": [
            {k: v for k, v in exhibition_dict(ex).items() if k != "stall_fee_paise"}
            for ex in Exhibition.query.order_by(Exhibition.id.desc()).limit(20)
        ],
        "suppliers": supplier_names(),
    }


# ── products from the stock app ────────────────────────────────────────
def _has_photo(product: Product) -> bool:
    return product.images.filter_by(type="ORIGINAL", status="READY").filter(Image.image_data.isnot(None)).count() > 0


def refresh_product(product: Product) -> None:
    """Keep the website in step with the pieces: sizes on offer and Sold."""
    pieces = product.pieces.all()
    if not pieces:
        return
    available = [p for p in pieces if p.status == "IN_STOCK"]
    if not available and product.status == "PUBLISHED":
        product.status = "SOLD_OUT"
    elif available and product.status == "SOLD_OUT":
        product.status = "PUBLISHED"
    if available:
        sizes = sorted({p.size for p in available if p.size}, key=size_key)
        current = sorted((v.value for v in product.variants if v.type == "Size"), key=size_key)
        if sizes != current:
            # Delete, flush, then add: inserting first would trip uq_variant.
            for variant in list(product.variants):
                if variant.type == "Size":
                    db.session.delete(variant)
            db.session.flush()
            for index, size in enumerate(sizes):
                db.session.add(VariantOption(product_id=product.id, type="Size", value=size, sort_order=index))
            db.session.flush()
            db.session.expire(product, ["variants"])
    product.updated_at = utcnow()


def publish_if_ready(product: Product) -> bool:
    """A new design goes on the website once it has a photo and a printed tag."""
    if product.status != "DRAFT" or not _has_photo(product):
        return False
    tagged = product.pieces.filter(Piece.status == "IN_STOCK", Piece.tag_printed_at.isnot(None)).count()
    if not tagged:
        return False
    product.status = "PUBLISHED"
    _audit("PUBLISH", product, reason="photo and tag ready")
    return True


def set_product_photo(product: Product, jpeg: bytes) -> Image:
    existing = Image.query.filter_by(product_id=product.id, type="ORIGINAL").all()
    version = max((img.version for img in existing), default=0) + 1
    for img in existing:
        db.session.delete(img)
    image = Image(
        product_id=product.id,
        type="ORIGINAL",
        version=version,
        storage_key=f"stock/{product.dress_id}/original-v{version}.jpg",
        status="READY",
        image_data=jpeg,
    )
    db.session.add(image)
    db.session.flush()
    image.url = f"/img/{image.id}"
    _audit("EDIT_METADATA", product, fields=["photo"])
    publish_if_ready(product)
    product.updated_at = utcnow()
    db.session.commit()
    return image


# ── supplier bills → products and pieces ───────────────────────────────
_NAME_FILLER = {"pvt", "ltd", "private", "limited", "llp"}


def supplier_key(name: str) -> str:
    """A supplier's name with the bill's dressing taken off, for matching:
    "M/S SHREE CREATION" and "Shree Creations" are both "shree creation",
    "K.C. DESIGNER SUITS (A Unit of Abhilasha Creation Pvt. Ltd.)" is "kc designer suit"."""
    text = re.sub(r"\(.*?\)", " ", (name or "").lower())
    text = re.sub(r"^\s*(m\s*/\s*s|messrs)\.?\s+", "", text)
    words = []
    for word in text.split():
        word = re.sub(r"[^a-z0-9]", "", word)
        if not word or word in _NAME_FILLER:
            continue
        words.append(word[:-1] if len(word) > 3 and word.endswith("s") else word)
    return " ".join(words)


def _supplier_gstin(gstin: str) -> str:
    """A 15-character GSTIN, or "" if it isn't one or is the shop's own
    (a bill reader can pick up the buyer's GSTIN instead of the seller's)."""
    gstin = re.sub(r"[^0-9A-Za-z]", "", gstin or "").upper()
    own = re.sub(r"[^0-9A-Za-z]", "", Settings.get("shop_gstin", "") or "").upper()
    return "" if len(gstin) != 15 or gstin == own else gstin


def find_supplier(name: str, gstin: str = "") -> Supplier | None:
    """The shop's supplier for a bill: same name, else same GSTIN, else the
    same name once "M/S", brackets and "Pvt. Ltd." are set aside."""
    name = re.sub(r"\s+", " ", (name or "").strip())[:120]
    if name:
        supplier = Supplier.query.filter(func.lower(Supplier.name) == name.lower()).first()
        if supplier:
            return supplier
    gstin = _supplier_gstin(gstin)
    if gstin:
        supplier = Supplier.query.filter(func.upper(Supplier.gstin) == gstin).first()
        if supplier:
            return supplier
    key = supplier_key(name)
    if key:
        return next((s for s in Supplier.query.order_by(Supplier.id) if supplier_key(s.name) == key), None)
    return None


def _supplier(name: str, gstin: str = "") -> Supplier:
    name = re.sub(r"\s+", " ", (name or "").strip())[:120]
    if not name:
        raise StockError("Whose bill is it? Add the supplier's name.")
    gstin = _supplier_gstin(gstin)
    supplier = find_supplier(name, gstin)
    if not supplier:
        supplier = Supplier(name=name, gstin=gstin)
        db.session.add(supplier)
        db.session.flush()
    elif gstin and not supplier.gstin and not Supplier.query.filter(func.upper(Supplier.gstin) == gstin).first():
        supplier.gstin = gstin  # the first bill read with a GSTIN fills it in
    return supplier


def _next_dress_id() -> str:
    from app.services.product_service import generate_dress_id

    return generate_dress_id()


def _clean_sizes(raw, quantity: int) -> list[str]:
    """{"S": 2, "M": 2} → ["S", "S", "M", "M"], checked against the piece count."""
    sizes: list[str] = []
    for size, count in (raw or {}).items():
        size = re.sub(r"\s+", " ", str(size).strip())[:20]
        try:
            count = int(count)
        except (TypeError, ValueError):
            raise StockError(f"Size {size}: the number of pieces must be a whole number.")
        if count < 0:
            raise StockError(f"Size {size}: the number of pieces can't be negative.")
        sizes.extend([size] * count)
    if not sizes:
        return [""] * quantity
    if len(sizes) != quantity:
        raise StockError(f"The sizes add up to {len(sizes)} pieces, but the line has {quantity}.")
    return sorted(sizes, key=size_key)


def save_bill(data: dict) -> dict:
    """Turn a checked bill into designs (D-xxxx) and tagged pieces (D-xxxx-n)."""
    lines = data.get("lines") or []
    if not lines:
        raise StockError("The bill has no lines to save.")
    supplier = _supplier(data.get("supplier", ""), data.get("supplier_gstin", ""))
    bill_no = str(data.get("bill_no") or "").strip()[:40]
    if bill_no:
        dup = SupplierBill.query.filter_by(supplier_id=supplier.id, bill_no=bill_no, status="SAVED").first()
        if dup:
            raise StockError(f"Bill {bill_no} from {supplier.name} is already saved.")

    bill = None
    if data.get("bill_id"):
        bill = db.session.get(SupplierBill, int(data["bill_id"]))
        if not bill or bill.status != "DRAFT":
            raise StockError("That bill photo has already been used. Start again from Add stock.")
    if bill is None:
        bill = SupplierBill()
        db.session.add(bill)
    bill.supplier_id = supplier.id
    bill.bill_no = bill_no
    bill.bill_date = parse_day(data.get("bill_date"))
    bill.total_paise = rupees_to_paise(data.get("total_inr") or 0, "The bill total", allow_zero=True)
    bill.status = "SAVED"
    bill.saved_at = utcnow()
    db.session.flush()

    location = _location(data["location_id"]) if data.get("location_id") else default_location()
    if location.kind == "EXHIBITION":  # new stock always starts in the shop
        location = default_location()
    received_at = utcnow()
    made = []
    for number, line in enumerate(lines, start=1):
        label = f"Line {number}"
        title = re.sub(r"\s+", " ", str(line.get("title") or "").strip())[:255]
        if not title:
            raise StockError(f"{label}: add the name for the tag.")
        try:
            quantity = int(line.get("quantity") or 0)
        except (TypeError, ValueError):
            raise StockError(f"{label}: the number of pieces must be a whole number.")
        if not 1 <= quantity <= MAX_PIECES_PER_LINE:
            raise StockError(f"{label}: the number of pieces must be between 1 and {MAX_PIECES_PER_LINE}.")
        cost = rupees_to_paise(line.get("cost_inr"), f"{label}: the cost")
        price = rupees_to_paise(line.get("price_inr"), f"{label}: the selling price")
        try:
            cost_rate = int(line.get("gst_rate") if line.get("gst_rate") not in (None, "") else gst_rate_for(cost))
        except (TypeError, ValueError):
            raise StockError(f"{label}: the GST rate must be a number.")
        sizes = _clean_sizes(line.get("sizes"), quantity)
        hsn = re.sub(r"\D", "", str(line.get("hsn") or ""))[:10]

        product = Product(
            dress_id=_next_dress_id(),
            title=title,
            description=str(line.get("description") or "").strip()[:2000],
            categories=[],
            tags=[],
            price_inr=price,
            status="DRAFT",
        )
        db.session.add(product)
        db.session.flush()
        codes = []
        for index, size in enumerate(sizes, start=1):
            piece = Piece(
                code=f"{product.dress_id}-{index}",
                product_id=product.id,
                bill_id=bill.id,
                size=size,
                hsn=hsn,
                cost_paise=cost,
                cost_gst_rate=cost_rate,
                price_paise=price,
                status="IN_STOCK",
                location_id=None,
                received_at=received_at,
            )
            db.session.add(piece)
            db.session.flush()
            _move(piece, location.id, "RECEIVED", None, received_at)
            piece.location_id = location.id
            codes.append(piece.code)
        _audit("CREATE_DRAFT", product, bill=bill.id, supplier=supplier.name, pieces=quantity)
        db.session.flush()
        refresh_product(product)
        made.append({"dress_id": product.dress_id, "title": title, "price_paise": price, "codes": codes})

    db.session.commit()
    return {
        "bill_id": bill.id,
        "supplier": supplier.name,
        "products": made,
        "codes": [code for item in made for code in item["codes"]],
    }


# ── ops from the phone ─────────────────────────────────────────────────
def _pieces_by_code(codes) -> dict[str, Piece]:
    wanted = []
    for code in codes or []:
        code = str(code or "").strip().upper()
        if code and code not in wanted:
            wanted.append(code)
    if not wanted:
        return {}
    rows = Piece.query.filter(Piece.code.in_(wanted)).all()
    found = {p.code: p for p in rows}
    return {code: found.get(code) for code in wanted}


def _sold_note(piece: Piece) -> str:
    sale = db.session.get(Sale, piece.sale_id) if piece.sale_id else None
    when = ist_day(piece.sold_at).strftime("%-d %b") if piece.sold_at else "earlier"
    return f"{piece.code} was already sold on {when}" + (f" (bill {sale.bill_no})" if sale else "") + "."


def next_bill_no(day: date) -> str:
    prefix = f"{BILL_PREFIX}/{financial_year(day)}/"
    last = (
        db.session.query(Sale.bill_no)
        .filter(Sale.bill_no.like(prefix + "%"))
        .order_by(func.length(Sale.bill_no).desc(), Sale.bill_no.desc())
        .first()
    )
    number = int(last[0].rsplit("/", 1)[1]) + 1 if last else 1
    return f"{prefix}{number:04d}"


def _apply_sale(op: dict, ref: str, at: datetime) -> dict:
    payment = str(op.get("payment") or "").upper()
    if payment not in PAYMENTS:
        raise StockError("Choose how the customer paid.")
    phone = clean_phone(op.get("customer_phone", ""))
    items = op.get("items") or []
    pieces = _pieces_by_code([item.get("code") for item in items])
    prices = {str(item.get("code") or "").strip().upper(): item.get("price_paise") for item in items}
    problems, chosen = [], []
    for code, piece in pieces.items():
        if piece is None:
            problems.append(f"{code} is not in the stock list.")
        elif piece.status == "SOLD":
            problems.append(_sold_note(piece))
        else:
            chosen.append(piece)
    if not chosen:
        raise StockError(" ".join(problems) or "The sale has no pieces.")

    location = _location(op["location_id"], allow_closed_exhibition=True) if op.get("location_id") else None
    exhibition = None
    if location and location.kind == "EXHIBITION":
        exhibition = Exhibition.query.filter_by(location_id=location.id).first()

    sale = Sale(
        bill_no=next_bill_no(ist_day(at)),
        client_ref=ref,
        sold_at=at,
        customer_phone=phone,
        payment=payment,
        total_paise=0,
        taxable_paise=0,
        gst_paise=0,
        location_id=location.id if location else None,
        exhibition_id=exhibition.id if exhibition else None,
        view_token=secrets.token_urlsafe(18),
    )
    db.session.add(sale)
    db.session.flush()
    touched = set()
    for piece in chosen:
        try:
            price = int(prices.get(piece.code) or piece.price_paise)
        except (TypeError, ValueError):
            price = piece.price_paise
        if not 100 <= price <= MAX_PRICE_PAISE:
            raise StockError(f"{piece.code}: the price must be between ₹1 and ₹10,00,000.")
        rate = gst_rate_for(price)
        taxable, gst = split_gst(price, rate)
        db.session.add(
            SaleItem(
                sale_id=sale.id,
                piece_id=piece.id,
                code=piece.code,
                description=piece.product.title,
                hsn=piece.hsn,
                size=piece.size,
                price_paise=price,
                gst_rate=rate,
                taxable_paise=taxable,
                gst_paise=gst,
                cost_paise=piece.cost_paise,
            )
        )
        sale.total_paise += price
        sale.taxable_paise += taxable
        sale.gst_paise += gst
        if piece.status == "MISSING":
            problems.append(f"{piece.code} was marked missing; it is sold now.")
        _move(piece, None, "SOLD", ref, at)
        piece.status = "SOLD"
        piece.sold_at = at
        piece.sale_id = sale.id
        touched.add(piece.product)
    db.session.flush()
    for product in touched:
        refresh_product(product)
    return {"sale": sale_dict(sale), "problems": problems}


def _apply_move(op: dict, ref: str, at: datetime) -> dict:
    target = _location(op.get("to_location_id"))
    pieces = _pieces_by_code(op.get("codes"))
    problems, moved, touched = [], [], set()
    for code, piece in pieces.items():
        if piece is None:
            problems.append(f"{code} is not in the stock list.")
            continue
        if piece.status == "SOLD":
            problems.append(_sold_note(piece))
            continue
        if piece.location_id == target.id and piece.status == "IN_STOCK":
            continue
        source = db.session.get(StockLocation, piece.location_id) if piece.location_id else None
        if target.kind == "EXHIBITION":
            reason = "EXHIBITION_OUT"
        elif source is not None and source.kind == "EXHIBITION":
            reason = "EXHIBITION_IN"
        else:
            reason = "MOVED"
        if piece.status == "MISSING":
            reason = "FOUND" if reason == "MOVED" else reason
            piece.status = "IN_STOCK"
            touched.add(piece.product)
        _move(piece, target.id, reason, ref, at)
        piece.location_id = target.id
        piece.updated_at = utcnow()
        moved.append(piece.code)
    db.session.flush()
    for product in touched:
        refresh_product(product)
    return {"moved": moved, "to": target.name, "problems": problems}


def _apply_count(op: dict, ref: str, at: datetime) -> dict:
    location = _location(op.get("location_id"))
    scanned = _pieces_by_code(op.get("codes"))
    expected = Piece.query.filter_by(location_id=location.id, status="IN_STOCK").all()
    scanned_codes = set(scanned)
    problems, moved_here, touched = [], [], set()
    for code, piece in scanned.items():
        if piece is None:
            problems.append(f"{code} is not in the stock list.")
            continue
        if piece.status == "SOLD":
            problems.append(_sold_note(piece) + " It was found on the rack: check the bill.")
            continue
        if piece.location_id != location.id or piece.status != "IN_STOCK":
            _move(piece, location.id, "FOUND" if piece.status == "MISSING" else "COUNTED", ref, at)
            if piece.status == "MISSING":
                touched.add(piece.product)
            piece.status = "IN_STOCK"
            piece.location_id = location.id
            moved_here.append(code)
        piece.last_counted_at = at
        piece.updated_at = utcnow()
    missing = []
    for piece in expected:
        if piece.code in scanned_codes:
            continue
        _move(piece, piece.location_id, "MISSING", ref, at)
        piece.status = "MISSING"
        piece.updated_at = utcnow()
        missing.append(piece.code)
        touched.add(piece.product)
    db.session.add(
        StockCount(
            location_id=location.id,
            started_at=parse_when(op.get("started_at"), default=at),
            finished_at=at,
            expected_count=len(expected),
            scanned_count=len([p for p in scanned.values() if p is not None]),
            missing=missing,
            moved_here=moved_here,
        )
    )
    db.session.flush()
    for product in touched:
        refresh_product(product)
    return {"location": location.name, "missing": missing, "moved_here": moved_here, "problems": problems}


def _apply_tags(op: dict, ref: str, at: datetime) -> dict:
    """Tags printed on the phone's Bluetooth printer."""
    pieces = _pieces_by_code(op.get("codes"))
    if not pieces:
        raise StockError("No tags were listed.")
    if len(pieces) > 500:
        raise StockError("At most 500 tags at a time.")
    problems = [f"{code} is not in the stock list." for code, piece in pieces.items() if piece is None]
    printed = mark_tags_printed([p for p in pieces.values() if p is not None], at)
    return {"printed": printed, "problems": problems}


OP_HANDLERS = {"sale": _apply_sale, "move": _apply_move, "count": _apply_count, "tags": _apply_tags}
OWNER_OPS = {"move", "count"}  # need the owner's Master unlock; sales and tags don't
REF_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,40}$")


def apply_op(op: dict) -> dict:
    ref = str(op.get("ref") or "")
    kind = op.get("kind")
    if not REF_PATTERN.match(ref):
        return {"ref": ref, "ok": False, "error": "This change has no valid reference and was not saved."}
    done = db.session.get(AppliedOp, ref)
    if done:
        return done.result
    handler = OP_HANDLERS.get(kind)
    if handler is None:
        return {"ref": ref, "ok": False, "error": f"Unknown kind of change: {kind!r}."}
    for attempt in range(3):
        try:
            at = parse_when(op.get("at"))
            result = {"ref": ref, "kind": kind, "ok": True, **handler(op, ref, at)}
        except StockError as exc:
            db.session.rollback()
            result = {"ref": ref, "kind": kind, "ok": False, "error": str(exc)}
        db.session.add(AppliedOp(client_ref=ref, kind=kind, result=result))
        try:
            db.session.commit()
            return result
        except IntegrityError:
            # Either the same op arrived twice at once, or two sales took the
            # same bill number. Look for the first case, retry the second.
            db.session.rollback()
            done = db.session.get(AppliedOp, ref)
            if done:
                return done.result
    return {"ref": ref, "kind": kind, "ok": False, "error": "The server was busy; this change will be sent again."}


def apply_ops(ops) -> list[dict]:
    if not isinstance(ops, list) or len(ops) > 200:
        raise StockError("Send between 1 and 200 changes at a time.")
    return [apply_op(op if isinstance(op, dict) else {}) for op in ops]


# ── sales and bills ────────────────────────────────────────────────────
def sale_dict(sale: Sale) -> dict:
    from flask import current_app

    base = current_app.config["APP_URL"].rstrip("/")
    return {
        "bill_no": sale.bill_no,
        "at": iso(sale.sold_at),
        "payment": sale.payment,
        "payment_label": PAYMENTS.get(sale.payment, sale.payment),
        "customer_phone": sale.customer_phone,
        "total_paise": sale.total_paise,
        "gst_paise": sale.gst_paise,
        "bill_url": f"{base}/bill/{sale.view_token}",
        "items": [
            {"code": i.code, "title": i.description, "size": i.size, "price_paise": i.price_paise, "gst_rate": i.gst_rate}
            for i in sale.items
        ],
    }


def shop_details() -> dict:
    return {
        "name": Settings.get("shop_name", "Rangoli Boutique"),
        "address": Settings.get("shop_address", ""),
        "gstin": Settings.get("shop_gstin", ""),
        "phone": Settings.get("shop_phone", ""),
    }


SHOP_FIELDS = {"name": 80, "address": 300, "gstin": 15, "phone": 20}


def save_shop_details(data: dict) -> dict:
    for field, limit in SHOP_FIELDS.items():
        if field in data:
            value = re.sub(r"[ \t]+", " ", str(data[field] or "")).strip()[:limit]
            if field == "gstin":
                value = value.upper()
                if value and not re.fullmatch(r"\d{2}[A-Z0-9]{13}", value):
                    raise StockError("A GSTIN has 15 letters and numbers, starting with the 2-digit state code.")
            Settings.set(f"shop_{field}", value)
    return shop_details()


# ── exhibitions ────────────────────────────────────────────────────────
def exhibition_dict(ex: Exhibition) -> dict:
    return {
        "id": ex.id,
        "name": ex.name,
        "location_id": ex.location_id,
        "start": ex.start_date.isoformat() if ex.start_date else None,
        "end": ex.end_date.isoformat() if ex.end_date else None,
        "stall_fee_paise": ex.stall_fee_paise,
        "status": ex.status,
    }


def create_exhibition(data: dict) -> dict:
    name = re.sub(r"\s+", " ", str(data.get("name") or "").strip())[:120]
    if not name:
        raise StockError("Give the exhibition a name.")
    start, end = parse_day(data.get("start")), parse_day(data.get("end"))
    if start and end and end < start:
        raise StockError("The last day is before the first day.")
    fee = rupees_to_paise(data.get("stall_fee_inr") or 0, "The stall fee", allow_zero=True)
    label = name
    if start:
        label = f"{name} · {start.strftime('%b %Y')}"
    suffix, base = 2, label
    while StockLocation.query.filter_by(name=label).first():
        label = f"{base} ({suffix})"
        suffix += 1
    loc = StockLocation(name=label[:80], kind="EXHIBITION", sort_order=1000)
    db.session.add(loc)
    db.session.flush()
    ex = Exhibition(name=name, start_date=start, end_date=end, stall_fee_paise=fee, location_id=loc.id)
    db.session.add(ex)
    db.session.commit()
    return exhibition_summary(ex)


def exhibition_summary(ex: Exhibition) -> dict:
    taken = (
        db.session.query(func.count(func.distinct(StockMove.piece_id)))
        .filter(StockMove.to_location_id == ex.location_id, StockMove.reason == "EXHIBITION_OUT")
        .scalar()
    )
    sold_count, sales, cost = (
        db.session.query(func.count(SaleItem.id), func.coalesce(func.sum(SaleItem.price_paise), 0), func.coalesce(func.sum(SaleItem.cost_paise), 0))
        .join(Sale, Sale.id == SaleItem.sale_id)
        .filter(Sale.exhibition_id == ex.id)
        .one()
    )
    out_pieces = (
        Piece.query.options(db.joinedload(Piece.product))
        .filter_by(location_id=ex.location_id, status="IN_STOCK")
        .order_by(Piece.code)
        .all()
    )
    missing = (
        Piece.query.filter_by(location_id=ex.location_id, status="MISSING").order_by(Piece.code).all()
    )
    return {
        **exhibition_dict(ex),
        "taken": taken or 0,
        "sold": sold_count,
        "still_out": len(out_pieces),
        "still_out_codes": [p.code for p in out_pieces],
        "missing_codes": [p.code for p in missing],
        "sales_paise": int(sales),
        "cost_paise": int(cost),
        "left_paise": int(sales) - int(cost) - ex.stall_fee_paise,
    }


def list_exhibitions() -> list[dict]:
    return [exhibition_summary(ex) for ex in Exhibition.query.order_by(Exhibition.id.desc()).limit(30)]


def close_exhibition(ex: Exhibition) -> dict:
    """Close a show. Pieces not scanned back in are marked missing."""
    if ex.status != "OPEN":
        raise StockError(f"{ex.name} is already closed.")
    now = utcnow()
    touched = set()
    for piece in Piece.query.filter_by(location_id=ex.location_id, status="IN_STOCK").all():
        _move(piece, piece.location_id, "MISSING", None, now)
        piece.status = "MISSING"
        touched.add(piece.product)
    ex.status = "CLOSED"
    ex.closed_at = now
    ex.location.active = False
    db.session.flush()
    for product in touched:
        refresh_product(product)
    db.session.commit()
    return exhibition_summary(ex)


# ── tags ───────────────────────────────────────────────────────────────
def label_dict(piece: Piece) -> dict:
    return {
        "code": piece.code,
        "title": piece.product.title,
        "size": piece.size,
        "price_paise": piece.price_paise,
    }


def create_print_job(codes) -> dict:
    pieces = _pieces_by_code(codes)
    missing = [code for code, piece in pieces.items() if piece is None]
    if missing:
        raise StockError("Not in the stock list: " + ", ".join(missing[:5]))
    if not pieces:
        raise StockError("Choose at least one tag to print.")
    if len(pieces) > 500:
        raise StockError("Print at most 500 tags at a time.")
    job = PrintJob(codes=list(pieces))
    db.session.add(job)
    db.session.commit()
    return print_job_dict(job)


def print_job_dict(job: PrintJob) -> dict:
    pieces = _pieces_by_code(job.codes)
    return {
        "id": job.id,
        "status": job.status,
        "created_at": iso(job.created_at),
        "labels": [label_dict(p) for p in pieces.values() if p is not None],
    }


def pending_print_jobs() -> list[dict]:
    Settings.set("printer_seen_at", utcnow().isoformat())
    jobs = PrintJob.query.filter_by(status="PENDING").order_by(PrintJob.id).limit(20).all()
    return [print_job_dict(job) for job in jobs]


def mark_tags_printed(pieces, at: datetime) -> int:
    """Note the tags as printed; a design with a photo then goes on the website.
    Doesn't commit."""
    pieces = list(pieces)
    products = set()
    for piece in pieces:
        piece.tag_printed_at = piece.tag_printed_at or at
        products.add(piece.product)
    db.session.flush()
    for product in products:
        publish_if_ready(product)
        refresh_product(product)
    return len(pieces)


def finish_print_job(job: PrintJob) -> dict:
    if job.status == "PRINTED":
        return print_job_dict(job)
    now = utcnow()
    job.status = "PRINTED"
    job.printed_at = now
    mark_tags_printed([p for p in _pieces_by_code(job.codes).values() if p is not None], now)
    db.session.commit()
    return print_job_dict(job)


def printer_status() -> dict:
    seen = Settings.get("printer_seen_at")
    seen_at = aware(datetime.fromisoformat(seen)) if seen else None
    ready = bool(seen_at and (utcnow() - seen_at).total_seconds() < PRINTER_FRESH_SECONDS)
    waiting = PrintJob.query.filter_by(status="PENDING").count()
    return {"ready": ready, "seen_at": iso(seen_at), "waiting_jobs": waiting}


# ── home screen ────────────────────────────────────────────────────────
WORKER_ATTENTION = {"tags", "photo"}  # Stock in jobs; the rest is for Master


def home_stats(owner: bool = True) -> dict:
    """Today's figures. Workers (owner=False) get sales and their Stock in
    jobs; cost, margin and the stock checks are only for the owner."""
    now = utcnow()
    today = now.astimezone(IST).date()
    day_start = datetime(today.year, today.month, today.day, tzinfo=IST).astimezone(timezone.utc)

    sales = (
        Sale.query.options(db.selectinload(Sale.items))
        .filter(Sale.sold_at >= day_start)
        .order_by(Sale.sold_at.desc())
        .all()
    )
    sold_items = [
        {
            "code": item.code,
            "title": item.description,
            "price_paise": item.price_paise,
            "payment_label": PAYMENTS.get(sale.payment, sale.payment),
            "bill_no": sale.bill_no,
        }
        for sale in sales
        for item in sale.items
    ]
    in_stock, stock_cost = (
        db.session.query(func.count(Piece.id), func.coalesce(func.sum(Piece.cost_paise), 0))
        .filter(Piece.status == "IN_STOCK")
        .one()
    )

    attention = []
    for ex in Exhibition.query.filter_by(status="OPEN").all():
        out = Piece.query.filter_by(location_id=ex.location_id, status="IN_STOCK").count()
        if out:
            attention.append({
                "kind": "exhibition", "exhibition_id": ex.id,
                "title": f"{out} piece{'s' if out != 1 else ''} still at {ex.name}",
                "detail": "Scan them back in after the show.",
            })
    missing = Piece.query.filter_by(status="MISSING").order_by(Piece.updated_at.desc()).all()
    if missing:
        codes = ", ".join(p.code for p in missing[:4]) + (" …" if len(missing) > 4 else "")
        attention.append({
            "kind": "missing",
            "title": f"{len(missing)} piece{'s' if len(missing) != 1 else ''} missing",
            "detail": f"{codes}. Scanning one anywhere puts it back in stock.",
            "codes": [p.code for p in missing[:50]],
        })
    untagged = (
        Piece.query.filter(Piece.status == "IN_STOCK", Piece.tag_printed_at.is_(None)).count()
    )
    if untagged:
        attention.append({
            "kind": "tags",
            "title": f"{untagged} piece{'s' if untagged != 1 else ''} without a printed tag",
            "detail": "Print them in Stock in.",
        })
    no_photo = (
        Product.query.filter(Product.status == "DRAFT", Product.pieces.any(Piece.status == "IN_STOCK"))
        .filter(~Product.images.any(db.and_(Image.type == "ORIGINAL", Image.status == "READY")))
        .order_by(Product.id)
        .all()
    )
    if no_photo:
        attention.append({
            "kind": "photo",
            "title": f"{len(no_photo)} design{'s need' if len(no_photo) != 1 else ' needs'} a photo for the website",
            "detail": ", ".join(p.dress_id for p in no_photo[:5]) + (" …" if len(no_photo) > 5 else ""),
            "products": [{"dress_id": p.dress_id, "title": p.title} for p in no_photo[:30]],
        })
    old = (
        Piece.query.filter(Piece.status == "IN_STOCK", Piece.received_at < now - timedelta(days=UNSOLD_DAYS)).count()
    )
    if old:
        attention.append({
            "kind": "old",
            "title": f"{old} piece{'s' if old != 1 else ''} unsold for {UNSOLD_DAYS}+ days",
            "detail": "Good candidates for the next exhibition or a discount.",
        })

    stats = {
        "today": today.isoformat(),
        "sold_today_paise": sum(s.total_paise for s in sales),
        "sold_today_pieces": len(sold_items),
        "bills_today": len(sales),
        "sold_today": sold_items[:30],
        "in_stock": in_stock,
        "attention": attention if owner else [a for a in attention if a["kind"] in WORKER_ATTENTION],
        "printer": printer_status(),
    }
    if owner:
        stats["stock_cost_paise"] = int(stock_cost)
        stats["margin_today_paise"] = sum(i.taxable_paise - (i.cost_paise or 0) for s in sales for i in s.items)
    return stats
