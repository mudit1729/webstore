"""Tests for the remote MCP server: tools, API-key access and the OAuth flow."""
import asyncio
import base64
import hashlib
import io
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import Client
from PIL import Image as PILImage
from starlette.testclient import TestClient

from app import create_app
from app.asgi import build_asgi_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.mcp_server import build_mcp_server
from app.models.audit_log import AuditLog

API_KEY = "test-api-key-" + "x" * 40
PASSWORD = "owner-password-for-tests"
BASE = "http://localhost:5000"
PROTOCOL = "2025-06-18"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"


@pytest.fixture(scope="module")
def mcp_app(tmp_path_factory):
    # A file database: tools run in worker threads, and each thread would see
    # its own empty copy of an in-memory SQLite database.
    db_path = tmp_path_factory.mktemp("mcp") / "store.db"

    class McpTestConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        REDIS_URL = ""
        APP_URL = BASE
        MCP_OWNER_PASSWORD = PASSWORD
        MCP_API_KEYS = f"tester={API_KEY}"

    config_map["mcp-test"] = McpTestConfig
    app = create_app("mcp-test")
    with app.app_context():
        db.create_all()
    yield app
    config_map.pop("mcp-test", None)


@pytest.fixture(scope="module")
def server(mcp_app):
    return build_mcp_server(mcp_app)


def _photo_b64(colour=(180, 60, 70)):
    buf = io.BytesIO()
    PILImage.new("RGB", (60, 80), colour).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def call(server, name, args=None):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, args or {})

    return asyncio.run(go())


def ok(result):
    assert not result.is_error, result.content
    return result.structured_content


def error_text(result):
    assert result.is_error
    return " ".join(getattr(c, "text", "") for c in result.content)


# ── tools ──────────────────────────────────────────────────────────────
def test_lists_all_tools(server):
    async def go():
        async with Client(server) as client:
            return await client.list_tools()

    names = {t.name for t in asyncio.run(go()).tools}
    assert names == {
        "search_products", "get_product", "add_product", "update_product",
        "set_product_photo", "photo_upload_link", "set_product_status", "discard_draft", "store_overview",
    }


def test_add_search_publish_flow(server, mcp_app):
    added = ok(call(server, "add_product", {
        "title": "Pink kurti with pant",
        "price_inr": 2500,
        "description": "Cotton kurti with matching pant",
        "categories": ["Kurti", "kurti", " Sets "],
        "tags": ["pink", "cotton"],
        "variants": [{"type": "Size", "value": "M"}, {"type": "Size", "value": "L"}],
        "photo_base64": _photo_b64(),
    }))
    code = added["dress_id"]
    assert code.startswith("D-")
    assert added["status"] == "DRAFT"
    assert added["has_photo"] is True
    assert added["categories"] == ["kurti", "sets"]
    assert added["page_url"] is None  # drafts are not public
    assert [v["value"] for v in added["variants"]] == ["M", "L"]

    found = ok(call(server, "search_products", {"query": "pink cotton"}))
    assert found["total"] == 1 and found["products"][0]["dress_id"] == code
    assert ok(call(server, "search_products", {"query": "silk"}))["total"] == 0
    assert ok(call(server, "search_products", {"category": "kurti"}))["total"] == 1
    assert ok(call(server, "search_products", {"max_price_inr": 2000}))["total"] == 0

    published = ok(call(server, "set_product_status", {"dress_id": code, "status": "PUBLISHED"}))
    assert published["status"] == "PUBLISHED"
    assert published["page_url"] == f"{BASE}/d/{code}"
    assert published["photo_url"].startswith(f"{BASE}/img/")

    # A bare number works as a code.
    number = code.split("-")[1]
    assert ok(call(server, "get_product", {"dress_id": number}))["title"] == "Pink kurti with pant"

    updated = ok(call(server, "update_product", {"dress_id": code, "price_inr": 2700, "tags": ["pink"]}))
    assert updated["price_inr"] == 2700 and updated["tags"] == ["pink"]

    sold = ok(call(server, "set_product_status", {"dress_id": code, "status": "SOLD_OUT"}))
    assert sold["status"] == "SOLD_OUT" and sold["page_url"]

    assert "not a draft" in error_text(call(server, "discard_draft", {"dress_id": code}))

    with mcp_app.app_context():
        actions = [a.action for a in AuditLog.query.filter(AuditLog.admin_id == 0).all()]
        payload = AuditLog.query.filter_by(action="CREATE_DRAFT").first().payload
    assert {"CREATE_DRAFT", "PUBLISH", "EDIT_PRICE", "EDIT_METADATA", "MARK_SOLD_OUT"} <= set(actions)
    assert payload["via"] == "mcp"


