"""Changes the owner makes on the shop laptop after the fact.

A piece: its name, size, prices, supplier, the day it came in, where it is,
whether it is missing, a fresh tag, and whether its design is on the website.
A piece added by mistake (never sold) can be removed. A piece that went back
to its supplier can't be moved, found, removed or given another supplier.

A saved sale: the customer's name and number, how they paid, where it was
sold, the price of each piece, a piece taken off or added. A whole sale can be
cancelled: it keeps its bill number, is marked cancelled, its pieces go back
into stock and it no longer counts anywhere.

Every change is written down (StockEdit) in plain words, so the laptop can show
what was changed and when.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import func, or_

from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.stock import (
    Exhibition,
    Piece,
    Sale,
    SaleItem,
    StockEdit,
    StockLocation,
    StockMove,
    SupplierBill,
    SupplierReturn,
    SupplierReturnItem,
)
from app.services.labels import format_inr
from app.services.stock_reports import format_phone
from app.services.stock_service import (
    EARLIEST_OP,
    IST,
    MAX_PRICE_PAISE,
    PAYMENTS,
    SALE_PAYMENTS,
    StockError,
    _audit,
    _has_photo,
    _location,
    _move,
    _pieces_by_code,
    _returned_note,
    _sellable,
    _sell,
    _supplier,
    clean_name,
    clean_phone,
    default_location,
    gst_rate_for,
    ist_day,
    iso,
    parse_day,
    refresh_product,
    rupees_to_paise,
    split_gst,
    supplier_names,
    utcnow,
)

STATUS_NAMES = {"IN_STOCK": "In stock", "SOLD": "Sold", "MISSING": "Missing", "RETURNED": "Returned to the supplier"}
WEBSITE_NAMES = {
    "PUBLISHED": "On the website",
    "SOLD_OUT": "On the website, marked sold out",
    "HIDDEN": "Taken off the website",
    "DRAFT": "Not on the website yet",
}
HISTORY_LIMIT = 40
SALES_LIMIT = 60


def _rs(paise: int) -> str:
    return format_inr(paise)


def _record(kind: str, changes: list[str], code: str = "", piece_id=None, sale_id=None) -> None:
    # Callers only record a change that happened, so `changes` is never empty.
    db.session.add(StockEdit(kind=kind, code=code, piece_id=piece_id, sale_id=sale_id, changes=changes))


def _history(*conditions) -> list[dict]:
    rows = StockEdit.query.filter(or_(*conditions)).order_by(StockEdit.at.desc(), StockEdit.id.desc()).limit(HISTORY_LIMIT)
    return [{"at": iso(row.at), "kind": row.kind, "changes": list(row.changes or [])} for row in rows]


def _piece(code) -> Piece:
    code = str(code or "").strip().upper()
    piece = (
        Piece.query.options(db.joinedload(Piece.product), db.joinedload(Piece.location),
                            db.joinedload(Piece.bill).joinedload(SupplierBill.supplier))
        .filter_by(code=code).first() if code else None
    )  # what a piece's page and edits read, in one query
    if piece is None:
        raise StockError(f"{code or 'That piece'} is not in the stock list.")
    return piece


def _design(dress_id) -> Product:
    dress_id = str(dress_id or "").strip().upper()
    product = Product.query.filter_by(dress_id=dress_id).first() if dress_id else None
    if product is None:
        raise StockError(f"No design called {dress_id or 'that'}.")
    return product


def _places() -> list[dict]:
    """Racks and rooms, then exhibitions still open: where a piece can be put."""
    rows = StockLocation.query.filter(StockLocation.active.is_(True)).order_by(StockLocation.sort_order, StockLocation.name)
    out = []
    for loc in rows:
        if loc.kind == "EXHIBITION":
            ex = Exhibition.query.filter_by(location_id=loc.id).first()
            if ex and ex.status != "OPEN":
                continue
        out.append({"id": loc.id, "name": loc.name, "kind": loc.kind})
    return out


# ── the website ───────────────────────────────────────────────────────
def website_dict(product: Product) -> dict:
    from flask import current_app

    base = current_app.config["APP_URL"].rstrip("/")
    photo = (
        product.images.filter_by(type="ORIGINAL", status="READY").filter(Image.image_data.isnot(None))
        .order_by(Image.version.desc()).first()
    )
    in_stock = product.pieces.filter(Piece.status == "IN_STOCK").count()
    showing = product.status in ("PUBLISHED", "SOLD_OUT")
    return {
        "status": product.status,
        "label": WEBSITE_NAMES.get(product.status, product.status),
        "on": showing,
        "page_url": f"{base}/d/{product.dress_id}" if showing else None,
        "photo_url": f"/team/api/products/{product.dress_id}/photo?v={photo.version}" if photo else None,
        "has_photo": photo is not None,
        "in_stock": in_stock,
        "description": product.description or "",
    }


def set_on_website(dress_id, on: bool) -> dict:
    """Put a design on the website, or take it off. Going on needs a photo;
    a design with nothing in stock shows as sold out."""
    product = _design(dress_id)
    old = product.status
    if on:
        if not _has_photo(product):
            raise StockError(f"{product.dress_id} has no photo yet. Add a photo first, then put it on the website.")
        if old in ("PUBLISHED", "SOLD_OUT"):
            return {"dress_id": product.dress_id, "website": website_dict(product), "note": "It is already on the website."}
        product.status = "PUBLISHED"
        db.session.flush()
        refresh_product(product)  # nothing in stock → sold out
        _audit("UNHIDE" if old == "HIDDEN" else "PUBLISH", product, old_status=old, new_status=product.status)
        change = "Put on the website" + (" (marked sold out: none in stock)" if product.status == "SOLD_OUT" else "")
    else:
        if old not in ("PUBLISHED", "SOLD_OUT"):
            return {"dress_id": product.dress_id, "website": website_dict(product), "note": "It is not on the website."}
        product.status = "HIDDEN"
        _audit("HIDE", product, old_status=old, new_status="HIDDEN")
        change = "Taken off the website"
    product.updated_at = utcnow()
    _record("DESIGN", [change], code=product.dress_id)
    db.session.commit()
    return {"dress_id": product.dress_id, "website": website_dict(product)}


# ── one piece ─────────────────────────────────────────────────────────
def _why_not_remove(piece: Piece) -> str:
    """Empty if the piece can be removed, otherwise what stops it. A bill
    that was cancelled doesn't count: it keeps its lines without the piece."""
    if piece.status == "SOLD":
        sale = db.session.get(Sale, piece.sale_id) if piece.sale_id else None
        on = f"bill {sale.bill_no}" if sale else "a bill"
        return f"{piece.code} is sold on {on}, so it can't be removed. Take it off the bill, or cancel the bill, first."
    if piece.status == "RETURNED":
        return _returned_note(piece)[:-1] + ", so it can't be removed."
    kept = (
        db.session.query(Sale.bill_no)
        .join(SaleItem, SaleItem.sale_id == Sale.id)
        .filter(SaleItem.piece_id == piece.id, Sale.cancelled_at.is_(None))
        .order_by(Sale.id)
        .first()
    )
    if kept:
        return f"{piece.code} has been on bill {kept[0]}, so it can't be removed. Mark it missing instead."
    return ""


