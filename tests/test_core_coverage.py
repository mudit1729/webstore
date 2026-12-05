"""Gap-filling tests: app factory, ASGI wiring, extensions, models, services."""
import json
import sys
import types

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.audit_log import AuditLog
from app.models.image import Image
from app.models.mcp_oauth import McpOAuthClient
from app.models.product import Product
from app.models.variant import VariantOption
from app.services import bill_reader, labels


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    """Factory: build an app from a throwaway config registered in config_map."""
    registered = []

    def build(name="core-test", config_name=None, **attrs):
        attrs.setdefault("SQLALCHEMY_DATABASE_URI", f"sqlite:///{tmp_path / (name + '.db')}")
        attrs.setdefault("REDIS_URL", "")
        attrs.setdefault("GEMINI_API_KEY", "")
        cfg = type("Cfg", (TestingConfig,), attrs)
        monkeypatch.setitem(config_map, name, cfg)
        registered.append(name)
        return create_app(config_name or name)

    yield build


@pytest.fixture
def ctx(make_app):
    flask_app = make_app()
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()


# ---------- app/__init__.py ----------


def _recording_config(tmp_path, calls, label):
    def init_app(cls, flask_app):
        calls.append((label, flask_app))

    return type(
        "Rec",
        (TestingConfig,),
        {
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / (label + '.db')}",
            "REDIS_URL": "",
            "init_app": classmethod(init_app),
        },
    )


@pytest.mark.parametrize(
    "env, expected",
    [
        ({"FLASK_ENV": "testing", "PORT": "8000"}, "testing"),  # explicit name wins
        ({"RAILWAY_ENVIRONMENT": "production"}, "production"),
        ({"PORT": "8080"}, "production"),
        ({}, "development"),
    ],
)
def test_config_name_defaults(monkeypatch, tmp_path, env, expected):
    for var in ("FLASK_ENV", "RAILWAY_ENVIRONMENT", "PORT"):
        monkeypatch.delenv(var, raising=False)
    for var, value in env.items():
        monkeypatch.setenv(var, value)
    calls = []
    for name in ("testing", "production", "development"):
        monkeypatch.setitem(config_map, name, _recording_config(tmp_path, calls, name))
    flask_app = create_app()
    # init_app of exactly the chosen config was invoked with the new app
    assert calls == [(expected, flask_app)]


