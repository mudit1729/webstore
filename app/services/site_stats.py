"""Website stats: note what shoppers do on the public website, and sum it up
for Master.

Nothing is stored that could follow a person: no cookies, no IP address.
Each visitor is a hash of the day, their address and their browser, so the
same person counts once a day and is a stranger again tomorrow. Search
engines, link previews and the shop's own signed-in phones aren't counted.
Stats must never get in the way of the shop window: recording swallows its
own errors, and the row is saved by a background thread after the page has
gone (SITE_STATS_INLINE saves it straight away, for tests).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from flask import current_app, request, session

from app.extensions import db
from app.models.product import Product
from app.models.site import SiteEvent
from app.services.product_service import KINDS, OTHER_KIND
from app.services.stock_service import IST, aware, utcnow

logger = logging.getLogger(__name__)

PERIODS = (7, 30, 90)
DEFAULT_DAYS = 30
KEEP_DAYS = 400  # older events are deleted
MAX_EVENTS_PER_DAY = 400  # per visitor: a page that loops can't flood the table
TOP_DESIGNS = 10
MAX_WAITING = 1000  # events not yet saved; past this they are dropped, not queued

# Things the page itself reports (the server notes page opens on its own).
CLIENT_KINDS = {"pick", "card", "grid", "whatsapp", "insta"}
DRESS_ID = re.compile(r"D-\d{1,8}")
PICKS = {key: label for key, label, _ in KINDS} | {OTHER_KIND[0]: OTHER_KIND[1], "all": "Everything"}

SOURCES = {
    "instagram": "Instagram",
    "whatsapp": "WhatsApp",
    "bill": "Bill message",
    "google": "Google",
    "facebook": "Facebook",
    "direct": "Typed in or saved",
    "other": "Other websites",
}
REF_PARAM = {"bill": "bill", "insta": "instagram", "ig": "instagram", "instagram": "instagram",
             "wa": "whatsapp", "whatsapp": "whatsapp"}
DEVICES = {"phone": "Phone", "laptop": "Laptop or tablet"}

# Search engines, link previews (WhatsApp, Facebook, Telegram…), scripts and monitors.
ROBOT = re.compile(
    r"bot\b|bot/|crawler|spider|slurp|facebookexternalhit|^WhatsApp/|preview|curl/|wget/|python|httpx|"
    r"go-http-client|java/|okhttp|headlesschrome|lighthouse|uptime|monitor",
    re.IGNORECASE,
)
PHONE = re.compile(r"Mobi|iPhone|Android.+Mobile", re.IGNORECASE)


def _counted() -> bool:
    agent = request.headers.get("User-Agent", "")
    if not agent or ROBOT.search(agent):
        return False
    return not session.get("stock_auth")  # the shop's own phones and laptop


def _visitor(day) -> str:
    address = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
               or request.remote_addr or "")
    secret = current_app.config["SECRET_KEY"]
    raw = f"{secret}|{day.isoformat()}|{address}|{request.headers.get('User-Agent', '')}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _source() -> str:
    """Where someone arriving on a page came from; "" when they were already
    on the site."""
    ref = REF_PARAM.get(request.args.get("ref", "").strip().lower())
    if ref:
        return ref
    host = (urlsplit(request.referrer or "").hostname or "").lower()
    if host and host == (request.host.split(":")[0] or "").lower():
        return ""
    if "Instagram" in request.headers.get("User-Agent", ""):  # Instagram's own browser
        return "instagram"
    if not host:
        return "direct"
    for word, source in (("instagram", "instagram"), ("whatsapp", "whatsapp"), ("wa.me", "whatsapp"),
                         ("google", "google"), ("facebook", "facebook"), ("fb.", "facebook")):
        if word in host:
            return source
    return "other"


_writer: ThreadPoolExecutor | None = None
_writer_lock = threading.Lock()
_waiting = 0  # events handed to the writer and not saved yet


def _background() -> ThreadPoolExecutor:
    global _writer
    with _writer_lock:
        if _writer is None:
            _writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="site-stats")
        return _writer


def _save(row: dict) -> bool:
    """Add one event, unless this visitor has already sent a day's worth."""
    try:
        day = row["at"].astimezone(IST).date()
        day_start = datetime(day.year, day.month, day.day, tzinfo=IST).astimezone(timezone.utc)
        if SiteEvent.query.filter(SiteEvent.visitor == row["visitor"], SiteEvent.at >= day_start).count() >= MAX_EVENTS_PER_DAY:
            return False
        db.session.add(SiteEvent(**row))
        db.session.commit()
        return True
    except Exception:
        logger.exception("Could not save a website event")
        try:
            db.session.rollback()
        except Exception:
            logger.exception("Could not roll back after a website event")
        return False


def _save_later(app, row: dict) -> bool:
    global _waiting
    try:
        with app.app_context():
            return _save(row)
    finally:
        with _writer_lock:
            _waiting -= 1


def _record(kind: str, dress_id: str = "", detail: str = "", source: str = "") -> bool:
    """Note it from the request, then save it off the page's critical path."""
    now = utcnow()
    row = {
        "at": now, "visitor": _visitor(now.astimezone(IST).date()), "kind": kind, "dress_id": dress_id,
        "detail": detail, "source": source,
        "device": "phone" if PHONE.search(request.headers.get("User-Agent", "")) else "laptop",
    }
    if current_app.config.get("SITE_STATS_INLINE"):
        return _save(row)
    global _waiting
    writer = _background()
    with _writer_lock:
        if _waiting >= MAX_WAITING:  # a page or script sending faster than the database takes them
            return False
        _waiting += 1
    writer.submit(_save_later, current_app._get_current_object(), row)
    return True


