"""Face ID for Master: passkeys (WebAuthn) as a second way to unlock it.

A soft passkey made here (an ES256 key, no attestation, like a phone's) goes
through the real py_webauthn checks end to end. The rarer failures swap the
library's verify functions for fakes.
"""
import base64
import hashlib
import json
import secrets
import time
from datetime import datetime
from types import SimpleNamespace

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import base64url_to_bytes

from app import create_app
from app.blueprints.stock import views
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.passkey import OwnerPasskey
from app.models.settings import Settings
from app.models.sign_in_failure import SignInFailure
from app.services import owner_passkeys as passkeys
from app.services.stock_service import StockError

PASSWORD = "shop-password-for-faceid-tests"
OWNER = "owner-password-for-faceid-tests"
BASE = "http://localhost:5000"
HEADERS = {"X-Stock-App": "1"}
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
FAILED = "Face ID didn't work. Use the owner password."
TOO_MANY = "Too many wrong tries. Wait 15 minutes, then try again."


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("owner_faceid") / "store.db"
    config = type("FaceIdTestConfig", (TestingConfig,), {
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_path}", "APP_URL": BASE, "GEMINI_API_KEY": "",
        "SECRET_KEY": "secret-key-for-faceid-tests", "STOCK_PASSWORD": PASSWORD, "STOCK_OWNER_PASSWORD": OWNER,
    })
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(config_map, "owner-faceid", config)
        flask_app = create_app("owner-faceid")
    with flask_app.app_context():
        db.create_all()
    return flask_app


@pytest.fixture(autouse=True)
def fresh(app, monkeypatch):
    """No passkeys, challenges or wrong tries left over from other tests, and no one-second waits."""
    monkeypatch.setattr(views.time, "sleep", lambda seconds: None)

    def clear():
        with app.app_context():
            SignInFailure.query.delete()
            OwnerPasskey.query.delete()
            Settings.query.filter(Settings.key.startswith(passkeys.CHALLENGES)).delete(synchronize_session=False)
            db.session.commit()

    clear()
    yield
    clear()


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SoftPasskey:
    """A passkey made in the test the way a phone makes one: an ES256 key and
    no attestation. Its answers are shaped like the ones faceid.js sends."""

    def __init__(self, origin=BASE, rp_id="localhost"):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.raw_id = secrets.token_bytes(16)
        self.id = b64(self.raw_id)
        self.origin, self.rp_id, self.count = origin, rp_id, 0

    def _client_data(self, kind, challenge):
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin, "crossOrigin": False}).encode()

    def _rp_hash(self):
        return hashlib.sha256(self.rp_id.encode()).digest()

    def create(self, options, transports=("internal", "hybrid")):
        numbers = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})
        auth_data = (self._rp_hash() + bytes([0x45]) + self.count.to_bytes(4, "big")  # present, verified, with a key
                     + bytes(16) + len(self.raw_id).to_bytes(2, "big") + self.raw_id + cose)
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        client_data = self._client_data("webauthn.create", options["challenge"])
        return {"id": self.id, "rawId": self.id, "type": "public-key", "authenticatorAttachment": "platform",
                "clientExtensionResults": {}, "response": {
                    "clientDataJSON": b64(client_data), "attestationObject": b64(attestation), "transports": list(transports)}}

    def get(self, options, flags=0x05):
        auth_data = self._rp_hash() + bytes([flags]) + self.count.to_bytes(4, "big")
        client_data = self._client_data("webauthn.get", options["challenge"])
        signature = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": self.id, "rawId": self.id, "type": "public-key", "authenticatorAttachment": "platform",
                "clientExtensionResults": {}, "response": {
                    "clientDataJSON": b64(client_data), "authenticatorData": b64(auth_data),
                    "signature": b64(signature), "userHandle": None}}


def signed_in(app):
    client = app.test_client()
    assert client.post("/team/login", data={"password": PASSWORD}).status_code == 302
    return client


def unlock(client):
    response = client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS)
    assert response.status_code == 200, response.json
    return response.json


def lock(client):
    assert client.post("/team/api/owner/lock", headers=HEADERS).status_code == 200


