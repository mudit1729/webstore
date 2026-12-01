"""OAuth records for the remote MCP server (/mcp).

ChatGPT and other MCP clients sign in with OAuth: they register themselves
(dynamic client registration), the shop owner approves them once with the
owner password, and they then hold short-lived access tokens plus a refresh
token. Only SHA-256 hashes of codes and tokens are stored.
"""
from datetime import datetime, timezone
from app.extensions import db


def _now():
    return datetime.now(timezone.utc)


class McpOAuthClient(db.Model):
    __tablename__ = "mcp_oauth_clients"

    client_id = db.Column(db.String(64), primary_key=True)
    client_info = db.Column(db.JSON, nullable=False)  # OAuthClientInformationFull as JSON
    created_at = db.Column(db.DateTime(timezone=True), default=_now)

    def __repr__(self):
        return f"<McpOAuthClient {self.client_id}>"


class McpOAuthCode(db.Model):
    __tablename__ = "mcp_oauth_codes"

    code_hash = db.Column(db.String(64), primary_key=True)
    client_id = db.Column(db.String(64), nullable=False, index=True)
    data = db.Column(db.JSON, nullable=False)  # AuthorizationCode fields, minus the code
    expires_at = db.Column(db.Float, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=_now)


class McpOAuthToken(db.Model):
    __tablename__ = "mcp_oauth_tokens"

    token_hash = db.Column(db.String(64), primary_key=True)
    kind = db.Column(db.String(10), nullable=False)  # "access" or "refresh"
    grant_id = db.Column(db.String(32), nullable=False, index=True)  # pairs access + refresh
    client_id = db.Column(db.String(64), nullable=False, index=True)
    scopes = db.Column(db.JSON, nullable=False, default=list)
    resource = db.Column(db.String(512))
    subject = db.Column(db.String(64))
    expires_at = db.Column(db.Integer)  # unix seconds; null = no expiry
    created_at = db.Column(db.DateTime(timezone=True), default=_now)
