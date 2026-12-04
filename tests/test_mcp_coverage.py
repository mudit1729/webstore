"""Extra MCP coverage: OAuth provider edge cases, consent page, tool error branches."""
import asyncio
import base64
import hashlib
import io
import logging
import secrets
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import Client
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull
from PIL import Image as PILImage
from pydantic import AnyUrl
from starlette.testclient import TestClient

import app.mcp_server as mcp_pkg
from app import create_app
from app.asgi import build_asgi_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.mcp_server import auth, build_mcp_server, mcp_enabled
from app.models.audit_log import AuditLog
from app.models.image import Image
from app.models.mcp_oauth import McpOAuthClient, McpOAuthCode, McpOAuthToken
from app.models.product import Product
from app.models.stock import Piece
from app.models.variant import VariantOption

API_KEY = "coverage-api-key-" + "y" * 40
PASSWORD = "coverage-owner-password"
BASE = "http://localhost:5000"
PROTOCOL = "2025-06-18"
REDIRECT = "https://chatgpt.com/connector_platform_oauth_redirect"


# ── fixtures ───────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def cov_app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("mcpcov") / "store.db"

    class CovConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path}"
        REDIS_URL = ""
        APP_URL = BASE
        MCP_OWNER_PASSWORD = PASSWORD
        MCP_API_KEYS = f"cov={API_KEY}"

    config_map["mcp-cov"] = CovConfig
    app = create_app("mcp-cov")
    with app.app_context():
        db.create_all()
    yield app
    config_map.pop("mcp-cov", None)


@pytest.fixture(scope="module")
def providers():
    return []


@pytest.fixture(scope="module")
def http(cov_app, providers):
    """ASGI client; every StoreAuthProvider built is recorded in `providers`."""
    original = mcp_pkg.StoreAuthProvider

    class Recording(original):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            providers.append(self)

    mp = pytest.MonkeyPatch()
    mp.setattr(mcp_pkg, "StoreAuthProvider", Recording)
    try:
        with TestClient(build_asgi_app(cov_app), base_url=BASE) as client:
            yield client
    finally:
        mp.undo()


@pytest.fixture(scope="module")
def provider(http, providers):
    return providers[-1]


@pytest.fixture(scope="module")
def server(cov_app):
    return build_mcp_server(cov_app)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def fake_sleep(_seconds):
        return None

    monkeypatch.setattr(auth.anyio, "sleep", fake_sleep)


def run(coro):
    return asyncio.run(coro)


def png_b64(colour=(10, 120, 200)):
    buf = io.BytesIO()
    PILImage.new("RGB", (40, 50), colour).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def call(server, name, args=None):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, args or {})

    return asyncio.run(go())


def ok(result):
    assert not result.is_error, result.content
    return result.structured_content


def err(result):
    assert result.is_error
    return " ".join(getattr(c, "text", "") for c in result.content)


def make_client(provider, client_id=None, redirect=REDIRECT):
    client_id = client_id or "c-" + secrets.token_hex(6)
    info = OAuthClientInformationFull(
        client_id=client_id,
        client_name="Test app",
        redirect_uris=[AnyUrl(redirect)],
        token_endpoint_auth_method="none",
        scope="store",
    )
    run(provider.register_client(info))
    return info


# ── mcp package __init__ ───────────────────────────────────────────────
def _fake_app(**config):
    base = {"APP_URL": BASE, "SECRET_KEY": "k" * 32}
    base.update(config)
    return SimpleNamespace(config=base)


def test_mcp_enabled_needs_a_way_to_sign_in():
    assert not mcp_enabled(_fake_app())
    assert mcp_enabled(_fake_app(MCP_OWNER_PASSWORD="pw"))
    assert mcp_enabled(_fake_app(MCP_API_KEYS="a=" + "k" * 40))


def test_build_server_logs_when_sign_in_methods_missing(caplog):
    with caplog.at_level(logging.INFO, logger="app.mcp_server"):
        build_mcp_server(_fake_app(MCP_API_KEYS="a=" + "k" * 40))
    assert "OAuth sign-in (ChatGPT) is off" in caplog.text
    assert "no MCP_API_KEYS" not in caplog.text

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.mcp_server"):
        build_mcp_server(_fake_app(MCP_OWNER_PASSWORD="pw"))
    assert "no MCP_API_KEYS set" in caplog.text
    assert "OAuth sign-in (ChatGPT) is off" not in caplog.text


