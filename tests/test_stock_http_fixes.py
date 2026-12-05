"""HTTP-level fixes for Rangoli Stock: double lock, bad Gemini answers, big ids, sign-in limit."""
import io
import json
import math
import time

import pytest
from PIL import Image as PILImage

from app import create_app
from app.blueprints.stock import views
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.sign_in_failure import SignInFailure
from app.services.bill_reader import normalise

PASSWORD = "shop-password-for-tests"
OWNER = "owner-password-for-tests"
BASE = "http://localhost:5000"
HEADERS = {"X-Stock-App": "1"}


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("stock_http_fixes") / "store.db"

    class FixesTestConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        REDIS_URL = ""
        APP_URL = BASE
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = OWNER
        GEMINI_API_KEY = ""

    config_map["stock-http-fixes"] = FixesTestConfig
    flask_app = create_app("stock-http-fixes")
    with flask_app.app_context():
        db.create_all()
    yield flask_app
    config_map.pop("stock-http-fixes", None)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def fresh_limits(app, monkeypatch):
    monkeypatch.setattr(views.time, "sleep", lambda seconds: None)

    def clear():
        with app.app_context():
            SignInFailure.query.delete()
            db.session.commit()

    clear()
    yield
    clear()


def login(client):
    assert client.post("/team/login", data={"password": PASSWORD}).status_code == 302


def unlock(client):
    response = client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS)
    assert response.status_code == 200, response.json


def _jpeg():
    out = io.BytesIO()
    PILImage.new("RGB", (40, 40), "white").save(out, "JPEG")
    return out.getvalue()


def _fake_gemini(monkeypatch, text):
    import google.generativeai as genai

    class Model:
        def __init__(self, name):
            pass

        def generate_content(self, *args, **kwargs):
            return type("Response", (), {"text": text})()

    monkeypatch.setattr(genai, "configure", lambda **kwargs: None)
    monkeypatch.setattr(genai, "GenerativeModel", Model)


def _read_bill(client, app, monkeypatch, text):
    login(client)
    monkeypatch.setitem(app.config, "GEMINI_API_KEY", "test-key")
    _fake_gemini(monkeypatch, text)
    return client.post(
        "/team/api/bills/read", data={"photo": (io.BytesIO(_jpeg()), "bill.jpg")},
        headers=HEADERS, content_type="multipart/form-data",
    )


# 1. revoking twice
def test_second_lock_with_the_old_cookie_is_not_a_500(client):
    login(client)
    unlock(client)
    old_cookie = client.get_cookie("session")
    assert client.post("/team/api/owner/lock", headers=HEADERS).status_code == 200

    client.set_cookie("session", old_cookie.value)
    assert client.post("/team/api/owner/lock", headers=HEADERS).status_code == 200
    client.set_cookie("session", old_cookie.value)
    assert client.post("/team/logout").status_code == 302
    client.set_cookie("session", old_cookie.value)
    assert client.get("/team/api/master", headers=HEADERS).status_code == 403


# 2. malformed Gemini answers
@pytest.mark.parametrize("lines", ["abc", {"a": 1}, 5, ["x", 3, None, ["y"]]])
def test_normalise_survives_bad_lines(lines):
    assert normalise({"lines": lines})["lines"] == []


@pytest.mark.parametrize("bad", ["NaN", "inf", "-inf", 1e999, float("nan")])
def test_normalise_survives_non_finite_numbers(bad):
    out = normalise({"total_inr": bad, "lines": [
        {"quantity": bad, "rate_inr": 100},
        {"quantity": 1, "rate_inr": bad},
        {"quantity": 1, "rate_inr": 100, "gst_rate": bad},
    ]})
    assert out["total_inr"] == 0
    assert len(out["lines"]) == 1 and out["lines"][0]["gst_rate"] == 5
    assert all(math.isfinite(v) for v in (out["total_inr"], out["lines"][0]["cost_inr"]))


def test_bill_route_with_lines_as_a_string(client, app, monkeypatch):
    response = _read_bill(client, app, monkeypatch, '{"lines": "abc"}')
    assert response.status_code == 200
    assert response.json["lines"] == []


def test_bill_route_with_a_nan_total_sends_strict_json(client, app, monkeypatch):
    response = _read_bill(client, app, monkeypatch, '{"total_inr": NaN, "lines": []}')
    assert response.status_code == 200
    assert b"NaN" not in response.data

    def refuse(token):
        raise ValueError(token)

    assert json.loads(response.data, parse_constant=refuse)["total_inr"] == 0