def set_up(client, key=None, agent=IPHONE, owner=OWNER):
    """Set up Face ID with a soft passkey (Master must be open). Returns the passkey."""
    key = key or SoftPasskey()
    options = client.post("/team/api/owner/passkeys/options", json={"password": owner}, headers=HEADERS).json
    saved = client.post("/team/api/owner/passkeys", json={"credential": key.create(options)},
                        headers={**HEADERS, "User-Agent": agent})
    assert saved.status_code == 200, saved.json
    key.row = saved.json
    return key


def faceid(client, key, **get):
    options = client.post("/team/api/owner/faceid/options", headers=HEADERS)
    assert options.status_code == 200, options.json
    return client.post("/team/api/owner/faceid", json={"credential": key.get(options.json, **get)}, headers=HEADERS)


def owner_tries(app):
    """Wrong owner tries from the test client's address (a password or Face ID)."""
    with app.app_context():
        return SignInFailure.query.filter_by(who=views._who("owner:127.0.0.1")).count()


def stored(app, key):
    with app.app_context():
        row = OwnerPasskey.query.filter_by(credential_id=key.id).one()
        db.session.expunge(row)
        return row


def is_waiting(app, kind, options):
    """Is the challenge in these options (what the browser was sent) waiting on the server?"""
    key = passkeys._challenge_key(kind, base64url_to_bytes(options["challenge"]))
    with app.app_context():
        return db.session.get(Settings, key) is not None


def waiting(app, kind):
    """How many challenges of this kind wait on the server."""
    with app.app_context():
        return Settings.query.filter(Settings.key.startswith(kind + ":")).count()


def age_challenges(app, seconds):
    """Every waiting challenge, handed out `seconds` earlier."""
    with app.app_context():
        for row in Settings.query.filter(Settings.key.startswith(passkeys.CHALLENGES)).all():
            issued, _, bound = row.value.partition(" ")
            row.value = f"{int(issued) - seconds} {bound}"
        db.session.commit()


def fake_verify(monkeypatch, *, registration=None, authentication=None):
    """Swap the library's checks: a value to return, or an exception to raise."""
    def make(result):
        def verify(**kwargs):
            if isinstance(result, Exception):
                raise result
            return result
        return verify

    if registration is not None:
        monkeypatch.setattr(passkeys, "verify_registration_response", make(registration))
    if authentication is not None:
        monkeypatch.setattr(passkeys, "verify_authentication_response", make(authentication))


# ── the site's name for passkeys ───────────────────────────────────────
@pytest.mark.parametrize("app_url, rp_id, origins", [
    ("https://www.rangoli-boutique.com", "rangoli-boutique.com",
     ["https://www.rangoli-boutique.com", "https://rangoli-boutique.com"]),
    ("https://rangoli-boutique.com/", "rangoli-boutique.com",
     ["https://rangoli-boutique.com", "https://www.rangoli-boutique.com"]),
    ("https://WWW.Rangoli-Boutique.com/shop", "rangoli-boutique.com",
     ["https://www.rangoli-boutique.com", "https://rangoli-boutique.com"]),
    ("http://localhost:5000", "localhost", ["http://localhost:5000", "http://www.localhost:5000"]),
    ("http://localhost", "localhost", ["http://localhost", "http://www.localhost"]),
])
def test_the_site_name_comes_from_app_url_only(app, monkeypatch, app_url, rp_id, origins):
    monkeypatch.setitem(app.config, "APP_URL", app_url)
    with app.test_request_context("/", headers={"Host": "evil.example.com"}, base_url="https://evil.example.com"):
        assert passkeys.relying_party() == (rp_id, origins)


@pytest.mark.parametrize("host, works", [
    ("www.rangoli-boutique.com", True), ("rangoli-boutique.com", True), ("WWW.Rangoli-Boutique.com", True),
    ("rangoli-production.up.railway.app", False), ("evil-rangoli-boutique.com", False), ("localhost", False),
])
def test_faceid_says_plainly_when_this_is_not_the_site(app, monkeypatch, host, works):
    """Opened at another address (the Railway one), or with APP_URL not set to
    the site, the browser would refuse Face ID with no reason; say why first."""
    monkeypatch.setitem(app.config, "APP_URL", "https://www.rangoli-boutique.com")
    with app.test_request_context("/", base_url=f"https://{host}"):
        if works:
            passkeys._check_site()
        else:
            with pytest.raises(StockError, match="^Face ID works only at rangoli-boutique.com. Open Master there"):
                passkeys._check_site()