# ── parse_api_keys ─────────────────────────────────────────────────────
def test_parse_api_keys_variants(caplog):
    long_a, long_b, long_c = "a" * 32, "b" * 40, "c" * 33
    with caplog.at_level(logging.WARNING, logger="app.mcp_server.auth"):
        keys = auth.parse_api_keys(f" , gemini={long_a},{long_b}, =  {long_c}, short=tooshort ,  ")
    assert keys == {long_a: "gemini", long_b: "api-key", long_c: "api-key"}
    assert "Ignoring MCP API key 'short'" in caplog.text
    assert auth.parse_api_keys("") == {}
    assert auth.parse_api_keys(None) == {}
    assert auth.parse_api_keys("x" * 31) == {}  # one char short of the minimum


# ── provider internals ─────────────────────────────────────────────────
def test_in_app_rolls_back_and_reraises(provider, cov_app):
    rolled = []

    def boom():
        db.session.add(McpOAuthClient(client_id="never-saved", client_info={}))
        rolled.append(True)
        raise RuntimeError("kaboom")

    with pytest.raises(RuntimeError, match="kaboom"):
        provider._in_app(boom)
    with cov_app.app_context():
        assert db.session.get(McpOAuthClient, "never-saved") is None
    assert provider._in_app(lambda: 42) == 42


def test_register_client_limit(provider, monkeypatch):
    monkeypatch.setattr(auth, "MAX_CLIENTS", 0)
    info = OAuthClientInformationFull(client_id="too-many", redirect_uris=[AnyUrl(REDIRECT)])
    with pytest.raises(RegistrationError) as exc:
        run(provider.register_client(info))
    assert exc.value.error == "invalid_client_metadata"
    assert "Too many" in exc.value.error_description
    assert run(provider.get_client("too-many")) is None


def test_register_endpoint_rejects_when_full(http, monkeypatch):
    monkeypatch.setattr(auth, "MAX_CLIENTS", 0)
    response = http.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "X"})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client_metadata"


def test_authorize_refused_without_owner_password():
    provider = auth.StoreAuthProvider(_fake_app(MCP_API_KEYS="a=" + "k" * 40), issuer_url=BASE)
    info = OAuthClientInformationFull(client_id="x", redirect_uris=[AnyUrl(REDIRECT)])
    params = AuthorizationParams(
        state="s", scopes=["store"], code_challenge="c" * 43,
        redirect_uri=AnyUrl(REDIRECT), redirect_uri_provided_explicitly=True,
    )
    with pytest.raises(AuthorizeError) as exc:
        run(provider.authorize(info, params))
    assert exc.value.error == "temporarily_unavailable"
    assert "MCP_OWNER_PASSWORD" in exc.value.error_description


def test_load_authorization_code_unknown_or_other_client(provider, cov_app):
    owner = make_client(provider)
    other = make_client(provider)
    assert run(provider.load_authorization_code(owner, "no-such-code")) is None

    params = AuthorizationParams(
        state=None, scopes=["store"], code_challenge="c" * 43,
        redirect_uri=AnyUrl(REDIRECT), redirect_uri_provided_explicitly=True,
    )
    code = run(provider._db(lambda: provider._create_code(owner.client_id, params)))
    assert run(provider.load_authorization_code(other, code)) is None
    loaded = run(provider.load_authorization_code(owner, code))
    assert loaded.client_id == owner.client_id and loaded.scopes == ["store"]
    assert loaded.expires_at > time.time()


def test_exchange_code_that_was_already_used(provider, cov_app):
    client = make_client(provider)
    gone = AuthorizationCode(
        code="already-spent", client_id=client.client_id, scopes=["store"], expires_at=time.time() + 60,
        code_challenge="c" * 43, redirect_uri=AnyUrl(REDIRECT), redirect_uri_provided_explicitly=True,
    )
    with pytest.raises(TokenError) as exc:
        run(provider.exchange_authorization_code(client, gone))
    assert exc.value.error == "invalid_grant"
    assert "already used" in exc.value.error_description
    with cov_app.app_context():
        assert McpOAuthToken.query.filter_by(client_id=client.client_id).count() == 0


def _issue(provider, client, scopes=("store",)):
    return run(provider._db(lambda: provider._issue_tokens(client.client_id, list(scopes), None, "owner")))