def _live_return(piece: Piece) -> SupplierReturn | None:
    """The return a piece went back to its supplier on (not one undone)."""
    return (
        SupplierReturn.query.join(SupplierReturnItem, SupplierReturnItem.return_id == SupplierReturn.id)
        .filter(SupplierReturnItem.piece_id == piece.id, SupplierReturn.cancelled_at.is_(None))
        .order_by(SupplierReturn.id.desc())
        .first()
    )


def piece_detail(code) -> dict:
    piece = _piece(code)
    product = piece.product
    bill = piece.bill
    sale = db.session.get(Sale, piece.sale_id) if piece.sale_id else None
    back = _live_return(piece) if piece.status == "RETURNED" else None
    why_not_remove = _why_not_remove(piece)
    same_bill = Piece.query.filter_by(bill_id=bill.id).count() if bill else 0
    return {
        "code": piece.code,
        "dress_id": product.dress_id,
        "title": product.title,
        "size": piece.size,
        "price_paise": piece.price_paise,
        "cost_paise": piece.cost_paise,
        "status": piece.status,
        "status_label": STATUS_NAMES.get(piece.status, piece.status),
        "location_id": piece.location_id if piece.status != "SOLD" else None,
        "place": piece.location.name if piece.location and piece.status != "SOLD" else "",
        "supplier": bill.supplier.name if bill and bill.supplier else "",
        "supplier_bill": {"bill_no": bill.bill_no, "date": bill.bill_date.isoformat() if bill.bill_date else None,
                          "pieces": same_bill} if bill else None,
        "received": ist_day(piece.received_at).isoformat() if piece.received_at else None,
        "sold": ist_day(piece.sold_at).isoformat() if piece.sold_at else None,
        "sale": {"id": sale.id, "bill_no": sale.bill_no} if sale else None,
        "supplier_return": {
            "id": back.id, "return_no": back.return_no, "at": iso(back.returned_at), "supplier": back.supplier.name,
        } if back else None,
        "tag_printed": piece.tag_printed_at is not None,
        "can_remove": not why_not_remove,
        "why_not_remove": why_not_remove,
        "design_pieces": product.pieces.count(),
        "website": website_dict(product),
        "history": _history(StockEdit.code == piece.code, StockEdit.code == product.dress_id),
        "places": _places(),
        "suppliers": supplier_names(200),
    }


