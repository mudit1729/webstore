"""Stock (inventory) records behind the Rangoli Stock phone app.

A Product is one design on the website (D-1020). Each physical piece of it
gets its own Piece row and tag code (D-1020-1, D-1020-2, ...), with its size,
cost, price and where it is. Sales, moves, counts and exhibitions all work on
pieces, so the website can show "Sold" once the last piece of a design goes.
"""
from datetime import datetime, timezone

from app.extensions import db


def _now():
    return datetime.now(timezone.utc)


class StockLocation(db.Model):
    """A rack, the storeroom, or an exhibition stall."""

    __tablename__ = "stock_locations"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False, unique=True)
    kind = db.Column(db.String(20), nullable=False, default="SHOP")  # SHOP, STORE, EXHIBITION
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)

    KINDS = {"SHOP", "STORE", "EXHIBITION"}


class Supplier(db.Model):
    __tablename__ = "suppliers"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)
    gstin = db.Column(db.String(20), nullable=False, default="")
    # The short code printed on this supplier's tags (Mangalam is M, Manya
    # Fashions MF). Given when the supplier is added; the owner can change it.
    code = db.Column(db.String(4), nullable=False, default="", server_default="")
    # Newest bill from before the app, taken from the shop's purchase sheet.
    # Orders the Purchase picker until bills saved in the app take over.
    last_bill_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)


class SupplierBill(db.Model):
    """A purchase bill. DRAFT while the phone checks what was read from the photo."""

    __tablename__ = "supplier_bills"

    id = db.Column(db.Integer, primary_key=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey("suppliers.id"), nullable=True, index=True)
    bill_no = db.Column(db.String(40), nullable=False, default="")
    bill_date = db.Column(db.Date, nullable=True)
    total_paise = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(10), nullable=False, default="DRAFT")  # DRAFT, SAVED
    photo = db.deferred(db.Column(db.LargeBinary))
    read_result = db.Column(db.JSON)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
    saved_at = db.Column(db.DateTime(timezone=True))

    supplier = db.relationship("Supplier")


class Exhibition(db.Model):
    __tablename__ = "exhibitions"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    stall_fee_paise = db.Column(db.Integer, nullable=False, default=0)
    location_id = db.Column(db.Integer, db.ForeignKey("stock_locations.id"), nullable=False, unique=True)
    status = db.Column(db.String(10), nullable=False, default="OPEN")  # OPEN, CLOSED
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
    closed_at = db.Column(db.DateTime(timezone=True))

    location = db.relationship("StockLocation")


class Sale(db.Model):
    __tablename__ = "stock_sales"

    id = db.Column(db.Integer, primary_key=True)
    bill_no = db.Column(db.String(30), nullable=False, unique=True)
    client_ref = db.Column(db.String(40), nullable=False, unique=True)
    sold_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now, index=True)
    customer_phone = db.Column(db.String(15), nullable=False, default="")
    customer_name = db.Column(db.String(80), nullable=False, default="", server_default="")
    payment = db.Column(db.String(10), nullable=False)  # CARD, UPI, CASH
    total_paise = db.Column(db.Integer, nullable=False)
    taxable_paise = db.Column(db.Integer, nullable=False)
    gst_paise = db.Column(db.Integer, nullable=False)
    location_id = db.Column(db.Integer, db.ForeignKey("stock_locations.id"), nullable=True)
    exhibition_id = db.Column(db.Integer, db.ForeignKey("exhibitions.id"), nullable=True, index=True)
    view_token = db.Column(db.String(40), nullable=False, unique=True)
    # An exchange is a bill of its own: the pieces brought back (at minus their
    # price on the earlier bill) and the pieces taken instead.
    exchange_of_id = db.Column(db.Integer, db.ForeignKey("stock_sales.id"), nullable=True, index=True)
    # A cancelled sale keeps its bill number (no gaps in the numbering) and its
    # lines, but counts nowhere: its pieces went back into stock.
    cancelled_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)

    items = db.relationship(
        "SaleItem", backref="sale", lazy="select", cascade="all, delete-orphan", order_by="SaleItem.id"
    )
    location = db.relationship("StockLocation")
    exchange_of = db.relationship("Sale", remote_side=[id], foreign_keys=[exchange_of_id])

    # EVEN: an exchange where the new pieces cost the same as the ones brought back.
    PAYMENTS = {"CARD": "Card", "UPI": "Google Pay", "CASH": "Cash", "EVEN": "Even exchange"}