def test_the_wrong_site_message_reaches_the_lock_screen_and_setup(app, monkeypatch):
    client = signed_in(app)
    unlock(client)
    set_up(client)
    monkeypatch.setitem(app.config, "APP_URL", "https://www.rangoli-boutique.com")  # the tests run at localhost
    for path, body in (("/team/api/owner/faceid/options", {}), ("/team/api/owner/passkeys/options", {"password": OWNER})):
        refused = client.post(path, json=body, headers=HEADERS)
        assert refused.status_code == 400 and refused.json["error"].startswith("Face ID works only at rangoli-boutique.com."), path
    assert waiting(app, passkeys.UNLOCK) == waiting(app, passkeys.SETUP) == 0 and owner_tries(app) == 0


# ── setting Face ID up needs Master open ───────────────────────────────
def test_setting_up_listing_and_removing_need_master_unlocked(app):
    client = signed_in(app)
    for method, path in (("post", "/team/api/owner/passkeys/options"), ("post", "/team/api/owner/passkeys"),
                         ("get", "/team/api/owner/passkeys"), ("delete", "/team/api/owner/passkeys/1")):
        refused = getattr(client, method)(path, json={}, headers=HEADERS)
        assert refused.status_code == 403 and refused.json["error"] == "owner_locked", path
        assert refused.json["owner"]["unlocked"] is False
    assert waiting(app, passkeys.SETUP) == 0  # no challenge handed out

    # Writes need the app's header, and everything needs the shop sign-in.
    unlock(client)
    assert client.post("/team/api/owner/passkeys/options").status_code == 400
    assert client.delete("/team/api/owner/passkeys/1").status_code == 400
    assert client.post("/team/api/owner/faceid/options").status_code == 400
    stranger = app.test_client()
    assert stranger.post("/team/api/owner/faceid/options", headers=HEADERS).status_code == 401
    assert stranger.post("/team/api/owner/faceid", json={}, headers=HEADERS).status_code == 401


def test_setting_up_needs_the_owner_password_again(app):
    """Master left open on the shop laptop is not enough to add a Face ID."""
    client = signed_in(app)
    unlock(client)
    for sent in ({}, {"password": "wrong"}, {"password": PASSWORD}):
        refused = client.post("/team/api/owner/passkeys/options", json=sent, headers=HEADERS)
        assert refused.status_code == 400 and refused.json["error"] == "That is not the owner password.", sent
        assert refused.json["owner"]["unlocked"] is True  # Master stays open
    assert owner_tries(app) == 3  # wrong tries, like at the lock
    assert waiting(app, passkeys.SETUP) == 0  # so step 2 can't happen
    sneaky = client.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create({"challenge": "AAAA"})},
                         headers=HEADERS)
    assert sneaky.status_code == 400 and sneaky.json["error"] == "Setting up Face ID took too long. Try again."

    for _ in range(views.LOCK_AFTER - 3):
        client.post("/team/api/owner/passkeys/options", json={"password": "wrong"}, headers=HEADERS)
    blocked = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS)
    assert blocked.status_code == 429 and blocked.json["error"] == TOO_MANY
    with app.app_context():
        assert OwnerPasskey.query.count() == 0


