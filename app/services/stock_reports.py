"""Reports for the owner's dashboard on the shop laptop.

A month's profit and GST, where the sales came from, which suppliers sell
(and what went back to them), slow stock, customers, and CSV files for the
accountant. Months are calendar months in India time; money is in paise
throughout.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import case, func, or_

from app.extensions import db
from app.models.product import Product
from app.models.settings import Settings
from app.models.stock import (
    Exhibition,
    Piece,
    Sale,
    SaleItem,
    StockLocation,
    StockMove,
    Supplier,
    SupplierBill,
    SupplierReturn,
    SupplierReturnItem,
)
from app.services.stock_service import (
    EARLIEST_OP,
    IST,
    PAYMENTS,
    UNSOLD_DAYS,
    StockError,
    aware,
    ist_day,
    iso,
    rupees_to_paise,
    utcnow,
)

MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
COST_FIELDS = {"staff": "Staff and tailoring", "rent": "Rent, electricity, other"}
PIECE_LIMIT = 300
CUSTOMER_LIMIT = 300


# ── months ─────────────────────────────────────────────────────────────
def parse_month(value) -> tuple[int, int]:
    if not value:
        today = utcnow().astimezone(IST).date()
        return today.year, today.month
    match = MONTH_RE.match(str(value).strip())
    if not match:
        raise StockError("Choose a month like 2026-10.")
    year, month = int(match[1]), int(match[2])
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise StockError("Choose a month like 2026-10.")
    return year, month


def month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def month_bounds(year: int, month: int) -> tuple[datetime, datetime, date, date]:
    """(start, end) in UTC for the month in India time, and its first and last day."""
    first = date(year, month, 1)
    following = date(year + (month == 12), month % 12 + 1, 1)
    start = datetime(first.year, first.month, 1, tzinfo=IST).astimezone(timezone.utc)
    end = datetime(following.year, following.month, 1, tzinfo=IST).astimezone(timezone.utc)
    return start, end, first, following - timedelta(days=1)


def available_months() -> list[dict]:
    """Every month from the first sale, piece or supplier bill to this one, newest first."""
    today = utcnow().astimezone(IST).date()
    firsts = [
        db.session.query(func.min(Sale.sold_at)).scalar(),
        db.session.query(func.min(Piece.received_at)).scalar(),
    ]
    firsts = [ist_day(dt) for dt in firsts if dt is not None]
    # A bill dated in an earlier month than its stock was added still has GST
    # credit in that month.
    first_bill = (
        db.session.query(func.min(SupplierBill.bill_date)).filter(SupplierBill.status == "SAVED").scalar()
    )
    if first_bill and EARLIEST_OP.date() <= first_bill <= today:  # not a mistyped year
        firsts.append(first_bill)
    year, month = (min(firsts).year, min(firsts).month) if firsts else (today.year, today.month)
    months = []
    while (year, month) <= (today.year, today.month) and len(months) < 120:
        months.append({"key": month_key(year, month), "label": date(year, month, 1).strftime("%B %Y")})
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return list(reversed(months))


# ── the month's other costs, typed in on the dashboard ─────────────────
def _costs_key(year: int, month: int) -> str:
    return f"stock_costs:{month_key(year, month)}"


def month_costs(year: int, month: int) -> dict:
    try:
        saved = json.loads(Settings.get(_costs_key(year, month), "{}"))
    except (TypeError, ValueError):
        saved = {}
    if not isinstance(saved, dict):  # a hand-edited setting such as null or []
        saved = {}
    return {field: saved.get(field) if isinstance(saved.get(field), int) else None for field in COST_FIELDS}


def save_month_costs(data: dict) -> dict:
    year, month = parse_month(data.get("month"))
    costs = month_costs(year, month)
    for field, label in COST_FIELDS.items():
        key = f"{field}_inr"
        if key not in data:
            continue
        raw = str(data[key] if data[key] is not None else "").strip()
        costs[field] = rupees_to_paise(raw, label, allow_zero=True) if raw else None
    Settings.set(_costs_key(year, month), json.dumps(costs))
    return month_report(month_key(year, month))


# ── stock on a given day ───────────────────────────────────────────────
# A piece counts once per line sold; a piece brought back on an exchange
# counts minus one, so it is not counted as sold twice.
SIGNED_PIECES = func.sum(case((SaleItem.returned_item_id.isnot(None), -1), else_=1))
NOT_EXCHANGE = func.sum(case((Sale.exchange_of_id.is_(None), 1), else_=0))
HOME = "Home"  # sales made at the shop, not at an exhibition


def _stock_at(moments: list[datetime]) -> list[dict]:
    """Pieces in stock at each moment, with those older than UNSOLD_DAYS.

    A piece counts from when it was received until it was sold. While it was
    missing it does not count: a "MISSING" move opens a missing period and the
    next later move of any other reason (found, counted, moved, sold) closes it,
    so a piece found or sold later still stays out of the months it was gone.
    A piece sold and later brought back on an exchange is out of stock from
    the sale ("SOLD") until it came back ("RETURNED"). A piece sent back to
    its supplier is out of stock from then on ("TO_SUPPLIER"; undoing the
    return takes that move away).
    """
    gone_ids = [
        row[0] for row in
        db.session.query(StockMove.piece_id).filter(StockMove.reason.in_(["MISSING", "RETURNED", "TO_SUPPLIER"])).distinct()
    ]
    gone_periods: dict[int, list[list]] = {}
    if gone_ids:
        moves = (
            db.session.query(StockMove.piece_id, StockMove.reason, StockMove.at)
            .filter(StockMove.piece_id.in_(gone_ids))
            .order_by(StockMove.at, StockMove.id)
            .all()
        )
        for piece_id, reason, at in moves:
            periods = gone_periods.setdefault(piece_id, [])
            open_kind = periods[-1][2] if periods and periods[-1][1] is None else None
            if reason in ("MISSING", "SOLD", "TO_SUPPLIER"):
                if open_kind == reason:
                    continue
                if open_kind:
                    periods[-1][1] = aware(at)
                periods.append([aware(at), None, reason])
            elif open_kind == "MISSING" or (open_kind == "SOLD" and reason == "RETURNED"):
                periods[-1][1] = aware(at)
    rows = db.session.query(Piece.id, Piece.cost_paise, Piece.received_at, Piece.sold_at).all()
    out = [{"pieces": 0, "cost_paise": 0, "old_pieces": 0, "old_cost_paise": 0} for _ in moments]
    for piece_id, cost, received, sold in rows:
        received, sold = aware(received), aware(sold)
        periods = gone_periods.get(piece_id, [])
        for index, moment in enumerate(moments):
            if received is None or received >= moment:
                continue
            if sold is not None and sold < moment:
                continue
            if any(start < moment and (end is None or end >= moment) for start, end, _ in periods):
                continue
            totals = out[index]
            totals["pieces"] += 1
            totals["cost_paise"] += cost
            if received < moment - timedelta(days=UNSOLD_DAYS):
                totals["old_pieces"] += 1
                totals["old_cost_paise"] += cost
    return out


def _bill_day(bill: SupplierBill) -> date | None:
    if bill.bill_date:
        return bill.bill_date
    return ist_day(bill.saved_at) if bill.saved_at else None


def _exhibition_day(ex: Exhibition) -> date | None:
    if ex.start_date:
        return ex.start_date
    return ist_day(ex.created_at) if ex.created_at else None


def _bills_in(first: date, last: date) -> list[SupplierBill]:
    bills = SupplierBill.query.options(db.joinedload(SupplierBill.supplier)).filter_by(status="SAVED").all()
    return [b for b in bills if (day := _bill_day(b)) and first <= day <= last]


def _bill_totals(bill_ids: list[int]) -> dict[int, dict]:
    """Pieces, cost before GST and the GST paid to the supplier, per bill."""
    if not bill_ids:
        return {}
    rows = (
        db.session.query(
            Piece.bill_id,
            func.count(Piece.id),
            func.coalesce(func.sum(Piece.cost_paise), 0),
            func.coalesce(func.sum(Piece.cost_paise * Piece.cost_gst_rate), 0),
        )
        .filter(Piece.bill_id.in_(bill_ids))
        .group_by(Piece.bill_id)
        .all()
    )
    return {
        bill_id: {"pieces": pieces, "cost_paise": int(cost), "gst_paise": round(int(gst_x100) / 100)}
        for bill_id, pieces, cost, gst_x100 in rows
    }


def _returns_in(start: datetime, end: datetime) -> dict:
    """Returns to suppliers made between start and end (not undone): how
    many, their pieces, cost before GST and the GST on it."""
    returns, pieces, cost, gst_x100 = (
        db.session.query(
            func.count(func.distinct(SupplierReturn.id)),
            func.count(SupplierReturnItem.id),
            func.coalesce(func.sum(SupplierReturnItem.cost_paise), 0),
            func.coalesce(func.sum(SupplierReturnItem.cost_paise * SupplierReturnItem.cost_gst_rate), 0),
        )
        .join(SupplierReturnItem, SupplierReturnItem.return_id == SupplierReturn.id)
        .filter(SupplierReturn.returned_at >= start, SupplierReturn.returned_at < end, SupplierReturn.cancelled_at.is_(None))
        .one()
    )
    return {"returns": returns, "pieces": pieces, "cost_paise": int(cost), "gst_paise": round(int(gst_x100) / 100)}


# ── the month ──────────────────────────────────────────────────────────
def month_report(month: str | None = None) -> dict:
    year, mon = parse_month(month)
    start, end, first, last = month_bounds(year, mon)
    now = utcnow()
    if start > now:
        raise StockError("That month has not started yet.")
    is_current = now < end
    upto = min(end, now)
    in_month = (Sale.sold_at >= start, Sale.sold_at < end, Sale.cancelled_at.is_(None))

    # Sales, split by GST rate
    by_rate = {}
    for rate, pieces, price, taxable, gst, cost in (
        db.session.query(
            SaleItem.gst_rate,
            SIGNED_PIECES,
            func.coalesce(func.sum(SaleItem.price_paise), 0),
            func.coalesce(func.sum(SaleItem.taxable_paise), 0),
            func.coalesce(func.sum(SaleItem.gst_paise), 0),
            func.coalesce(func.sum(SaleItem.cost_paise), 0),
        )
        .join(Sale, Sale.id == SaleItem.sale_id)
        .filter(*in_month)
        .group_by(SaleItem.gst_rate)
        .all()
    ):
        by_rate[int(rate)] = {
            "rate": int(rate), "pieces": pieces, "sales_paise": int(price),
            "taxable_paise": int(taxable), "gst_paise": int(gst), "cost_paise": int(cost),
        }
    rates = [by_rate[rate] for rate in sorted(by_rate)]
    sales = sum(r["sales_paise"] for r in rates)
    gst = sum(r["gst_paise"] for r in rates)
    cost = sum(r["cost_paise"] for r in rates)
    pieces_sold = sum(r["pieces"] for r in rates)
    bills = Sale.query.filter(*in_month, Sale.exchange_of_id.is_(None)).count()
    exchanges = Sale.query.filter(*in_month, Sale.exchange_of_id.isnot(None)).count()

    # Exhibitions: a show's stall fee belongs to the month it starts in
    exhibitions = Exhibition.query.order_by(Exhibition.start_date, Exhibition.id).all()
    fee_here = {ex.id for ex in exhibitions if (day := _exhibition_day(ex)) and first <= day <= last}
    stall_fees = sum(ex.stall_fee_paise for ex in exhibitions if ex.id in fee_here)

    where_rows = (
        db.session.query(
            Sale.exhibition_id,
            SIGNED_PIECES,
            func.coalesce(func.sum(SaleItem.price_paise), 0),
            func.coalesce(func.sum(SaleItem.price_paise - SaleItem.cost_paise), 0),
        )
        .join(SaleItem, SaleItem.sale_id == Sale.id)
        .filter(*in_month)
        .group_by(Sale.exhibition_id)
        .all()
    )
    sold_at = {ex_id: (pieces, int(paise), int(margin)) for ex_id, pieces, paise, margin in where_rows}
    counter = sold_at.get(None, (0, 0, 0))
    where = [{
        "name": HOME, "exhibition_id": None, "pieces": counter[0],
        "sales_paise": counter[1], "margin_paise": counter[2], "fee_paise": None, "fee_month": None,
    }]
    for ex in exhibitions:
        if ex.id not in sold_at and ex.id not in fee_here:
            continue
        pieces, paise, margin = sold_at.get(ex.id, (0, 0, 0))
        day = _exhibition_day(ex)
        where.append({
            "name": ex.name,
            "exhibition_id": ex.id,
            "start": ex.start_date.isoformat() if ex.start_date else None,
            "end": ex.end_date.isoformat() if ex.end_date else None,
            "pieces": pieces,
            "sales_paise": paise,
            "margin_paise": margin,
            "fee_paise": ex.stall_fee_paise if ex.id in fee_here else None,
            "fee_month": day.strftime("%b %Y") if day and ex.id not in fee_here else None,
        })

    # GST: on sales, less the GST on this month's supplier bills, plus the
    # GST on what went back to suppliers this month
    month_bills = _bills_in(first, last)
    bill_totals = _bill_totals([b.id for b in month_bills])
    bought_pieces = sum(t["pieces"] for t in bill_totals.values())
    bought_cost = sum(t["cost_paise"] for t in bill_totals.values())
    returned = _returns_in(start, end)
    credit = sum(t["gst_paise"] for t in bill_totals.values()) - returned.pop("gst_paise")
    following = last + timedelta(days=1)

    # Profit
    costs = month_costs(year, mon)
    margin = sales - cost
    profit = margin - stall_fees - sum(v or 0 for v in costs.values())

    # Stock at the start of the month and at its end (or now)
    opening, closing = _stock_at([start, upto])

    return {
        "month": month_key(year, mon),
        "label": first.strftime("%B %Y"),
        "first_day": first.isoformat(),
        "last_day": last.isoformat(),
        "is_current": is_current,
        "as_of": iso(upto),
        "months": available_months(),
        "sales_paise": sales,
        "gst_paise": gst,
        "cost_paise": cost,
        "pieces_sold": pieces_sold,
        "bills": bills,
        "exchanges": exchanges,
        "margin_paise": margin,
        "stall_fees_paise": stall_fees,
        "costs": costs,
        "costs_complete": all(v is not None for v in costs.values()),
        "profit_paise": profit,
        "by_rate": rates,
        "where": where,
        "gst": {
            "on_sales_paise": gst,
            "credit_paise": credit,
            "net_paise": gst - credit,
            "bills": len(month_bills),
            "due": date(following.year, following.month, 20).isoformat(),
        },
        "bought": {"bills": len(month_bills), "pieces": bought_pieces, "cost_paise": bought_cost},
        "returned": returned,
        "stock_start": opening,
        "stock_end": closing,
        "oldest": oldest_pieces(),
        "suppliers": supplier_table()[:6],
    }


def oldest_pieces(limit: int = 6) -> list[dict]:
    now = utcnow()
    pieces = (
        Piece.query.options(
            db.joinedload(Piece.product), db.joinedload(Piece.bill).joinedload(SupplierBill.supplier)
        )
        .filter(Piece.status == "IN_STOCK")
        .order_by(Piece.received_at, Piece.id)
        .limit(limit)
        .all()
    )
    return [
        {
            "code": p.code,
            "title": p.product.title,
            "size": p.size,
            "supplier": p.bill.supplier.name if p.bill and p.bill.supplier else "",
            "cost_paise": p.cost_paise,
            "price_paise": p.price_paise,
            "days": (now - aware(p.received_at)).days if p.received_at else None,
        }
        for p in pieces
    ]


# ── suppliers ──────────────────────────────────────────────────────────
def supplier_table() -> list[dict]:
    """Every supplier: what was bought, what sold, what went back to them
    (pieces of their bills sent back; the cost paid for them is in
    returned_cost_paise), and the margin on what sold."""
    bought = (
        db.session.query(
            Supplier.id,
            Supplier.name,
            Supplier.code,
            func.count(func.distinct(SupplierBill.id)),
            func.count(Piece.id),
            func.coalesce(func.sum(Piece.cost_paise), 0),
        )
        .join(SupplierBill, SupplierBill.supplier_id == Supplier.id)
        .join(Piece, Piece.bill_id == SupplierBill.id)
        .group_by(Supplier.id, Supplier.name, Supplier.code)
        .all()
    )
    status = defaultdict(lambda: defaultdict(int))
    returned_cost = defaultdict(int)
    for supplier_id, piece_status, pieces, cost in (
        db.session.query(SupplierBill.supplier_id, Piece.status, func.count(Piece.id), func.coalesce(func.sum(Piece.cost_paise), 0))
        .join(Piece, Piece.bill_id == SupplierBill.id)
        .group_by(SupplierBill.supplier_id, Piece.status)
        .all()
    ):
        status[supplier_id][piece_status] = pieces
        if piece_status == "RETURNED":
            returned_cost[supplier_id] = int(cost)
    sold = {
        supplier_id: (int(price), int(cost))
        for supplier_id, price, cost in (
            db.session.query(
                SupplierBill.supplier_id,
                func.coalesce(func.sum(SaleItem.price_paise), 0),
                func.coalesce(func.sum(SaleItem.cost_paise), 0),
            )
            .select_from(SaleItem)
            .join(Sale, Sale.id == SaleItem.sale_id)
            .filter(Sale.cancelled_at.is_(None))
            .join(Piece, Piece.id == SaleItem.piece_id)
            .join(SupplierBill, SupplierBill.id == Piece.bill_id)
            .group_by(SupplierBill.supplier_id)
            .all()
        )
    }
    rows = []
    for supplier_id, name, code, bills, pieces, cost in bought:
        price, sold_cost = sold.get(supplier_id, (0, 0))
        counts = status[supplier_id]
        rows.append({
            "name": name,
            "code": code,
            "bills": bills,
            "bought": pieces,
            "bought_cost_paise": int(cost),
            "sold": counts.get("SOLD", 0),
            "in_stock": counts.get("IN_STOCK", 0),
            "missing": counts.get("MISSING", 0),
            "returned": counts.get("RETURNED", 0),
            "returned_cost_paise": returned_cost[supplier_id],
            "sales_paise": price,
            "margin_paise": price - sold_cost,
            "margin_pct": round((price - sold_cost) * 100 / price, 1) if price else None,
            "sold_pct": round(counts.get("SOLD", 0) * 100 / pieces) if pieces else 0,
        })
    rows.sort(key=lambda r: (-r["bought"], r["name"].lower()))
    return rows


# ── pieces ─────────────────────────────────────────────────────────────
def pieces_list(q: str = "", status: str = "", place: str = "") -> dict:
    query = (
        Piece.query.join(Piece.product)
        .outerjoin(SupplierBill, SupplierBill.id == Piece.bill_id)
        .outerjoin(Supplier, Supplier.id == SupplierBill.supplier_id)
    )
    status = (status or "").upper()
    if status in Piece.STATUSES:
        query = query.filter(Piece.status == status)
    if place:
        try:
            place_id = int(place)
        except ValueError:
            raise StockError("Choose a place from the list.") from None
        if not 1 <= place_id <= 2147483647:
            raise StockError("Choose a place from the list.")
        query = query.filter(Piece.location_id == place_id)
    words = re.sub(r"\s+", " ", (q or "").strip())[:60]
    for word in words.split(" ") if words else []:
        word = word.replace("%", "").replace("_", "").replace("\\", "")
        if not word:
            continue
        like = f"%{word}%"
        query = query.filter(or_(Piece.code.ilike(like), Product.title.ilike(like), Supplier.name.ilike(like), Piece.size.ilike(like)))
    total, cost, price = query.with_entities(
        func.count(Piece.id), func.coalesce(func.sum(Piece.cost_paise), 0), func.coalesce(func.sum(Piece.price_paise), 0)
    ).one()
    pieces = (
        query.options(
            db.contains_eager(Piece.product),
            db.joinedload(Piece.location),
            db.joinedload(Piece.bill).joinedload(SupplierBill.supplier),
        )
        .order_by(Piece.id.desc())
        .limit(PIECE_LIMIT)
        .all()
    )
    now = utcnow()
    places = (
        StockLocation.query.order_by(StockLocation.active.desc(), StockLocation.sort_order, StockLocation.name).all()
    )
    return {
        "total": total,
        "cost_paise": int(cost),
        "price_paise": int(price),
        "limit": PIECE_LIMIT,
        "places": [{"id": loc.id, "name": loc.name, "kind": loc.kind, "active": loc.active} for loc in places],
        "pieces": [
            {
                "code": p.code,
                "title": p.product.title,
                "dress_id": p.product.dress_id,
                "website": p.product.status,
                "size": p.size,
                "supplier": p.bill.supplier.name if p.bill and p.bill.supplier else "",
                "cost_paise": p.cost_paise,
                "price_paise": p.price_paise,
                "status": p.status,
                "place": p.location.name if p.location and p.status != "SOLD" else "",
                "received": ist_day(p.received_at).isoformat() if p.received_at else None,
                "sold": ist_day(p.sold_at).isoformat() if p.sold_at else None,
                "days": (
                    ((aware(p.sold_at) if p.sold_at else now) - aware(p.received_at)).days
                    if p.received_at else None
                ),
            }
            for p in pieces
        ],
    }


# ── customers ──────────────────────────────────────────────────────────
def format_phone(digits: str) -> str:
    if len(digits) == 12 and digits.startswith("91"):
        return f"+91 {digits[2:7]} {digits[7:]}"
    if len(digits) == 11 and digits.startswith("1"):  # the US and Canada
        return f"+1 {digits[1:4]} {digits[4:7]} {digits[7:]}"
    return f"+{digits}" if digits else ""


def customers() -> dict:
    pieces = dict(
        db.session.query(Sale.customer_phone, SIGNED_PIECES)
        .join(SaleItem, SaleItem.sale_id == Sale.id)
        .filter(Sale.customer_phone != "", Sale.cancelled_at.is_(None))
        .group_by(Sale.customer_phone)
        .all()
    )
    rows = (
        db.session.query(
            Sale.customer_phone,
            NOT_EXCHANGE,
            func.coalesce(func.sum(Sale.total_paise), 0),
            func.min(Sale.sold_at),
            func.max(Sale.sold_at),
        )
        .filter(Sale.customer_phone != "", Sale.cancelled_at.is_(None))
        .group_by(Sale.customer_phone)
        .order_by(func.sum(Sale.total_paise).desc())
        .limit(CUSTOMER_LIMIT)
        .all()
    )
    known = db.session.query(func.count(func.distinct(Sale.customer_phone))).filter(Sale.customer_phone != "", Sale.cancelled_at.is_(None)).scalar()
    walk_in_bills, walk_in_paise = (
        db.session.query(func.coalesce(NOT_EXCHANGE, 0), func.coalesce(func.sum(Sale.total_paise), 0))
        .filter(Sale.customer_phone == "", Sale.cancelled_at.is_(None))
        .one()
    )
    # The name given at each number's latest sale that had one.
    # (later sales overwrite earlier ones in the dict)
    names = {}
    phones = [row[0] for row in rows]
    if phones:
        names = {
            phone: name
            for phone, name in db.session.query(Sale.customer_phone, Sale.customer_name)
            .filter(Sale.customer_phone.in_(phones), Sale.customer_name != "", Sale.cancelled_at.is_(None))
            .order_by(Sale.sold_at, Sale.id)
            .all()
        }
    return {
        "total": known or 0,
        "limit": CUSTOMER_LIMIT,
        "no_number": {"bills": walk_in_bills, "sales_paise": int(walk_in_paise)},
        "customers": [
            {
                "phone": format_phone(phone),
                "name": names.get(phone, ""),
                "wa": phone,
                "bills": int(bills or 0),
                "pieces": int(pieces.get(phone, 0) or 0),
                "spent_paise": int(spent),
                "first": ist_day(first_at).isoformat(),
                "last": ist_day(last_at).isoformat(),
            }
            for phone, bills, spent, first_at, last_at in rows
        ],
    }


# ── CSV files for the accountant ───────────────────────────────────────
def _text(value) -> str:
    """Keep spreadsheet programs from reading a cell as a formula."""
    value = str(value or "")
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def _rupees(paise: int) -> str:
    return f"{paise / 100:.2f}"


def sales_csv(month: str) -> str:
    year, mon = parse_month(month)
    start, end, _, _ = month_bounds(year, mon)
    names = {ex.id: ex.name for ex in Exhibition.query.all()}
    sales = (
        Sale.query.options(db.selectinload(Sale.items))
        .filter(Sale.sold_at >= start, Sale.sold_at < end)
        .order_by(Sale.sold_at, Sale.id)
        .all()
    )
    out = io.StringIO()
    out.write("\ufeff")  # so Excel reads the file as UTF-8
    writer = csv.writer(out)
    writer.writerow([
        "Bill no", "Date", "Customer", "Phone", "Where", "Paid by", "Piece", "Description", "Size",
        "Price (Rs)", "Cost (Rs)", "Profit (Rs)",
    ])
    for sale in sales:
        where = names.get(sale.exhibition_id, HOME)
        if sale.cancelled_at is not None:
            # Kept in the list so the bill numbers have no gaps; it adds to nothing.
            writer.writerow([
                _text(sale.bill_no), ist_day(sale.sold_at).isoformat(), "", "", _text(where), "", "",
                "Cancelled", "", "", "", "",
            ])
            continue
        paid = PAYMENTS.get(sale.payment, sale.payment)
        if sale.total_paise < 0:
            paid = f"Given back by {paid}"
        for item in sale.items:
            description = item.description
            if item.returned_item_id is not None:
                description = f"Brought back from bill {item.returned_item.sale.bill_no}: {description}"
            writer.writerow([
                _text(sale.bill_no), ist_day(sale.sold_at).isoformat(), _text(sale.customer_name),
                _text(sale.customer_phone), _text(where), paid, _text(item.code), _text(description),
                _text(item.size), _rupees(item.price_paise), _rupees(item.cost_paise),
                _rupees(item.price_paise - item.cost_paise),
            ])
    return out.getvalue()


def purchases_csv(month: str) -> str:
    """The month's supplier bills, then what went back to suppliers that
    month (pieces and cost as minus amounts). An undone return is one line
    with nothing in it, so the return numbers have no gaps."""
    year, mon = parse_month(month)
    start, end, first, last = month_bounds(year, mon)
    bills = sorted(_bills_in(first, last), key=lambda b: (_bill_day(b), b.id))
    totals = _bill_totals([b.id for b in bills])
    returns = (
        SupplierReturn.query.options(db.selectinload(SupplierReturn.items), db.joinedload(SupplierReturn.supplier))
        .filter(SupplierReturn.returned_at >= start, SupplierReturn.returned_at < end)
        .order_by(SupplierReturn.returned_at, SupplierReturn.id)
        .all()
    )
    out = io.StringIO()
    out.write("﻿")
    writer = csv.writer(out)
    writer.writerow([
        "Supplier", "Bill no", "Bill date", "Pieces", "Cost of pieces (Rs)", "Bill total as typed (Rs)",
    ])
    for bill in bills:
        t = totals.get(bill.id, {"pieces": 0, "cost_paise": 0})
        writer.writerow([
            _text(bill.supplier.name if bill.supplier else ""),
            _text(bill.bill_no), _bill_day(bill).isoformat(), t["pieces"], _rupees(t["cost_paise"]),
            _rupees(bill.total_paise),
        ])
    for ret in returns:
        undone = ret.cancelled_at is not None
        writer.writerow([
            _text(ret.supplier.name), _text(f"Return {ret.return_no}" + (" (undone)" if undone else "")),
            ist_day(ret.returned_at).isoformat(), 0 if undone else -len(ret.items),
            _rupees(0 if undone else -ret.total_cost_paise), "",
        ])
    return out.getvalue()
