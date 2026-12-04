"""Rangoli Team and Master over HTTP: the less-travelled paths.

The app switched off, Master's lock (wrong tries, a setup that isn't ready, two
locks at once), grants on queued changes, batches of changes, photos, places,
shows and the shop's details.
"""
import io

import pytest
from PIL import Image as PILImage

from app import create_app
from app.blueprints.stock import views
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.settings import Settings
from app.models.stock import AppliedOp, Exhibition, Piece, StockLocation
from app.services import image_service
from app.services import stock_service as stock

PASSWORD = "shop-password-for-view-tests"
OWNER = "owner-password-for-view-tests"
BASE = "http://localhost:5000"
HEADERS = {"X-Stock-App": "1"}
OWNER_ONLY = "Only the owner can do this. Unlock Master and do it again."


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("views_coverage") / "store.db"
    config = type("ViewsCoverageConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_path}", "APP_URL": BASE, "GEMINI_API_KEY": "",
        "SECRET_KEY": "secret-key-for-view-tests", "STOCK_PASSWORD": PASSWORD, "STOCK_OWNER_PASSWORD": OWNER,
    })
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(config_map, "views-coverage", config)
        flask_app = create_app("views-coverage")
    with flask_app.app_context():
        db.create_all()
        stock.ensure_default_locations()  # as the phone's first sync does
    return flask_app


@pytest.fixture
def fresh_limits(monkeypatch):
    """No wrong tries left over from other tests, and no one-second waits."""
    monkeypatch.setattr(views.time, "sleep", lambda seconds: None)

    def clear():
        with views._failures_lock:
            views._failures.clear()
            for scope in views._total_failures:
                views._total_failures[scope] = []

    clear()
    yield
    clear()


def signed_in(app):
    client = app.test_client()
    assert client.post("/team/login", data={"password": PASSWORD}).status_code == 302
    return client


def unlock(client):
    response = client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS)
    assert response.status_code == 200, response.json
    return response.json


def new_stock(app, quantity=1):
    with app.app_context():
        return stock.save_bill({
            "supplier": "View Coverage Suppliers", "bill_no": f"V-{stock.secrets.token_hex(3)}",
            "bill_date": "2026-08-03", "total_inr": 0,
            "lines": [{"title": "Salwar suit", "hsn": "6204", "quantity": quantity, "cost_inr": 2095,
                       "gst_rate": 5, "price_inr": 3800}],
        })


def picture(size, mode="RGB", kind="PNG"):
    out = io.BytesIO()
    PILImage.new(mode, size).save(out, kind)
    return out.getvalue()


def move(code, rack, **fields):
    return {"ref": stock.secrets.token_hex(12), "kind": "move", "to_location_id": rack, "codes": [code], **fields}


# ── switched off ───────────────────────────────────────────────────────
def test_with_no_shop_password_the_app_is_off(app, monkeypatch):
    client = signed_in(app)  # signed in while the app was on
    monkeypatch.setitem(app.config, "STOCK_PASSWORD", "")
    for path in ("/team", "/team/login", "/master/dashboard"):
        page = client.get(path)
        assert page.status_code == 404 and "Rangoli Team is switched off" in page.text, path
    for method, path in (("get", "/team/api/home"), ("post", "/team/api/ops")):
        response = getattr(client, method)(path, json={"ops": []}, headers=HEADERS)
        assert response.status_code == 404 and response.json == {"error": "The stock app is switched off."}, path

    # An empty password must never sign anyone in.
    stranger = app.test_client()
    assert stranger.post("/team/login", data={"password": ""}).status_code == 404
    with stranger.session_transaction() as sess:
        assert "stock_auth" not in sess


# ── Master's lock ──────────────────────────────────────────────────────
@pytest.mark.parametrize("owner_password, message", [
    ("", "Master has no owner password yet. Set STOCK_OWNER_PASSWORD on the server first."),
    (PASSWORD, "The owner password must be different from the shop password. Change STOCK_OWNER_PASSWORD on the server."),
])
def test_the_unlock_page_says_why_master_is_shut(app, monkeypatch, fresh_limits, owner_password, message):
    client = signed_in(app)
    monkeypatch.setitem(app.config, "STOCK_OWNER_PASSWORD", owner_password)
    page = client.get("/master/unlock")
    assert page.status_code == 200 and f'<p class="error" role="alert">{message}</p>' in page.text
    assert '<button class="btn btn-primary btn-block" type="submit" disabled>' in page.text
    assert page.headers["X-Frame-Options"] == "DENY" and page.headers["Cache-Control"] == "no-store"
    assert not any(views._failures.values()) and views._total_failures["owner"] == []  # opening it is not a wrong try