# ── the whole way, through the real library ────────────────────────────
def test_set_up_then_unlock_with_a_real_passkey(app):
    client = signed_in(app)
    assert client.get("/team/api/owner").json["faceid"] is False
    unlock(client)

    options = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    assert options["rp"] == {"name": "Rangoli Master", "id": "localhost"}
    assert options["user"]["name"] == "Rangoli Master" and options["user"]["id"]
    assert options["authenticatorSelection"] == {
        "authenticatorAttachment": "platform", "residentKey": "preferred", "requireResidentKey": False,
        "userVerification": "required",
    }
    assert options["excludeCredentials"] == [] and options["attestation"] == "none"
    assert is_waiting(app, passkeys.SETUP, options)
    with client.session_transaction() as sess:
        assert not any(name.startswith(passkeys.CHALLENGES) for name in sess)  # not in the cookie

    key = SoftPasskey()
    saved = client.post("/team/api/owner/passkeys", headers={**HEADERS, "User-Agent": IPHONE},
                        json={"credential": key.create(options, transports=("internal", "hybrid", "smoke", 7))})
    assert saved.status_code == 200, saved.json
    assert saved.json["name"] == "iPhone" and saved.json["last_used_at"] is None
    row = stored(app, key)
    assert row.transports == "hybrid,internal" and row.sign_count == 0  # only transports the browser knows
    assert not is_waiting(app, passkeys.SETUP, options)

    # The same phone is left out of the next setup, so it can't be added twice.
    again = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    assert again["excludeCredentials"] == [{"id": key.id, "type": "public-key", "transports": ["hybrid", "internal"]}]

    lock(client)
    status = client.get("/team/api/owner").json
    assert status["faceid"] is True and status["unlocked"] is False
    assert set(status) == {"setup", "unlocked", "idle_minutes", "faceid"}  # a yes or no, nothing about the passkeys

    challenge = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    assert challenge["rpId"] == "localhost" and challenge["userVerification"] == "required"
    assert challenge["allowCredentials"] == [{"id": key.id, "type": "public-key", "transports": ["hybrid", "internal"]}]
    assert is_waiting(app, passkeys.UNLOCK, challenge)
    opened = client.post("/team/api/owner/faceid", json={"credential": key.get(challenge)}, headers=HEADERS)
    assert opened.status_code == 200, opened.json
    assert opened.json["unlocked"] is True and opened.json["grant"] and opened.json["faceid"] is True
    assert not is_waiting(app, passkeys.UNLOCK, challenge)
    assert client.get("/team/api/master").status_code == 200
    assert stored(app, key).last_used_at is not None

    # A phone that counts its uses: the count is kept, and an older count is refused.
    lock(client)
    key.count = 7
    assert faceid(client, key).status_code == 200
    assert stored(app, key).sign_count == 7
    lock(client)
    key.count = 3
    replay = faceid(client, key)
    assert replay.status_code == 400 and replay.json["error"] == FAILED
    assert stored(app, key).sign_count == 7 and owner_tries(app) == 1


def test_the_real_checks_refuse_a_wrong_site_a_wrong_key_and_no_face(app):
    client = signed_in(app)
    unlock(client)
    key = set_up(client)
    lock(client)

    elsewhere = SoftPasskey(origin="https://evil.example.com")
    elsewhere.key, elsewhere.raw_id, elsewhere.id = key.key, key.raw_id, key.id
    assert faceid(client, elsewhere).json["error"] == FAILED

    impostor = SoftPasskey()
    impostor.raw_id, impostor.id = key.raw_id, key.id  # the right id, the wrong key
    assert faceid(client, impostor).json["error"] == FAILED

    # Present but not verified (no Face ID, only a tap): refused, Face ID is required.
    assert faceid(client, key, flags=0x01).json["error"] == FAILED
    assert owner_tries(app) == 3
    assert client.get("/team/api/master").status_code == 403

    # And a setup that isn't from this site is refused too.
    unlock(client)
    options = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    bad = client.post("/team/api/owner/passkeys", json={"credential": elsewhere.create(options)}, headers=HEADERS)
    assert bad.status_code == 400
    assert bad.json == {"error": "Face ID could not be set up. Try again, or keep using the owner password."}


# ── the unlock is the password's unlock ────────────────────────────────
def test_faceid_gives_the_same_session_as_the_password(app):
    by_password = signed_in(app)
    unlock(by_password)
    key = set_up(by_password)
    with by_password.session_transaction() as sess:
        password_session = dict(sess)

    by_face = signed_in(app)
    assert faceid(by_face, key).status_code == 200
    with by_face.session_transaction() as sess:
        face_session = dict(sess)
    assert set(face_session) == set(password_session)
    assert face_session["stock_owner"] == password_session["stock_owner"]
    assert abs(face_session["stock_owner_until"] - time.time() - views.OWNER_IDLE_SECONDS) < 5
    assert face_session["stock_owner_id"] != password_session["stock_owner_id"]

    # Locking ends it, and a late reply with the old cookie can't undo that.
    stale = by_face.get_cookie("session").value
    lock(by_face)
    by_face.set_cookie("session", stale)
    assert by_face.get("/team/api/master").status_code == 403
    # It still locks after 10 idle minutes.
    assert faceid(by_face, key).status_code == 200
    with by_face.session_transaction() as sess:
        sess["stock_owner_until"] -= 11 * 60
    assert by_face.get("/team/api/master").status_code == 403


