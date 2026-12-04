"""Link checking: pages crawled with the test client, static references in JS/CSS, and docs.

Three checks, none of which touch the network:
  1. crawl the public and stock pages and request every same-site link
  2. every '/static/...' path named in app/static JS/CSS exists on disk
  3. every relative link in the repo's Markdown files points at a real file
"""
import re
import secrets
from collections import deque
from html.parser import HTMLParser
from pathlib import Path
from flask import url_for
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.services import stock_service as stock

PASSWORD = "shop-password-for-link-tests"
OWNER = "owner-password-for-link-tests"
BASE = "http://localhost:5000"
ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
MAX_URLS = 200

# Links known to be broken in the app: (page it is found on, url) -> why.
# Fill this in rather than editing the app from a test.
KNOWN_BROKEN: dict[tuple[str, str], str] = {}

SKIP_SCHEMES = ("mailto:", "tel:", "sms:", "javascript:", "data:", "blob:", "whatsapp:")
PLACEHOLDER = re.compile(r"\{\{|\}\}|\{%|%\}|\$\{|<%|%7B%7B|%7B%25|\[selected variant\]")


class _Collector(HTMLParser):
    """Collects href / src / action / srcset URLs from one HTML page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("a", "link", "area") and a.get("href"):
            self.urls.append(a["href"])
        if tag in ("script", "img", "source", "iframe", "audio", "video", "input") and a.get("src"):
            self.urls.append(a["src"])
        if tag == "form" and a.get("action"):
            self.urls.append(a["action"])
        if tag in ("img", "source") and a.get("srcset"):
            first = a["srcset"].split(",")[0].strip().split(" ")[0]
            if first:
                self.urls.append(first)


def extract_urls(html):
    parser = _Collector()
    parser.feed(html)
    return parser.urls


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("links") / "store.db"

    class LinksTestConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        REDIS_URL = ""
        APP_URL = BASE
        STOCK_PASSWORD = PASSWORD
        STOCK_OWNER_PASSWORD = OWNER
        GEMINI_API_KEY = ""

    config_map["links-test"] = LinksTestConfig
    flask_app = create_app("links-test")
    with flask_app.app_context():
        db.create_all()
        with flask_app.test_request_context():
            flask_app.config["LINK_SEEDS"] = _seed()
    yield flask_app
    config_map.pop("links-test", None)


def _seed():
    """A published product with a photo, one supplier bill and one sale. Returns extra URLs to visit."""
    product = Product(dress_id="D-9001", title="Link Test Saree", price_inr=450000, status="PUBLISHED")
    db.session.add(product)
    db.session.flush()
    image = Image(product_id=product.id, type="ORIGINAL", version=1, storage_key="originals/D-9001/v1.jpg",
                  status="READY", image_data=b"fake-jpeg-bytes")
    db.session.add(image)
    db.session.flush()
    image.url = f"/img/{image.id}"  # the app sets this when it stores a photo
    db.session.commit()

    saved = stock.save_bill({
        "supplier": "Link Supplier", "bill_no": "1", "bill_date": "2026-10-03", "total_inr": 3800,
        "lines": [{"title": "Suit", "hsn": "6204", "quantity": 2, "cost_inr": 1800, "gst_rate": 5,
                   "price_inr": 3800, "sizes": {}}],
    })
    codes = saved["products"][0]["codes"]
    sale = stock.apply_op({"ref": secrets.token_hex(12), "kind": "sale", "payment": "UPI",
                           "at": "2026-10-05T12:00:00+05:30", "items": [{"code": codes[0]}]})
    seeds = [url_for("public.product_detail", dress_id=product.dress_id), url_for("public.serve_image", image_id=image.id), url_for("stock.tag_svg", code=codes[1])]
    bill_url = (sale.get("sale") or {}).get("bill_url") or sale.get("bill_url") or ""
    if "/bill/" in bill_url:
        seeds.append(url_for("stock.customer_bill", token=bill_url.rsplit("/bill/", 1)[1]))
    return seeds


def _rule_url(app, endpoint, **values):
    with app.test_request_context():
        return url_for(endpoint, **values)


def _start_pages(app):
    """Every GET page with no URL arguments (public site and stock blueprint), found from the url_map."""
    pages = set()
    for rule in app.url_map.iter_rules():
        if "GET" not in rule.methods or rule.endpoint == "static" or "/api/" in rule.rule:
            continue
        if rule.endpoint.split(".")[0] not in ("public", "stock") and rule.endpoint != "health":
            continue
        if set(rule.arguments) - set(rule.defaults or ()):
            continue
        pages.add(rule.rule)
    return sorted(pages)


def _sign_in(app):
    """A client with the shop password entered and the owner area unlocked, using whatever paths the app has."""
    client = app.test_client()
    assert client.post(_rule_url(app, "stock.login"), data={"password": PASSWORD}).status_code == 302
    unlocked = client.post(_rule_url(app, "stock.unlock"), data={"password": OWNER, "next": "/"})
    assert unlocked.status_code == 302
    return client


def _same_site(url):
    """Path+query of a same-site URL, or None for external / skipped URLs."""
    url = url.strip()
    if not url or url.startswith("#") or url.lower().startswith(SKIP_SCHEMES) or PLACEHOLDER.search(url):
        return None
    full = urljoin(BASE + "/", url) if not url.startswith(("http://", "https://", "//")) else url
    parts = urlsplit(full)
    # The test client's own host ("http://localhost") counts as this site too.
    if f"{parts.scheme}://{parts.netloc}" not in (BASE, "http://localhost"):
        return None
    path = urldefrag(parts.path or "/")[0] or "/"
    return path + (f"?{parts.query}" if parts.query else "")


def _crawl(client, seeds, checked, external, broken, redirects):
    """Breadth-first over same-site URLs. Records problems; mutates the given collections."""
    queue = deque((s, "(seed)") for s in seeds)
    while queue and len(checked) < MAX_URLS:
        url, found_on = queue.popleft()
        if url in checked:
            continue
        resp = client.get(url, follow_redirects=False)
        checked[url] = resp.status_code
        if resp.status_code == 404 or resp.status_code >= 500:
            broken.append((found_on, url, resp.status_code))
            continue
        if resp.status_code in (301, 302, 303, 307, 308):
            target = _same_site(resp.headers.get("Location", ""))
            redirects.append((url, resp.status_code, resp.headers.get("Location", "")))
            if target:
                queue.append((target, url))
            continue
        if resp.status_code == 200 and "text/html" in (resp.mimetype or ""):
            for raw in extract_urls(resp.get_data(as_text=True)):
                target = _same_site(raw)
                if target is None:
                    if raw.startswith(("http://", "https://", "//")) and not PLACEHOLDER.search(raw):
                        external.add(raw)
                elif target not in checked:
                    queue.append((target, url))


def test_internal_links(app):
    seeds = app.config["LINK_SEEDS"]
    checked, external, broken, redirects = {}, set(), [], []

    pages = _start_pages(app)
    assert pages, "no start pages found in the url_map"
    anon = app.test_client()
    _crawl(anon, [*pages, *seeds], checked, external, broken, redirects)

    owner = _sign_in(app)
    extra = [_rule_url(app, "stock.report_csv", kind=k, year=2026, month=10) for k in ("sales", "purchases")]
    _crawl(owner, [*pages, *extra, *seeds], checked, external, broken, redirects)

    print(f"\nlink check: {len(checked)} same-site URLs requested")
    print("redirects:", *(f"  {u} -> {s} {loc}" for u, s, loc in redirects), sep="\n")
    print("external links (not checked):", *(f"  {u}" for u in sorted(external)), sep="\n")

    real = [b for b in broken if (b[0], b[1]) not in KNOWN_BROKEN]
    assert not real, "Broken same-site links:\n" + "\n".join(
        f"  {url}  -> {status}  (found on {page})" for page, url, status in real)
    assert len(checked) >= 10, f"crawl looked too small: {sorted(checked)}"


_STRING = re.compile(r"""(['"`])(/(?:static|stock|team|master|img|d|bill)/[^'"`\s]*)\1""")
_CSS_URL = re.compile(r"""url\(\s*['"]?(/static/[^'")\s]+)""")


def _static_refs():
    for path in sorted(STATIC.rglob("*")):
        if path.suffix not in (".js", ".css"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        refs = [m.group(2) for m in _STRING.finditer(text)] + _CSS_URL.findall(text)
        for ref in refs:
            if "${" in ref or "{" in ref or "+" in ref:
                continue  # built at run time
            yield path, ref.split("?")[0].split("#")[0]


def test_static_references_in_js_and_css(app):
    missing, seen, pages = [], 0, []
    for path, ref in _static_refs():
        if not ref.startswith("/static/"):
            # Only plain GET pages are checked below; API paths need POST/JSON and are skipped.
            if "/api/" not in ref and not ref.endswith(("/", "=")) and "/sw.js" not in ref:
                pages.append((path, ref))
            continue
        seen += 1
        target = STATIC / unquote(ref[len("/static/"):])
        if ref.endswith("/") or not target.is_file():
            missing.append(f"  {ref}  (found in {path.relative_to(ROOT)})")
    print(f"\nstatic references checked: {seen}; page paths checked: {len(pages)}")
    assert not missing, "Static files named in JS/CSS that do not exist:\n" + "\n".join(missing)

    client = _sign_in(app)
    bad = []
    for path, ref in pages:
        url = re.split(r"[?#]", ref)[0]
        if url.endswith("-"):
            continue  # report names are finished at run time
        status = client.get(url, follow_redirects=False).status_code
        if status == 404 or status >= 500:
            bad.append(f"  {ref}  -> {status}  (found in {path.relative_to(ROOT)})")
    assert not bad, "Page paths named in JS that do not resolve:\n" + "\n".join(bad)


_MD_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)|!\[[^\]]*\]\(([^)\s]+)\)")


def test_markdown_links():
    broken, seen = [], 0
    files = [p for p in ROOT.rglob("*.md")
             if not any(part.startswith(".") or part in ("node_modules", "venv") for part in p.relative_to(ROOT).parts)]
    for md in sorted(files):
        text = re.sub(r"```.*?```", "", md.read_text(encoding="utf-8", errors="replace"), flags=re.S)
        text = re.sub(r"`[^`\n]*`", "", text)
        for m in _MD_LINK.finditer(text):
            link = (m.group(1) or m.group(2)).strip("<>")
            if link.startswith(("http://", "https://", "mailto:", "tel:", "#", "//")) or PLACEHOLDER.search(link):
                continue
            rel = unquote(link.split("#")[0].split("?")[0])
            if not rel:
                continue
            seen += 1
            target = (ROOT / rel.lstrip("/")) if rel.startswith("/") else (md.parent / rel)
            if not target.exists():
                broken.append(f"  {link}  (found in {md.relative_to(ROOT)})")
    print(f"\nmarkdown links checked: {seen} in {len(files)} files")
    assert not broken, "Markdown links to files that do not exist:\n" + "\n".join(broken)
