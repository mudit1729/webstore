"""Sign-in for the remote MCP server.

Two ways in:

* **API keys** (MCP_API_KEYS) for agents that can send an
  ``Authorization: Bearer <key>`` header, such as Gemini CLI or Claude.
* **OAuth** for ChatGPT, which cannot send custom headers. ChatGPT registers
  itself (dynamic client registration), the owner approves it once on
  /mcp/authorize/confirm with MCP_OWNER_PASSWORD, and ChatGPT then holds an
  access token (1 hour) and a refresh token (30 days).

PKCE, redirect-URI and expiry checks are done by the MCP SDK's handlers; this
module stores clients, codes and tokens (hashed) and renders the approval page.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import secrets
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import anyio.to_thread
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from app.extensions import db
from app.models.mcp_oauth import McpOAuthClient, McpOAuthCode, McpOAuthToken

logger = logging.getLogger(__name__)

SCOPE = "store"
ACCESS_TTL = 60 * 60  # 1 hour
REFRESH_TTL = 60 * 60 * 24 * 30  # 30 days
CODE_TTL = 5 * 60
CONSENT_TTL = 10 * 60
CONSENT_PATH = "/mcp/authorize/confirm"
MAX_CLIENTS = 500
MIN_API_KEY_LENGTH = 32

# Wrong-password throttle: 5 misses per address locks it out for 15 minutes.
MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def parse_api_keys(raw: str) -> dict[str, str]:
    """Parse "name=key,name2=key2" into {key: name}. Short keys are ignored."""
    keys: dict[str, str] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        name, sep, key = part.partition("=")
        if not sep:
            name, key = "api-key", part
        name, key = name.strip() or "api-key", key.strip()
        if len(key) < MIN_API_KEY_LENGTH:
            logger.warning("Ignoring MCP API key %r: shorter than %d characters", name, MIN_API_KEY_LENGTH)
            continue
        keys[key] = name
    return keys


class StoreAuthProvider:
    """OAuth authorization server + API-key check, backed by the store database."""

    def __init__(self, flask_app, issuer_url: str):
        self.app = flask_app
        self.issuer_url = issuer_url.rstrip("/")
        self.api_keys = parse_api_keys(flask_app.config.get("MCP_API_KEYS", ""))
        self.owner_password = flask_app.config.get("MCP_OWNER_PASSWORD", "")
        self._serializer = URLSafeTimedSerializer(flask_app.config["SECRET_KEY"], salt="mcp-consent")
        self._failures: dict[str, tuple[int, float]] = {}
        self._failures_lock = threading.Lock()

    # ── helpers ────────────────────────────────────────────────────────
    def _in_app(self, fn: Callable[[], Any]) -> Any:
        with self.app.app_context():
            try:
                return fn()
            except Exception:
                db.session.rollback()
                raise

    async def _db(self, fn: Callable[[], Any]) -> Any:
        return await anyio.to_thread.run_sync(self._in_app, fn)

    def _issue_tokens(self, client_id: str, scopes: list[str], resource: str | None, subject: str | None) -> OAuthToken:
        now = int(time.time())
        grant_id = secrets.token_hex(8)
        access = "rb_at_" + secrets.token_urlsafe(32)
        refresh = "rb_rt_" + secrets.token_urlsafe(32)
        # Housekeeping: drop expired rows while we are here.
        McpOAuthToken.query.filter(McpOAuthToken.expires_at < now).delete(synchronize_session=False)
        McpOAuthCode.query.filter(McpOAuthCode.expires_at < now).delete(synchronize_session=False)
        for token, kind, ttl in ((access, "access", ACCESS_TTL), (refresh, "refresh", REFRESH_TTL)):
            db.session.add(
                McpOAuthToken(
                    token_hash=_hash(token),
                    kind=kind,
                    grant_id=grant_id,
                    client_id=client_id,
                    scopes=scopes,
                    resource=resource,
                    subject=subject,
                    expires_at=now + ttl,
                )
            )
        db.session.commit()
        return OAuthToken(
            access_token=access,
            token_type="Bearer",  # noqa: S106 - the OAuth token type, not a secret
            expires_in=ACCESS_TTL,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    # ── clients ────────────────────────────────────────────────────────
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        def load():
            row = db.session.get(McpOAuthClient, client_id)
            return OAuthClientInformationFull.model_validate(row.client_info) if row else None

        return await self._db(load)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        def save():
            if McpOAuthClient.query.count() >= MAX_CLIENTS:
                raise RegistrationError(
                    error="invalid_client_metadata",
                    error_description="Too many registered clients",
                )
            db.session.add(
                McpOAuthClient(
                    client_id=client_info.client_id,
                    client_info=client_info.model_dump(mode="json", exclude_none=True),
                )
            )
            db.session.commit()
            logger.info("MCP client registered: %s (%s)", client_info.client_id, client_info.client_name)

        await self._db(save)

    # ── authorization ──────────────────────────────────────────────────
    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self.owner_password:
            raise AuthorizeError(
                error="temporarily_unavailable",
                error_description="Sign-in is switched off: MCP_OWNER_PASSWORD is not set",
            )
        request_token = self._serializer.dumps(
            {"client_id": client.client_id, "params": params.model_dump(mode="json")}
        )
        return construct_redirect_uri(f"{self.issuer_url}{CONSENT_PATH}", req=request_token)

    def _load_consent_request(self, token: str) -> tuple[str, AuthorizationParams]:
        data = self._serializer.loads(token, max_age=CONSENT_TTL)
        return data["client_id"], AuthorizationParams.model_validate(data["params"])

    def _create_code(self, client_id: str, params: AuthorizationParams) -> str:
        code = secrets.token_urlsafe(32)
        scopes = params.scopes or [SCOPE]
        db.session.add(
            McpOAuthCode(
                code_hash=_hash(code),
                client_id=client_id,
                data={
                    "scopes": scopes,
                    "code_challenge": params.code_challenge,
                    "redirect_uri": str(params.redirect_uri),
                    "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
                    "resource": params.resource,
                    "subject": "owner",
                },
                expires_at=time.time() + CODE_TTL,
            )
        )
        db.session.commit()
        return code

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        def load():
            row = db.session.get(McpOAuthCode, _hash(authorization_code))
            if not row or row.client_id != client.client_id:
                return None
            return AuthorizationCode(
                code=authorization_code, client_id=row.client_id, expires_at=row.expires_at, **row.data
            )

        return await self._db(load)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        def exchange():
            # Codes are single use: deleting it first means a replay finds nothing.
            deleted = McpOAuthCode.query.filter_by(code_hash=_hash(authorization_code.code)).delete(
                synchronize_session=False
            )
            if not deleted:
                db.session.rollback()
                raise TokenError(error="invalid_grant", error_description="Authorization code already used")
            return self._issue_tokens(
                client.client_id,
                authorization_code.scopes or [SCOPE],
                authorization_code.resource,
                authorization_code.subject,
            )

        return await self._db(exchange)

    # ── refresh tokens ─────────────────────────────────────────────────
    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        def load():
            row = db.session.get(McpOAuthToken, _hash(refresh_token))
            if not row or row.kind != "refresh" or row.client_id != client.client_id:
                return None
            if row.expires_at and row.expires_at < time.time():
                return None
            return RefreshToken(
                token=refresh_token,
                client_id=row.client_id,
                scopes=row.scopes or [SCOPE],
                expires_at=row.expires_at,
                resource=row.resource,
                subject=row.subject,
            )

        return await self._db(load)

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        def exchange():
            row = db.session.get(McpOAuthToken, _hash(refresh_token.token))
            if not row:
                raise TokenError(error="invalid_grant", error_description="Refresh token not found")
            granted = scopes or refresh_token.scopes
            if not set(granted) <= set(refresh_token.scopes):
                raise TokenError(error="invalid_scope", error_description="Cannot widen scopes on refresh")
            # Rotate: the old access + refresh pair stops working.
            McpOAuthToken.query.filter_by(grant_id=row.grant_id).delete(synchronize_session=False)
            return self._issue_tokens(client.client_id, granted, refresh_token.resource, refresh_token.subject)

        return await self._db(exchange)

    # ── access tokens ──────────────────────────────────────────────────
    async def load_access_token(self, token: str) -> AccessToken | None:
        for key, name in self.api_keys.items():
            if hmac.compare_digest(token.encode(), key.encode()):
                return AccessToken(token=token, client_id=f"api-key:{name}", scopes=[SCOPE], subject=name)

        def load():
            row = db.session.get(McpOAuthToken, _hash(token))
            if not row or row.kind != "access":
                return None
            if row.expires_at and row.expires_at < time.time():
                return None
            return AccessToken(
                token=token,
                client_id=row.client_id,
                scopes=row.scopes or [SCOPE],
                expires_at=row.expires_at,
                resource=row.resource,
                subject=row.subject,
            )

        return await self._db(load)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        def revoke():
            row = db.session.get(McpOAuthToken, _hash(token.token))
            if row:
                McpOAuthToken.query.filter_by(grant_id=row.grant_id).delete(synchronize_session=False)
                db.session.commit()

        await self._db(revoke)

    # ── owner approval page ────────────────────────────────────────────
    def _locked_out(self, ip: str) -> bool:
        with self._failures_lock:
            count, since = self._failures.get(ip, (0, 0.0))
            if count and time.time() - since > LOCKOUT_SECONDS:
                self._failures.pop(ip, None)
                return False
            return count >= MAX_FAILURES

    def _record_failure(self, ip: str) -> None:
        with self._failures_lock:
            count, since = self._failures.get(ip, (0, time.time()))
            self._failures[ip] = (count + 1, since)

    async def consent_page(self, request: Request) -> Response:
        if request.method == "GET":
            token = request.query_params.get("req", "")
            form: dict[str, str] = {}
        else:
            form = dict(await request.form())
            token = form.get("req", "")

        try:
            client_id, params = self._load_consent_request(token)
        except SignatureExpired:
            return _page("This sign-in link has expired", "<p>Go back to the app and connect again.</p>", 400)
        except (BadSignature, KeyError, ValueError):
            return _page("This sign-in link is not valid", "<p>Go back to the app and connect again.</p>", 400)

        client = await self.get_client(client_id)
        if client is None:
            return _page("Unknown app", "<p>Go back to the app and connect again.</p>", 400)

        if request.method == "POST":
            if form.get("action") == "deny":
                return RedirectResponse(
                    construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state),
                    status_code=302,
                )
            ip = request.client.host if request.client else "unknown"
            if self._locked_out(ip):
                return _consent_form(token, client, params, "Too many wrong passwords. Try again in 15 minutes.", 429)
            password = form.get("password", "")
            if not hmac.compare_digest(password.encode(), self.owner_password.encode()):
                self._record_failure(ip)
                logger.warning("Wrong MCP owner password from %s", ip)
                await anyio.sleep(1)
                return _consent_form(token, client, params, "That password is not right.", 401)

            code = await self._db(lambda: self._create_code(client_id, params))
            logger.info("MCP client approved: %s (%s)", client_id, client.client_name)
            return RedirectResponse(
                construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state),
                status_code=302,
            )

        return _consent_form(token, client, params, None, 200)


# ── HTML ───────────────────────────────────────────────────────────────
_STYLE = """
:root{--bg:#faf6f1;--card:#ffffff;--fg:#3a322b;--muted:#6b5e52;--line:#d4cbc0;--accent:#7a3b3f;--accent-dk:#612e31;--on-accent:#ffffff;--error:#8b3a3a}
@media (prefers-color-scheme: dark){:root{--bg:#1f1a16;--card:#2a231e;--fg:#f3ece4;--muted:#c4b8ab;--line:#4a4038;--accent:#c4777c;--accent-dk:#d68d92;--on-accent:#1f1a16;--error:#e29a9a;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;
padding:48px max(16px,env(safe-area-inset-left,0px)) 48px max(16px,env(safe-area-inset-right,0px))}
main{max-width:440px;margin:0 auto;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:28px}
h1{font:600 28px/1.2 Georgia,'Times New Roman',serif;margin:0 0 12px}
p{margin:0 0 12px}.muted{color:var(--muted);font-size:14px}
ul{margin:0 0 16px;padding-left:20px}
label{display:block;font-weight:600;margin:16px 0 6px}
input[type=password]{width:100%;height:46px;padding:0 12px;font:inherit;color:var(--fg);background:var(--bg);border:1px solid var(--muted);border-radius:6px}
.row{display:flex;flex-direction:row-reverse;gap:10px;margin-top:20px}
button{flex:1;height:46px;font:inherit;font-weight:600;border-radius:6px;cursor:pointer}
.allow{background:var(--accent);color:var(--on-accent);border:0}.allow:hover{background:var(--accent-dk)}
.deny{background:transparent;color:var(--fg);border:1px solid var(--line)}
.error{color:var(--error);font-weight:600}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
"""


def _page(title: str, body_html: str, status: int) -> HTMLResponse:
    doc = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{html.escape(title)} · Rangoli Boutique</title><style>{_STYLE}</style></head>"
        f"<body><main><h1>{html.escape(title)}</h1>{body_html}</main></body></html>"
    )
    return HTMLResponse(
        doc,
        status_code=status,
        headers={
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https: http://localhost:* http://127.0.0.1:*; frame-ancestors 'none'",
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


def _consent_form(
    token: str, client: OAuthClientInformationFull, params: AuthorizationParams, error: str | None, status: int
) -> HTMLResponse:
    app_name = client.client_name or "An app"
    redirect_host = urlsplit(str(params.redirect_uri)).hostname or "unknown"
    error_html = f"<p class='error' role='alert'>{html.escape(error)}</p>" if error else ""
    body = f"""
<p><b>{html.escape(app_name)}</b> wants to manage the Rangoli Boutique catalogue.</p>
<p class="muted">It will send you back to {html.escape(redirect_host)}.</p>
<p>If you allow it, it can:</p>
<ul><li>search and read every product, including drafts</li>
<li>add new products as drafts and change details and prices</li>
<li>publish, hide or mark products sold out</li></ul>
{error_html}
<form method="post" action="{CONSENT_PATH}">
<input type="hidden" name="req" value="{html.escape(token)}">
<label for="password">Owner password</label>
<input id="password" name="password" type="password" autocomplete="current-password" autofocus>
<div class="row"><button class="allow" type="submit" name="action" value="allow">Allow</button>
<button class="deny" type="submit" name="action" value="deny">Don't allow</button></div>
</form>"""
    return _page("Connect an app to your store", body, status)
