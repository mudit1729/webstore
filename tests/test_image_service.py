"""validate_image (size, real-image check, EXIF strip, JPEG) and DB-backed storage."""
import io

import pytest
from PIL import Image as PILImage

from app import create_app
from app.config import TestingConfig, config_map
from app.extensions import db
from app.models.image import Image
from app.models.product import Product
from app.services import image_service as imgs
from app.services import storage_service as storage


def png(size=(8, 6), mode="RGB", color=(200, 10, 10), fmt="PNG", **save):
    buf = io.BytesIO()
    PILImage.new(mode, size, color).save(buf, format=fmt, **save)
    return buf.getvalue()


def test_png_becomes_jpeg_with_same_size():
    out = imgs.validate_image(png())
    img = PILImage.open(io.BytesIO(out))
    assert img.format == "JPEG" and img.size == (8, 6)


@pytest.mark.parametrize("mode,color", [("RGBA", (1, 2, 3, 128)), ("P", 3), ("CMYK", (1, 2, 3, 4))])
def test_other_modes_are_converted_to_rgb(mode, color):
    fmt = "TIFF" if mode == "CMYK" else "PNG"
    img = PILImage.open(io.BytesIO(imgs.validate_image(png(mode=mode, color=color, fmt=fmt))))
    assert img.format == "JPEG" and img.mode == "RGB"


def test_greyscale_stays_greyscale():
    img = PILImage.open(io.BytesIO(imgs.validate_image(png(mode="L", color=120))))
    assert img.mode == "L"


def test_webp_accepted():
    img = PILImage.open(io.BytesIO(imgs.validate_image(png(fmt="WEBP"))))
    assert img.format == "JPEG"


def test_exif_is_stripped():
    exif = PILImage.Exif()
    exif[0x010F] = "SecretCamera"
    exif[0x8825] = {1: "N"}  # GPS ifd
    buf = io.BytesIO()
    PILImage.new("RGB", (10, 10), (0, 0, 255)).save(buf, format="JPEG", exif=exif)
    assert b"SecretCamera" in buf.getvalue()
    cleaned = imgs.validate_image(buf.getvalue())
    assert b"SecretCamera" not in cleaned
    assert len(PILImage.open(io.BytesIO(cleaned)).getexif()) == 0


@pytest.mark.parametrize("junk", [b"", b"not an image at all", b"GIF89a" + b"\x00" * 5, png()[:30]])
def test_garbage_is_rejected(junk):
    with pytest.raises(ValueError, match="Invalid image file"):
        imgs.validate_image(junk)


def test_too_many_bytes_rejected_before_decoding():
    with pytest.raises(ValueError, match="Image too large"):
        imgs.validate_image(b"\x00" * (imgs.MAX_FILE_SIZE + 1))


def test_size_limit_is_inclusive_at_exactly_max():
    # exactly the limit passes the size check and then fails as "not an image"
    with pytest.raises(ValueError, match="Invalid image file"):
        imgs.validate_image(b"\x00" * imgs.MAX_FILE_SIZE)


def test_too_many_pixels_rejected(monkeypatch):
    monkeypatch.setattr(imgs, "MAX_IMAGE_PIXELS", 50)
    with pytest.raises(ValueError, match="dimensions are too large"):
        imgs.validate_image(png(size=(10, 10)))
    assert imgs.validate_image(png(size=(7, 7)))  # 49 pixels is fine


# --- storage_service (images live in the database) ---------------------------

@pytest.fixture
def app(tmp_path):
    class Cfg(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'img.db'}"
        REDIS_URL = ""
        GEMINI_API_KEY = ""

    config_map["img-test"] = Cfg
    flask_app = create_app("img-test")
    with flask_app.app_context():
        db.create_all()
        yield flask_app
        db.session.remove()
    config_map.pop("img-test", None)


@pytest.fixture
def product(app):
    p = Product(dress_id="D-1", title="t", price_inr=1, status="DRAFT")
    db.session.add(p)
    db.session.commit()
    return p


def add_image(product, key, version=1, data=None):
    im = Image(product_id=product.id, type="ORIGINAL", version=version, storage_key=key, image_data=data)
    db.session.add(im)
    db.session.commit()
    return im


def test_upload_then_download_roundtrip(product):
    add_image(product, "orig/a.jpg")
    storage.upload("orig/a.jpg", b"JPEGDATA", content_type="image/jpeg")
    assert storage.download("orig/a.jpg") == b"JPEGDATA"


def test_upload_overwrites_existing_bytes(product):
    add_image(product, "k", data=b"old")
    storage.upload("k", b"new")
    assert storage.download("k") == b"new"


def test_upload_to_unknown_key_is_a_silent_noop(product):
    storage.upload("missing", b"x")
    assert Image.query.count() == 0
    with pytest.raises(FileNotFoundError, match="Image not found: missing"):
        storage.download("missing")


def test_download_with_no_data_raises(product):
    add_image(product, "empty")
    with pytest.raises(FileNotFoundError):
        storage.download("empty")


def test_get_image_url():
    assert storage.get_image_url(42) == "/img/42"


def test_delete_clears_only_that_images_bytes(product):
    add_image(product, "a", 1, b"A")
    add_image(product, "b", 2, b"B")
    storage.delete("a")
    assert Image.query.filter_by(storage_key="a").one().image_data is None
    assert storage.download("b") == b"B"
    storage.delete("nothing")  # no error


def test_delete_many(product):
    add_image(product, "a", 1, b"A")
    add_image(product, "b", 2, b"B")
    add_image(product, "c", 3, b"C")
    storage.delete_many([])  # no-op
    storage.delete_many(None)
    assert storage.download("a") == b"A"
    storage.delete_many(["a", "c", "unknown"])
    assert storage.download("b") == b"B"
    for key in ("a", "c"):
        with pytest.raises(FileNotFoundError):
            storage.download(key)