def test_five_wrong_owner_passwords_shut_master_for_that_address(app, fresh_limits):
    client = signed_in(app)
    phone = {"REMOTE_ADDR": "10.20.0.1"}

    def try_owner(password, addr=phone):
        return client.post("/team/api/owner/unlock", json={"password": password}, headers=HEADERS, environ_overrides=addr)

    for _ in range(views.LOCK_AFTER):
        wrong = try_owner("a guess")
        assert wrong.status_code == 400 and wrong.json["error"] == "That is not the owner password."
    locked = try_owner(OWNER)  # even the right password waits now
    assert locked.status_code == 429
    assert locked.json["error"] == "Too many wrong tries. Wait 15 minutes, then try again."
    assert locked.json["owner"]["unlocked"] is False
    page = client.post("/master/unlock", data={"password": OWNER}, environ_overrides=phone)
    assert page.status_code == 429 and "Too many wrong tries" in page.text
    assert client.get("/team/api/master", environ_overrides=phone).status_code == 403

    assert try_owner(OWNER, {"REMOTE_ADDR": "10.20.0.2"}).status_code == 200  # another address isn't held up


def test_two_locks_at_the_same_moment_are_not_a_500(app, monkeypatch):
    """The lock button and a sync already on its way carry the same unlocked
    cookie, and both lock Master. The second to save the revocation finds the
    first one's row."""
    client = signed_in(app)
    unlock(client)
    cookie = client.get_cookie("session").value
    with client.session_transaction() as sess:
        key = views.REVOKED + sess["stock_owner_id"]
    other = app.test_client()
    other.set_cookie("session", cookie)

    real_get = db.session.get
    landed = []

    def get(entity, ident, *args, **kwargs):
        found = real_get(entity, ident, *args, **kwargs)
        if not landed and entity is Settings and ident == key:
            landed.append(True)
            with app.app_context():  # its own request, its own database session
                landed.append(other.post("/team/api/owner/lock", headers=HEADERS))
        return found

    monkeypatch.setattr(db.session, "get", get)
    response = client.post("/team/api/owner/lock", headers=HEADERS)
    monkeypatch.undo()

    assert landed[1].status_code == 200 and landed[1].json["unlocked"] is False
    assert response.status_code == 200 and response.json["unlocked"] is False
    with app.app_context():
        assert Settings.query.filter_by(key=key).count() == 1
    client.set_cookie("session", cookie)  # the old, unlocked cookie
    assert client.get("/team/api/master").status_code == 403


# ── changes queued on the phone ────────────────────────────────────────
def test_a_grant_lets_only_its_own_change_through(app):
    first, second = new_stock(app, quantity=2)["codes"]
    with app.app_context():
        rack = stock.add_location("Grant shelf")["id"]
    client = signed_in(app)
    grant = unlock(client)["grant"]
    client.post("/team/api/owner/lock", headers=HEADERS)

    signature = grant.partition(".")[2]
    ops = [
        move(first, rack, grant=grant),  # queued while Master was open
        move(second, rack),  # no grant, and Master is locked now
        move(second, rack, grant=f"1e9.{signature}"),  # the time isn't a whole number
        move(second, rack, grant=""),
    ]
    results = client.post("/team/api/ops", json={"ops": ops}, headers=HEADERS).json["results"]
    assert results[0]["ok"] is True and results[0]["moved"] == [first]
    assert results[1:] == [{"ref": op["ref"], "kind": "move", "ok": False, "error": OWNER_ONLY} for op in ops[1:]]
    with app.app_context():
        assert {p.code: p.location_id == rack for p in Piece.query.filter(Piece.code.in_([first, second]))} == {
            first: True, second: False,
        }
        # a refused change isn't kept as done: sent again once Master is open, it is saved
        assert AppliedOp.query.filter(AppliedOp.client_ref.in_([op["ref"] for op in ops[1:]])).count() == 0
    unlock(client)
    again = client.post("/team/api/ops", json={"ops": [ops[1], ops[2]]}, headers=HEADERS).json["results"]
    assert [r["ok"] for r in again] == [True, True] and again[0]["moved"] == [second] and again[1]["moved"] == []


def test_a_batch_is_a_list_of_at_most_200_changes(app):
    [code] = new_stock(app)["codes"]
    client = signed_in(app)
    sale = {"ref": stock.secrets.token_hex(12), "kind": "sale", "payment": "CASH", "items": [{"code": code}]}
    too_many = [sale] + [{"ref": f"batch-limit-{n:04d}", "kind": "nothing"} for n in range(200)]
    for body in ({"ops": sale}, {"ops": "sale"}, {}, {"ops": too_many}):
        response = client.post("/team/api/ops", json=body, headers=HEADERS)
        assert response.status_code == 400 and response.json == {"error": "Send between 1 and 200 changes at a time."}
    with app.app_context():
        assert db.session.get(AppliedOp, sale["ref"]) is None
        assert Piece.query.filter_by(code=code).one().status == "IN_STOCK"

    full = client.post("/team/api/ops", json={"ops": too_many[1:]}, headers=HEADERS)
    assert full.status_code == 200 and len(full.json["results"]) == 200
    assert full.json["results"][0] == {"ref": "batch-limit-0000", "ok": False, "error": "Unknown kind of change: 'nothing'."}