def _received_at(day_text, piece: Piece) -> datetime:
    day = parse_day(day_text)  # day_text is never empty: edit_piece skips an empty day
    today = ist_day(utcnow())
    if day > today:
        raise StockError("The day it came in can't be in the future.")
    if day < EARLIEST_OP.date():
        raise StockError("The day it came in is too far back.")
    if piece.bill and piece.bill.bill_date and day < piece.bill.bill_date:
        raise StockError("It can't have come in before the date on the supplier's bill.")
    if piece.sold_at and day > ist_day(piece.sold_at):
        raise StockError("It can't have come in after the day it was sold.")
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=IST).astimezone(timezone.utc)
    return min(noon, utcnow())


def edit_piece(code, data: dict) -> dict:
    """Change anything about a piece. Only the fields sent are changed."""
    if not isinstance(data, dict):
        raise StockError("The changes could not be read.")
    piece = _piece(code)
    product = piece.product
    now = utcnow()
    changes: list[str] = []  # about this piece
    design: list[str] = []  # about the design: every piece of it

    if "title" in data:
        title = re.sub(r"\s+", " ", str(data.get("title") or "").strip())[:255]
        if not title:
            raise StockError("Add the name.")
        if title != product.title:
            design.append(f"Name: {product.title} → {title}")
            product.title = title
            # every piece of the design changes name on the phones too
            Piece.query.filter(Piece.product_id == product.id).update({Piece.updated_at: now}, synchronize_session=False)

    if "description" in data:
        words = str(data.get("description") or "").strip()[:2000]
        if words != (product.description or ""):
            design.append("Words on the website changed")
            product.description = words

    if "size" in data:
        size = re.sub(r"\s+", " ", str(data.get("size") or "").strip()).upper()[:20]
        if size != piece.size:
            changes.append(f"Size: {piece.size or 'none'} → {size or 'none'}")
            piece.size = size

    if "price_inr" in data:
        price = rupees_to_paise(data.get("price_inr"), "The selling price")  # ₹1 to ₹10,00,000
        if price != piece.price_paise:
            changes.append(f"Selling price: {_rs(piece.price_paise)} → {_rs(price)}")
            piece.price_paise = price

    if "cost_inr" in data:
        cost = rupees_to_paise(data.get("cost_inr"), "The cost", allow_zero=True)  # at most ₹10,00,000
        if cost != piece.cost_paise:
            changes.append(f"Cost: {_rs(piece.cost_paise)} → {_rs(cost)}")
            piece.cost_paise = cost
            # bills already made with this piece keep the profit right
            for item in SaleItem.query.filter_by(piece_id=piece.id):
                item.cost_paise = -cost if item.price_paise < 0 else cost
            # and so do returns to the supplier
            for line in SupplierReturnItem.query.filter_by(piece_id=piece.id):
                line.supplier_return.total_cost_paise += cost - line.cost_paise
                line.cost_paise = cost

    if "supplier" in data:
        name = str(data.get("supplier") or "")
        if not piece.bill:
            raise StockError("This piece has no supplier's bill to change.")
        supplier = _supplier(name)
        old = piece.bill.supplier
        if old is None or supplier.id != old.id:
            gone = (
                db.session.query(SupplierReturn.return_no)
                .join(SupplierReturnItem, SupplierReturnItem.return_id == SupplierReturn.id)
                .join(Piece, Piece.id == SupplierReturnItem.piece_id)
                .filter(Piece.bill_id == piece.bill_id, SupplierReturn.cancelled_at.is_(None))
                .first()
            )
            if gone:
                raise StockError(
                    f"Pieces of this supplier bill went back to {old.name} on return {gone[0]}, so its supplier can't change."
                )
            others = Piece.query.filter_by(bill_id=piece.bill_id).count()
            what = f"Supplier: {old.name if old else 'none'} → {supplier.name}"
            changes.append(what + (f" (all {others} pieces on that bill)" if others > 1 else ""))
            piece.bill.supplier_id = supplier.id
            Piece.query.filter(Piece.bill_id == piece.bill_id).update({Piece.updated_at: now}, synchronize_session=False)

    if data.get("received_on"):
        received = _received_at(data["received_on"], piece)
        if not piece.received_at or ist_day(received) != ist_day(piece.received_at):
            before = ist_day(piece.received_at).strftime("%-d %b %Y") if piece.received_at else "not set"
            changes.append(f"Came in: {before} → {ist_day(received).strftime('%-d %b %Y')}")
            piece.received_at = received

    status = str(data.get("status") or "").upper()
    if status and status != piece.status:
        if piece.status == "RETURNED":
            raise StockError(_returned_note(piece))
        if piece.status == "SOLD" or status not in ("IN_STOCK", "MISSING"):
            raise StockError(
                f"{piece.code} is sold. Fix its sale in Sales instead." if piece.status == "SOLD"
                else "Choose In stock or Missing."
            )
        _move(piece, piece.location_id, "MISSING" if status == "MISSING" else "FOUND", None, now)
        changes.append(f"{STATUS_NAMES[piece.status]} → {STATUS_NAMES[status]}")
        piece.status = status

    if data.get("location_id"):
        if piece.status == "SOLD":
            raise StockError(f"{piece.code} is sold, so it isn't on a rack.")
        if piece.status == "RETURNED":
            raise StockError(_returned_note(piece)[:-1] + ", so it isn't on a rack.")
        target = _location(data["location_id"])
        if target.id != piece.location_id:
            source = piece.location
            if target.kind == "EXHIBITION":
                reason = "EXHIBITION_OUT"
            elif source is not None and source.kind == "EXHIBITION":
                reason = "EXHIBITION_IN"
            else:
                reason = "MOVED"
            _move(piece, target.id, reason, None, now)
            changes.append(f"Place: {source.name if source else 'none'} → {target.name}")
            piece.location_id = target.id

    if data.get("reprint_tag") and piece.tag_printed_at is not None:
        piece.tag_printed_at = None
        changes.append("New tag asked for (it shows in Print tags on the phone)")

    if not changes and not design:
        return {**piece_detail(piece.code), "note": "Nothing was changed."}
    if changes:
        piece.updated_at = now
        _record("PIECE", changes, code=piece.code, piece_id=piece.id)
    if design:
        product.updated_at = now
        _record("DESIGN", design, code=product.dress_id)
    db.session.flush()
    _website_price(product)
    refresh_product(product)
    db.session.commit()
    return piece_detail(piece.code)


