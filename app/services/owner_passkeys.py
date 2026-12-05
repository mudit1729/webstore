"""Face ID for Master: setting up the owner's passkeys and checking them.

WebAuthn through py_webauthn, which does the CBOR, COSE and signature checks.
On an iPhone the passkey opens with Face ID, on a Mac with Touch ID. A passkey
only counts while it was set up under today's owner password (`fingerprint`
is views._owner_fingerprint()), so changing STOCK_OWNER_PASSWORD turns every
Face ID set up before it off.

Each challenge waits in the signed session cookie, one for setting up and one
for unlocking, is used once and lasts 5 minutes. The lock itself (wrong tries,
the session lines) stays in views.py.
"""
from __future__ import annotations

import hmac
import hashlib
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from flask import current_app, session
from sqlalchemy.exc import IntegrityError
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json_dict
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.extensions import db
from app.models.passkey import OwnerPasskey
from app.services.stock_service import StockError, iso

SETUP = "stock_faceid_setup"
UNLOCK = "stock_faceid_unlock"
CHALLENGE_SECONDS = 5 * 60
TRANSPORTS = {t.value for t in AuthenticatorTransport}
# Checked in order: an iPhone also says "like Mac OS X", so it comes first. An
# iPad's Safari usually says "Macintosh" and shows as a Mac.
DEVICES = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android phone"), ("Macintosh", "Mac"),
           ("Windows", "Windows laptop"), ("CrOS", "Chromebook"))


def relying_party() -> tuple[str, list[str]]:
    """The site's name for passkeys (rp_id) and the pages that may use them.

    Both come from APP_URL, never from the request's Host header. The rp_id is
    the host without a leading "www.", so a passkey made on
    www.rangoli-boutique.com works on rangoli-boutique.com too; local runs and
    the tests use localhost."""
    url = urlsplit(current_app.config.get("APP_URL") or "http://localhost:5000")
    host = (url.hostname or "localhost").lower()
    rp_id = host.removeprefix("www.")
    port = f":{url.port}" if url.port else ""
    origins = [f"{url.scheme}://{name}{port}" for name in (host, rp_id, "www." + rp_id)]
    return rp_id, list(dict.fromkeys(origins))


def _user_handle() -> bytes:
    """Master has one user, the owner. The same handle every time, so setting
    Face ID up again on a phone replaces its old passkey instead of adding one."""
    key = current_app.config["SECRET_KEY"].encode()
    return hmac.new(key, b"stock-owner-passkey", hashlib.sha256).digest()[:16]


# ── challenges, in the session ─────────────────────────────────────────
def _new_challenge(kind: str) -> bytes:
    challenge = secrets.token_bytes(32)
    session[kind] = [bytes_to_base64url(challenge), time.time()]
    return challenge


def take_challenge(kind: str) -> bytes | None:
    """The waiting challenge, once: None when there is none or it is over 5 minutes old."""
    saved = session.pop(kind, None)
    if not saved or time.time() - saved[1] > CHALLENGE_SECONDS:
        return None
    return base64url_to_bytes(saved[0])


# ── the passkeys ───────────────────────────────────────────────────────
def valid_passkeys(fingerprint: str) -> list[OwnerPasskey]:
    return OwnerPasskey.query.filter_by(owner_fingerprint=fingerprint).order_by(OwnerPasskey.id).all()


def any_valid(fingerprint: str) -> bool:
    return db.session.query(OwnerPasskey.query.filter_by(owner_fingerprint=fingerprint).exists()).scalar()


def _descriptor(passkey: OwnerPasskey) -> PublicKeyCredentialDescriptor:
    transports = [AuthenticatorTransport(t) for t in passkey.transports.split(",") if t]
    return PublicKeyCredentialDescriptor(id=base64url_to_bytes(passkey.credential_id), transports=transports or None)


def as_dict(passkey: OwnerPasskey) -> dict:
    return {"id": passkey.id, "name": passkey.name, "created_at": iso(passkey.created_at),
            "last_used_at": iso(passkey.last_used_at)}