def test_issue_tokens_cleans_up_expired_rows(provider, cov_app):
    client = make_client(provider)
    with cov_app.app_context():
        db.session.add(McpOAuthToken(
            token_hash="e" * 64, kind="access", grant_id="old", client_id=client.client_id,
            scopes=["store"], expires_at=int(time.time()) - 10,
        ))
        db.session.add(McpOAuthCode(
            code_hash="f" * 64, client_id=client.client_id, data={}, expires_at=time.time() - 10,
        ))
        db.session.commit()
    tokens = _issue(provider, client)
    assert tokens.access_token.startswith("rb_at_") and tokens.refresh_token.startswith("rb_rt_")
    assert tokens.expires_in == auth.ACCESS_TTL and tokens.scope == "store"
    with cov_app.app_context():
        assert db.session.get(McpOAuthToken, "e" * 64) is None
        assert db.session.get(McpOAuthCode, "f" * 64) is None
        rows = McpOAuthToken.query.filter_by(client_id=client.client_id).all()
        assert sorted(r.kind for r in rows) == ["access", "refresh"]
        assert len({r.grant_id for r in rows}) == 1
        assert all(r.token_hash not in (tokens.access_token, tokens.refresh_token) for r in rows)  # hashed


def test_load_refresh_token_rejections(provider, cov_app):
    client = make_client(provider)
    other = make_client(provider)
    tokens = _issue(provider, client)

    assert run(provider.load_refresh_token(client, "unknown")) is None
    assert run(provider.load_refresh_token(client, tokens.access_token)) is None  # wrong kind
    assert run(provider.load_refresh_token(other, tokens.refresh_token)) is None  # wrong client
    good = run(provider.load_refresh_token(client, tokens.refresh_token))
    assert good.client_id == client.client_id and good.scopes == ["store"]

    with cov_app.app_context():
        row = db.session.get(McpOAuthToken, auth._hash(tokens.refresh_token))
        row.expires_at = int(time.time()) - 5
        db.session.commit()
    assert run(provider.load_refresh_token(client, tokens.refresh_token)) is None  # expired


def test_exchange_refresh_token_errors_and_rotation(provider, cov_app):
    client = make_client(provider)
    tokens = _issue(provider, client)
    ghost = RefreshToken(token="rb_rt_ghost", client_id=client.client_id, scopes=["store"])
    with pytest.raises(TokenError) as exc:
        run(provider.exchange_refresh_token(client, ghost, []))
    assert exc.value.error == "invalid_grant" and "not found" in exc.value.error_description

    real = RefreshToken(token=tokens.refresh_token, client_id=client.client_id, scopes=["store"])
    with pytest.raises(TokenError) as exc:
        run(provider.exchange_refresh_token(client, real, ["store", "admin"]))
    assert exc.value.error == "invalid_scope"
    # a refused refresh must not rotate anything
    assert run(provider.load_access_token(tokens.access_token)).client_id == client.client_id

    fresh = run(provider.exchange_refresh_token(client, real, []))
    assert fresh.scope == "store" and fresh.access_token != tokens.access_token
    assert run(provider.load_access_token(tokens.access_token)) is None
    assert run(provider.load_refresh_token(client, tokens.refresh_token)) is None


def test_load_access_token_rejections(provider, cov_app):
    client = make_client(provider)
    tokens = _issue(provider, client)
    assert run(provider.load_access_token("nonsense")) is None
    assert run(provider.load_access_token(tokens.refresh_token)) is None  # refresh is not an access token
    api = run(provider.load_access_token(API_KEY))
    assert api.client_id == "api-key:cov" and api.scopes == ["store"]
    assert run(provider.load_access_token(API_KEY + "x")) is None

    good = run(provider.load_access_token(tokens.access_token))
    assert good.client_id == client.client_id and good.subject == "owner"
    with cov_app.app_context():
        row = db.session.get(McpOAuthToken, auth._hash(tokens.access_token))
        row.expires_at = int(time.time()) - 1
        db.session.commit()
    assert run(provider.load_access_token(tokens.access_token)) is None


def test_revoke_token_removes_pair_and_ignores_unknown(provider, cov_app):
    client = make_client(provider)
    tokens = _issue(provider, client)
    run(provider.revoke_token(AccessToken(token="never-issued", client_id="x", scopes=[])))  # no error
    run(provider.revoke_token(RefreshToken(token=tokens.refresh_token, client_id=client.client_id, scopes=["store"])))
    with cov_app.app_context():
        assert McpOAuthToken.query.filter_by(client_id=client.client_id).count() == 0


def test_lockout_window_expires(provider):
    ip = "10.9.8.7"
    assert not provider._locked_out(ip)
    for _ in range(auth.MAX_FAILURES):
        provider._record_failure(ip)
    assert provider._locked_out(ip)
    count, since = provider._failures[ip]
    assert count == auth.MAX_FAILURES
    provider._failures[ip] = (count, since - auth.LOCKOUT_SECONDS - 1)
    assert not provider._locked_out(ip)
    assert ip not in provider._failures  # forgotten, so the count restarts