def _website_price(product: Product, pieces: list[Piece] | None = None) -> None:
    """The website shows the lowest price of the design's pieces still in stock."""
    if pieces is not None:
        lowest = min((p.price_paise for p in pieces if p.status == "IN_STOCK"), default=None)
    else:
        lowest = (
            db.session.query(func.min(Piece.price_paise))
            .filter(Piece.product_id == product.id, Piece.status == "IN_STOCK").scalar()
        )
    if lowest and lowest != product.price_inr:
        product.price_inr = lowest


def remove_piece(code) -> dict:
    """A piece added by mistake goes, if it was never sold (a bill that was
    cancelled doesn't count). Its supplier bill always stays, with the
    photo of the bill, even when this was the bill's last piece."""
    piece = _piece(code)
    why = _why_not_remove(piece)
    if why:
        raise StockError(why)
    product, code, bill = piece.product, piece.code, piece.bill
    changes = [f"Removed {piece.code} ({product.title}{', size ' + piece.size if piece.size else ''}, {format_inr(piece.price_paise)})"]
    if bill is not None and Piece.query.filter(Piece.bill_id == bill.id, Piece.id != piece.id).count() == 0:
        supplier = bill.supplier.name if bill.supplier else ""
        changes.append(
            f"Supplier bill {bill.bill_no or 'without a number'}{' from ' + supplier if supplier else ''} "
            "has no pieces left; the bill is kept"
        )
    StockMove.query.filter_by(piece_id=piece.id).delete(synchronize_session=False)
    # a cancelled bill keeps its lines (code, name, size, price) without the piece,
    # and so does an undone return to the supplier
    SaleItem.query.filter_by(piece_id=piece.id).update({"piece_id": None}, synchronize_session=False)
    SupplierReturnItem.query.filter_by(piece_id=piece.id).update({"piece_id": None}, synchronize_session=False)
    db.session.add(StockEdit(kind="PIECE_REMOVED", code=piece.code, piece_id=piece.id, changes=changes))
    db.session.delete(piece)
    db.session.flush()
    left = product.pieces.all()  # one query for the price, sizes and Sold below
    if not left and product.status in ("PUBLISHED", "SOLD_OUT"):
        product.status = "HIDDEN"  # nothing of it left to sell
        _audit("HIDE", product, reason="its only piece was removed")
    else:
        _website_price(product, left)
        refresh_product(product, left)
    dress_id = product.dress_id  # read before the commit, which would make it ask again
    db.session.commit()
    return {"removed": code, "dress_id": dress_id}