def test_a_replayed_faceid_answer_cannot_reopen_a_locked_master(app):
    """The session is a cookie, and a copy can be sent again. The challenge
    waits on the server and works once, so the same answer with an old copy
    can't undo a lock."""
    client = signed_in(app)
    unlock(client)
    key = set_up(client)
    lock(client)
    challenge = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    before = client.get_cookie("session").value
    answer = {"credential": key.get(challenge)}
    assert client.post("/team/api/owner/faceid", json=answer, headers=HEADERS).status_code == 200
    lock(client)

    client.set_cookie("session", before)
    replay = client.post("/team/api/owner/faceid", json=answer, headers=HEADERS)
    assert replay.status_code == 400 and replay.json["error"] == FAILED and replay.json["owner"]["unlocked"] is False
    assert client.get("/team/api/master").status_code == 403
    assert owner_tries(app) == 1


# ── challenges ─────────────────────────────────────────────────────────
TOO_LONG = "Face ID took too long. Try again."
SETUP_TOO_LONG = "Setting up Face ID took too long. Try again."


def test_challenges_are_used_once_and_last_five_minutes(app):
    client = signed_in(app)
    unlock(client)
    key = set_up(client)
    lock(client)

    # Used once: the same answer again finds no challenge waiting, and is a wrong try.
    challenge = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    answer = {"credential": key.get(challenge)}
    assert client.post("/team/api/owner/faceid", json=answer, headers=HEADERS).status_code == 200
    lock(client)
    again = client.post("/team/api/owner/faceid", json=answer, headers=HEADERS)
    assert again.status_code == 400 and again.json["error"] == FAILED
    assert owner_tries(app) == 1

    # Several wait at once (a tap while the lock screen's own request is still
    # on its way), and each works once, whichever answer comes first.
    first = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    second = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    assert faceid_answer_ok(client, key, second)
    lock(client)
    assert faceid_answer_ok(client, key, first)
    lock(client)

    # Over five minutes old: "too long", not a wrong try, and gone.
    challenge = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    age_challenges(app, passkeys.CHALLENGE_SECONDS + 1)
    late = client.post("/team/api/owner/faceid", json={"credential": key.get(challenge)}, headers=HEADERS)
    assert late.status_code == 400 and late.json["error"] == TOO_LONG
    assert not is_waiting(app, passkeys.UNLOCK, challenge)
    assert owner_tries(app) == 1

    # Over an hour old: cleared away when the next one is handed out.
    stale = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    age_challenges(app, passkeys.KEEP_SECONDS + 1)
    newer = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    assert not is_waiting(app, passkeys.UNLOCK, stale) and is_waiting(app, passkeys.UNLOCK, newer)

    # Setting up and unlocking keep their own challenges: one can't stand in for the other.
    unlock(client)
    setup = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    challenge = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    assert setup["challenge"] != challenge["challenge"]
    crossed = client.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create(challenge)},
                          headers=HEADERS)
    assert crossed.status_code == 400 and crossed.json["error"] == SETUP_TOO_LONG
    assert client.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create(setup)},
                       headers=HEADERS).status_code == 200
    assert faceid_answer_ok(client, key, challenge)

    setup = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    age_challenges(app, passkeys.CHALLENGE_SECONDS + 1)
    late = client.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create(setup)}, headers=HEADERS)
    assert late.status_code == 400 and late.json["error"] == SETUP_TOO_LONG
    nothing = client.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create(setup)}, headers=HEADERS)
    assert nothing.json["error"] == SETUP_TOO_LONG
    assert owner_tries(app) == 1


def test_a_cookie_sent_back_by_another_request_keeps_the_challenge(app):
    """The phone often has another request on its way (a sync, the lock) when
    a challenge is handed out. That request's answer sends back the cookie it
    went out with, so the challenge must not live in the cookie."""
    client = signed_in(app)
    unlock(client)
    before = client.get_cookie("session").value
    options = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    client.set_cookie("session", before)  # the sync's answer lands last
    key = SoftPasskey()
    saved = client.post("/team/api/owner/passkeys", json={"credential": key.create(options)}, headers=HEADERS)
    assert saved.status_code == 200, saved.json

    lock(client)
    before = client.get_cookie("session").value
    challenge = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    client.set_cookie("session", before)
    opened = client.post("/team/api/owner/faceid", json={"credential": key.get(challenge)}, headers=HEADERS)
    assert opened.status_code == 200 and opened.json["unlocked"] is True
    assert owner_tries(app) == 0