def test_bill_reader_error_when_normalise_blows_up(client, app, monkeypatch):
    from app.services import bill_reader

    def boom(raw):
        raise RuntimeError("bad")

    monkeypatch.setattr(bill_reader, "normalise", boom)
    response = _read_bill(client, app, monkeypatch, '{"lines": []}')
    assert response.status_code == 200
    assert "couldn't be read" in response.json["error"] and response.json["lines"] == []


# 3. default GST on a pre-GST cost
def test_default_gst_switches_above_2500_before_gst():
    def rate(rate_inr):
        return normalise({"lines": [{"quantity": 1, "rate_inr": rate_inr, "gst_rate": "?"}]})["lines"][0]["gst_rate"]

    assert rate(2500) == 5
    assert rate(2600) == 18
    assert rate(2500.01) == 18
    assert rate(1000) == 5


# 5. a list as an op kind
def test_ops_batch_with_a_list_kind_is_not_a_500(client):
    login(client)
    response = client.post("/team/api/ops", json={"ops": [{"ref": "aaaaaaaaaaaa", "kind": ["x"]}]}, headers=HEADERS)
    assert response.status_code == 200
    assert response.json["results"][0]["ok"] is False


# 6. ids too big for the database
@pytest.mark.parametrize("method,url", [
    ("get", "/team/api/exhibitions/99999999999999999999"),
    ("post", "/team/api/exhibitions/99999999999999999999/close"),
])
def test_huge_ids_are_not_a_500(client, method, url):
    login(client)
    unlock(client)
    response = getattr(client, method)(url, headers=HEADERS)
    # SQLite can't hold the number (404); Postgres simply finds nothing (400).
    assert response.status_code in (400, 404)
    assert response.json["error"]


# 7. sign-in limits
def _shop_try(client, password, addr):
    return client.post("/team/login", data={"password": password}, environ_overrides={"REMOTE_ADDR": addr})


def test_per_address_limit_still_works(client, fresh_limits):
    for _ in range(5):
        assert _shop_try(client, "wrong", "10.0.0.1").status_code == 401
    assert _shop_try(client, PASSWORD, "10.0.0.1").status_code == 429
    assert _shop_try(client, PASSWORD, "10.0.0.2").status_code == 302


def test_shop_limit_cannot_be_dodged_with_new_addresses(client, fresh_limits):
    for i in range(30):
        assert _shop_try(client, "wrong", f"10.1.{i // 200}.{i % 200}").status_code == 401
    response = _shop_try(client, PASSWORD, "10.9.9.9")
    assert response.status_code == 429
    assert b"Too many wrong tries" in response.data


def test_every_server_process_counts_the_same_tries_and_owner_is_separate(app, client, fresh_limits):
    """The site runs two server processes. Wrong tries wait in the database, so
    the ones another process saw count here too, and old ones are cleared."""
    login(client)
    now = time.time()
    with app.app_context():
        db.session.add_all([SignInFailure(scope="shop", who=views._who(f"10.2.0.{i}"), at=now) for i in range(30)])
        db.session.add(SignInFailure(scope="shop", who=views._who("10.2.9.9"), at=now - views.LOCK_SECONDS - 1))
        db.session.commit()
        assert views._locked("10.3.0.1")  # 30 from anyone shut the shop sign-in
        assert not views._locked("owner:10.3.0.1")
        views._record_failure("10.2.1.1")  # and the one from over 15 minutes ago goes
        assert SignInFailure.query.count() == 31
        assert all("." not in row.who for row in SignInFailure.query)  # only hashes, no addresses
    assert _shop_try(client, PASSWORD, "10.3.0.1").status_code == 429
    # the owner unlock has its own total
    response = client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS,
                           environ_overrides={"REMOTE_ADDR": "10.3.0.2"})
    assert response.status_code == 200


# 7. a photo over the upload limit says so in words, not "Something went wrong (413)"
def test_too_big_a_photo_says_so(client, app, monkeypatch):
    login(client)
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 2048)
    response = client.post("/team/api/bills/read", data={"photo": (io.BytesIO(b"\xff\xd8" + b"0" * 4096), "bill.jpg")},
                           headers=HEADERS, content_type="multipart/form-data")
    assert response.status_code == 400
    assert response.json == {"error": "That photo is too big to send. Take a new photo with the camera."}
