"""Goods going back to a supplier: the Return tab of Purchase on the phone.

The shop scans the pieces going back. Only pieces still in stock can go
(not sold, not gone back already), all from one supplier: the supplier on each
piece's bill, or for a piece with no bill the one picked from the shop's list.
The return gets a number like a sale bill (RT/26-27/0001); its pieces get the
status RETURNED, leave their rack or exhibition, and the website's stock and
price follow, as when a piece is removed.

A return made by mistake can be undone on the day it was made, like a
cancelled sale: it keeps its number, is marked cancelled and counts nowhere,
and its pieces go back where they were.

A return needs the internet: the phone's stock list has no costs or
suppliers, so each piece is looked up here as it is scanned. A `ref` sent with
the return makes a resend after a lost reply harmless.
"""
from __future__ import annotations

from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.product import Product
from app.models.stock import Piece, Supplier, SupplierReturn, SupplierReturnItem
from app.services.stock_edits import _back_on_shelf, _website_price
from app.services.stock_service import (
    REF_PATTERN,
    StockError,
    _codes,
    _move,
    _pieces_by_code,
    _returned_note,
    _sold_note,
    find_supplier,
    financial_year,
    ist_day,
    iso,
    next_number,
    refresh_product,
    utcnow,
)

RETURN_PREFIX = "RT"
RETURN_NO_LOCK = 7265002  # names the Postgres lock for taking a return number
RETURNS_LIMIT = 20
MAX_RETURN_PIECES = 200
NOTE_LENGTH = 200


def next_return_no(day) -> str:
    return next_number(SupplierReturn.return_no, f"{RETURN_PREFIX}/{financial_year(day)}/", RETURN_NO_LOCK)


def _supplier_of(piece: Piece) -> Supplier | None:
    """The supplier on the piece's bill; None for a piece with no bill."""
    return piece.bill.supplier if piece.bill is not None else None


def _refusal(code: str, piece: Piece | None) -> str:
    """Why a piece can't go back, or "" if it can."""
    if piece is None:
        return f"{code} is not in the stock list."
    if piece.status == "SOLD":
        return _sold_note(piece)
    if piece.status == "RETURNED":
        return _returned_note(piece)
    return ""


def return_piece(code) -> dict:
    """A piece as the Return screen shows it when it is scanned: its supplier
    and cost, or why it can't go back."""
    code = str(code or "").strip().upper()
    piece = _pieces_by_code([code]).get(code) if code else None
    why = _refusal(code or "That piece", piece)
    if why:
        raise StockError(why)
    supplier = _supplier_of(piece)
    bill = piece.bill
    return {
        "code": piece.code,
        "title": piece.product.title,
        "size": piece.size,
        "cost_paise": piece.cost_paise,
        "supplier": supplier.name if supplier else "",
        "bill_no": bill.bill_no if bill else "",
        "bill_date": bill.bill_date.isoformat() if bill and bill.bill_date else None,
        "missing": piece.status == "MISSING",
    }


def return_dict(ret: SupplierReturn) -> dict:
    today = ist_day(utcnow())
    return {
        "id": ret.id,
        "return_no": ret.return_no,
        "at": iso(ret.returned_at),
        "supplier": ret.supplier.name,
        "note": ret.note,
        "total_cost_paise": ret.total_cost_paise,
        "pieces": len(ret.items),
        "items": [
            {"code": i.code, "title": i.description, "size": i.size, "cost_paise": i.cost_paise}
            for i in ret.items
        ],
        "cancelled": ret.cancelled_at is not None,
        "cancelled_at": iso(ret.cancelled_at),
        "can_undo": ret.cancelled_at is None and ist_day(ret.returned_at) == today,
    }


def _which_supplier(pieces: list[Piece], picked: str) -> Supplier:
    """One supplier for the whole return. The bills decide; the name picked
    on the phone is only for pieces that have no bill."""
    from_bills: dict[int, tuple[Supplier, str]] = {}
    for piece in pieces:
        supplier = _supplier_of(piece)
        if supplier is not None:
            from_bills.setdefault(supplier.id, (supplier, piece.code))
    if len(from_bills) > 1:
        names = ", ".join(f"{code} is from {supplier.name}" for supplier, code in from_bills.values())
        raise StockError(f"One supplier per return: {names}. Send each supplier's pieces back on their own.")
    chosen = find_supplier(picked) if picked else None
    if from_bills:
        supplier = next(iter(from_bills.values()))[0]
        if picked and (chosen is None or chosen.id != supplier.id):
            raise StockError(f"These pieces came from {supplier.name}, not {picked}.")
        return supplier
    if not picked:
        raise StockError("Which supplier are they going back to? Pick one from the list.")
    if chosen is None:
        raise StockError(f"{picked} is not on the shop's list of suppliers. Pick one from the list.")
    return chosen