class SaleItem(db.Model):
    __tablename__ = "stock_sale_items"

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("stock_sales.id", ondelete="CASCADE"), nullable=False, index=True)
    # Empty only on a cancelled bill whose piece was removed afterwards; the
    # line keeps its code, name, size and price.
    piece_id = db.Column(db.Integer, db.ForeignKey("stock_pieces.id"), nullable=True, index=True)
    code = db.Column(db.String(20), nullable=False)
    description = db.Column(db.String(255), nullable=False, default="")
    hsn = db.Column(db.String(10), nullable=False, default="")
    size = db.Column(db.String(20), nullable=False, default="")
    price_paise = db.Column(db.Integer, nullable=False)  # with GST, as charged
    gst_rate = db.Column(db.Integer, nullable=False)
    taxable_paise = db.Column(db.Integer, nullable=False)
    gst_paise = db.Column(db.Integer, nullable=False)
    cost_paise = db.Column(db.Integer, nullable=False, default=0)  # before GST, copied for reports
    # On an exchange bill, a piece brought back: the earlier bill's line it
    # undoes, with every amount negative. A line can be brought back once.
    returned_item_id = db.Column(db.Integer, db.ForeignKey("stock_sale_items.id"), nullable=True, unique=True)

    returned_item = db.relationship(
        "SaleItem", remote_side=[id], foreign_keys=[returned_item_id],
        backref=db.backref("returned_by", uselist=False),
    )


class Piece(db.Model):
    __tablename__ = "stock_pieces"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), nullable=False, unique=True)
    product_id = db.Column(
        db.Integer, db.ForeignKey("products.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    bill_id = db.Column(db.Integer, db.ForeignKey("supplier_bills.id"), nullable=True, index=True)
    size = db.Column(db.String(20), nullable=False, default="")
    hsn = db.Column(db.String(10), nullable=False, default="")
    cost_paise = db.Column(db.Integer, nullable=False, default=0)  # each, before GST
    cost_gst_rate = db.Column(db.Integer, nullable=False, default=0)  # GST % on the supplier bill
    price_paise = db.Column(db.Integer, nullable=False)  # selling price with GST
    # IN_STOCK, SOLD, MISSING, RETURNED (gone back to the supplier, on a SupplierReturn)
    status = db.Column(db.String(12), nullable=False, default="IN_STOCK", index=True)
    location_id = db.Column(db.Integer, db.ForeignKey("stock_locations.id"), nullable=True, index=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("stock_sales.id"), nullable=True)
    received_at = db.Column(db.DateTime(timezone=True), default=_now)
    sold_at = db.Column(db.DateTime(timezone=True))
    tag_printed_at = db.Column(db.DateTime(timezone=True))
    last_counted_at = db.Column(db.DateTime(timezone=True))
    updated_at = db.Column(db.DateTime(timezone=True), default=_now, onupdate=_now, index=True)

    product = db.relationship("Product", backref=db.backref("pieces", lazy="dynamic"))
    location = db.relationship("StockLocation")
    bill = db.relationship("SupplierBill")

    STATUSES = {"IN_STOCK", "SOLD", "MISSING", "RETURNED"}


class SupplierReturn(db.Model):
    """Goods sent back to a supplier: pieces off the stock list, from one
    supplier, numbered like the shop's bills (RT/26-27/0001). Undone on the
    day it was made, it keeps its number, is marked cancelled and counts
    nowhere: its pieces went back into stock."""

    __tablename__ = "supplier_returns"

    id = db.Column(db.Integer, primary_key=True)
    return_no = db.Column(db.String(30), nullable=False, unique=True)
    client_ref = db.Column(db.String(40), nullable=False, unique=True)
    supplier_id = db.Column(db.Integer, db.ForeignKey("suppliers.id"), nullable=False, index=True)
    returned_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now, index=True)
    note = db.Column(db.String(200), nullable=False, default="", server_default="")
    total_cost_paise = db.Column(db.Integer, nullable=False, default=0)  # before GST
    cancelled_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)

    supplier = db.relationship("Supplier")
    items = db.relationship(
        "SupplierReturnItem", backref="supplier_return", lazy="select", cascade="all, delete-orphan",
        order_by="SupplierReturnItem.id",
    )


