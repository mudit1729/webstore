"""Fewer trips to the database: pages look photos, sizes and settings up once,
photo bytes load only for /img, website stats are saved off the page's path,
and every response says how long it and its queries took."""
import asyncio
import logging
import re
import threading
import time

import pytest
from flask import Flask
from sqlalchemy import event

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.settings import Settings
from app.models.site import SiteEvent
from app.models.variant import VariantOption
from app.services import site_stats
from app import timing
from app.timing import database_route

BROWSER = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) Mobile/15E148 Safari/604.1"}


@pytest.fixture
def app(tmp_path, monkeypatch):
    config = type("SpeedConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'speed.db'}", "APP_URL": "http://localhost",
        "GEMINI_API_KEY": "", "SECRET_KEY": "secret-key-for-speed-tests",
    })
    monkeypatch.setitem(config_map, "speed", config)
    flask_app = create_app("speed")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def queries(app):
    seen = []

    def note(conn, cursor, statement, *args):
        seen.append(statement)

    event.listen(db.engine, "before_cursor_execute", note)
    yield seen
    event.remove(db.engine, "before_cursor_execute", note)


def design(n, photos=(("ORIGINAL", 1),), sizes=("M", "L")):
    product = Product(dress_id=f"D-{2000 + n}", title=f"Kurti {n}", price_inr=250000, status="PUBLISHED",
                      categories=[], tags=[])
    db.session.add(product)
    db.session.flush()
    for kind, version in photos:
        image = Image(product_id=product.id, type=kind, version=version, status="READY",
                      storage_key=f"{kind}/{n}/{version}", image_data=b"\xff\xd8" + bytes(5000))
        db.session.add(image)
        db.session.flush()
        image.url = f"/img/{image.id}"
    for index, size in enumerate(sizes):
        db.session.add(VariantOption(product_id=product.id, type="Size", value=size, sort_order=index))
    db.session.commit()
    return product


def test_the_home_page_asks_the_same_few_questions_however_many_designs(client, queries):
    design(1)
    db.session.remove()  # each request starts with an empty session, as on the server
    queries.clear()
    client.get("/", headers=BROWSER)
    few = len(queries)
    for n in range(2, 12):
        design(n)
    db.session.remove()
    queries.clear()
    page = client.get("/", headers=BROWSER).get_data(as_text=True)
    assert len(queries) == few <= 10
    assert page.count('/img/') >= 11
    assert not any("image_data" in q for q in queries)  # photo bytes stay in the database


def test_a_design_page_shows_the_newest_ai_photo_and_the_first_original(client):
    product = design(1, photos=(("ORIGINAL", 1), ("ORIGINAL", 2), ("AI_GENERATED", 1), ("AI_GENERATED", 3),
                                ("AI_GENERATED", 2)))
    url = {(i.type, i.version): i.url for i in Image.query.filter_by(product_id=product.id)}
    page = client.get(f"/d/{product.dress_id}", headers=BROWSER).get_data(as_text=True)
    assert f'"{url["AI_GENERATED", 3]}"' in page and f'"{url["ORIGINAL", 1]}"' in page
    assert f'"{url["ORIGINAL", 2]}"' not in page and f'"{url["AI_GENERATED", 2]}"' not in page


def test_outside_a_request_photos_and_settings_are_asked_for_directly(app):
    dress_id = design(1, photos=(("ORIGINAL", 1), ("AI_GENERATED", 1))).dress_id
    found = {}

    def elsewhere():  # a thread of its own: no request here (the tests run inside one)
        with app.app_context():
            product = Product.query.filter_by(dress_id=dress_id).one()
            Product.preload_photos([product])  # nothing to keep them in
            Settings.preload()
            Settings.set("whatsapp_number", "919000000000")
            found.update(original=product.original_image.version, ai=product.ai_image.type,
                         number=Settings.get("whatsapp_number"))

    worker = threading.Thread(target=elsewhere)
    worker.start()
    worker.join()
    assert found == {"original": 1, "ai": "AI_GENERATED", "number": "919000000000"}


def test_photos_already_found_are_not_looked_up_again(app, queries):
    product = design(1)
    with app.test_request_context("/"):
        Product.preload_photos([product])
        queries.clear()
        Product.preload_photos([product])
        assert product.original_image is not None and queries == []


def test_a_photo_is_one_query_and_kept_for_a_month(client, queries):
    product = design(1)
    image = product.original_image
    queries.clear()
    response = client.get(image.url)
    assert response.status_code == 200 and response.data.startswith(b"\xff\xd8")
    assert len(queries) == 1
    assert response.headers["Cache-Control"] == "public, max-age=2592000, immutable"
    assert client.get("/img/999999").status_code == 404
    product.status = "HIDDEN"
    db.session.commit()
    assert client.get(image.url).status_code == 404