def save_return(data: dict) -> dict:
    """Send the scanned pieces back to their supplier."""
    ref = data.get("ref")
    if not (isinstance(ref, str) and REF_PATTERN.match(ref)):
        raise StockError("This return has no valid reference and was not saved.")
    done = SupplierReturn.query.filter_by(client_ref=ref).first()
    if done is not None:  # the same return sent again after a lost reply
        return return_dict(done)
    raw = data.get("codes")
    if not isinstance(raw, list):
        raise StockError("The pieces could not be read.")
    codes = _codes(raw)
    if not codes:
        raise StockError("Scan the pieces going back.")
    if len(codes) > MAX_RETURN_PIECES:
        raise StockError(f"At most {MAX_RETURN_PIECES} pieces in one return.")
    found = _pieces_by_code(codes, lock=True)  # two phones can't send one piece back twice
    problems = [why for code, piece in found.items() if (why := _refusal(code, piece))]
    if problems:
        raise StockError(" ".join(problems))
    pieces = [found[code] for code in codes]
    picked = " ".join(str(data.get("supplier") or "").split())[:120]
    supplier = _which_supplier(pieces, picked)
    note = " ".join(str(data.get("note") or "").split())[:NOTE_LENGTH]

    now = utcnow()
    ret = SupplierReturn(
        return_no=next_return_no(ist_day(now)), client_ref=ref, supplier=supplier,
        returned_at=now, note=note, total_cost_paise=0,
    )
    db.session.add(ret)
    touched: dict[int, Product] = {}
    for piece in pieces:
        ret.items.append(SupplierReturnItem(
            piece_id=piece.id, code=piece.code, description=piece.product.title, size=piece.size,
            cost_paise=piece.cost_paise, cost_gst_rate=piece.cost_gst_rate,
        ))
        ret.total_cost_paise += piece.cost_paise
        _move(piece, None, "TO_SUPPLIER", ref, now)  # off its rack or exhibition
        piece.status = "RETURNED"
        piece.location_id = None
        piece.updated_at = now
        touched[piece.product_id] = piece.product
    db.session.flush()
    _follow_website(touched.values())
    result = return_dict(ret)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()  # the same return arrived twice at once
        done = SupplierReturn.query.filter_by(client_ref=ref).first()
        if done is not None:
            return return_dict(done)
        raise StockError("The return could not be saved. Try again.") from None
    return result


def _follow_website(products) -> None:
    """The website shows what is left in stock: sizes, Sold, the lowest price."""
    for product in products:
        left = product.pieces.all()
        _website_price(product, left)
        refresh_product(product, left)


def _return(return_id) -> SupplierReturn:
    try:
        number = int(return_id)
    except (TypeError, ValueError, OverflowError):
        number = 0
    ret = db.session.get(SupplierReturn, number) if 0 < number < 2**31 else None
    if ret is None:
        raise StockError("That return was not found.")
    return ret


def undo_return(return_id) -> dict:
    """The return never happened: its pieces go back where they were. Only on
    the day it was made (India time). It keeps its number, marked cancelled."""
    ret = _return(return_id)
    if ret.cancelled_at is not None:
        raise StockError(f"Return {ret.return_no} is already undone.")
    now = utcnow()
    made = ist_day(ret.returned_at)
    if made != ist_day(now):
        raise StockError(
            f"Return {ret.return_no} was made on {made.strftime('%-d %b')}. A return can only be undone on the day it was made."
        )
    touched: dict[int, Product] = {}
    for item in ret.items:
        piece = item.piece
        if piece is None or piece.status != "RETURNED":
            # Only a change saved meanwhile gets here: undo nothing.
            raise StockError(f"{item.code} is not on return {ret.return_no} any more.")
        _back_on_shelf(piece, "TO_SUPPLIER", ret.client_ref, now)
        touched[piece.product_id] = piece.product
    ret.cancelled_at = now
    db.session.flush()
    _follow_website(touched.values())
    db.session.commit()
    return return_dict(ret)


def recent_returns(limit: int = RETURNS_LIMIT) -> dict:
    rows = (
        SupplierReturn.query.options(db.selectinload(SupplierReturn.items), db.joinedload(SupplierReturn.supplier))
        .order_by(SupplierReturn.returned_at.desc(), SupplierReturn.id.desc())
        .limit(limit)
        .all()
    )
    return {"returns": [return_dict(r) for r in rows], "limit": limit}