def removed_since(cutoff: datetime) -> list[str]:
    rows = db.session.query(StockEdit.code).filter(StockEdit.kind == "PIECE_REMOVED", StockEdit.at >= cutoff)
    return sorted({row[0] for row in rows if row[0]})


# ── sales ─────────────────────────────────────────────────────────────
def _sale(sale_id) -> Sale:
    try:
        number = int(sale_id)
    except (TypeError, ValueError, OverflowError):
        number = 0
    sale = db.session.get(Sale, number) if 0 < number < 2**31 else None
    if sale is None:
        raise StockError("That bill was not found.")
    return sale


def _place_name(sale: Sale) -> str:
    return sale.location.name if sale.location_id and sale.location else "Home"


def sale_row(sale: Sale) -> dict:
    taken = [i for i in sale.items if i.price_paise > 0]
    return {
        "id": sale.id,
        "bill_no": sale.bill_no,
        "at": iso(sale.sold_at),
        "customer_name": sale.customer_name,
        "customer_phone": sale.customer_phone,
        "phone_label": format_phone(sale.customer_phone) if sale.customer_phone else "",
        "total_paise": sale.total_paise,
        "payment_label": PAYMENTS.get(sale.payment, sale.payment),
        "pieces": len(taken),
        "codes": [i.code for i in sale.items],
        "place": _place_name(sale),
        "exchange_of": sale.exchange_of.bill_no if sale.exchange_of_id else None,
        "cancelled": sale.cancelled_at is not None,
    }