def device_name(user_agent: str, taken: set[str]) -> str:
    """"iPhone", "Mac"…, from the browser; "iPhone 2" when there is one already."""
    base = next((name for needle, name in DEVICES if needle in (user_agent or "")), "Phone or laptop")
    name, number = base, 2
    while name in taken:
        name, number = f"{base} {number}", number + 1
    return name


def _transports(credential) -> str:
    try:
        sent = credential["response"]["transports"]
    except (KeyError, TypeError):
        return ""
    if not isinstance(sent, list):
        return ""
    return ",".join(sorted({t for t in sent if isinstance(t, str) and t in TRANSPORTS}))


# ── setting Face ID up (Master already unlocked) ───────────────────────
def setup_options(fingerprint: str) -> dict:
    rp_id, _ = relying_party()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name="Rangoli Master",
        user_id=_user_handle(),
        user_name="Rangoli Master",
        user_display_name="Rangoli Master",
        challenge=_new_challenge(SETUP),
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,  # this phone's own Face ID
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[_descriptor(p) for p in valid_passkeys(fingerprint)],
    )
    return options_to_json_dict(options)


def save_passkey(fingerprint: str, credential, user_agent: str) -> dict:
    challenge = take_challenge(SETUP)
    if challenge is None:
        raise StockError("Setting up Face ID took too long. Try again.")
    rp_id, origins = relying_party()
    try:
        verified = verify_registration_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
            expected_origin=origins, require_user_verification=True,
        )
    except Exception:  # whatever the library says, the owner only needs to know it failed
        raise StockError("Face ID could not be set up. Try again, or keep using the owner password.") from None
    # Passkeys from before the owner password changed can never open Master again.
    OwnerPasskey.query.filter(OwnerPasskey.owner_fingerprint != fingerprint).delete(synchronize_session=False)
    passkey = OwnerPasskey(
        credential_id=bytes_to_base64url(verified.credential_id),
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        transports=_transports(credential),
        name=device_name(user_agent, {p.name for p in valid_passkeys(fingerprint)}),
        owner_fingerprint=fingerprint,
    )
    db.session.add(passkey)
    try:
        db.session.commit()
    except IntegrityError:  # the same passkey sent twice
        db.session.rollback()
        raise StockError("Face ID is already set up on this device.") from None
    return as_dict(passkey)


def remove_passkey(passkey_id: int) -> None:
    passkey = db.session.get(OwnerPasskey, passkey_id)
    if passkey is None:
        raise StockError("That Face ID is already removed.")
    db.session.delete(passkey)
    db.session.commit()


# ── unlocking Master with Face ID ──────────────────────────────────────
def unlock_options(fingerprint: str) -> dict:
    passkeys = valid_passkeys(fingerprint)
    if not passkeys:
        raise StockError("Face ID is not set up for Master. Use the owner password.")
    rp_id, _ = relying_party()
    options = generate_authentication_options(
        rp_id=rp_id,
        challenge=_new_challenge(UNLOCK),
        allow_credentials=[_descriptor(p) for p in passkeys],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return options_to_json_dict(options)


def check_unlock(fingerprint: str, credential, challenge: bytes) -> bool:
    """Is this Face ID answer from one of today's passkeys, for this challenge?
    On yes, its use is recorded."""
    credential_id = credential.get("id") if isinstance(credential, dict) else None
    if not isinstance(credential_id, str) or not credential_id:
        return False
    passkey = OwnerPasskey.query.filter_by(credential_id=credential_id, owner_fingerprint=fingerprint).first()
    if passkey is None:
        return False
    rp_id, origins = relying_party()
    try:
        verified = verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origins,
            credential_public_key=passkey.public_key, credential_current_sign_count=passkey.sign_count,
            require_user_verification=True,
        )
    except Exception:  # a bad signature, a wrong site, a reused count: all just "no"
        return False
    passkey.sign_count = verified.new_sign_count
    passkey.last_used_at = datetime.now(timezone.utc)
    db.session.commit()
    return True