def test_settings_are_read_once_per_page(client, queries):
    Settings.set("usd_fx_rate", "84.5")
    queries.clear()
    client.get("/", headers=BROWSER)
    assert sum(q.lstrip().upper().startswith("SELECT") and "FROM settings" in q for q in queries) == 1


def test_every_response_says_how_long_it_took(client):
    timing = client.get("/", headers=BROWSER).headers["Server-Timing"]
    assert re.fullmatch(r'db;dur=[\d.]+;desc="\d+ queries", app;dur=[\d.]+', timing)
    assert client.get("/team/login").headers["Server-Timing"].startswith('db;dur=0.0;desc="0 queries"')


def test_website_stats_are_saved_after_the_page_has_gone(client, app):
    app.config["SITE_STATS_INLINE"] = False
    try:
        assert client.get("/", headers=BROWSER).status_code == 200
        assert client.post("/e", data='{"k": "grid"}', headers=BROWSER).status_code == 204
        site_stats._background().shutdown(wait=True)
    finally:
        site_stats._writer = None
    assert sorted(e.kind for e in SiteEvent.query.all()) == ["grid", "page"]


def test_a_stats_row_that_cannot_be_saved_is_logged_not_shown(client, monkeypatch, caplog):
    def broken():
        raise RuntimeError("disk full")

    monkeypatch.setattr(db.session, "commit", broken)
    assert client.get("/", headers=BROWSER).status_code == 200
    logged = [r.getMessage() for r in caplog.records]
    assert "Could not save a website event" in logged
    assert "Could not roll back after a website event" not in logged
    assert SiteEvent.query.count() == 0


def test_a_failed_rollback_is_logged_too(client, monkeypatch, caplog):
    def broken():
        raise RuntimeError("connection lost")

    monkeypatch.setattr(db.session, "commit", broken)
    monkeypatch.setattr(db.session, "rollback", broken)
    assert client.get("/", headers=BROWSER).status_code == 200
    logged = [r.getMessage() for r in caplog.records]
    assert "Could not save a website event" in logged
    assert "Could not roll back after a website event" in logged


def test_stats_are_dropped_when_too_many_are_waiting(app, monkeypatch):
    monkeypatch.setitem(app.config, "SITE_STATS_INLINE", False)
    monkeypatch.setattr(site_stats, "_writer", None)
    monkeypatch.setattr(site_stats, "_waiting", site_stats.MAX_WAITING)
    with app.test_request_context("/", headers=BROWSER):
        assert site_stats.record_page() is False
    assert site_stats._waiting == site_stats.MAX_WAITING
    site_stats._background().shutdown(wait=True)


def test_pages_are_served_side_by_side():
    from app.asgi import PooledWsgiToAsgi

    bare = Flask("side-by-side")
    threads = []

    @bare.get("/slow")
    def slow():
        threads.append(threading.current_thread().name)
        time.sleep(0.3)
        return "ok"

    asgi = PooledWsgiToAsgi(bare)

    async def one():
        sent = []
        scope = {"type": "http", "method": "GET", "path": "/slow", "raw_path": b"/slow", "query_string": b"",
                 "headers": [(b"host", b"shop.test")], "server": ("shop.test", 80), "client": ("10.0.0.1", 5000),
                 "scheme": "http", "http_version": "1.1", "root_path": ""}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await asgi(scope, receive, send)
        return sent

    async def three():
        return await asyncio.gather(one(), one(), one())

    started = time.monotonic()
    answers = asyncio.run(three())
    assert time.monotonic() - started < 0.8  # one after another would take 0.9 s or more
    assert len(set(threads)) == 3
    assert [a[0]["status"] for a in answers] == [200, 200, 200]
    assert all(b"".join(m.get("body", b"") for m in a[1:]) == b"ok" for a in answers)


@pytest.mark.parametrize("uri, warned", [
    ("postgresql://postgres:hunter2@mainline.proxy.rlwy.net:44131/railway", True),
    ("postgresql://postgres:hunter2@containers-us-west-12.railway.app:6543/railway", True),
    ("postgresql://postgres:hunter2@postgres.railway.internal:5432/railway", False),
    ("postgresql://localhost/rangoli", False),
    ("sqlite:///shop.db", False),
])
def test_the_log_says_when_the_database_is_reached_the_slow_way(uri, warned):
    message = database_route(uri)
    assert bool(message) is warned
    if warned:
        assert "hunter2" not in message and "postgres.railway.internal" in message


def test_the_warning_is_logged_at_start_up(caplog):
    bare = Flask("proxy-check")  # built by hand: the Postgres test plugin rewrites create_app's database
    bare.config["SQLALCHEMY_DATABASE_URI"] = "postgresql://postgres:hunter2@mainline.proxy.rlwy.net:44131/railway"
    db.init_app(bare)  # no connection is made until a query runs
    with caplog.at_level(logging.WARNING):
        timing.install(bare)
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "mainline.proxy.rlwy.net:44131" in logged and "hunter2" not in logged
