"""Rangoli Stock: the shop's phone app, the owner's dashboard and bills.

Pages and a small JSON API under /stock. The shop password (STOCK_PASSWORD)
opens the workers' Purchase and Sale views. Master (inventory, exhibitions,
counts, profit and GST) also needs the owner's password
(STOCK_OWNER_PASSWORD), or Face ID set up while it was open, and locks again
after 10 idle minutes. The customer's
GST bill is public at /bill/<token>.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import os
import secrets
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
from sqlalchemy.exc import DataError, IntegrityError
from werkzeug.exceptions import RequestEntityTooLarge

from app.blueprints.stock import stock_bp
from app.extensions import db
from app.models.image import Image as ProductImage
from app.models.product import Product
from app.models.settings import Settings
from app.models.sign_in_failure import SignInFailure
from app.models.stock import Exhibition, Sale, SupplierBill
from app.services import owner_passkeys as passkeys
from app.services import stock_edits as edits
from app.services import stock_reports as reports
from app.services import stock_returns as returns
from app.services import site_stats
from app.services import stock_service as stock
from app.services.bill_reader import BillReadError, read_bill
from app.services.image_service import validate_image
from app.services.labels import format_inr, label_svg
from app.services.stock_service import StockError

ASSETS = ("app.js", "app.css", "dashboard.js", "bt-print.js", "scan.js", "faceid.js")
# The shop's app lives at /team (Purchase and Sale, for everyone) and the
# owner's at /master (Master on a phone, the dashboard on a laptop). Both use
# the API under /team/api. Old /stock addresses are sent on.
TEAM = "/team"
MASTER = "/master"
APP_NAMES = {"team": "Rangoli Team", "master": "Rangoli Master"}
MAX_PHOTO_SIDE = 2000
LOCK_AFTER = 5
LOCK_SECONDS = 15 * 60
LOCK_TOTAL_AFTER = 30  # wrong tries from anyone, whatever address they claim
OWNER_IDLE_SECONDS = 10 * 60
GRANT_SECONDS = 7 * 24 * 3600  # how long an owner's queued offline change stays valid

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


def _keep_signed_in() -> None:
    """The sign-in lasts PERMANENT_SESSION_LIFETIME from the last day it was
    used. Answers only send the cookie back when the session changed (see
    SESSION_REFRESH_EACH_REQUEST in config.py), so it changes once a day."""
    today = int(time.time() // 86400)
    if session.get("stock_day") != today:
        session["stock_day"] = today


# Wrong tries wait in the database, so every server process counts the same
# ones. `ip` is "owner:<address>" for Master's lock, else the shop sign-in's
# address. Each sign-in also has a total over every address, since the
# address can be forged.
def _scope(ip: str) -> str:
    return "owner" if ip.startswith("owner:") else "shop"


def _who(ip: str) -> str:
    return hashlib.sha256(ip.encode()).hexdigest()  # not the address itself


def _locked(ip: str) -> bool:
    recent = SignInFailure.query.filter(SignInFailure.at > time.time() - LOCK_SECONDS)
    return (recent.filter_by(who=_who(ip)).count() >= LOCK_AFTER
            or recent.filter_by(scope=_scope(ip)).count() >= LOCK_TOTAL_AFTER)


def _record_failure(ip: str) -> None:
    now = time.time()
    SignInFailure.query.filter(SignInFailure.at <= now - LOCK_SECONDS).delete(synchronize_session=False)
    db.session.add(SignInFailure(scope=_scope(ip), who=_who(ip), at=now))
    db.session.commit()


# ── the owner's lock on Master ─────────────────────────────────────────
def _owner_password() -> str:
    return current_app.config.get("STOCK_OWNER_PASSWORD") or ""


def owner_setup() -> str:
    """'ready', 'missing' (no owner password yet) or 'same' (it equals the shop password)."""
    password = _owner_password()
    if not password:
        return "missing"
    if hmac.compare_digest(password.encode(), _password().encode()):
        return "same"
    return "ready"


def _owner_fingerprint() -> str:
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, b"stock-owner:" + _owner_password().encode(), hashlib.sha256).hexdigest()[:32]


REVOKED = "stock_owner_revoked:"


def lock_owner(revoke: bool = False) -> None:
    """Lock Master on this device. With revoke, the server also remembers that
    this unlock is over: the session lives in a cookie, and a request that was
    already on its way (a background sync) would otherwise send back the old,
    unlocked cookie and quietly undo the lock."""
    unlock_id = session.pop("stock_owner_id", None)
    session.pop("stock_owner", None)
    session.pop("stock_owner_until", None)
    if revoke and unlock_id:
        now = int(time.time())
        key = REVOKED + str(unlock_id)[:40]
        try:
            if db.session.get(Settings, key) is None:  # revoked already: nothing to add
                db.session.add(Settings(key=key, value=str(now)))
            # An unlock can't outlive 10 idle minutes, so a day of history is plenty.
            # The delete flushes the new row first, so it is inside the try too.
            Settings.query.filter(
                Settings.key.like(REVOKED + "%"), Settings.value < str(now - 24 * 3600)
            ).delete(synchronize_session=False)
            db.session.commit()
        except IntegrityError:  # another request revoked it at the same moment
            db.session.rollback()


def _revoked(unlock_id) -> bool:
    return db.session.get(Settings, REVOKED + str(unlock_id)[:40]) is not None


def owner_unlocked(touch: bool = True) -> bool:
    """Is Master unlocked on this device? Each use keeps it open another 10
    minutes, except the dashboard's background refresh."""
    if owner_setup() != "ready" or not signed_in():
        return False
    if not hmac.compare_digest(str(session.get("stock_owner", "")), _owner_fingerprint()):
        return False
    unlock_id = session.get("stock_owner_id")
    if not unlock_id or _revoked(unlock_id):
        lock_owner()
        return False
    until = session.get("stock_owner_until")
    now = time.time()
    if not isinstance(until, (int, float)) or until < now:
        lock_owner()
        return False
    if touch and request.headers.get("X-Stock-Background") != "1":
        session["stock_owner_until"] = now + OWNER_IDLE_SECONDS
    return True