def test_a_setup_challenge_belongs_to_the_unlock_that_asked(app):
    """Setting up needs the owner password; its challenge only works inside the
    Master unlock that typed it."""
    owner = signed_in(app)
    unlock(owner)
    options = owner.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    with owner.session_transaction() as sess, app.app_context():
        row = Settings.query.filter(Settings.key.startswith(passkeys.SETUP + ":")).one()
        assert row.value.endswith(" " + sess["stock_owner_id"])

    # Another device with Master open can't use it (and it is used up).
    other = signed_in(app)
    unlock(other)
    taken = other.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create(options)}, headers=HEADERS)
    assert taken.status_code == 400 and taken.json["error"] == SETUP_TOO_LONG
    assert not is_waiting(app, passkeys.SETUP, options)

    # Nor this device, once Master has locked and been opened again.
    options = owner.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    lock(owner)
    unlock(owner)
    again = owner.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create(options)}, headers=HEADERS)
    assert again.status_code == 400 and again.json["error"] == SETUP_TOO_LONG
    with app.app_context():
        assert OwnerPasskey.query.count() == 0


def faceid_answer_ok(client, key, challenge):
    return client.post("/team/api/owner/faceid", json={"credential": key.get(challenge)}, headers=HEADERS).status_code == 200


# ── refusals and wrong tries ───────────────────────────────────────────
@pytest.mark.parametrize("spoil", [
    lambda answer: {**answer, "id": "bm90LWEtcGFzc2tleQ", "rawId": "bm90LWEtcGFzc2tleQ"},
    lambda answer: {**answer, "id": ""},
    lambda answer: {**answer, "id": 7},
    lambda answer: {key: value for key, value in answer.items() if key != "response"},
    lambda answer: {**answer, "response": {**answer["response"], "clientDataJSON": "bm90IGpzb24"}},
    lambda answer: "a string",
    lambda answer: ["a", "list"],
    lambda answer: None,
], ids=["not-ours", "no-id", "number-id", "no-response", "client-data-not-json", "string", "list", "none"])
def test_an_unknown_passkey_is_refused_and_counts(app, monkeypatch, spoil):
    fake_verify(monkeypatch, authentication=SimpleNamespace(new_sign_count=1))  # would pass, if it were asked
    client = signed_in(app)
    unlock(client)
    key = set_up(client)
    lock(client)
    options = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    refused = client.post("/team/api/owner/faceid", json={"credential": spoil(key.get(options))}, headers=HEADERS)
    assert refused.status_code == 400 and refused.json["error"] == FAILED
    assert owner_tries(app) == 1


def test_wrong_faceid_tries_lock_both_ways_in(app, monkeypatch):
    fake_verify(monkeypatch, authentication=ValueError("bad signature, in the library's words"))
    client = signed_in(app)
    unlock(client)
    key = set_up(client)
    lock(client)
    for _ in range(views.LOCK_AFTER):
        wrong = faceid(client, key)
        assert wrong.status_code == 400 and wrong.json == {"error": FAILED, "owner": wrong.json["owner"]}
        assert "library" not in wrong.text
    assert owner_tries(app) == views.LOCK_AFTER

    # Locked out: Face ID can't even start, its answer isn't looked at, and the password waits too.
    shut = client.post("/team/api/owner/faceid/options", headers=HEADERS)
    assert shut.status_code == 429 and shut.json["error"] == TOO_MANY
    assert client.post("/team/api/owner/faceid", json={"credential": key.get({"challenge": "x"})},
                       headers=HEADERS).status_code == 429
    assert client.post("/team/api/owner/unlock", json={"password": OWNER}, headers=HEADERS).status_code == 429
    assert owner_tries(app) == views.LOCK_AFTER