def sales_list(q: str = "") -> dict:
    """Bills newest first; search by bill number, tag code, name or number."""
    q = " ".join(str(q or "").split())[:80]
    query = Sale.query.options(db.selectinload(Sale.items))
    if q:
        upper = q.upper()
        digits = re.sub(r"\D", "", q)
        conditions = [
            Sale.bill_no == upper,
            Sale.id.in_(db.session.query(SaleItem.sale_id).filter(SaleItem.code == upper)),
            Sale.customer_name.icontains(q, autoescape=True),
        ]
        if "/" in q:
            conditions.append(Sale.bill_no.endswith(upper, autoescape=True))
        elif digits and digits == q.replace(" ", "") and len(digits) <= 5:
            conditions.append(Sale.bill_no.endswith(f"/{int(digits):04d}"))
        if len(digits) >= 7:
            conditions.append(Sale.customer_phone.endswith(digits[-10:], autoescape=True))
        query = query.filter(or_(*conditions))
    rows = query.order_by(Sale.sold_at.desc(), Sale.id.desc()).limit(SALES_LIMIT).all()
    return {"sales": [sale_row(s) for s in rows], "limit": SALES_LIMIT}


def _sale_places(sale: Sale) -> list[dict]:
    """Where a sale can have been made: Home (the shop), or any exhibition
    (the latest 40, and always the one this sale was made at)."""
    shows = list(Exhibition.query.order_by(Exhibition.start_date.desc().nullslast(), Exhibition.id.desc()).limit(40))
    own = db.session.get(Exhibition, sale.exhibition_id) if sale.exhibition_id else None
    if own is not None and own not in shows:
        shows.append(own)
    return [{"id": "", "name": "Home"}] + [{"id": ex.location_id, "name": ex.name} for ex in shows]


def _sale_location_id(sale: Sale):
    """The exhibition's place, or None for Home (a rack in the shop is Home too)."""
    return sale.location_id if sale.exhibition_id else None


def sale_detail(sale_id) -> dict:
    from flask import current_app

    sale = _sale(sale_id)
    base = current_app.config["APP_URL"].rstrip("/")
    exchange = sale.exchange_of_id is not None
    lines = []
    for item in sale.items:
        back = item.returned_by.sale if item.returned_by is not None else None
        lines.append({
            "code": item.code,
            "title": item.description,
            "size": item.size,
            "price_paise": item.price_paise,
            "cost_paise": item.cost_paise,
            "returned": item.returned_item_id is not None,
            "exchanged": {"bill_no": back.bill_no, "id": back.id} if back else None,
            "locked": exchange or back is not None,
        })
    exchanged_later = [line["code"] for line in lines if line["exchanged"]]
    later = [s for s in Sale.query.filter_by(exchange_of_id=sale.id).order_by(Sale.id)]
    return {
        **sale_row(sale),
        "payment": sale.payment,
        "location_id": _sale_location_id(sale) or "",
        "cancelled_at": iso(sale.cancelled_at),
        "bill_url": f"{base}/bill/{sale.view_token}",
        "items": lines,
        "cost_paise": sum(line["cost_paise"] for line in lines),
        "exchanges": [{"id": s.id, "bill_no": s.bill_no} for s in later],
        "can_cancel": sale.cancelled_at is None and not exchange and not exchanged_later,
        "why_not_cancel": (
            "This bill is already cancelled." if sale.cancelled_at else
            "An exchange can't be cancelled. You can still change the name and number." if exchange else
            f"{', '.join(exchanged_later)} on this bill was exchanged later, so it can't be cancelled." if exchanged_later else ""
        ),
        "places": _sale_places(sale),
        "payments": [{"id": p, "name": PAYMENTS[p]} for p in SALE_PAYMENTS],
        "history": _history(StockEdit.sale_id == sale.id),
    }


def _back_on_shelf(piece: Piece, reason: str, ref: str, now: datetime) -> str:
    """A piece goes back in stock where it was before a move (a sale, or a
    return to the supplier), as if the move never happened: the move is
    taken away. The shop's first rack if that place is gone or its
    exhibition has closed."""
    gone = (
        StockMove.query.filter_by(piece_id=piece.id, reason=reason, client_ref=ref)
        .order_by(StockMove.id.desc()).first()
    )
    shelf = None
    if gone is not None:
        if gone.from_location_id:
            loc = db.session.get(StockLocation, gone.from_location_id)
            ex = Exhibition.query.filter_by(location_id=loc.id).first() if loc and loc.kind == "EXHIBITION" else None
            if loc and loc.active and (ex is None or ex.status == "OPEN"):
                shelf = loc
        db.session.delete(gone)
    if shelf is None:
        shelf = default_location()
        _move(piece, shelf.id, "MOVED", None, now)
    piece.status = "IN_STOCK"
    piece.location_id = shelf.id
    piece.updated_at = now
    return shelf.name