# ── HTTP: OAuth endpoints ──────────────────────────────────────────────
def _register(http, redirect=REDIRECT):
    response = http.post("/register", json={
        "redirect_uris": [redirect], "client_name": "ChatGPT",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "client_secret_post", "scope": "store",
    })
    assert response.status_code == 201, response.text
    return response.json()


def _challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def _authorize(http, client, redirect=REDIRECT, state="st"):
    verifier = secrets.token_urlsafe(48)
    response = http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": redirect,
        "code_challenge": _challenge(verifier), "code_challenge_method": "S256", "state": state, "scope": "store",
    }, follow_redirects=False)
    assert response.status_code == 302, response.text
    return verifier, parse_qs(urlsplit(response.headers["location"]).query)["req"][0]


def _approve(http, req):
    response = http.post("/mcp/authorize/confirm", data={"req": req, "password": PASSWORD, "action": "allow"},
                         follow_redirects=False)
    assert response.status_code == 302
    return parse_qs(urlsplit(response.headers["location"]).query)["code"][0]


def _token_form(client, code, verifier, redirect=REDIRECT):
    return {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
            "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
            "code_verifier": verifier}


def _rpc_initialize(http, token):
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1"}}}
    return http.post("/mcp", json=body, headers=headers)


def test_authorize_rejects_unregistered_redirect_uri(http):
    client = _register(http)
    response = http.get("/authorize", params={
        "response_type": "code", "client_id": client["client_id"], "redirect_uri": "https://evil.example/cb",
        "code_challenge": _challenge("v" * 50), "code_challenge_method": "S256", "state": "x",
    }, follow_redirects=False)
    assert response.status_code == 400
    assert "redirect" in response.text.lower()
    assert "location" not in response.headers


def test_authorize_rejects_unknown_client(http):
    response = http.get("/authorize", params={
        "response_type": "code", "client_id": "nobody", "redirect_uri": REDIRECT,
        "code_challenge": _challenge("v" * 50), "code_challenge_method": "S256",
    }, follow_redirects=False)
    assert response.status_code == 400


def test_token_pkce_failure(http):
    client = _register(http)
    verifier, req = _authorize(http, client)
    code = _approve(http, req)
    bad = http.post("/token", data=_token_form(client, code, "w" * 60))
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_grant"
    assert "code_verifier" in bad.json()["error_description"]


def test_token_wrong_redirect_uri(http):
    client = _register(http)
    verifier, req = _authorize(http, client)
    code = _approve(http, req)
    bad = http.post("/token", data=_token_form(client, code, verifier, redirect="https://chatgpt.com/other"))
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_request"


def test_token_wrong_client_secret(http):
    client = _register(http)
    verifier, req = _authorize(http, client)
    code = _approve(http, req)
    form = _token_form(client, code, verifier)
    form["client_secret"] = "not-the-secret"
    bad = http.post("/token", data=form)
    assert bad.status_code == 401
    assert bad.json()["error"] == "invalid_client"


def test_token_expired_code(http, cov_app):
    client = _register(http)
    verifier, req = _authorize(http, client)
    code = _approve(http, req)
    with cov_app.app_context():
        row = db.session.get(McpOAuthCode, auth._hash(code))
        row.expires_at = time.time() - 1
        db.session.commit()
    bad = http.post("/token", data=_token_form(client, code, verifier))
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_grant"
    assert "expired" in bad.json()["error_description"]


def test_token_code_for_other_client_is_unknown(http):
    first, second = _register(http), _register(http)
    verifier, req = _authorize(http, first)
    code = _approve(http, req)
    bad = http.post("/token", data=_token_form(second, code, verifier))
    assert bad.status_code == 400
    assert bad.json()["error"] == "invalid_grant"


def _full_tokens(http):
    client = _register(http)
    verifier, req = _authorize(http, client)
    code = _approve(http, req)
    response = http.post("/token", data=_token_form(client, code, verifier))
    assert response.status_code == 200, response.text
    return client, response.json()


def _refresh_form(client, refresh, **extra):
    return {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client["client_id"],
            "client_secret": client.get("client_secret", ""), **extra}


