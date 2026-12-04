"""Flask CLI commands, above all seed-demo which runs on every deploy."""
import json

import pytest

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.models.settings import Settings
from app.models.stock import Piece


@pytest.fixture
def app(tmp_path):
    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'cli.db'}"
        REDIS_URL = ""
        GEMINI_API_KEY = ""
        TELEGRAM_ADMIN_IDS = [11, 22]
        TELEGRAM_BOT_TOKEN = "tok123"
        TELEGRAM_WEBHOOK_SECRET = "sec"
        APP_URL = "https://shop.example.com/"

    config_map["cli-test"] = Cfg
    flask_app = create_app("cli-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("cli-test", None)


def product(dress_id, status, with_image=False, with_piece=False, image_status="READY"):
    p = Product(dress_id=dress_id, title=dress_id, price_inr=100, status=status)
    db.session.add(p)
    db.session.flush()
    if with_image:
        db.session.add(Image(product_id=p.id, type="ORIGINAL", version=1, storage_key=f"k/{dress_id}",
                             status=image_status, image_data=b"jpegbytes"))
    else:
        # an image row with no bytes still counts as "no image data"
        db.session.add(Image(product_id=p.id, type="ORIGINAL", version=1, storage_key=f"k/{dress_id}",
                             status="PENDING", image_data=None))
    if with_piece:
        db.session.add(Piece(code=f"T-{dress_id}", product_id=p.id, price_paise=100))
    db.session.commit()
    return p


def run(app, *args):
    return app.test_cli_runner().invoke(args=list(args))


def remaining():
    return {p.dress_id for p in Product.query.all()}


# --- seed-demo ---------------------------------------------------------------

def test_seed_demo_deletes_only_imageless_non_draft_products_without_stock(app):
    product("D-1", "PUBLISHED", with_image=True)             # has a photo: keep
    product("D-2", "PUBLISHED")                              # no photo: delete
    product("D-3", "HIDDEN")                                 # no photo: delete
    product("D-4", "SOLD_OUT")                               # no photo: delete
    product("D-5", "DRAFT")                                  # draft: keep (photo may come later)
    product("D-6", "PUBLISHED", with_piece=True)             # real stock, no photo: keep
    product("D-7", "SOLD_OUT", with_piece=True)              # sold-out but has sales history: keep
    product("D-8", "HIDDEN", with_image=True, with_piece=True)
    p9 = Product(dress_id="D-9", title="bare", price_inr=1, status="PUBLISHED")  # no image rows at all
    db.session.add(p9)
    db.session.commit()

    result = run(app, "seed-demo")
    assert result.exit_code == 0, result.output
    assert remaining() == {"D-1", "D-5", "D-6", "D-7", "D-8"}
    assert "Removed 4 products with no images." in result.output
    # deleting a product removes its image rows too, kept products keep theirs
    assert Image.query.filter_by(storage_key="k/D-2").count() == 0
    assert Image.query.filter_by(storage_key="k/D-1").count() == 1
    assert Piece.query.count() == 3


def test_seed_demo_keeps_product_when_any_image_has_data(app):
    p = product("D-1", "PUBLISHED")  # starts with an empty image
    db.session.add(Image(product_id=p.id, type="AI_GENERATED", version=1, storage_key="ai/1",
                         status="READY", image_data=b"x"))
    db.session.commit()
    run(app, "seed-demo")
    assert remaining() == {"D-1"}


def test_seed_demo_drafts_with_stock_and_pieces_survive_repeat_runs(app):
    product("D-5", "DRAFT", with_piece=True)
    for _ in range(2):
        out = run(app, "seed-demo")
        assert out.exit_code == 0
        assert "Removed" not in out.output
    assert remaining() == {"D-5"} and Piece.query.count() == 1


def test_seed_demo_seeds_instagram_posts_once(app):
    out = run(app, "seed-demo")
    assert "Seeded 6 Instagram posts." in out.output
    posts = Settings.get_instagram_posts()
    assert len(posts) == 6 and all(p.startswith("https://www.instagram.com/p/") for p in posts)
    again = run(app, "seed-demo")
    assert "Seeded" not in again.output
    assert Settings.get_instagram_posts() == posts


def test_seed_demo_does_not_overwrite_existing_instagram_posts(app):
    Settings.set("instagram_posts", json.dumps(["https://www.instagram.com/p/mine"]))
    out = run(app, "seed-demo")
    assert "Seeded" not in out.output
    assert Settings.get_instagram_posts() == ["https://www.instagram.com/p/mine"]


# --- init-db -----------------------------------------------------------------

def test_init_db_seeds_defaults_and_keeps_existing_values(app):
    Settings.set("whatsapp_number", "911111111111")
    out = run(app, "init-db")
    assert out.exit_code == 0, out.output
    assert "Database initialized with default settings." in out.output
    assert Settings.get("whatsapp_number") == "911111111111"  # not overwritten
    assert Settings.get("usd_fx_rate") == str(app.config["DEFAULT_USD_FX_RATE"])


def test_init_db_fixes_wrong_image_urls_only(app):
    p = product("D-1", "DRAFT", with_image=True)
    bad = Image(product_id=p.id, type="AI_GENERATED", version=1, storage_key="a", url="https://old.s3/x.jpg",
                status="READY")
    good = Image(product_id=p.id, type="AI_GENERATED", version=2, storage_key="b", url="/img/77", status="READY")
    db.session.add_all([bad, good])
    db.session.commit()
    bad_id = bad.id
    out = run(app, "init-db")
    assert "Fixed 1 image URLs." in out.output
    assert db.session.get(Image, bad_id).url == f"/img/{bad_id}"
    assert Image.query.filter_by(storage_key="b").one().url == "/img/77"


def test_init_db_on_postgres_creates_and_syncs_sequence(app, monkeypatch):
    app.config["SQLALCHEMY_DATABASE_URI"] = "postgresql://x/y"
    statements = []
    real_execute = db.session.execute

    def fake(stmt, *a, **k):
        text = str(stmt)
        if "dress_id_seq" in text:
            statements.append(text)
            return None
        return real_execute(stmt, *a, **k)

    monkeypatch.setattr(db.session, "execute", fake)
    out = run(app, "init-db")
    assert out.exit_code == 0, out.output
    assert any("CREATE SEQUENCE IF NOT EXISTS dress_id_seq" in s for s in statements)
    assert any("setval('dress_id_seq'" in s for s in statements)


# --- the small commands ------------------------------------------------------

def test_create_product_makes_a_draft_in_paise(app):
    out = run(app, "create-product", "--title", "Test Kurta", "--price", "2500",
              "--category", "kurta, ,cotton", "--tags", "blue,summer")
    assert out.exit_code == 0, out.output
    assert "Created: D-1001" in out.output and "Test Kurta" in out.output and "INR 2500" in out.output
    p = Product.query.one()
    assert (p.status, p.price_inr, p.categories, p.tags) == ("DRAFT", 250000, ["kurta", "cotton"], ["blue", "summer"])


def test_create_product_requires_title_and_price(app):
    assert run(app, "create-product", "--title", "x").exit_code != 0
    assert run(app, "create-product", "--price", "x").exit_code != 0
    assert Product.query.count() == 0


def test_stats_counts_by_status(app):
    out = run(app, "stats")
    assert "Total products: 0" in out.output
    product("D-1", "PUBLISHED")
    product("D-2", "PUBLISHED")
    product("D-3", "DRAFT")
    out = run(app, "stats")
    assert "Total products: 3" in out.output
    assert out.output.index("DRAFT: 1") < out.output.index("PUBLISHED: 2")
