"""Face ID for Master: the owner's passkeys (WebAuthn).

A passkey lives on the owner's phone or laptop (in iCloud Keychain on Apple
devices) and is opened with Face ID or Touch ID. The server keeps only its
public key. Each one remembers the owner password it was set up under (as a
fingerprint, never the password): once STOCK_OWNER_PASSWORD changes, it no
longer opens Master.
"""
from datetime import datetime, timezone

from app.extensions import db


def _now():
    return datetime.now(timezone.utc)


class OwnerPasskey(db.Model):
    __tablename__ = "owner_passkeys"

    id = db.Column(db.Integer, primary_key=True)
    credential_id = db.Column(db.String(1400), nullable=False, unique=True)  # base64url, as the browser sends it
    public_key = db.Column(db.LargeBinary, nullable=False)  # COSE key
    sign_count = db.Column(db.BigInteger, nullable=False, default=0)
    transports = db.Column(db.Text, nullable=False, default="")  # "hybrid,internal"
    name = db.Column(db.String(60), nullable=False, default="")  # "iPhone", from the browser
    owner_fingerprint = db.Column(db.String(64), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=_now)
    last_used_at = db.Column(db.DateTime(timezone=True), nullable=True)