def test_wrong_passwords_lock_faceid_too(app):
    client = signed_in(app)
    unlock(client)
    key = set_up(client)
    lock(client)
    for _ in range(views.LOCK_AFTER):
        assert client.post("/team/api/owner/unlock", json={"password": "a guess"}, headers=HEADERS).status_code == 400
    assert client.post("/team/api/owner/faceid/options", headers=HEADERS).status_code == 429
    # Another address isn't shut out.
    other = {"REMOTE_ADDR": "10.9.8.7"}
    options = client.post("/team/api/owner/faceid/options", headers=HEADERS, environ_overrides=other).json
    assert client.post("/team/api/owner/faceid", json={"credential": key.get(options)}, headers=HEADERS,
                       environ_overrides=other).status_code == 200


# ── the owner password changes ─────────────────────────────────────────
def test_a_new_owner_password_turns_old_faceid_off(app, monkeypatch):
    client = signed_in(app)
    unlock(client)
    old = set_up(client)
    lock(client)
    old_options = client.post("/team/api/owner/faceid/options", headers=HEADERS).json

    monkeypatch.setitem(app.config, "STOCK_OWNER_PASSWORD", "a-brand-new-owner-password")
    assert client.get("/team/api/owner").json["faceid"] is False
    page = client.get("/master/unlock")
    assert 'id="faceid-unlock"' not in page.text and "faceid.js" not in page.text
    refused = client.post("/team/api/owner/faceid", json={"credential": old.get(old_options)}, headers=HEADERS)
    assert refused.status_code == 400 and refused.json["error"] == FAILED
    none = client.post("/team/api/owner/faceid/options", headers=HEADERS)
    assert none.status_code == 400 and none.json["error"] == "Face ID is not set up for Master. Use the owner password."

    # Set up again under the new password: the old passkey is gone for good.
    assert client.post("/team/api/owner/unlock", json={"password": "a-brand-new-owner-password"}, headers=HEADERS).status_code == 200
    assert client.get("/team/api/owner/passkeys").json == {"passkeys": []}
    new = set_up(client, owner="a-brand-new-owner-password")
    with app.app_context():
        assert [p.credential_id for p in OwnerPasskey.query.all()] == [new.id]
    monkeypatch.setitem(app.config, "STOCK_OWNER_PASSWORD", OWNER)
    assert client.get("/team/api/owner").json["faceid"] is False


@pytest.mark.parametrize("owner_password, message", [
    ("", "Master has no owner password yet. Set STOCK_OWNER_PASSWORD on the server first."),
    (PASSWORD, "The owner password must be different from the shop password. Change STOCK_OWNER_PASSWORD on the server."),
])
def test_faceid_waits_for_a_proper_owner_password(app, monkeypatch, owner_password, message):
    client = signed_in(app)
    unlock(client)
    key = set_up(client)
    lock(client)
    options = client.post("/team/api/owner/faceid/options", headers=HEADERS).json
    monkeypatch.setitem(app.config, "STOCK_OWNER_PASSWORD", owner_password)
    assert client.get("/team/api/owner").json["faceid"] is False
    for path, body in (("/team/api/owner/faceid/options", {}), ("/team/api/owner/faceid", {"credential": key.get(options)})):
        refused = client.post(path, json=body, headers=HEADERS)
        assert refused.status_code == 409 and refused.json["error"] == message, path
    assert owner_tries(app) == 0