def test_refresh_flow_rejections(http, cov_app):
    client, tokens = _full_tokens(http)

    unknown = http.post("/token", data=_refresh_form(client, "rb_rt_unknown"))
    assert unknown.status_code == 400 and unknown.json()["error"] == "invalid_grant"

    widened = http.post("/token", data=_refresh_form(client, tokens["refresh_token"], scope="store other"))
    assert widened.status_code == 400 and widened.json()["error"] == "invalid_scope"
    assert _rpc_initialize(http, tokens["access_token"]).status_code == 200  # nothing rotated

    with cov_app.app_context():
        row = db.session.get(McpOAuthToken, auth._hash(tokens["refresh_token"]))
        row.expires_at = int(time.time()) - 1
        db.session.commit()
    expired = http.post("/token", data=_refresh_form(client, tokens["refresh_token"]))
    assert expired.status_code == 400 and expired.json()["error"] == "invalid_grant"


def test_refresh_rotation_over_http(http):
    client, tokens = _full_tokens(http)
    again = http.post("/token", data=_refresh_form(client, tokens["refresh_token"]))
    assert again.status_code == 200
    assert _rpc_initialize(http, tokens["access_token"]).status_code == 401
    replay = http.post("/token", data=_refresh_form(client, tokens["refresh_token"]))
    assert replay.status_code == 400  # old refresh token is gone
    assert _rpc_initialize(http, again.json()["access_token"]).status_code == 200


def test_expired_access_token_is_401(http, cov_app):
    _, tokens = _full_tokens(http)
    assert _rpc_initialize(http, tokens["access_token"]).status_code == 200
    with cov_app.app_context():
        row = db.session.get(McpOAuthToken, auth._hash(tokens["access_token"]))
        row.expires_at = int(time.time()) - 1
        db.session.commit()
    response = _rpc_initialize(http, tokens["access_token"])
    assert response.status_code == 401
    assert "resource_metadata" in response.headers["www-authenticate"]


def test_revoked_refresh_token_kills_access_token(http):
    client, tokens = _full_tokens(http)
    revoked = http.post("/revoke", data={
        "token": tokens["refresh_token"], "token_type_hint": "refresh_token",
        "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
    })
    assert revoked.status_code == 200
    assert _rpc_initialize(http, tokens["access_token"]).status_code == 401
    assert http.post("/token", data=_refresh_form(client, tokens["refresh_token"])).status_code == 400


def test_revoking_an_unknown_token_is_still_200(http):
    client = _register(http)
    revoked = http.post("/revoke", data={
        "token": "rb_at_never-issued", "client_id": client["client_id"],
        "client_secret": client.get("client_secret", ""),
    })
    assert revoked.status_code == 200


# ── HTTP: consent page ─────────────────────────────────────────────────
def test_consent_page_content_and_headers(http):
    client = _register(http)
    _, req = _authorize(http, client)
    page = http.get("/mcp/authorize/confirm", params={"req": req})
    assert page.status_code == 200
    assert "ChatGPT" in page.text and "chatgpt.com" in page.text
    assert "Owner password" in page.text
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]


def test_consent_link_expired(http, provider, monkeypatch):
    client = _register(http)
    _, req = _authorize(http, client)
    monkeypatch.setattr(auth, "CONSENT_TTL", -1)
    for response in (
        http.get("/mcp/authorize/confirm", params={"req": req}),
        http.post("/mcp/authorize/confirm", data={"req": req, "password": PASSWORD, "action": "allow"}),
    ):
        assert response.status_code == 400
        assert "has expired" in response.text


def test_consent_link_with_bad_payload(http, provider):
    for payload in ({"client_id": "x"}, {"client_id": "x", "params": {"nope": 1}}):
        token = provider._serializer.dumps(payload)  # validly signed but unusable
        response = http.get("/mcp/authorize/confirm", params={"req": token})
        assert response.status_code == 400
        assert "not valid" in response.text
    assert "not valid" in http.get("/mcp/authorize/confirm").text  # missing req


def test_consent_link_for_unknown_client(http, provider):
    params = AuthorizationParams(
        state="s", scopes=["store"], code_challenge="c" * 43,
        redirect_uri=AnyUrl(REDIRECT), redirect_uri_provided_explicitly=True,
    )
    token = provider._serializer.dumps({"client_id": "deleted-client", "params": params.model_dump(mode="json")})
    response = http.get("/mcp/authorize/confirm", params={"req": token})
    assert response.status_code == 400 and "Unknown app" in response.text