def _grant_for(issued: int) -> str:
    key = current_app.config["SECRET_KEY"].encode()
    signed = f"stock-owner-grant:{issued}:{_owner_fingerprint()}".encode()
    return f"{issued}.{hmac.new(key, signed, hashlib.sha256).hexdigest()[:32]}"


def grant_ok(grant) -> bool:
    """A grant lets a count or a show scan that the owner queued while offline
    be saved later, after Master has locked again."""
    if owner_setup() != "ready" or not isinstance(grant, str):
        return False
    issued, _, _sig = grant.partition(".")
    if not issued.isdigit():
        return False
    age = time.time() - int(issued)
    if not -300 <= age <= GRANT_SECONDS:
        return False
    return hmac.compare_digest(grant, _grant_for(int(issued)))


def _faceid_offered() -> bool:
    """Is Face ID set up for Master under today's owner password? Asked
    before unlocking, so it is only ever yes or no."""
    return owner_setup() == "ready" and passkeys.any_valid(_owner_fingerprint())


def owner_status(touch: bool = False) -> dict:
    unlocked = owner_unlocked(touch=touch)
    data = {"setup": owner_setup(), "unlocked": unlocked, "idle_minutes": OWNER_IDLE_SECONDS // 60, "faceid": _faceid_offered()}
    if unlocked:
        data["until"] = session["stock_owner_until"]
        data["grant"] = _grant_for(int(time.time()))
    return data


TOO_MANY = "Too many wrong tries. Wait 15 minutes, then try again."
FACEID_FAILED = "Face ID didn't work. Use the owner password."


def _owner_ip() -> str:
    """The key for wrong owner tries: the password and Face ID share it."""
    return "owner:" + (request.remote_addr or "unknown")


def _setup_problem() -> str | None:
    setup = owner_setup()
    if setup == "missing":
        return "Master has no owner password yet. Set STOCK_OWNER_PASSWORD on the server first."
    if setup == "same":
        return "The owner password must be different from the shop password. Change STOCK_OWNER_PASSWORD on the server."
    return None


def _unlock_owner() -> None:
    """Open Master on this device, the same way for the password and Face ID."""
    session["stock_owner"] = _owner_fingerprint()
    session["stock_owner_id"] = secrets.token_hex(12)
    session["stock_owner_until"] = time.time() + OWNER_IDLE_SECONDS


def _check_owner_password(password: str) -> str | None:
    """None when this is the owner password, else what to say. A wrong one is
    a wrong try."""
    problem = _setup_problem()
    if problem:
        return problem
    ip = _owner_ip()
    if _locked(ip):
        return TOO_MANY
    if hmac.compare_digest(str(password or "").encode(), _owner_password().encode()):
        return None
    _record_failure(ip)
    time.sleep(1)
    return "That is not the owner password."


def _try_owner_password(password: str) -> str | None:
    """Unlock Master. Returns an error message, or None when unlocked."""
    error = _check_owner_password(password)
    if error is None:
        _unlock_owner()
    return error


def _try_owner_faceid(credential) -> str | None:
    """Unlock Master with a Face ID answer. Returns an error message, or None
    when unlocked. A failed check is a wrong try, like a wrong password."""
    problem = _setup_problem()
    if problem:
        return problem
    ip = _owner_ip()
    if _locked(ip):
        return TOO_MANY
    # The challenge waits on the server and works once, so the same answer
    # sent again (say with an old copy of the cookie) finds nothing.
    try:
        challenge = passkeys.take_challenge(passkeys.UNLOCK, credential)
    except passkeys.TooLate:
        return "Face ID took too long. Try again."
    if challenge is not None and passkeys.check_unlock(_owner_fingerprint(), credential, challenge):
        _unlock_owner()
        return None
    _record_failure(ip)
    time.sleep(1)
    return FACEID_FAILED


def _safe_next(value, default: str) -> str:
    """Only a path inside the two apps; anything else goes to the default."""
    value = str(value or "")
    if value.startswith("//") or not (value == TEAM or value == MASTER or value.startswith((f"{TEAM}/", f"{TEAM}#", f"{MASTER}/", f"{MASTER}#", f"{TEAM}?", f"{MASTER}?"))):
        return default
    return value


def page_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _password():
            return render_template("stock/off.html"), 404
        if not signed_in():
            return redirect(url_for("stock.login", next=request.path))
        _keep_signed_in()
        return fn(*args, **kwargs)

    return wrapper


def owner_page(fn):
    """A page for the owner: signed in, and Master unlocked on this device."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not owner_unlocked():
            return redirect(url_for("stock.unlock", next=request.path))
        return fn(*args, **kwargs)

    return page_login_required(wrapper)


def api(fn):
    """JSON endpoint for the app: signed in, and writes carry the app's header."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not _password():
            return jsonify(error="The stock app is switched off."), 404
        if not signed_in():
            return jsonify(error="signed_out"), 401
        _keep_signed_in()
        # A custom header can't be sent cross-site without a CORS preflight,
        # which this API never allows, so it stops forged form posts.
        if request.method != "GET" and request.headers.get("X-Stock-App") != "1":
            return jsonify(error="Missing app header."), 400
        try:
            return fn(*args, **kwargs)
        except StockError as exc:
            db.session.rollback()
            return jsonify(error=str(exc)), 400
        except (OverflowError, DataError):  # an id too big for the database
            db.session.rollback()
            return jsonify(error="Not found."), 404

    return wrapper


def owner_api(fn):
    """JSON endpoint for Master: everything api() checks, plus the owner's unlock."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not owner_unlocked():
            return jsonify(error="owner_locked", owner=owner_status()), 403
        return fn(*args, **kwargs)

    return api(wrapper)


@stock_bp.route(f"{TEAM}/login", methods=["GET", "POST"])
def login():
    if not _password():
        return render_template("stock/off.html"), 404
    next_path = _safe_next(request.values.get("next"), TEAM)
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
            _keep_signed_in()
            return redirect(next_path)
        else:
            _record_failure(ip)
            time.sleep(1)
            error, status = "That password is not right.", 401
    response = Response(render_template("stock/login.html", error=error, next_path=next_path, version=asset_version(), app="team"), status)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


@stock_bp.route(f"{TEAM}/logout", methods=["POST"])
def logout():
    lock_owner(revoke=True)
    session.pop("stock_auth", None)
    return redirect(url_for("stock.login"))


@stock_bp.route(f"{MASTER}/unlock", methods=["GET", "POST"])
@page_login_required
def unlock():
    """The owner's password, for the dashboard on the laptop. The phone app
    unlocks Master through the API instead."""
    next_path = _safe_next(request.values.get("next"), f"{MASTER}/dashboard")
    error, status = None, 200
    if request.method == "POST":
        error = _try_owner_password(request.form.get("password", ""))
        if error is None:
            return redirect(next_path)
        status = 429 if error.startswith("Too many") else 401
    elif owner_setup() != "ready":
        error = _try_owner_password("")
    response = Response(render_template(
        "stock/unlock.html", error=error, next_path=next_path, setup=owner_setup(), version=asset_version(), app="master",
        faceid=_faceid_offered(),
    ), status)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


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


@stock_bp.route(TEAM)
@stock_bp.route(f"{TEAM}/")
@page_login_required
def app_shell():
    """Purchase and Sale, for everyone in the shop."""
    return _no_store(Response(render_template("stock/app.html", version=asset_version(), app="team")))


@stock_bp.route(MASTER)
@stock_bp.route(f"{MASTER}/")
@page_login_required
def master_shell():
    """Master, for the owner, on a phone. It asks for the owner's password
    itself; on a laptop the page moves on to the dashboard."""
    return _no_store(Response(render_template("stock/app.html", version=asset_version(), app="master")))


@stock_bp.route(f"{MASTER}/dashboard")
@owner_page
def dashboard():
    return _no_store(Response(render_template("stock/dashboard.html", version=asset_version(), app="master")))


@stock_bp.route(f"{MASTER}/reports/<kind>-<int:year>-<int:month>.csv")
@owner_page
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


@stock_bp.route(f"{TEAM}/sw.js", defaults={"app": "team"})
@stock_bp.route(f"{MASTER}/sw.js", defaults={"app": "master"})
def service_worker(app):
    base = MASTER if app == "master" else TEAM
    body = render_template("stock/sw.js", version=asset_version(), base=base, app=app)
    response = Response(body, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = base
    return response


@stock_bp.route("/stock/sw.js")
def retired_service_worker():
    """The app moved from /stock to /team and /master. Phones that saved the
    old app fetch this on their next visit: it clears the old copy and steps
    aside, so the page reloads from the server and is sent on."""
    body = (
        "// Rangoli: the app moved to /team and /master; this retires the old /stock copy.\n"
        "self.addEventListener('install', () => self.skipWaiting());\n"
        "self.addEventListener('activate', (event) => {\n"
        "  event.waitUntil((async () => {\n"
        "    const keys = await caches.keys();\n"
        "    await Promise.all(keys.filter((k) => k.startsWith('rangoli-stock-')).map((k) => caches.delete(k)));\n"
        "    await self.registration.unregister();\n"
        "    const windows = await self.clients.matchAll({ type: 'window' });\n"
        "    windows.forEach((w) => w.navigate(w.url));\n"
        "  })());\n"
        "});\n"
    )
    response = Response(body, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    return response


@stock_bp.route(f"{TEAM}/manifest.webmanifest", defaults={"app": "team"})
@stock_bp.route(f"{MASTER}/manifest.webmanifest", defaults={"app": "master"})
def manifest(app):
    base = MASTER if app == "master" else TEAM
    name = APP_NAMES[app]
    return jsonify({
        "name": name,
        "short_name": name,
        "start_url": base,
        "scope": base,
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#ffffff",
        "icons": [
            {"src": "/static/stock/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/stock/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/stock/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    })


@stock_bp.route(f"{TEAM}/tag/<code>.svg")
@page_login_required
def tag_svg(code):
    pieces = stock._pieces_by_code([code])
    piece = next(iter(pieces.values()), None)
    if piece is None:
        abort(404)
    response = Response(label_svg(stock.label_dict(piece)), mimetype="image/svg+xml")
    response.headers["Cache-Control"] = "private, max-age=300"
    return response


# ── the old /stock addresses ───────────────────────────────────────────
_OLD_OWNER_PAGES = ("dashboard", "unlock", "reports/")


@stock_bp.route("/stock/<path:rest>", methods=["GET", "POST"])
def old_address(rest):
    """Bookmarks, saved phone apps and bill links made before the move.
    308 keeps the method and body, so a phone still running the old page
    can send its waiting sales on."""
    base = MASTER if rest.startswith(_OLD_OWNER_PAGES) else TEAM
    target = f"{base}/{rest}" if rest else base
    if request.query_string:
        target += "?" + request.query_string.decode("latin-1")
    return redirect(target, code=308)


@stock_bp.route("/stock", methods=["GET", "POST"], strict_slashes=False)
def old_home():
    return old_address("")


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
        phone=reports.format_phone,
        ist_day=stock.ist_day,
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
    try:
        upload = request.files.get("photo")
    except RequestEntityTooLarge:
        # Over MAX_CONTENT_LENGTH. The app sends a smaller copy, so this is a
        # phone that couldn't make one: say so in words, not as a bare 413.
        raise StockError("That photo is too big to send. Take a new photo with the camera.") from None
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
        raise StockError("That file is not a photo.") from None
    try:
        return validate_image(raw)
    except ValueError as exc:
        raise StockError(str(exc)) from None


@stock_bp.route("/team/api/sync")
@api
def api_sync():
    return jsonify(stock.sync_payload(request.args.get("since")))


@stock_bp.route("/team/api/home")
@api
def api_home():
    return jsonify(stock.home_stats(owner=False))


@stock_bp.route("/team/api/sales/find")
@api
def api_find_bills():
    # The Exchange screen: a scanned tag, bill number, WhatsApp number or name.
    return jsonify(bills=stock.find_bills(request.args.get("q", "")))


@stock_bp.route("/team/api/master")
@owner_api
def api_master():
    return jsonify(stock.home_stats(owner=True))


@stock_bp.route("/team/api/owner")
@api
def api_owner():
    # ?touch=1: the owner is using Master on the phone without calling the
    # server (scanning a rack), so keep it unlocked.
    return jsonify(owner_status(touch=request.args.get("touch") == "1"))


def _owner_refused(error: str):
    # Not 401: the app reads 401 as "signed out of the shop".
    status = 429 if error == TOO_MANY else (409 if owner_setup() != "ready" else 400)
    return jsonify(error=error, owner=owner_status()), status


@stock_bp.route("/team/api/owner/unlock", methods=["POST"])
@api
def api_owner_unlock():
    error = _try_owner_password(_json().get("password", ""))
    if error:
        return _owner_refused(error)
    return jsonify(owner_status())


# ── Face ID (a passkey) for Master ─────────────────────────────────────
@stock_bp.route("/team/api/owner/faceid/options", methods=["POST"])
@api
def api_owner_faceid_options():
    """Unlocking with Face ID, step 1: what the phone asks Face ID to sign."""
    error = _setup_problem() or (TOO_MANY if _locked(_owner_ip()) else None)
    if error:
        return _owner_refused(error)
    return jsonify(passkeys.unlock_options(_owner_fingerprint()))


@stock_bp.route("/team/api/owner/faceid", methods=["POST"])
@api
def api_owner_faceid():
    """Step 2: Face ID's answer. Right, and Master opens as with the password."""
    error = _try_owner_faceid(_json().get("credential"))
    if error:
        return _owner_refused(error)
    return jsonify(owner_status())


def _passkey_list():
    return jsonify(passkeys=[passkeys.as_dict(p) for p in passkeys.valid_passkeys(_owner_fingerprint())])


@stock_bp.route("/team/api/owner/passkeys/options", methods=["POST"])
@owner_api
def api_passkey_options():
    """Setting Face ID up on this device, step 1 (Master is open). It needs
    the owner password again: Master left open on the shop laptop must not be
    enough to add a Face ID that keeps opening it. The setup challenge is only
    made after that, so step 2 needs it too."""
    error = _check_owner_password(_json().get("password", ""))
    if error:
        return _owner_refused(error)
    return jsonify(passkeys.setup_options(_owner_fingerprint(), session["stock_owner_id"]))


@stock_bp.route("/team/api/owner/passkeys", methods=["GET", "POST"])
@owner_api
def api_passkeys():
    if request.method == "POST":
        credential = _json().get("credential")
        return jsonify(passkeys.save_passkey(
            _owner_fingerprint(), credential, request.headers.get("User-Agent", ""), session["stock_owner_id"]
        ))
    return _passkey_list()


@stock_bp.route("/team/api/owner/passkeys/<int:passkey_id>", methods=["DELETE"])
@owner_api
def api_remove_passkey(passkey_id):
    passkeys.remove_passkey(passkey_id)
    return _passkey_list()


@stock_bp.route("/team/api/owner/lock", methods=["POST"])
@api
def api_owner_lock():
    lock_owner(revoke=True)
    return jsonify(owner_status())


@stock_bp.route("/team/api/ops", methods=["POST"])
@api
def api_ops():
    ops = _json().get("ops")
    if not isinstance(ops, list) or len(ops) > 200:
        raise StockError("Send between 1 and 200 changes at a time.")
    owner_now = None
    results = []
    for op in ops:
        op = op if isinstance(op, dict) else {}
        if isinstance(op.get("kind"), str) and op["kind"] in stock.OWNER_OPS:
            if owner_now is None:
                owner_now = owner_unlocked()
            if not (owner_now or grant_ok(op.get("grant"))):
                results.append({
                    "ref": str(op.get("ref") or ""), "kind": op.get("kind"), "ok": False,
                    "error": "Only the owner can do this. Unlock Master and do it again.",
                })
                continue
        results.append(stock.apply_op(op))
    return jsonify(results=results)


@stock_bp.route("/team/api/bills/read", methods=["POST"])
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
    # Use the shop's name for a known supplier ("M/S SHREE CREATION" → "Shree Creation"),
    # so the picker preselects it instead of offering a new supplier.
    known = stock.find_supplier(result.get("supplier", ""), result.get("supplier_gstin", ""))
    if known and known.name != result.get("supplier"):
        result = {**result, "supplier": known.name, "supplier_printed": result.get("supplier", "")}
    bill.read_result = result
    db.session.commit()
    return jsonify(bill_id=bill.id, error=error, **result)


@stock_bp.route("/team/api/bills", methods=["POST"])
@api
def api_save_bill():
    return jsonify(stock.save_bill(_json()))


# ── Purchase → Return: goods going back to a supplier ──────────────────
# For everyone in the shop, like Purchase (which shows costs too). Online only.
@stock_bp.route("/team/api/returns/piece/<code>")
@api
def api_return_piece(code):
    return jsonify(returns.return_piece(code))


@stock_bp.route("/team/api/returns", methods=["GET", "POST"])
@api
def api_returns():
    if request.method == "POST":
        return jsonify(returns.save_return(_json()))
    return jsonify(returns.recent_returns())


@stock_bp.route("/team/api/returns/<int:return_id>/undo", methods=["POST"])
@api
def api_undo_return(return_id):
    return jsonify(returns.undo_return(return_id))


@stock_bp.route("/team/api/locations", methods=["POST"])
@owner_api
def api_add_location():
    data = _json()
    return jsonify(stock.add_location(data.get("name", ""), data.get("kind", "SHOP")))


@stock_bp.route("/team/api/exhibitions", methods=["GET", "POST"])
@owner_api
def api_exhibitions():
    if request.method == "POST":
        return jsonify(stock.create_exhibition(_json()))
    return jsonify(exhibitions=stock.list_exhibitions())


def _exhibition(exhibition_id: int) -> Exhibition:
    ex = db.session.get(Exhibition, exhibition_id)
    if ex is None:
        raise StockError("That exhibition no longer exists.")
    return ex


@stock_bp.route("/team/api/exhibitions/<int:exhibition_id>")
@owner_api
def api_exhibition(exhibition_id):
    return jsonify(stock.exhibition_summary(_exhibition(exhibition_id)))


@stock_bp.route("/team/api/exhibitions/<int:exhibition_id>/close", methods=["POST"])
@owner_api
def api_close_exhibition(exhibition_id):
    return jsonify(stock.close_exhibition(_exhibition(exhibition_id)))


@stock_bp.route("/team/api/products/<dress_id>/photo", methods=["POST"])
@api
def api_product_photo(dress_id):
    product = Product.query.filter_by(dress_id=dress_id.strip().upper()).first()
    if product is None:
        raise StockError(f"No design called {dress_id}.")
    image = stock.set_product_photo(product, _photo_from_request())
    return jsonify(dress_id=product.dress_id, status=product.status, photo_url=image.url)


@stock_bp.route("/team/api/shop", methods=["GET", "POST"])
@api
def api_shop():
    if request.method == "POST":
        if not owner_unlocked():
            return jsonify(error="owner_locked", owner=owner_status()), 403
        return jsonify(stock.save_shop_details(_json()))
    return jsonify(stock.shop_details())


# ── owner's dashboard ──────────────────────────────────────────────────
@stock_bp.route("/team/api/reports/month")
@owner_api
def api_report_month():
    return jsonify(reports.month_report(request.args.get("month")))


@stock_bp.route("/team/api/reports/costs", methods=["POST"])
@owner_api
def api_report_costs():
    return jsonify(reports.save_month_costs(_json()))


@stock_bp.route("/team/api/reports/pieces")
@owner_api
def api_report_pieces():
    args = request.args
    return jsonify(reports.pieces_list(args.get("q", ""), args.get("status", ""), args.get("place", "")))


@stock_bp.route("/team/api/reports/suppliers")
@owner_api
def api_report_suppliers():
    return jsonify(suppliers=reports.supplier_table(), codes=stock.supplier_codes())


@stock_bp.route("/team/api/suppliers/<int:supplier_id>/code", methods=["POST"])
@owner_api
def api_supplier_code(supplier_id):
    return jsonify(stock.set_supplier_code(supplier_id, _json().get("code")))


@stock_bp.route("/team/api/reports/exhibitions")
@owner_api
def api_report_exhibitions():
    return jsonify(exhibitions=stock.list_exhibitions())


@stock_bp.route("/team/api/reports/customers")
@owner_api
def api_report_customers():
    return jsonify(reports.customers())


@stock_bp.route("/team/api/reports/website")
@owner_api
def api_report_website():
    return jsonify(site_stats.website_report(request.args.get("days")))


# ── laptop: change a piece, put a design on the website, fix a sale ─────
@stock_bp.route("/team/api/pieces/<code>", methods=["GET", "POST"])
@owner_api
def api_piece(code):
    if request.method == "POST":
        return jsonify(edits.edit_piece(code, _json()))
    return jsonify(edits.piece_detail(code))


@stock_bp.route("/team/api/pieces/<code>/remove", methods=["POST"])
@owner_api
def api_remove_piece(code):
    return jsonify(edits.remove_piece(code))


@stock_bp.route("/team/api/products/<dress_id>/website", methods=["POST"])
@owner_api
def api_product_website(dress_id):
    return jsonify(edits.set_on_website(dress_id, bool(_json().get("on"))))


@stock_bp.route("/team/api/products/<dress_id>/photo", methods=["GET"])
@api
def api_product_photo_file(dress_id):
    """The design's photo for the app, even before it is on the website."""
    product = Product.query.filter_by(dress_id=dress_id.strip().upper()).first()
    image = None
    if product is not None:
        image = (
            product.images.filter_by(type="ORIGINAL", status="READY")
            .filter(ProductImage.image_data.isnot(None))
            .options(db.undefer(ProductImage.image_data))
            .order_by(ProductImage.version.desc())
            .first()
        )
    if image is None:
        abort(404)
    response = Response(image.image_data, mimetype="image/jpeg")
    response.headers["Cache-Control"] = "private, max-age=86400"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@stock_bp.route("/team/api/sales")
@owner_api
def api_sales():
    return jsonify(edits.sales_list(request.args.get("q", "")))


@stock_bp.route("/team/api/sales/<int:sale_id>")
@owner_api
def api_sale(sale_id):
    return jsonify(edits.sale_detail(sale_id))


@stock_bp.route("/team/api/sales/<int:sale_id>/fix", methods=["POST"])
@owner_api
def api_fix_sale(sale_id):
    return jsonify(edits.fix_sale(sale_id, _json()))


@stock_bp.route("/team/api/sales/<int:sale_id>/cancel", methods=["POST"])
@owner_api
def api_cancel_sale(sale_id):
    return jsonify(edits.cancel_sale(sale_id))