def test_publish_needs_a_photo(server):
    draft = ok(call(server, "add_product", {"title": "White kurti", "price_inr": 2500}))
    assert draft["has_photo"] is False
    assert "no photo" in error_text(call(server, "set_product_status", {"dress_id": draft["dress_id"], "status": "PUBLISHED"}))

    with_photo = ok(call(server, "set_product_photo", {"dress_id": draft["dress_id"], "photo_base64": _photo_b64((240, 240, 240))}))
    assert with_photo["has_photo"] is True
    assert ok(call(server, "discard_draft", {"dress_id": draft["dress_id"]}))["discarded"] == draft["dress_id"]
    assert "No product" in error_text(call(server, "get_product", {"dress_id": draft["dress_id"]}))


def test_rejects_bad_input(server):
    assert "not a product code" in error_text(call(server, "get_product", {"dress_id": "kurti"}))
    assert "https://" in error_text(call(server, "add_product", {"title": "X", "price_inr": 100, "photo_url": "http://example.com/a.jpg"}))
    assert "private address" in error_text(call(server, "add_product", {"title": "X", "price_inr": 100, "photo_url": "https://127.0.0.1/a.jpg"}))
    assert "Invalid image" in error_text(call(server, "add_product", {"title": "X", "price_inr": 100, "photo_base64": base64.b64encode(b"not an image").decode()}))
    assert call(server, "add_product", {"title": "X", "price_inr": 0}).is_error
    assert "No product" in error_text(call(server, "update_product", {"dress_id": "D-9999", "title": "Y"}))


def test_store_overview(server):
    overview = ok(call(server, "store_overview"))
    assert overview["total_products"] == sum(overview["products_by_status"].values())
    assert overview["website"] == BASE


# ── HTTP: website, API keys, OAuth ─────────────────────────────────────
@pytest.fixture(scope="module")
def http(mcp_app):
    with TestClient(build_asgi_app(mcp_app), base_url=BASE) as client:
        yield client


def rpc(http, method, params=None, token=None, rid=1):
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
    return http.post("/mcp", json=body, headers=headers)


def initialize(http, token):
    return rpc(http, "initialize", {
        "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"},
    }, token)


def test_website_still_served(http):
    assert http.get("/").status_code == 200


def test_mcp_requires_a_token(http):
    response = initialize(http, None)
    assert response.status_code == 401
    assert "resource_metadata" in response.headers.get("www-authenticate", "")
    assert initialize(http, "wrong-token").status_code == 401


def test_discovery_documents(http):
    resource = http.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == f"{BASE}/mcp"
    server_meta = http.get("/.well-known/oauth-authorization-server").json()
    assert server_meta["registration_endpoint"] == f"{BASE}/register"
    assert "S256" in server_meta["code_challenge_methods_supported"]


def test_api_key_works_over_http(http):
    response = initialize(http, API_KEY)
    assert response.status_code == 200, response.text
    assert response.json()["result"]["serverInfo"]["name"] == "rangoli-boutique"
    tools = rpc(http, "tools/list", token=API_KEY, rid=2)
    assert tools.status_code == 200, tools.text
    assert len(tools.json()["result"]["tools"]) == 9


def _register(http):
    response = http.post("/register", json={
        "redirect_uris": [REDIRECT],
        "client_name": "ChatGPT",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "client_secret_post",
        "scope": "store",
    })
    assert response.status_code == 201, response.text
    return response.json()


def _start_authorize(http, client, state="state-123"):
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    response = http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "scope": "store",
    }, follow_redirects=False)
    assert response.status_code == 302, response.text
    confirm = response.headers["location"]
    assert "/mcp/authorize/confirm?req=" in confirm
    req = parse_qs(urlsplit(confirm).query)["req"][0]
    return verifier, req