def test_wrong_passwords_lock_the_address_out(http, provider, cov_app):
    client = _register(http)
    _, req = _authorize(http, client)
    provider._failures.clear()
    wrong = {"req": req, "password": "nope", "action": "allow"}
    for _ in range(auth.MAX_FAILURES):
        response = http.post("/mcp/authorize/confirm", data=wrong, follow_redirects=False)
        assert response.status_code == 401
        assert "not right" in response.text
    # Locked: even the right password is refused, and no code is issued.
    with cov_app.app_context():
        codes_before = McpOAuthCode.query.count()
    locked = http.post("/mcp/authorize/confirm", data={**wrong, "password": PASSWORD}, follow_redirects=False)
    assert locked.status_code == 429
    assert "Too many wrong passwords" in locked.text
    with cov_app.app_context():
        assert McpOAuthCode.query.count() == codes_before

    # Deny still works while locked out (it never asks for the password).
    denied = http.post("/mcp/authorize/confirm", data={"req": req, "action": "deny"}, follow_redirects=False)
    assert denied.status_code == 302

    # After 15 minutes the address is let back in.
    count, since = provider._failures["testclient"]
    provider._failures["testclient"] = (count, since - auth.LOCKOUT_SECONDS - 1)
    allowed = http.post("/mcp/authorize/confirm", data={**wrong, "password": PASSWORD}, follow_redirects=False)
    assert allowed.status_code == 302
    assert "code=" in allowed.headers["location"]
    provider._failures.clear()


# ── MCP tools: error and edge branches ─────────────────────────────────
def _add(server, **args):
    args.setdefault("title", "Cov product")
    args.setdefault("price_inr", 1500)
    return ok(call(server, "add_product", args))


def _set_status(cov_app, code, status):
    with cov_app.app_context():
        p = Product.query.filter_by(dress_id=code).one()
        p.status = status
        db.session.commit()


def test_add_product_clean_words_blank_and_too_long(server):
    added = _add(server, categories=["", "  ", "Silk  Saree", "silk saree"], tags=["x"])
    assert added["categories"] == ["silk saree"]
    message = err(call(server, "add_product", {"title": "T", "price_inr": 100, "tags": ["z" * 41]}))
    assert "tag entry must be 40 characters or fewer" in message
    message = err(call(server, "add_product", {"title": "T", "price_inr": 100, "categories": ["c" * 41]}))
    assert "category entry" in message


def test_add_product_rejects_url_and_base64_together(server, cov_app):
    with cov_app.app_context():
        before = Product.query.count()
    message = err(call(server, "add_product", {
        "title": "T", "price_inr": 100, "photo_url": "https://example.com/a.png", "photo_base64": png_b64()}))
    assert "either photo_url or photo_base64" in message
    with cov_app.app_context():
        assert Product.query.count() == before


def test_add_product_with_duplicate_variants_and_no_photo(server, cov_app):
    added = _add(server, variants=[
        {"type": "Size", "value": "M"}, {"type": " Size ", "value": "M "}, {"type": "Size", "value": "L"},
    ])
    assert [(v["type"], v["value"]) for v in added["variants"]] == [("Size", "M"), ("Size", "L")]
    assert added["has_photo"] is False and "without a photo" in added["next_step"]


def test_set_photo_replaces_original_and_bumps_version(server, cov_app):
    code = _add(server, photo_base64=png_b64())["dress_id"]
    result = ok(call(server, "set_product_photo", {"dress_id": code, "photo_base64": png_b64((1, 2, 3))}))
    assert result["has_photo"] is True
    with cov_app.app_context():
        pid = Product.query.filter_by(dress_id=code).one().id
        images = Image.query.filter_by(product_id=pid).all()
        assert [(i.type, i.version, i.status) for i in images] == [("ORIGINAL", 2, "READY")]
        assert images[0].storage_key == f"mcp/{code}/original-v2.jpg" and images[0].url == f"/img/{images[0].id}"
        entry = AuditLog.query.filter_by(action="EDIT_METADATA", product_id=pid).one()
        assert entry.payload["changes"] == {"photo": "replaced"} and entry.admin_id == 0


def test_set_photo_needs_a_source_and_a_known_product(server):
    code = _add(server)["dress_id"]
    assert "Give photo_url or photo_base64" in err(call(server, "set_product_photo", {"dress_id": code}))
    assert "No product with code D-99999" in err(
        call(server, "set_product_photo", {"dress_id": "D-99999", "photo_base64": png_b64()}))