class SupplierReturnItem(db.Model):
    __tablename__ = "supplier_return_items"

    id = db.Column(db.Integer, primary_key=True)
    return_id = db.Column(
        db.Integer, db.ForeignKey("supplier_returns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Empty only on an undone return whose piece was removed afterwards; the
    # line keeps its code, name, size and cost.
    piece_id = db.Column(db.Integer, db.ForeignKey("stock_pieces.id"), nullable=True, index=True)
    code = db.Column(db.String(20), nullable=False)
    description = db.Column(db.String(255), nullable=False, default="")
    size = db.Column(db.String(20), nullable=False, default="")
    cost_paise = db.Column(db.Integer, nullable=False, default=0)  # each, before GST, copied for reports
    cost_gst_rate = db.Column(db.Integer, nullable=False, default=0)  # GST % on the supplier bill

    piece = db.relationship("Piece")


class StockMove(db.Model):
    """Every change of place or status, so nothing quietly disappears."""

    __tablename__ = "stock_moves"

    id = db.Column(db.Integer, primary_key=True)
    piece_id = db.Column(db.Integer, db.ForeignKey("stock_pieces.id"), nullable=False, index=True)
    from_location_id = db.Column(db.Integer, db.ForeignKey("stock_locations.id"), nullable=True)
    to_location_id = db.Column(db.Integer, db.ForeignKey("stock_locations.id"), nullable=True, index=True)
    reason = db.Column(db.String(20), nullable=False)
    client_ref = db.Column(db.String(40), nullable=True, index=True)
    at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)

    # RETURNED: a customer brought the piece back on an exchange.
    # TO_SUPPLIER: the piece went back to its supplier (a SupplierReturn).
    REASONS = {
        "RECEIVED", "MOVED", "EXHIBITION_OUT", "EXHIBITION_IN", "SOLD", "RETURNED", "COUNTED", "MISSING", "FOUND",
        "TO_SUPPLIER",
    }


class StockCount(db.Model):
    __tablename__ = "stock_counts"

    id = db.Column(db.Integer, primary_key=True)
    location_id = db.Column(db.Integer, db.ForeignKey("stock_locations.id"), nullable=False, index=True)
    started_at = db.Column(db.DateTime(timezone=True))
    finished_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)
    expected_count = db.Column(db.Integer, nullable=False, default=0)
    scanned_count = db.Column(db.Integer, nullable=False, default=0)
    missing = db.Column(db.JSON, default=list)  # codes not found
    moved_here = db.Column(db.JSON, default=list)  # codes found here but listed elsewhere

    location = db.relationship("StockLocation")


class PrintJob(db.Model):
    """Tags once sent to the old laptop print page. Nothing uses it any more;
    the table stays so its old rows are kept."""

    __tablename__ = "stock_print_jobs"

    id = db.Column(db.Integer, primary_key=True)
    codes = db.Column(db.JSON, nullable=False, default=list)
    status = db.Column(db.String(10), nullable=False, default="PENDING", index=True)  # PENDING, PRINTED
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
    printed_at = db.Column(db.DateTime(timezone=True))


class StockEdit(db.Model):
    """A change the owner made by hand on the laptop, to a piece or to a saved
    sale, kept as plain lines ("Price: ₹3,800 → ₹3,500") so anyone can read
    what changed and when. A removed piece keeps its code here, which also
    tells the phones to forget it."""

    __tablename__ = "stock_edits"

    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now, index=True)
    kind = db.Column(db.String(20), nullable=False)  # PIECE, DESIGN, PIECE_REMOVED, SALE, SALE_CANCELLED
    code = db.Column(db.String(20), nullable=False, default="", index=True)
    piece_id = db.Column(db.Integer, nullable=True, index=True)  # no foreign key: a removed piece is gone
    sale_id = db.Column(db.Integer, db.ForeignKey("stock_sales.id"), nullable=True, index=True)
    changes = db.Column(db.JSON, nullable=False, default=list)

    KINDS = {"PIECE", "DESIGN", "PIECE_REMOVED", "SALE", "SALE_CANCELLED"}


class AppliedOp(db.Model):
    """Phone operations already applied, so a resend after a lost reply is harmless."""

    __tablename__ = "stock_ops"

    client_ref = db.Column(db.String(40), primary_key=True)
    kind = db.Column(db.String(20), nullable=False)
    result = db.Column(db.JSON)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