def test_oauth_flow(http):
    client = _register(http)
    verifier, req = _start_authorize(http, client)

    page = http.get("/mcp/authorize/confirm", params={"req": req})
    assert page.status_code == 200 and "ChatGPT" in page.text
    assert page.headers["x-frame-options"] == "DENY"

    wrong = http.post("/mcp/authorize/confirm", data={"req": req, "password": "nope", "action": "allow"}, follow_redirects=False)
    assert wrong.status_code == 401

    allowed = http.post("/mcp/authorize/confirm", data={"req": req, "password": PASSWORD, "action": "allow"}, follow_redirects=False)
    assert allowed.status_code == 302
    query = parse_qs(urlsplit(allowed.headers["location"]).query)
    assert query["state"] == ["state-123"]
    code = query["code"][0]

    token_form = {
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
        "client_id": client["client_id"], "client_secret": client.get("client_secret", ""), "code_verifier": verifier,
    }
    tokens = http.post("/token", data=token_form)
    assert tokens.status_code == 200, tokens.text
    tokens = tokens.json()
    assert tokens["token_type"].lower() == "bearer" and tokens["refresh_token"]

    assert http.post("/token", data=token_form).status_code == 400  # codes work once

    assert initialize(http, tokens["access_token"]).status_code == 200

    refreshed = http.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
        "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
    })
    assert refreshed.status_code == 200, refreshed.text
    refreshed = refreshed.json()
    assert initialize(http, tokens["access_token"]).status_code == 401  # rotated out
    assert initialize(http, refreshed["access_token"]).status_code == 200

    revoked = http.post("/revoke", data={
        "token": refreshed["access_token"], "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
    })
    assert revoked.status_code == 200, revoked.text
    assert initialize(http, refreshed["access_token"]).status_code == 401


def test_oauth_deny(http):
    client = _register(http)
    _, req = _start_authorize(http, client, state="s2")
    denied = http.post("/mcp/authorize/confirm", data={"req": req, "action": "deny"}, follow_redirects=False)
    assert denied.status_code == 302
    query = parse_qs(urlsplit(denied.headers["location"]).query)
    assert query["error"] == ["access_denied"] and query["state"] == ["s2"]


def test_tampered_consent_link(http):
    assert http.get("/mcp/authorize/confirm", params={"req": "forged"}).status_code == 400


# ── photos for the shop's stock, and upload links for photo files ─────
def _stock_design(mcp_app, tagged=True):
    """A design from a supplier bill, like the shop's app makes, with its tags printed."""
    from datetime import datetime, timezone

    from app.models.stock import Piece
    from app.services import stock_service as stock

    with mcp_app.app_context():
        stock.ensure_default_locations()
        saved = stock.save_bill({
            "supplier": "Link Fashions", "bill_no": secrets.token_hex(4), "bill_date": "2026-12-01", "total_inr": 2100,
            "lines": [{"title": "Blue kurti", "hsn": "6206", "quantity": 2, "cost_inr": 1000, "gst_rate": 5, "price_inr": 2000, "sizes": {}}],
        })
        codes = saved["products"][0]["codes"]
        if tagged:
            for piece in Piece.query.filter(Piece.code.in_(codes)):
                piece.tag_printed_at = datetime.now(timezone.utc)
            db.session.commit()
    return codes[0].rsplit("-", 1)[0], codes


def _photo(size=(60, 80), colour=(30, 90, 160)):
    buf = io.BytesIO()
    PILImage.new("RGB", size, colour).save(buf, format="JPEG")
    return buf.getvalue()


def _stored_photo(mcp_app, code):
    from app.models.image import Image
    from app.models.product import Product

    with mcp_app.app_context():
        product = Product.query.filter_by(dress_id=code).one()
        image = Image.query.filter_by(product_id=product.id, type="ORIGINAL").one()
        return PILImage.open(io.BytesIO(image.image_data)).size, product.status


def test_tag_codes_work_as_product_codes(server, mcp_app):
    code, codes = _stock_design(mcp_app, tagged=False)
    number = code.split("-")[1]
    for given in (codes[1], codes[1].lower(), f"{number}-2", f" {code} "):
        assert ok(call(server, "get_product", {"dress_id": given}))["dress_id"] == code
    for bad in ("D-1019-", "D-1019-2-3", "D1019", "kurti"):
        assert "D-1019-2 on a tag" in error_text(call(server, "get_product", {"dress_id": bad}))


def test_a_photo_puts_a_tagged_stock_design_on_the_website_like_the_app(server, mcp_app):
    code, codes = _stock_design(mcp_app)
    done = ok(call(server, "set_product_photo", {"dress_id": codes[0], "photo_base64": base64.b64encode(_photo((3000, 1000))).decode()}))
    assert done["dress_id"] == code and done["status"] == "PUBLISHED" and done["page_url"] == f"{BASE}/d/{code}"
    assert _stored_photo(mcp_app, code) == ((2000, 667), "PUBLISHED")  # shrunk like the app's photos

    untagged, _ = _stock_design(mcp_app, tagged=False)
    assert ok(call(server, "set_product_photo", {"dress_id": untagged, "photo_base64": _photo_b64()}))["status"] == "DRAFT"