def test_search_filters_by_status_and_min_price(server):
    unique = "zz" + secrets.token_hex(3)
    cheap = _add(server, title=f"{unique} cheap", price_inr=500)["dress_id"]
    dear = _add(server, title=f"{unique} dear", price_inr=9000)["dress_id"]
    found = ok(call(server, "search_products", {"query": unique, "min_price_inr": 1000}))
    assert [p["dress_id"] for p in found["products"]] == [dear] and found["total"] == 1
    found = ok(call(server, "search_products", {"query": unique, "min_price_inr": 500, "max_price_inr": 500}))
    assert [p["dress_id"] for p in found["products"]] == [cheap]
    assert ok(call(server, "search_products", {"query": unique, "status": "DRAFT"}))["total"] == 2
    assert ok(call(server, "search_products", {"query": unique, "status": "PUBLISHED"}))["total"] == 0
    # percent / underscore are literals, not wildcards
    assert ok(call(server, "search_products", {"query": "%"}))["total"] == 0
    assert ok(call(server, "search_products", {"query": unique, "limit": 1}))["returned"] == 1


def test_photo_ranking_prefers_ai_then_newest(server, cov_app):
    code = _add(server, photo_base64=png_b64())["dress_id"]
    with cov_app.app_context():
        p = Product.query.filter_by(dress_id=code).one()
        original = Image.query.filter_by(product_id=p.id).one()
        ai_old = Image(product_id=p.id, type="AI_GENERATED", version=1, status="READY", image_data=b"a")
        ai_new = Image(product_id=p.id, type="AI_GENERATED", version=2, status="READY", image_data=b"b")
        failed = Image(product_id=p.id, type="AI_GENERATED", version=3, status="FAILED", image_data=b"c")
        db.session.add_all([ai_old, ai_new, failed])
        db.session.commit()
        original_id, newest_id = original.id, ai_new.id
        p.status = "PUBLISHED"
        db.session.commit()
    # Lower-ranked rows (original / older AI) come back after the newest one in id order
    # for at least one product, so the "keep the best" comparison is exercised.
    details = ok(call(server, "get_product", {"dress_id": code}))
    assert details["photo_url"] == f"{BASE}/img/{newest_id}"
    assert details["photo_url"] != f"{BASE}/img/{original_id}"


def test_photo_ranking_original_after_ai_in_id_order(server, cov_app):
    code = _add(server)["dress_id"]
    with cov_app.app_context():
        p = Product.query.filter_by(dress_id=code).one()
        ai = Image(product_id=p.id, type="AI_GENERATED", version=1, status="READY", image_data=b"a")
        db.session.add(ai)
        db.session.flush()
        orig = Image(product_id=p.id, type="ORIGINAL", version=1, status="READY", image_data=b"o")
        db.session.add(orig)
        p.status = "PUBLISHED"
        db.session.commit()
        ai_id = ai.id
    assert ok(call(server, "get_product", {"dress_id": code}))["photo_url"] == f"{BASE}/img/{ai_id}"


def test_update_product_every_field(server, cov_app):
    code = _add(server, title="Old title", description="old", price_inr=1000,
                categories=["a"], tags=["t"], variants=[{"type": "Size", "value": "S"}])["dress_id"]
    result = ok(call(server, "update_product", {
        "dress_id": code, "title": "  New title ", "description": " new words ", "price_inr": 1200,
        "categories": ["Kurti", "Sets"], "tags": ["Cotton"], "variants": [{"type": "Size", "value": "XL"}],
    }))
    assert result["title"] == "New title" and result["description"] == "new words"
    assert result["price_inr"] == 1200 and result["categories"] == ["kurti", "sets"]
    assert result["tags"] == ["cotton"] and result["variants"] == [{"type": "Size", "value": "XL"}]
    with cov_app.app_context():
        pid = Product.query.filter_by(dress_id=code).one().id
        assert [v.value for v in VariantOption.query.filter_by(product_id=pid)] == ["XL"]
        price = AuditLog.query.filter_by(action="EDIT_PRICE", product_id=pid).one()
        assert price.payload["old_paise"] == 100000 and price.payload["new_paise"] == 120000
        meta = AuditLog.query.filter_by(action="EDIT_METADATA", product_id=pid).one()
        assert set(meta.payload["changes"]) == {"title", "description", "categories", "tags", "variants"}
        assert meta.payload["changes"]["title"] == ["Old title", "New title"]
        assert "price_inr" not in meta.payload["changes"]


def test_update_product_nothing_changed(server):
    code = _add(server, title="Same", description="d", price_inr=700)["dress_id"]
    message = err(call(server, "update_product", {
        "dress_id": code, "title": " Same ", "description": "d", "price_inr": 700}))
    assert "Nothing to change" in message
    assert "Nothing to change" in err(call(server, "update_product", {"dress_id": code}))


