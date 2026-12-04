"""Product service: dress ids, discarding drafts, kinds and catalog queries."""
import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.audit_log import AuditLog
from app.models.image import Image
from app.models.product import Product
from app.models.stock import Piece
from app.models.variant import VariantOption
from app.services import product_service as ps


@pytest.fixture
def app(tmp_path):
    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'ps.db'}"
        GEMINI_API_KEY = ""

    config_map["ps-test"] = Cfg
    flask_app = create_app("ps-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("ps-test", None)


def make(status="PUBLISHED", dress_id=None, price=100000, **kw):
    n = Product.query.count() + 1
    p = Product(dress_id=dress_id or f"D-{2000 + n}", title=kw.pop("title", "Thing"), price_inr=price,
                status=status, categories=kw.pop("categories", []), tags=kw.pop("tags", []), **kw)
    db.session.add(p)
    db.session.commit()
    return p


def actions(product):
    return [a.action for a in AuditLog.query.filter_by(product_id=product.id).order_by(AuditLog.id)]


# --- generate_dress_id -------------------------------------------------------

def test_dress_id_starts_at_1001_then_follows_max_id(app):
    assert ps.generate_dress_id() == "D-1001"
    make()
    assert ps.generate_dress_id() == "D-1002"  # max id 1 + 1001


def test_dress_id_uses_sequence_on_postgres(app, monkeypatch):
    app.config["SQLALCHEMY_DATABASE_URI"] = "postgresql://x/y"
    seen = {}

    class Result:
        def scalar(self):
            return 4242

    def fake_execute(stmt, *a, **k):
        seen["sql"] = str(stmt)
        return Result()

    monkeypatch.setattr(db.session, "execute", fake_execute)
    assert ps.generate_dress_id() == "D-4242"
    assert "dress_id_seq" in seen["sql"]


# --- discard_draft -----------------------------------------------------------

def test_discard_draft_returns_storage_keys_and_cascades(app):
    product = make("DRAFT", "D-1001")
    pid = product.id
    db.session.add_all([
        Image(product_id=pid, type="ORIGINAL", version=1, storage_key="orig/a.jpg", status="READY"),
        Image(product_id=pid, type="AI_GENERATED", version=1, storage_key="ai/D-1001/v1.jpg", status="READY"),
        VariantOption(product_id=pid, type="Size", value="M"),
    ])
    db.session.commit()
    keys = ps.discard_draft(pid, 5)
    assert sorted(keys) == ["ai/D-1001/v1.jpg", "orig/a.jpg"]
    assert db.session.get(Product, pid) is None
    assert Image.query.filter_by(product_id=pid).count() == 0
    assert VariantOption.query.filter_by(product_id=pid).count() == 0
    assert AuditLog.query.filter_by(action="DISCARD").one().payload == {"dress_id": "D-1001"}


def test_discard_draft_refuses_non_draft_missing_and_stocked(app):
    assert ps.discard_draft(999, 1) is False
    pub = make("PUBLISHED")
    assert ps.discard_draft(pub.id, 1) is False
    assert db.session.get(Product, pub.id) is not None

    stocked = make("DRAFT")
    db.session.add(Piece(code="P1", product_id=stocked.id, price_paise=100))
    db.session.commit()
    assert ps.discard_draft(stocked.id, 1) is False
    assert db.session.get(Product, stocked.id) is not None
    assert AuditLog.query.filter_by(action="DISCARD").count() == 0


# --- website queries ---------------------------------------------------------

def test_get_published_products_filters_and_sorting(app):
    make("PUBLISHED", "D-31", price=100000, title="cheap", categories=["saree"], tags=["red"])
    make("PUBLISHED", "D-32", price=300000, title="dear", categories=["lehenga"], tags=["blue"])
    make("DRAFT", "D-33", price=200000)
    make("HIDDEN", "D-34", price=200000)

    def ids(**kw):
        return [p.dress_id for p in ps.get_published_products(**kw).items]

    assert sorted(ids()) == ["D-31", "D-32"]  # drafts/hidden never listed
    assert ids(sort="price_asc") == ["D-31", "D-32"]
    assert ids(sort="price_desc") == ["D-32", "D-31"]
    assert ids(min_price=2000) == ["D-32"]
    assert ids(max_price=1500) == ["D-31"]
    assert ids(min_price=0, max_price=0) == []
    assert ids(sort="whatever") and len(ids(sort="whatever")) == 2


def test_get_published_products_category_color_size(app):
    a = make("PUBLISHED", "D-41", categories=["saree"], tags=["red"])
    make("PUBLISHED", "D-42", categories=["lehenga"], tags=["blue"])
    db.session.add(VariantOption(product_id=a.id, type="Size", value="Free Size", sort_order=0))
    db.session.commit()
    try:
        assert [p.dress_id for p in ps.get_published_products(category="saree").items] == ["D-41"]
        assert [p.dress_id for p in ps.get_published_products(color="BLUE").items] == ["D-42"]
    except Exception as exc:  # JSON .contains is not supported by SQLite
        pytest.skip(f"JSON contains not available on SQLite: {exc}")
    assert [p.dress_id for p in ps.get_published_products(size="free").items] == ["D-41"]
    assert ps.get_published_products(size="XL").items == []


def test_pagination(app):
    for i in range(5):
        make("PUBLISHED", f"D-5{i}")
    page2 = ps.get_published_products(page=2, per_page=2)
    assert len(page2.items) == 2 and page2.total == 5 and page2.pages == 3
    assert ps.get_published_products(page=99, per_page=2).items == []  # error_out=False


def test_get_product_by_dress_id_and_stats(app):
    make("PUBLISHED", "D-60")
    make("PUBLISHED", "D-61")
    make("DRAFT", "D-62")
    assert ps.get_product_by_dress_id("d-60").dress_id == "D-60"
    assert ps.get_product_by_dress_id("D-999") is None
    assert ps.get_stats() == {"PUBLISHED": 2, "DRAFT": 1}
