"""Rangoli Stock: the shop's phone app, the laptop print station, the owner's
dashboard and bills.

Pages and a small JSON API under /stock, behind one shop password
(STOCK_PASSWORD). The customer's GST bill is public at /bill/<token>.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import os
import threading
import time
from functools import wraps

from flask import (
    Response,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from PIL import Image as PILImage
from PIL import ImageOps

from app.blueprints.stock import stock_bp
from app.extensions import db
from app.models.product import Product
from app.models.stock import Exhibition, PrintJob, Sale, SupplierBill
from app.services import stock_reports as reports
from app.services import stock_service as stock
from app.services.bill_reader import BillReadError, read_bill
from app.services.image_service import validate_image
from app.services.labels import format_inr, label_svg
from app.services.stock_service import StockError

ASSETS = ("app.js", "app.css", "print.js", "dashboard.js")
MAX_PHOTO_SIDE = 2000
LOCK_AFTER = 5
LOCK_SECONDS = 15 * 60

_failures: dict[str, list[float]] = {}
_failures_lock = threading.Lock()
_asset_version: str | None = None


# ── sign-in ────────────────────────────────────────────────────────────
def _password() -> str:
    return current_app.config.get("STOCK_PASSWORD") or ""


def _fingerprint(password: str) -> str:
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, b"stock-app:" + password.encode(), hashlib.sha256).hexdigest()[:32]


def signed_in() -> bool:
    password = _password()
    return bool(password) and hmac.compare_digest(str(session.get("stock_auth", "")), _fingerprint(password))


def _locked(ip: str) -> bool:
    now = time.monotonic()
    with _failures_lock:
        recent = [t for t in _failures.get(ip, []) if now - t < LOCK_SECONDS]
        _failures[ip] = recent
        return len(recent) >= LOCK_AFTER


def _record_failure(ip: str) -> None:
    with _failures_lock:
        _failures.setdefault(ip, []).append(time.monotonic())
        if len(_failures) > 5000:  # keep memory bounded
            _failures.clear()


def page_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _password():
            return render_template("stock/off.html"), 404
        if not signed_in():
            return redirect(url_for("stock.login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def api(fn):
    """JSON endpoint for the app: signed in, and writes carry the app's header."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _password():
            return jsonify(error="The stock app is switched off."), 404
        if not signed_in():
            return jsonify(error="signed_out"), 401
        # A custom header can't be sent cross-site without a CORS preflight,
        # which this API never allows, so it stops forged form posts.
        if request.method != "GET" and request.headers.get("X-Stock-App") != "1":
            return jsonify(error="Missing app header."), 400
        try:
            return fn(*args, **kwargs)
        except StockError as exc:
            db.session.rollback()
            return jsonify(error=str(exc)), 400

    return wrapper


@stock_bp.route("/stock/login", methods=["GET", "POST"])
def login():
    if not _password():
        return render_template("stock/off.html"), 404
    next_path = request.values.get("next") or "/stock"
    if not next_path.startswith("/stock") or next_path.startswith("//"):
        next_path = "/stock"
    error = None
    status = 200
    if request.method == "POST":
        ip = request.remote_addr or "unknown"
        if _locked(ip):
            error, status = "Too many wrong tries. Wait 15 minutes, then try again.", 429
        elif hmac.compare_digest(request.form.get("password", "").encode(), _password().encode()):
            session.clear()
            session.permanent = True
            session["stock_auth"] = _fingerprint(_password())
            return redirect(next_path)
        else:
            _record_failure(ip)
            time.sleep(1)
            error, status = "That password is not right.", 401
    response = Response(render_template("stock/login.html", error=error, next_path=next_path, version=asset_version()), status)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


@stock_bp.route("/stock/logout", methods=["POST"])
def logout():
    session.pop("stock_auth", None)
    return redirect(url_for("stock.login"))