# ── tags and photos ────────────────────────────────────────────────────
def test_a_tag_only_for_a_piece_in_the_stock_list(app):
    [code] = new_stock(app)["codes"]
    client = signed_in(app)
    tag = client.get(f"/team/tag/{code}.svg")
    assert tag.status_code == 200 and tag.mimetype == "image/svg+xml" and code in tag.text
    assert client.get("/team/tag/D-0000-9.svg").status_code == 404


def test_design_photos_from_the_phone(app, monkeypatch):
    dress_id = new_stock(app)["products"][0]["dress_id"]
    client = signed_in(app)

    def send(files, design=dress_id.lower()):
        return client.post(f"/team/api/products/{design}/photo", data=files, headers=HEADERS,
                           content_type="multipart/form-data")

    nothing = send({})
    assert nothing.status_code == 400 and nothing.json == {"error": "Add a photo."}
    unknown = send({"photo": (io.BytesIO(picture((40, 40))), "a.png")}, design="D-0000")
    assert unknown.status_code == 400 and unknown.json == {"error": "No design called D-0000."}

    # A wide PNG with see-through parts: made a JPEG, at most 2,000 pixels a side.
    saved = send({"photo": (io.BytesIO(picture((2400, 60), mode="RGBA")), "wide.png")})
    assert saved.status_code == 200
    assert saved.json["dress_id"] == dress_id and saved.json["status"] == "DRAFT"  # no tag printed yet
    with app.app_context():
        photo = Image.query.filter_by(product_id=Product.query.filter_by(dress_id=dress_id).one().id).one()
        stored = PILImage.open(io.BytesIO(photo.image_data))
        assert saved.json["photo_url"] == f"/img/{photo.id}"
        assert (stored.format, stored.mode, stored.size) == ("JPEG", "RGB", (2000, 50))

    # What the photo checker refuses comes back with its reason; the old photo stays.
    monkeypatch.setattr(image_service, "MAX_FILE_SIZE", 100)
    refused = send({"photo": (io.BytesIO(picture((40, 40))), "small.png")})
    assert refused.status_code == 400
    assert refused.json["error"].startswith("Image too large: ") and refused.json["error"].endswith(" bytes (max 100)")
    with app.app_context():
        assert [i.url for i in Image.query.filter_by(product_id=photo.product_id)] == [saved.json["photo_url"]]


# ── places, shows and the shop ─────────────────────────────────────────
def test_places_and_shows_from_master(app):
    client = signed_in(app)
    unlock(client)

    room = client.post("/team/api/locations", json={"name": "  Back room ", "kind": "STORE"}, headers=HEADERS)
    assert room.status_code == 200
    assert room.json == {"id": room.json["id"], "name": "Back room", "kind": "STORE", "active": True}
    twice = client.post("/team/api/locations", json={"name": "BACK ROOM"}, headers=HEADERS)
    assert twice.status_code == 400 and twice.json == {"error": "There is already a place called BACK ROOM."}
    assert room.json in client.get("/team/api/locations").json["locations"]

    unnamed = client.post("/team/api/exhibitions", json={"name": " "}, headers=HEADERS)
    assert unnamed.status_code == 400 and unnamed.json == {"error": "Give the exhibition a name."}
    show = client.post("/team/api/exhibitions", headers=HEADERS,
                       json={"name": "Dastkar", "start": "2026-12-20", "end": "2026-12-22", "stall_fee_inr": 5000})
    assert show.status_code == 200
    assert (show.json["name"], show.json["status"], show.json["stall_fee_paise"]) == ("Dastkar", "OPEN", 500_000)
    show_id = show.json["id"]
    assert client.get(f"/team/api/exhibitions/{show_id}").json == show.json

    closed = client.post(f"/team/api/exhibitions/{show_id}/close", headers=HEADERS)
    assert closed.status_code == 200 and closed.json == {**show.json, "status": "CLOSED"}
    again = client.post(f"/team/api/exhibitions/{show_id}/close", headers=HEADERS)
    assert again.status_code == 400 and again.json == {"error": "Dastkar is already closed."}
    for method, path in (("get", f"/team/api/exhibitions/{2**31 - 1}"), ("post", f"/team/api/exhibitions/{2**31 - 1}/close")):
        gone = getattr(client, method)(path, headers=HEADERS)
        assert gone.status_code == 400 and gone.json == {"error": "That exhibition no longer exists."}, path

    with app.app_context():
        assert db.session.get(StockLocation, room.json["id"]).kind == "STORE"
        ex = db.session.get(Exhibition, show_id)
        assert ex.status == "CLOSED" and ex.location.active is False


def test_shop_details_are_read_without_the_owner(app):
    with app.app_context():
        Settings.set("shop_address", "Road No. 12, Banjara Hills")
    response = signed_in(app).get("/team/api/shop")
    assert response.status_code == 200
    assert response.json == {"name": "Rangoli Boutique", "address": "Road No. 12, Banjara Hills", "gstin": "", "phone": ""}