# ── the list, names and removing ───────────────────────────────────────
def test_list_names_and_remove(app):
    client = signed_in(app)
    unlock(client)
    assert client.get("/team/api/owner/passkeys").json == {"passkeys": []}
    phone = set_up(client, agent=IPHONE)
    second_phone = set_up(client, agent=IPHONE)
    mac = set_up(client, agent=MAC)
    other = set_up(client, agent="curl/8.0")
    listed = client.get("/team/api/owner/passkeys").json["passkeys"]
    assert [k["name"] for k in listed] == ["iPhone", "iPhone 2", "Mac", "Phone or laptop"]
    assert [k["id"] for k in listed] == [phone.row["id"], second_phone.row["id"], mac.row["id"], other.row["id"]]
    assert set(listed[0]) == {"id", "name", "created_at", "last_used_at"}
    assert datetime.fromisoformat(listed[0]["created_at"]).tzinfo is not None and listed[0]["last_used_at"] is None

    lock(client)
    assert faceid(client, mac).status_code == 200
    used = client.get("/team/api/owner/passkeys").json["passkeys"]
    assert used[2]["last_used_at"] and used[0]["last_used_at"] is None

    left = client.delete(f"/team/api/owner/passkeys/{phone.row['id']}", headers=HEADERS)
    assert left.status_code == 200 and [k["name"] for k in left.json["passkeys"]] == ["iPhone 2", "Mac", "Phone or laptop"]
    # Removed already (say from the other phone): fine, and the list shows how things stand.
    gone = client.delete(f"/team/api/owner/passkeys/{phone.row['id']}", headers=HEADERS)
    assert gone.status_code == 200 and gone.json == left.json
    # An id too big for the database is never a 500: SQLite can't hold the number
    # (400/404); Postgres finds nothing to remove, which is fine like the case above (200).
    huge = client.delete("/team/api/owner/passkeys/99999999999999999999", headers=HEADERS)
    assert huge.status_code in (400, 404) or (huge.status_code == 200 and huge.json == left.json)
    for key in (second_phone, mac, other):
        client.delete(f"/team/api/owner/passkeys/{key.row['id']}", headers=HEADERS)
    lock(client)
    assert client.get("/team/api/owner").json["faceid"] is False
    # A removed phone's Face ID no longer opens Master.
    removed = client.post("/team/api/owner/faceid/options", headers=HEADERS)
    assert removed.status_code == 400


def test_device_names_from_the_browser():
    assert passkeys.device_name(IPHONE, set()) == "iPhone"
    assert passkeys.device_name(IPHONE, {"iPhone", "iPhone 2"}) == "iPhone 3"
    assert passkeys.device_name("Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X)", set()) == "iPad"
    assert passkeys.device_name("Mozilla/5.0 (Linux; Android 15; Pixel 9)", set()) == "Android phone"
    assert passkeys.device_name(MAC, set()) == "Mac"
    assert passkeys.device_name("Mozilla/5.0 (Windows NT 10.0; Win64; x64)", set()) == "Windows laptop"
    assert passkeys.device_name("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0)", set()) == "Chromebook"
    assert passkeys.device_name("", set()) == "Phone or laptop"


@pytest.mark.parametrize("credential", [None, "text", {}, {"response": None}, {"response": {}},
                                        {"response": {"transports": "internal"}}])
def test_transports_only_from_a_proper_list(credential):
    assert passkeys._transports(credential) == ""


# ── setting up: what can go wrong ──────────────────────────────────────
def test_setup_failures_are_plain_words(app, monkeypatch):
    client = signed_in(app)
    unlock(client)
    assert client.post("/team/api/owner/passkeys", data="not json", headers=HEADERS).json == {"error": "Send the details as JSON."}

    options = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
    answer = SoftPasskey().create(options)
    answer["response"]["attestationObject"] = b64(b"not an attestation")  # the real check refuses it
    broken = client.post("/team/api/owner/passkeys", json={"credential": answer}, headers=HEADERS)
    assert broken.status_code == 400 and broken.json["error"].startswith("Face ID could not be set up.")

    fake_verify(monkeypatch, registration=SimpleNamespace(credential_id=b"same-passkey", credential_public_key=b"key", sign_count=0))
    for expected in (200, 400):
        options = client.post("/team/api/owner/passkeys/options", json={"password": OWNER}, headers=HEADERS).json
        response = client.post("/team/api/owner/passkeys", json={"credential": SoftPasskey().create(options)}, headers=HEADERS)
        assert response.status_code == expected
    assert response.json == {"error": "Face ID is already set up on this device."}
    with app.app_context():
        assert OwnerPasskey.query.count() == 1


# ── pages ──────────────────────────────────────────────────────────────
def test_pages_offer_faceid_only_when_it_is_set_up(app):
    client = signed_in(app)
    page = client.get("/master/unlock")
    assert page.status_code == 200 and 'id="faceid-unlock"' not in page.text
    unlock(client)
    set_up(client)
    lock(client)
    page = client.get("/master/unlock?next=/master/dashboard%23settings")
    assert 'id="faceid-unlock" data-next="/master/dashboard#settings" hidden' in page.text
    assert "Unlock with Face ID or Touch ID" in page.text and '/static/stock/faceid.js?v=' in page.text
    for path in ("/master", "/team"):
        assert '/static/stock/faceid.js?v=' in client.get(path).text, path
    assert "/static/stock/faceid.js?v=" in client.get("/master/sw.js").text