def record_page(dress_id: str = "") -> bool:
    """A shopper opened the home page, or a design's page."""
    try:
        if not _counted():
            return False
        return _record("page", dress_id=dress_id, source=_source())
    except Exception:
        db.session.rollback()
        logger.exception("Could not note a page view")
        return False


def record_event(body: bytes) -> bool:
    """Something a shopper did on the page, sent by js/track.js:
    {"k": kind, "d": dress id, "x": detail}."""
    try:
        if not _counted() or len(body) > 1024:
            return False
        data = json.loads(body.decode("utf-8") or "null")
        if not isinstance(data, dict) or not isinstance(data.get("k"), str) or data["k"] not in CLIENT_KINDS:
            return False
        kind = data["k"]
        dress_id = str(data.get("d") or "").strip().upper()
        if dress_id and not DRESS_ID.fullmatch(dress_id):
            return False
        if kind == "card" and not dress_id:
            return False
        detail = str(data.get("x") or "").strip().lower()
        if kind == "pick" and detail not in PICKS:
            return False
        if kind != "pick":
            detail = ""
        return _record(kind, dress_id=dress_id, detail=detail)
    except (ValueError, UnicodeDecodeError):
        return False
    except Exception:
        db.session.rollback()
        logger.exception("Could not note a website event")
        return False


# ── Master: the Website section ─────────────────────────────────────────
def website_report(days=None) -> dict:
    days = int(days) if str(days or "").isdigit() and int(days) in PERIODS else DEFAULT_DAYS
    now = utcnow()
    SiteEvent.query.filter(SiteEvent.at < now - timedelta(days=KEEP_DAYS)).delete(synchronize_session=False)
    db.session.commit()

    today = now.astimezone(IST).date()
    first = today - timedelta(days=days - 1)
    before = first - timedelta(days=days)
    start = datetime(before.year, before.month, before.day, tzinfo=IST).astimezone(timezone.utc)
    rows = (
        db.session.query(SiteEvent.at, SiteEvent.visitor, SiteEvent.kind, SiteEvent.dress_id,
                         SiteEvent.detail, SiteEvent.device, SiteEvent.source)
        .filter(SiteEvent.at >= start)
        .order_by(SiteEvent.at, SiteEvent.id)  # a visit's first event says where it came from
        .all()
    )

    visits, previous_visits = set(), set()
    previous_whatsapp = views = whatsapp = 0
    daily_visits: dict = defaultdict(set)
    daily_whatsapp: Counter = Counter()
    looked: set = set()  # (visit, design): a design counts once per person a day
    taps: Counter = Counter()
    picks: Counter = Counter()
    source_of: dict = {}
    previous_source_of: dict = {}
    device_of: dict = {}
    for at, visitor, kind, dress_id, detail, device, source in rows:
        day = aware(at).astimezone(IST).date()
        visit = (day, visitor)
        if day < first:
            previous_visits.add(visit)
            if source:
                previous_source_of.setdefault(visit, source)
            if kind == "whatsapp":
                previous_whatsapp += 1
            continue
        visits.add(visit)
        daily_visits[day].add(visitor)
        device_of.setdefault(visit, device)
        if source:
            source_of.setdefault(visit, source)
        if kind == "page":
            views += 1
        if kind in ("page", "card") and dress_id:
            looked.add((visit, dress_id))
        elif kind == "whatsapp":
            whatsapp += 1
            daily_whatsapp[day] += 1
            if dress_id:
                taps[dress_id] += 1
        elif kind == "pick":
            picks[detail] += 1

    seen = Counter(dress_id for _, dress_id in looked)
    sources = Counter(source_of.values())
    devices = Counter(device_of.values())
    top = sorted(set(seen) | set(taps), key=lambda d: (-seen[d], -taps[d], d))[:TOP_DESIGNS]
    products = {p.dress_id: p for p in Product.query.filter(Product.dress_id.in_(top)).all()} if top else {}
    Product.preload_photos(products.values())
    designs = []
    for dress_id in top:
        product = products.get(dress_id)
        image = (product.ai_image or product.original_image) if product else None
        designs.append({
            "dress_id": dress_id,
            "title": product.title if product else "",
            "img": image.url if image and image.url else "",
            "seen": seen[dress_id],
            "whatsapp": taps[dress_id],
        })
    return {
        "days": days,
        "first_day": first.isoformat(),
        "last_day": today.isoformat(),
        "visitors": len(visits),
        "views": views,
        "designs_seen": sum(seen.values()),
        "whatsapp": whatsapp,
        "from_bill": sources["bill"],  # opened the website link in the bill message
        "previous": {"visitors": len(previous_visits), "whatsapp": previous_whatsapp,
                     "from_bill": sum(source == "bill" for source in previous_source_of.values())},
        "by_day": [
            {"day": (first + timedelta(days=n)).isoformat(),
             "visitors": len(daily_visits[first + timedelta(days=n)]),
             "whatsapp": daily_whatsapp[first + timedelta(days=n)]}
            for n in range(days)
        ],
        "sources": [{"key": key, "label": SOURCES[key], "visitors": count}
                    for key, count in sorted(sources.items(), key=lambda kv: (-kv[1], list(SOURCES).index(kv[0])))],
        "devices": [{"key": key, "label": DEVICES[key], "visitors": devices[key]} for key in DEVICES if devices[key]],
        "picks": [{"key": key, "label": PICKS[key], "count": count}
                  for key, count in sorted(picks.items(), key=lambda kv: (-kv[1], list(PICKS).index(kv[0])))],
        "designs": designs,
    }
