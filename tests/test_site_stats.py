"""Website stats: what shoppers do on the public site, and Master's sum of it."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.site import SiteEvent
from app.services import site_stats

PASSWORD = "shop-password-for-site-tests"
OWNER = "owner-password-for-site-tests"
HEADERS = {"X-Stock-App": "1"}
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"
LAPTOP = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
TABLET = "Mozilla/5.0 (Linux; Android 14; SM-X710) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
INSTAGRAM_APP = PHONE + " Instagram 350.0.0.0 (iPhone15,2; iOS 17_5; en_IN)"
NOON = datetime(2026, 12, 4, 6, 30, tzinfo=timezone.utc)  # 12:00 on 4 December in India


@pytest.fixture
def app(tmp_path, monkeypatch):
    config = type("SiteStatsConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'site.db'}", "APP_URL": "http://localhost",
        "GEMINI_API_KEY": "", "SECRET_KEY": "secret-key-for-site-tests",
        "STOCK_PASSWORD": PASSWORD, "STOCK_OWNER_PASSWORD": OWNER,
    })
    monkeypatch.setitem(config_map, "site-stats", config)
    flask_app = create_app("site-stats")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()


@pytest.fixture
def client(app):
    return app.test_client()


def events():
    return SiteEvent.query.order_by(SiteEvent.id).all()


def get(client, path="/", agent=LAPTOP, referrer=None, address="203.0.113.7", **headers):
    headers["User-Agent"] = agent  # the test client would otherwise say "Werkzeug/…"
    if referrer:
        headers["Referer"] = referrer
    return client.get(path, headers=headers, environ_base={"REMOTE_ADDR": address})


def send(client, body, agent=PHONE, address="203.0.113.7"):
    data = body if isinstance(body, bytes) else json.dumps(body)
    return client.post("/e", data=data, headers={"User-Agent": agent, "Content-Type": "text/plain"},
                       environ_base={"REMOTE_ADDR": address})


def design(dress_id, title="Blue kurti", image_url="/img/1", status="PUBLISHED"):
    product = Product(dress_id=dress_id, title=title, price_inr=250000, status=status, categories=[], tags=[])
    db.session.add(product)
    db.session.flush()
    if image_url is not None:
        db.session.add(Image(product_id=product.id, type="ORIGINAL", version=1, storage_key=f"o/{dress_id}.jpg",
                             status="READY", image_data=b"jpeg", url=image_url))
    db.session.commit()
    return product


# ── noting what shoppers do ────────────────────────────────────────────
def test_opening_the_shop_is_noted_without_a_cookie(client):
    response = get(client)
    assert response.status_code == 200 and "Set-Cookie" not in response.headers
    [event] = events()
    assert (event.kind, event.dress_id, event.detail, event.device, event.source) == ("page", "", "", "laptop", "direct")
    assert len(event.visitor) == 16 and "203.0.113.7" not in event.visitor
    assert repr(event) == "<SiteEvent page >"


def test_opening_a_design_notes_which_one(client):
    design("D-1001")
    design("D-1002", status="DRAFT")
    assert get(client, "/d/D-1001", agent=PHONE).status_code == 200
    assert get(client, "/d/D-1002").status_code == 404  # a draft isn't shown, so it isn't counted
    assert get(client, "/d/D-9999").status_code == 404
    [event] = events()
    assert (event.kind, event.dress_id, event.device) == ("page", "D-1001", "phone")
    assert repr(event) == "<SiteEvent page D-1001>"


@pytest.mark.parametrize("agent", [
    "", "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "facebookexternalhit/1.1", "WhatsApp/2.24.1.6 i", "TelegramBot (like TwitterBot)", "curl/8.4.0",
    "python-requests/2.32", "Mozilla/5.0 HeadlessChrome/120", "UptimeRobot/2.0",
])
def test_robots_and_link_previews_are_not_counted(client, agent):
    assert get(client, agent=agent).status_code == 200
    assert send(client, {"k": "grid"}, agent=agent).status_code == 204
    assert events() == []


def test_the_shops_own_signed_in_devices_are_not_counted(client):
    assert client.post("/team/login", data={"password": PASSWORD}).status_code == 302
    get(client)
    send(client, {"k": "insta"})
    assert events() == []


@pytest.mark.parametrize("path, referrer, agent, source", [
    ("/?ref=bill", None, LAPTOP, "bill"),
    ("/?ref=IG", None, LAPTOP, "instagram"),
    ("/?ref=wa", "https://www.google.com/", LAPTOP, "whatsapp"),  # the link's own label wins
    ("/?ref=bill", "http://localhost/d/D-1", LAPTOP, "bill"),
    ("/?ref=nonsense", None, LAPTOP, "direct"),
    ("/", None, INSTAGRAM_APP, "instagram"),  # Instagram's own browser sends no referrer
    ("/", "https://l.instagram.com/?u=x", LAPTOP, "instagram"),
    ("/", "https://web.whatsapp.com/", LAPTOP, "whatsapp"),
    ("/", "https://wa.me/919999999999", LAPTOP, "whatsapp"),
    ("/", "https://www.google.co.in/", LAPTOP, "google"),
    ("/", "https://m.facebook.com/", LAPTOP, "facebook"),
    ("/", "https://fb.me/abc", LAPTOP, "facebook"),
    ("/", "https://duckduckgo.com/", LAPTOP, "other"),
    ("/", "not a link", LAPTOP, "direct"),
    ("/", "http://localhost/?see=kurtis", LAPTOP, ""),  # moving around inside the site
    ("/", "http://LOCALHOST:5000/", INSTAGRAM_APP, ""),
])
def test_where_a_visitor_came_from(client, path, referrer, agent, source):
    get(client, path, agent=agent, referrer=referrer)
    assert [e.source for e in events()] == [source]


@pytest.mark.parametrize("agent, device", [(PHONE, "phone"), (TABLET, "laptop"), (LAPTOP, "laptop"),
                                           ("Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile Safari/537.36", "phone")])
def test_phone_or_laptop(client, agent, device):
    get(client, agent=agent)
    assert [e.device for e in events()] == [device]


def test_a_visitor_is_the_same_all_day_and_a_stranger_tomorrow(client, monkeypatch):
    clock = {"now": datetime(2026, 12, 3, 18, 29, tzinfo=timezone.utc)}  # 23:59 on 3 December in India
    monkeypatch.setattr(site_stats, "utcnow", lambda: clock["now"])
    get(client)
    get(client, "/?page=2")
    get(client, agent=PHONE)  # another browser on the same wifi
    get(client, address="198.51.100.4")
    get(client, **{"X-Forwarded-For": "192.0.2.9, 10.0.0.1"})  # behind the host's proxy
    get(client, address="10.0.0.2", **{"X-Forwarded-For": "192.0.2.9"})
    clock["now"] = datetime(2026, 12, 3, 18, 31, tzinfo=timezone.utc)  # 00:01 on 4 December
    get(client)
    v = [e.visitor for e in events()]
    assert v[0] == v[1] and v[4] == v[5]
    assert len({v[0], v[2], v[3], v[4], v[6]}) == 5


def test_one_visitor_cannot_flood_the_table(client, monkeypatch):
    clock = {"now": NOON}
    monkeypatch.setattr(site_stats, "utcnow", lambda: clock["now"])
    monkeypatch.setattr(site_stats, "MAX_EVENTS_PER_DAY", 3)
    for _ in range(4):
        get(client)
    send(client, {"k": "grid"}, agent=LAPTOP)
    assert len(events()) == 3
    get(client, address="198.51.100.4")  # someone else is still counted
    clock["now"] = NOON + timedelta(days=1)
    get(client)  # and so is the same person tomorrow
    assert len(events()) == 5


# ── things the page reports (js/track.js) ──────────────────────────────
@pytest.mark.parametrize("body, row", [
    ({"k": "pick", "x": "Kurtis"}, ("pick", "", "kurtis")),
    ({"k": "pick", "x": "all"}, ("pick", "", "all")),
    ({"k": "pick", "x": "other"}, ("pick", "", "other")),
    ({"k": "card", "d": "d-1001"}, ("card", "D-1001", "")),
    ({"k": "whatsapp", "d": "D-1001"}, ("whatsapp", "D-1001", "")),
    ({"k": "whatsapp"}, ("whatsapp", "", "")),
    ({"k": "grid", "x": "kurtis"}, ("grid", "", "")),  # only a pick keeps its detail
    ({"k": "insta", "d": None}, ("insta", "", "")),
])
def test_the_page_reports_what_a_shopper_did(client, body, row):
    response = send(client, body)
    assert response.status_code == 204 and response.data == b""
    [event] = events()
    assert (event.kind, event.dress_id, event.detail, event.device, event.source) == (*row, "phone", "")


@pytest.mark.parametrize("body", [
    b"", b"not json", b"\xff\xfe", b"[1, 2]", b"null", {"d": "D-1001"}, {"k": 5}, {"k": "page"},
    {"k": "details", "d": "D-1001"}, {"k": "card"}, {"k": "card", "d": "1001"}, {"k": "whatsapp", "d": "D-1<b>"},
    {"k": "pick"}, {"k": "pick", "x": "jewellery"}, {"k": "grid", "pad": "x" * 1100},
])
def test_reports_that_make_no_sense_are_dropped(client, body):
    assert send(client, body).status_code == 204
    assert events() == []


def test_noting_never_breaks_the_shop_window(client, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("database is down")

    monkeypatch.setattr(site_stats, "_record", broken)
    assert get(client).status_code == 200
    assert send(client, {"k": "grid"}).status_code == 204
    messages = [r.getMessage() for r in caplog.records]
    assert "Could not note a page view" in messages and "Could not note a website event" in messages


def test_pages_load_the_tracker_and_mark_what_to_count(client):
    design("D-1001")
    home = get(client).get_data(as_text=True)
    assert '/static/js/track.js?v=' in home
    assert 'data-track="insta"' in home and home.count('data-track="whatsapp"') == 2  # footer and the green button
    page = get(client, "/d/D-1001").get_data(as_text=True)
    assert 'data-track="whatsapp"\n               data-d="D-1001"' in page
    script = client.get("/static/js/track.js").get_data(as_text=True)
    assert "sendBeacon" in script and "'/e'" in script


# ── Master's Website section ───────────────────────────────────────────
def add(at, visitor, kind="page", dress_id="", detail="", device="laptop", source=""):
    db.session.add(SiteEvent(at=at, visitor=visitor, kind=kind, dress_id=dress_id, detail=detail,
                             device=device, source=source))


def india(day, hour=12, minute=0):
    """A time on a December 2026 (or late November) day in India, stored in UTC."""
    month = 12 if day <= 4 else 11
    return datetime(2026, month, day, hour, minute, tzinfo=timezone(timedelta(hours=5, minutes=30))).astimezone(timezone.utc)


@pytest.mark.parametrize("asked, days", [(None, 30), ("", 30), ("7", 7), (7, 7), ("90", 90), ("15", 30),
                                         ("-7", 30), ("week", 30)])
def test_the_period_is_one_of_three(app, asked, days):
    assert site_stats.website_report(asked)["days"] == days


def test_a_quiet_month(app, monkeypatch):
    monkeypatch.setattr(site_stats, "utcnow", lambda: NOON)
    report = site_stats.website_report()
    assert report == {
        "days": 30, "first_day": "2026-11-05", "last_day": "2026-12-04",
        "visitors": 0, "views": 0, "designs_seen": 0, "whatsapp": 0, "from_bill": 0,
        "previous": {"visitors": 0, "whatsapp": 0, "from_bill": 0},
        "by_day": report["by_day"], "sources": [], "devices": [], "picks": [], "designs": [],
    }
    assert len(report["by_day"]) == 30 and {d["visitors"] + d["whatsapp"] for d in report["by_day"]} == {0}
    assert report["by_day"][0]["day"] == "2026-11-05" and report["by_day"][-1]["day"] == "2026-12-04"


def test_a_week_of_shoppers(app, monkeypatch):
    monkeypatch.setattr(site_stats, "utcnow", lambda: NOON)
    design("D-1001", title="Blue kurti", image_url="/img/1")
    design("D-1002", title="Pink saree", image_url="")
    design("D-1004", title="Green suit", image_url=None)
    # A came from Instagram on her phone today: picked kurtis, swiped, opened one, asked on WhatsApp.
    add(india(4, 10), "A", source="instagram", device="phone")
    add(india(4, 10, 1), "A", "pick", detail="kurtis", device="phone")
    add(india(4, 10, 2), "A", "card", "D-1001", device="phone")
    add(india(4, 10, 3), "A", "card", "D-1001", device="phone")  # swiped back to it: still one look
    add(india(4, 10, 4), "A", "page", "D-1001", device="phone")
    add(india(4, 10, 5), "A", "whatsapp", "D-1001", device="phone")
    add(india(4, 10, 6), "A", "insta", device="phone")
    add(india(4, 10, 7), "A", "grid", device="phone")
    add(india(4, 10, 8), "A", "page", source="google", device="phone")  # only the first source counts
    # H on a laptop from Google today: everything, twice, then sets, then asked about a design not on the site.
    add(india(4, 11), "H", source="google")
    add(india(4, 11, 1), "H", "pick", detail="all")
    add(india(4, 11, 2), "H", "pick", detail="all")
    add(india(4, 11, 3), "H", "pick", detail="sets")
    add(india(4, 11, 4), "H", "whatsapp", "D-1003")
    add(india(4, 11, 5), "H", "card", "D-1004")
    # A again yesterday, from the bill message: a new visit.
    add(india(3), "A", "page", "D-1001", source="bill", device="phone")
    # B on 2 December from Google: a design, then the general WhatsApp button.
    add(india(2), "B", "page", "D-1002", source="google")
    add(india(2, 12, 1), "B", "whatsapp")
    # F just after midnight on 28 November, the first day of the week.
    add(india(28, 0, 30), "F", source="whatsapp")
    # The week before: G just before that midnight, and C on 25 November.
    add(india(27, 23, 30), "G", source="bill")
    add(india(27, 23, 31), "G", "page", "D-1001", source="direct")
    add(india(25), "C", source="instagram")
    add(india(25, 12, 1), "C", "whatsapp")
    # Older than the week before: left out. Older than 400 days: deleted.
    add(india(10), "D", source="direct")
    add(NOON - timedelta(days=401), "E", source="direct")
    db.session.commit()

    report = site_stats.website_report("7")

    assert SiteEvent.query.filter_by(visitor="E").count() == 0
    assert SiteEvent.query.filter_by(visitor="D").count() == 1
    assert (report["first_day"], report["last_day"]) == ("2026-11-28", "2026-12-04")
    assert (report["visitors"], report["views"], report["designs_seen"], report["whatsapp"]) == (5, 7, 4, 3)
    assert report["from_bill"] == 1
    assert report["previous"] == {"visitors": 2, "whatsapp": 1, "from_bill": 1}
    assert [(d["day"], d["visitors"], d["whatsapp"]) for d in report["by_day"]] == [
        ("2026-11-28", 1, 0), ("2026-11-29", 0, 0), ("2026-11-30", 0, 0), ("2026-12-01", 0, 0),
        ("2026-12-02", 1, 1), ("2026-12-03", 1, 0), ("2026-12-04", 2, 2),
    ]
    assert report["sources"] == [
        {"key": "google", "label": "Google", "visitors": 2},
        {"key": "instagram", "label": "Instagram", "visitors": 1},
        {"key": "whatsapp", "label": "WhatsApp", "visitors": 1},
        {"key": "bill", "label": "Bill message", "visitors": 1},
    ]
    assert report["devices"] == [{"key": "phone", "label": "Phone", "visitors": 2},
                                 {"key": "laptop", "label": "Laptop or tablet", "visitors": 3}]
    assert report["picks"] == [{"key": "all", "label": "Everything", "count": 2},
                               {"key": "kurtis", "label": "Kurtis", "count": 1},
                               {"key": "sets", "label": "Sets", "count": 1}]
    assert report["designs"] == [
        {"dress_id": "D-1001", "title": "Blue kurti", "img": "/img/1", "seen": 2, "whatsapp": 1},
        {"dress_id": "D-1002", "title": "Pink saree", "img": "", "seen": 1, "whatsapp": 0},
        {"dress_id": "D-1004", "title": "Green suit", "img": "", "seen": 1, "whatsapp": 0},
        {"dress_id": "D-1003", "title": "", "img": "", "seen": 0, "whatsapp": 1},
    ]

    monkeypatch.setattr(site_stats, "TOP_DESIGNS", 2)
    assert [d["dress_id"] for d in site_stats.website_report("7")["designs"]] == ["D-1001", "D-1002"]


def test_only_the_owner_sees_website_stats(client):
    assert client.get("/team/api/reports/website", headers=HEADERS).status_code == 401
    assert client.post("/team/login", data={"password": PASSWORD}).status_code == 302
    assert client.get("/team/api/reports/website", headers=HEADERS).status_code == 403
    unlocked = client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS)
    assert unlocked.status_code == 200, unlocked.json
    response = client.get("/team/api/reports/website?days=90", headers=HEADERS)
    assert response.status_code == 200
    assert response.json["days"] == 90 and len(response.json["by_day"]) == 90
    assert events() == []  # the owner looking at stats isn't a visit