# ── pages ──────────────────────────────────────────────────────────────
def asset_version() -> str:
    global _asset_version
    if _asset_version is None or current_app.debug:
        digest = hashlib.sha256()
        folder = os.path.join(current_app.static_folder, "stock")
        for name in ASSETS:
            with open(os.path.join(folder, name), "rb") as handle:
                digest.update(handle.read())
        _asset_version = digest.hexdigest()[:10]
    return _asset_version


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@stock_bp.route("/stock")
@stock_bp.route("/stock/")
@page_login_required
def app_shell():
    return _no_store(Response(render_template("stock/app.html", version=asset_version())))


@stock_bp.route("/stock/print")
@page_login_required
def print_station():
    return _no_store(Response(render_template("stock/print.html", version=asset_version())))


@stock_bp.route("/stock/dashboard")
@page_login_required
def dashboard():
    return _no_store(Response(render_template("stock/dashboard.html", version=asset_version())))


@stock_bp.route("/stock/reports/<kind>-<int:year>-<int:month>.csv")
@page_login_required
def report_csv(kind, year, month):
    makers = {"sales": reports.sales_csv, "purchases": reports.purchases_csv}
    if kind not in makers:
        abort(404)
    try:
        body = makers[kind](reports.month_key(year, month))
    except StockError:
        abort(404)
    response = Response(body, mimetype="text/csv")
    response.headers["Content-Disposition"] = f'attachment; filename="rangoli-{kind}-{year:04d}-{month:02d}.csv"'
    response.headers["Cache-Control"] = "no-store"
    return response