def test_unknown_config_name_falls_back_to_development(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setitem(config_map, "development", _recording_config(tmp_path, calls, "development"))
    flask_app = create_app("no-such-config")
    assert calls == [("development", flask_app)]


def test_config_without_init_app_is_fine(make_app):
    flask_app = make_app("noinit")
    assert not hasattr(config_map["noinit"], "init_app")
    assert flask_app.config["TESTING"] is True


# ---------- app/asgi.py ----------


class _FakeMCP:
    def __init__(self):
        self.kwargs = None

    def streamable_http_app(self, **kwargs):
        self.kwargs = kwargs
        return types.SimpleNamespace(router=types.SimpleNamespace(routes=[]))


@pytest.mark.parametrize("url, local", [("http://localhost:5000", True), ("https://shop.example.com", False)])
def test_build_asgi_app_transport_security(make_app, monkeypatch, url, local):
    from app import asgi

    flask_app = make_app("asgi", APP_URL=url, MCP_OWNER_PASSWORD="pw")
    fake = _FakeMCP()
    monkeypatch.setattr(asgi, "build_mcp_server", lambda a: fake)
    result = asgi.build_asgi_app(flask_app)
    assert fake.kwargs["streamable_http_path"] == asgi.MCP_PATH
    assert fake.kwargs["stateless_http"] is True
    if local:
        assert fake.kwargs["host"] == "127.0.0.1"
        assert "transport_security" not in fake.kwargs
    else:
        assert fake.kwargs["transport_security"].enable_dns_rebinding_protection is False
        assert "host" not in fake.kwargs
    # the website is mounted at the root, after the MCP routes
    assert result.router.routes[-1].path == ""
    assert result.router.routes[-1].app is not None


def test_build_asgi_app_public_host_real_mcp(make_app):
    from app import asgi

    flask_app = make_app("asgi-real", APP_URL="https://shop.example.com", MCP_API_KEYS="a=secret")
    result = asgi.build_asgi_app(flask_app)
    paths = [getattr(r, "path", None) for r in result.router.routes]
    assert asgi.MCP_PATH in paths


# ---------- models ----------


def test_model_reprs_and_product_properties(ctx):
    assert repr(AuditLog(action="PUBLISH", admin_id=7)) == "<AuditLog PUBLISH by 7>"
    assert repr(Image(type="ORIGINAL", version=2, status="READY")) == "<Image ORIGINAL v2 [READY]>"
    assert repr(McpOAuthClient(client_id="abc")) == "<McpOAuthClient abc>"
    assert repr(VariantOption(type="Size", value="Free Size")) == "<Variant Size: Free Size>"
    product = Product(dress_id="D-1", title="Red saree", price_inr=1250000, status="PUBLISHED")
    assert repr(product) == "<Product D-1: Red saree>"
    assert product.price_inr_display == 12500
    assert product.price_usd_display(83) == 151
    assert product.price_usd_display(0) == 0
    assert product.price_usd_display(None) == 0
    assert product.is_visible is True
    product.status = "DRAFT"
    assert product.is_visible is False


# ---------- bill_reader ----------


@pytest.fixture
def gemini(monkeypatch):
    """Fake google.generativeai; `script` maps model name -> text or exception."""
    state = types.SimpleNamespace(script={}, used=[], timeouts=[], retries=[], key=None)

    class FakeModel:
        def __init__(self, name):
            self.name = name

        def generate_content(self, *a, **k):
            state.used.append(self.name)
            state.timeouts.append(k["request_options"]["timeout"])
            state.retries.append(k["request_options"].get("retry", "the client's own"))
            out = state.script[self.name]
            if isinstance(out, Exception):
                raise out
            return types.SimpleNamespace(text=out)

    genai = types.ModuleType("google.generativeai")
    genai.configure = lambda api_key: setattr(state, "key", api_key)
    genai.GenerativeModel = FakeModel
    google = sys.modules.get("google") or types.ModuleType("google")
    monkeypatch.setitem(sys.modules, "google", google)
    monkeypatch.setattr(google, "generativeai", genai, raising=False)
    monkeypatch.setitem(sys.modules, "google.generativeai", genai)
    return state


class _CodeError(Exception):
    def __init__(self, code):
        super().__init__(f"error {code}")
        self.code = code


GOOD = json.dumps({"supplier": "ABC", "lines": [{"description": "suit", "quantity": 2, "rate_inr": 500, "gst_rate": 5}]})


def test_read_bill_requires_api_key(ctx):
    ctx.config["GEMINI_API_KEY"] = ""
    with pytest.raises(bill_reader.BillReadError, match="GEMINI_API_KEY"):
        bill_reader.read_bill(b"jpeg")


def test_read_bill_happy_path(ctx, gemini):
    ctx.config["GEMINI_API_KEY"] = "k"
    gemini.script[bill_reader.DEFAULT_MODEL] = GOOD
    result = bill_reader.read_bill(b"jpeg")
    assert gemini.key == "k"
    assert gemini.used == [bill_reader.DEFAULT_MODEL]
    assert result["supplier"] == "ABC"
    assert result["lines"][0]["quantity"] == 2


def test_read_bill_falls_back_when_model_refused(ctx, gemini):
    ctx.config["GEMINI_API_KEY"] = "k"
    gemini.script[bill_reader.DEFAULT_MODEL] = _CodeError(404)
    gemini.script[bill_reader.FALLBACK_MODEL] = GOOD
    assert bill_reader.read_bill(b"x")["supplier"] == "ABC"
    assert gemini.used == [bill_reader.DEFAULT_MODEL, bill_reader.FALLBACK_MODEL]


@pytest.mark.parametrize("code", [429, 500, 503, 504])  # 504: hydrogen's timeouts on 4 Dec 2026
def test_read_bill_falls_back_when_the_model_is_slow_or_busy(ctx, gemini, code):
    ctx.config["GEMINI_API_KEY"] = "k"
    gemini.script[bill_reader.DEFAULT_MODEL] = _CodeError(code)
    gemini.script[bill_reader.FALLBACK_MODEL] = GOOD
    assert bill_reader.read_bill(b"x")["supplier"] == "ABC"
    assert gemini.used == [bill_reader.DEFAULT_MODEL, bill_reader.FALLBACK_MODEL]
    assert gemini.timeouts == [bill_reader.FIRST_TIMEOUT, bill_reader.LAST_TIMEOUT]
    assert gemini.retries == [None, None]  # no hidden retries before the next model


def test_read_bill_falls_back_when_retries_ran_out(ctx, gemini):
    from google.api_core import exceptions as google_errors

    ctx.config["GEMINI_API_KEY"] = "k"
    busy = google_errors.ServiceUnavailable("The model is overloaded.")
    gemini.script[bill_reader.DEFAULT_MODEL] = google_errors.RetryError("Deadline of 600.0s exceeded", busy)
    gemini.script[bill_reader.FALLBACK_MODEL] = GOOD
    assert bill_reader.read_bill(b"x")["supplier"] == "ABC"
    assert gemini.used == [bill_reader.DEFAULT_MODEL, bill_reader.FALLBACK_MODEL]


def test_read_bill_other_errors_do_not_fall_back(ctx, gemini):
    ctx.config["GEMINI_API_KEY"] = "k"
    gemini.script[bill_reader.DEFAULT_MODEL] = _CodeError(401)  # a bad key is bad for every model
    with pytest.raises(bill_reader.BillReadError):
        bill_reader.read_bill(b"x")
    assert gemini.used == [bill_reader.DEFAULT_MODEL]


def test_read_bill_fallback_model_failure_raises(ctx, gemini):
    ctx.config["GEMINI_API_KEY"] = "k"
    ctx.config["GEMINI_BILL_MODEL"] = bill_reader.FALLBACK_MODEL
    gemini.script[bill_reader.FALLBACK_MODEL] = _CodeError(404)  # last model: no more to try
    with pytest.raises(bill_reader.BillReadError):
        bill_reader.read_bill(b"x")
    assert gemini.used == [bill_reader.FALLBACK_MODEL]


def test_read_bill_json_that_is_not_an_object(ctx, gemini):
    ctx.config["GEMINI_API_KEY"] = "k"
    gemini.script[bill_reader.DEFAULT_MODEL] = "[1, 2, 3]"
    with pytest.raises(bill_reader.BillReadError, match="couldn't be read"):
        bill_reader.read_bill(b"x")


def test_read_bill_bad_json_is_unreadable(ctx, gemini):
    ctx.config["GEMINI_API_KEY"] = "k"
    gemini.script[bill_reader.DEFAULT_MODEL] = "not json"
    with pytest.raises(bill_reader.BillReadError):
        bill_reader.read_bill(b"x")


def test_read_bill_normalise_failure_wrapped(ctx, gemini, monkeypatch):
    ctx.config["GEMINI_API_KEY"] = "k"
    gemini.script[bill_reader.DEFAULT_MODEL] = "{}"
    monkeypatch.setattr(bill_reader, "normalise", lambda raw: 1 / 0)
    with pytest.raises(bill_reader.BillReadError):
        bill_reader.read_bill(b"x")


# ---------- labels ----------


@pytest.mark.parametrize(
    "paise, exact, want",
    [
        (95000, False, "₹950"),
        (123400, False, "₹1,234"),
        (1234500, False, "₹12,345"),
        (12345600, False, "₹1,23,456"),
        (186000000, False, "₹18,60,000"),
        (-500000, False, "-₹5,000"),
        (569653, True, "₹5,696.53"),
        (-569653, True, "-₹5,696.53"),
    ],
)
def test_format_inr_grouping(paise, exact, want):
    assert labels.format_inr(paise, exact=exact) == want


def test_label_svg_rejects_code_too_long_for_tag():
    code = "D-" + "9" * 60
    with pytest.raises(ValueError, match="too long"):
        labels.label_svg({"code": code, "title": "x", "size": "M", "price_paise": 100})