def _back_in_stock(piece: Piece, sale: Sale, now: datetime) -> str:
    """A piece taken off a bill goes back where it was before the sale, as if
    the sale never happened: the sale's "SOLD" move is taken away."""
    shelf = _back_on_shelf(piece, "SOLD", sale.client_ref, now)
    piece.sold_at = None
    piece.sale_id = None
    return shelf


def _totals(sale: Sale) -> None:
    db.session.flush()
    db.session.expire(sale, ["items"])
    sale.total_paise = sum(i.price_paise for i in sale.items)
    sale.taxable_paise = sum(i.taxable_paise for i in sale.items)
    sale.gst_paise = sum(i.gst_paise for i in sale.items)


def fix_sale(sale_id, data: dict) -> dict:
    """Change a saved sale. Only the fields sent are changed."""
    if not isinstance(data, dict):
        raise StockError("The changes could not be read.")
    sale = _sale(sale_id)
    if sale.cancelled_at is not None:
        raise StockError(f"Bill {sale.bill_no} is cancelled, so it can't be changed.")
    exchange = sale.exchange_of_id is not None
    now = utcnow()
    changes: list[str] = []
    touched: set[Product] = set()

    if "customer_name" in data:
        name = clean_name(data.get("customer_name"))
        if name != sale.customer_name:
            changes.append(f"Customer's name: {sale.customer_name or 'none'} → {name or 'none'}")
            sale.customer_name = name
    if "customer_phone" in data:
        phone = clean_phone(data.get("customer_phone") or "")
        if phone != sale.customer_phone:
            changes.append(f"Phone number: {sale.customer_phone or 'none'} → {phone or 'none'}")
            sale.customer_phone = phone

    # What would actually change, so a save that sends unchanged values along
    # with a new name is not refused on an exchange bill.
    lines = {item.code: item for item in sale.items if item.price_paise > 0}
    prices = data.get("prices") or {}
    if not isinstance(prices, dict):
        raise StockError("The prices could not be read.")
    new_prices: dict[str, int] = {}
    for code, value in prices.items():
        code = str(code).strip().upper()
        item = lines.get(code)
        if item is None:
            raise StockError(f"{code} is not on bill {sale.bill_no}.")
        price = rupees_to_paise(value, f"{code}: the price")
        if not 100 <= price <= MAX_PRICE_PAISE:
            raise StockError(f"{code}: the price must be between ₹1 and ₹10,00,000.")
        if price != item.price_paise:
            new_prices[code] = price
    payment = str(data.get("payment") or "").upper()
    new_payment = payment if payment and payment != sale.payment else ""
    new_place = "location_id" in data and str(data.get("location_id") or "") != str(_sale_location_id(sale) or "")
    if exchange and (new_payment or new_place or new_prices or data.get("remove") or data.get("add")):
        raise StockError("On an exchange bill only the customer's name and number can be changed.")

    if new_payment:
        if new_payment not in SALE_PAYMENTS:
            raise StockError("Choose how the customer paid.")
        changes.append(f"Paid by: {PAYMENTS[sale.payment]} → {PAYMENTS[new_payment]}")
        sale.payment = new_payment

    if new_place:
        raw = data.get("location_id")
        if raw in ("", None, 0, "0"):
            location, show = None, None
        else:
            location = _location(raw, allow_closed_exhibition=True)
            show = Exhibition.query.filter_by(location_id=location.id).first() if location.kind == "EXHIBITION" else None
            if show is None:
                location = None  # a rack in the shop: sold at Home
        new_id = location.id if location else None
        if new_id != _sale_location_id(sale):
            changes.append(f"Sold at: {_place_name(sale)} → {location.name if location else 'Home'}")
            sale.location_id = new_id
            sale.exhibition_id = show.id if show else None

    for code, price in new_prices.items():
        item = lines[code]
        if item.returned_by is not None:
            raise StockError(f"{code} was exchanged later, so its price can't change.")
        changes.append(f"Price of {code}: {_rs(item.price_paise)} → {_rs(price)}")
        rate = gst_rate_for(price)
        item.price_paise = price
        item.gst_rate = rate
        item.taxable_paise, item.gst_paise = split_gst(price, rate)

    remove = data.get("remove") or []
    if not isinstance(remove, list):
        raise StockError("The pieces to take off could not be read.")
    for code in remove:
        code = str(code or "").strip().upper()
        item = lines.pop(code, None)
        if item is None:
            raise StockError(f"{code} is not on bill {sale.bill_no}.")
        if item.returned_by is not None:
            raise StockError(f"{code} was exchanged later, so it can't be taken off.")
        piece = db.session.get(Piece, item.piece_id)
        if piece is None or piece.status != "SOLD" or piece.sale_id != sale.id:
            # Only a change saved meanwhile gets here (the bill cancelled, or the
            # piece taken off in another tab): change nothing.
            raise StockError(f"{code} is not sold on bill {sale.bill_no} any more.")
        shelf = _back_in_stock(piece, sale, now)
        touched.add(piece.product)
        changes.append(f"Took off {code} ({_rs(item.price_paise)}); it is back in stock at {shelf}")
        db.session.delete(item)

    add = data.get("add") or []
    if not isinstance(add, list):
        raise StockError("The pieces to add could not be read.")
    if add:
        # a piece already on the bill is left alone, not refused as "already sold"
        codes = [c for c in dict.fromkeys(str(c or "").strip().upper() for c in add) if c and c not in lines]
        found = _pieces_by_code(codes, lock=True)
        problems: list[str] = []
        chosen = _sellable(found, list(found), problems)
        if problems:
            raise StockError(" ".join(problems))
        for piece in chosen:
            was_missing = piece.status == "MISSING"
            _sell(sale, piece, None, sale.client_ref, sale.sold_at, problems)
            touched.add(piece.product)
            changes.append(f"Added {piece.code} ({_rs(piece.price_paise)})" + ("; it had been marked missing" if was_missing else ""))
            lines[piece.code] = True

    if not lines:
        raise StockError("A bill needs at least one piece. To undo the whole sale, cancel the bill instead.")
    if not changes:
        return {**sale_detail(sale.id), "note": "Nothing was changed."}
    _totals(sale)
    for product in touched:
        refresh_product(product)
    _record("SALE", changes, code=sale.bill_no, sale_id=sale.id)
    db.session.commit()
    return sale_detail(sale.id)


def cancel_sale(sale_id) -> dict:
    """The sale never happened: its pieces go back into stock and it counts
    nowhere. The bill keeps its number, marked cancelled."""
    sale = _sale(sale_id)
    detail = sale_detail(sale.id)
    if not detail["can_cancel"]:
        raise StockError(detail["why_not_cancel"])
    now = utcnow()
    changes = [f"Cancelled bill {sale.bill_no} ({_rs(sale.total_paise)})"]
    touched = set()
    for item in sale.items:
        piece = db.session.get(Piece, item.piece_id)
        if piece is None or piece.status != "SOLD" or piece.sale_id != sale.id:
            # Only a change saved meanwhile gets here (the bill cancelled, or a
            # piece of it taken off or exchanged): cancel nothing.
            raise StockError(f"{item.code} is not sold on bill {sale.bill_no} any more.")
        shelf = _back_in_stock(piece, sale, now)
        touched.add(piece.product)
        changes.append(f"{item.code} is back in stock at {shelf}")
    sale.cancelled_at = now
    db.session.flush()
    for product in touched:
        refresh_product(product)
    _record("SALE_CANCELLED", changes, code=sale.bill_no, sale_id=sale.id)
    db.session.commit()
    return sale_detail(sale.id)