def _link(server, code):
    link = ok(call(server, "photo_upload_link", {"dress_id": code}))
    assert link["upload_url"].startswith(f"{BASE}/mcp/photo/") and link["expires_in_minutes"] == 15
    assert link["how"] == f'curl -F photo=@photo.jpg "{link["upload_url"]}"'
    return link["upload_url"][len(BASE):]


def test_upload_link_takes_a_photo_file_once(server, mcp_app, http):
    code, codes = _stock_design(mcp_app)
    path = _link(server, codes[1])
    sent = http.post(path, files={"photo": ("photo.jpg", _photo(), "image/jpeg")})
    assert sent.status_code == 200, sent.text
    assert sent.json()["dress_id"] == code and sent.json()["status"] == "PUBLISHED" and sent.json()["has_photo"] is True
    again = http.post(path, files={"photo": ("photo.jpg", _photo(), "image/jpeg")})
    assert again.status_code == 404 and "photo_upload_link" in again.json()["error"]
    with mcp_app.app_context():
        audit = AuditLog.query.filter_by(action="EDIT_METADATA").order_by(AuditLog.id.desc()).first()
        assert audit.payload["via"] == "mcp" and audit.payload["client"] == "local"

    # The file itself as the body works too, and replaces the photo.
    raw = http.post(_link(server, code), content=_photo((50, 40)), headers={"Content-Type": "image/jpeg"})
    assert raw.status_code == 200, raw.text
    assert _stored_photo(mcp_app, code) == ((50, 40), "PUBLISHED")


def test_upload_link_refuses_what_it_cannot_use(server, mcp_app, http, monkeypatch):
    from app.mcp_server import tools

    code, _ = _stock_design(mcp_app)
    path = _link(server, code)
    assert http.post("/mcp/photo/made-up", content=_photo()).status_code == 404
    no_length = http.post(path, content=iter([_photo()]))  # streamed, so no Content-Length
    assert no_length.status_code == 411 and "curl -F" in no_length.json()["error"]
    no_photo = http.post(path, files={"picture": ("photo.jpg", _photo(), "image/jpeg")})
    assert no_photo.status_code == 400 and 'named "photo"' in no_photo.json()["error"]
    assert http.post(path, content=b"").status_code == 400
    not_image = http.post(path, files={"photo": ("photo.jpg", b"not an image", "image/jpeg")})
    assert not_image.status_code == 400 and "Invalid image" in not_image.json()["error"]
    monkeypatch.setattr(tools, "MAX_FILE_SIZE", 10)
    too_big = http.post(path, content=b"x" * 70_000)
    assert too_big.status_code == 413 and "10 MB" in too_big.json()["error"]
    monkeypatch.undo()
    # None of those used the link up.
    assert http.post(path, files={"photo": ("photo.jpg", _photo(), "image/jpeg")}).status_code == 200


def test_upload_link_runs_out_and_dies_with_its_product(server, mcp_app, http, monkeypatch):
    from app.mcp_server import tools
    from app.models.settings import Settings

    code, _ = _stock_design(mcp_app)
    old = _link(server, code)
    with mcp_app.app_context():
        for row in Settings.query.filter(Settings.key.startswith(tools.UPLOAD_LINKS)):
            issued, rest = row.value.split(" ", 1)
            row.value = f"{int(issued) - tools.UPLOAD_SECONDS - 1} {rest}"
        db.session.commit()
    assert http.post(old, content=_photo()).status_code == 404  # over 15 minutes old
    _link(server, code)  # making a new link clears the old ones
    with mcp_app.app_context():
        assert Settings.query.filter(Settings.key.startswith(tools.UPLOAD_LINKS)).count() == 1

    # Two uploads at the same moment: the one that doesn't get to use the link up is refused.
    path = _link(server, code)
    monkeypatch.setattr(tools, "_take_link", lambda token: False)
    assert http.post(path, content=_photo()).status_code == 404
    monkeypatch.undo()

    draft = ok(call(server, "add_product", {"title": "Gone kurti", "price_inr": 900}))
    gone = _link(server, draft["dress_id"])
    ok(call(server, "discard_draft", {"dress_id": draft["dress_id"]}))
    assert http.post(gone, content=_photo()).status_code == 404