def test_update_product_price_only_has_no_metadata_audit(server, cov_app):
    code = _add(server, price_inr=700)["dress_id"]
    assert ok(call(server, "update_product", {"dress_id": code, "price_inr": 800}))["price_inr"] == 800
    with cov_app.app_context():
        pid = Product.query.filter_by(dress_id=code).one().id
        assert AuditLog.query.filter_by(action="EDIT_PRICE", product_id=pid).count() == 1
        assert AuditLog.query.filter_by(action="EDIT_METADATA", product_id=pid).count() == 0


def test_update_product_title_only_leaves_lists_alone(server):
    code = _add(server, categories=["keep"], tags=["me"])["dress_id"]
    result = ok(call(server, "update_product", {"dress_id": code, "title": "Renamed"}))
    assert result["categories"] == ["keep"] and result["tags"] == ["me"]


def test_update_product_clearing_lists_counts_as_change(server):
    code = _add(server, categories=["a"], tags=["b"])["dress_id"]
    result = ok(call(server, "update_product", {"dress_id": code, "categories": [], "tags": []}))
    assert result["categories"] == [] and result["tags"] == []


def test_status_transitions_and_errors(server, cov_app):
    code = _add(server, photo_base64=png_b64())["dress_id"]

    # drafts cannot be hidden or sold out
    assert "is a draft, so it is already off the website" in err(
        call(server, "set_product_status", {"dress_id": code, "status": "HIDDEN"}))
    assert "is a draft. Publish it first" in err(
        call(server, "set_product_status", {"dress_id": code, "status": "SOLD_OUT"}))

    assert ok(call(server, "set_product_status", {"dress_id": code, "status": "PUBLISHED"}))["status"] == "PUBLISHED"
    noop = ok(call(server, "set_product_status", {"dress_id": code, "status": "PUBLISHED"}))
    assert noop["note"] == "Already PUBLISHED; nothing changed."

    assert ok(call(server, "set_product_status", {"dress_id": code, "status": "HIDDEN"}))["page_url"] is None
    assert ok(call(server, "set_product_status", {"dress_id": code, "status": "PUBLISHED"}))["status"] == "PUBLISHED"
    assert ok(call(server, "set_product_status", {"dress_id": code, "status": "SOLD_OUT"}))["status"] == "SOLD_OUT"
    # sold out -> published takes the default "PUBLISH" action
    assert ok(call(server, "set_product_status", {"dress_id": code, "status": "PUBLISHED"}))["status"] == "PUBLISHED"

    with cov_app.app_context():
        pid = Product.query.filter_by(dress_id=code).one().id
        actions = [a.action for a in AuditLog.query.filter_by(product_id=pid).order_by(AuditLog.id)]
    assert actions == ["CREATE_DRAFT", "PUBLISH", "HIDE", "UNHIDE", "MARK_SOLD_OUT", "PUBLISH"]


def test_discard_blocked_by_stock_pieces(server, cov_app):
    code = _add(server)["dress_id"]
    with cov_app.app_context():
        pid = Product.query.filter_by(dress_id=code).one().id
        db.session.add(Piece(code="P-" + secrets.token_hex(4), product_id=pid, price_paise=100000))
        db.session.commit()
    assert "has stock pieces from a supplier bill" in err(call(server, "discard_draft", {"dress_id": code}))
    with cov_app.app_context():
        assert Product.query.filter_by(dress_id=code).count() == 1
        assert AuditLog.query.filter_by(action="DISCARD", product_id=pid).count() == 0


def test_discard_draft_success_audited(server, cov_app):
    added = _add(server, title="Throwaway", photo_base64=png_b64())
    result = ok(call(server, "discard_draft", {"dress_id": added["dress_id"]}))
    assert result == {"discarded": added["dress_id"], "title": "Throwaway"}
    with cov_app.app_context():
        assert Product.query.filter_by(dress_id=added["dress_id"]).count() == 0
        entry = AuditLog.query.filter_by(action="DISCARD").order_by(AuditLog.id.desc()).first()
        assert entry.payload["dress_id"] == added["dress_id"] and entry.payload["via"] == "mcp"


def test_tool_failure_rolls_back_the_session(server, cov_app, monkeypatch):
    """A crash inside a tool must not leave half a product behind."""
    import app.mcp_server.tools as tools

    with cov_app.app_context():
        before = Product.query.count()

    def explode(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(tools, "_audit", explode)
    message = err(call(server, "add_product", {"title": "Ghost", "price_inr": 100}))
    assert message == "Error executing tool add_product"  # internals are not leaked
    with cov_app.app_context():
        assert Product.query.count() == before