@stock_bp.route("/stock/sw.js")
def service_worker():
    body = render_template("stock/sw.js", version=asset_version())
    response = Response(body, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/stock"
    return response


@stock_bp.route("/stock/manifest.webmanifest")
def manifest():
    return jsonify({
        "name": "Rangoli Stock",
        "short_name": "Rangoli Stock",
        "start_url": "/stock",
        "scope": "/stock",
        "display": "standalone",
        "background_color": "#faf6f1",
        "theme_color": "#7a3b3f",
        "icons": [
            {"src": "/static/stock/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/stock/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/stock/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    })


@stock_bp.route("/stock/tag/<code>.svg")
@page_login_required
def tag_svg(code):
    pieces = stock._pieces_by_code([code])
    piece = next(iter(pieces.values()), None)
    if piece is None:
        abort(404)
    response = Response(label_svg(stock.label_dict(piece)), mimetype="image/svg+xml")
    response.headers["Cache-Control"] = "private, max-age=300"
    return response


@stock_bp.route("/bill/<token>")
def customer_bill(token):
    sale = Sale.query.filter_by(view_token=token).first() if len(token) <= 40 else None
    if sale is None:
        abort(404)
    response = Response(render_template(
        "stock/bill.html",
        sale=sale,
        shop=stock.shop_details(),
        day=stock.ist_day(sale.sold_at),
        inr=format_inr,
        payments=stock.PAYMENTS,
    ))
    response.headers["X-Robots-Tag"] = "noindex"
    response.headers["Cache-Control"] = "private, no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# ── API ────────────────────────────────────────────────────────────────
def _json() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise StockError("Send the details as JSON.")
    return data


def _photo_from_request() -> bytes:
    upload = request.files.get("photo")
    if upload is None:
        raise StockError("Add a photo.")
    raw = upload.read()
    try:
        image = PILImage.open(io.BytesIO(raw))
        image = ImageOps.exif_transpose(image)  # phone photos are often stored sideways
        image.thumbnail((MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=88)
        raw = buffer.getvalue()
    except Exception:
        raise StockError("That file is not a photo.")
    try:
        return validate_image(raw)
    except ValueError as exc:
        raise StockError(str(exc))


@stock_bp.route("/stock/api/sync")
@api
def api_sync():
    return jsonify(stock.sync_payload(request.args.get("since")))


@stock_bp.route("/stock/api/home")
@api
def api_home():
    return jsonify(stock.home_stats())


@stock_bp.route("/stock/api/ops", methods=["POST"])
@api
def api_ops():
    return jsonify(results=stock.apply_ops(_json().get("ops")))


@stock_bp.route("/stock/api/bills/read", methods=["POST"])
@api
def api_read_bill():
    jpeg = _photo_from_request()
    bill = SupplierBill(status="DRAFT", photo=jpeg)
    db.session.add(bill)
    db.session.commit()
    try:
        result = read_bill(jpeg)
        error = None
    except BillReadError as exc:
        result, error = {"supplier": "", "supplier_gstin": "", "bill_no": "", "bill_date": "", "total_inr": 0, "lines": []}, str(exc)
    bill.read_result = result
    db.session.commit()
    return jsonify(bill_id=bill.id, error=error, **result)


@stock_bp.route("/stock/api/bills", methods=["POST"])
@api
def api_save_bill():
    return jsonify(stock.save_bill(_json()))


@stock_bp.route("/stock/api/locations", methods=["POST"])
@api
def api_add_location():
    data = _json()
    return jsonify(stock.add_location(data.get("name", ""), data.get("kind", "SHOP")))


@stock_bp.route("/stock/api/exhibitions", methods=["GET", "POST"])
@api
def api_exhibitions():
    if request.method == "POST":
        return jsonify(stock.create_exhibition(_json()))
    return jsonify(exhibitions=stock.list_exhibitions())


def _exhibition(exhibition_id: int) -> Exhibition:
    ex = db.session.get(Exhibition, exhibition_id)
    if ex is None:
        raise StockError("That exhibition no longer exists.")
    return ex


@stock_bp.route("/stock/api/exhibitions/<int:exhibition_id>")
@api
def api_exhibition(exhibition_id):
    return jsonify(stock.exhibition_summary(_exhibition(exhibition_id)))


@stock_bp.route("/stock/api/exhibitions/<int:exhibition_id>/close", methods=["POST"])
@api
def api_close_exhibition(exhibition_id):
    return jsonify(stock.close_exhibition(_exhibition(exhibition_id)))


@stock_bp.route("/stock/api/print-jobs", methods=["GET", "POST"])
@api
def api_print_jobs():
    if request.method == "POST":
        return jsonify(stock.create_print_job(_json().get("codes")))
    return jsonify(jobs=stock.pending_print_jobs())


@stock_bp.route("/stock/api/print-jobs/<int:job_id>/done", methods=["POST"])
@api
def api_print_job_done(job_id):
    job = db.session.get(PrintJob, job_id)
    if job is None:
        raise StockError("That print job no longer exists.")
    return jsonify(stock.finish_print_job(job))


@stock_bp.route("/stock/api/printer")
@api
def api_printer():
    return jsonify(stock.printer_status())


@stock_bp.route("/stock/api/products/<dress_id>/photo", methods=["POST"])
@api
def api_product_photo(dress_id):
    product = Product.query.filter_by(dress_id=dress_id.strip().upper()).first()
    if product is None:
        raise StockError(f"No design called {dress_id}.")
    image = stock.set_product_photo(product, _photo_from_request())
    return jsonify(dress_id=product.dress_id, status=product.status, photo_url=image.url)


@stock_bp.route("/stock/api/shop", methods=["GET", "POST"])
@api
def api_shop():
    if request.method == "POST":
        return jsonify(stock.save_shop_details(_json()))
    return jsonify(stock.shop_details())


# ── owner's dashboard ──────────────────────────────────────────────────
@stock_bp.route("/stock/api/reports/month")
@api
def api_report_month():
    return jsonify(reports.month_report(request.args.get("month")))


@stock_bp.route("/stock/api/reports/costs", methods=["POST"])
@api
def api_report_costs():
    return jsonify(reports.save_month_costs(_json()))


@stock_bp.route("/stock/api/reports/pieces")
@api
def api_report_pieces():
    args = request.args
    return jsonify(reports.pieces_list(args.get("q", ""), args.get("status", ""), args.get("place", "")))


@stock_bp.route("/stock/api/reports/suppliers")
@api
def api_report_suppliers():
    return jsonify(suppliers=reports.supplier_table())


@stock_bp.route("/stock/api/reports/exhibitions")
@api
def api_report_exhibitions():
    return jsonify(exhibitions=stock.list_exhibitions())


@stock_bp.route("/stock/api/reports/customers")
@api
def api_report_customers():
    return jsonify(reports.customers())
