import io
from PIL import Image as PILImage
from PIL import ImageOps


ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB
MAX_IMAGE_PIXELS = 40_000_000  # prevent decompression-bomb style inputs
MAX_PHOTO_SIDE = 2000  # longest side of a design's photo, as the shop keeps it


def validate_image(image_bytes):
    """Validate and sanitize uploaded image.

    - Checks file size
    - Verifies it's a real image via Pillow
    - Strips EXIF data by re-encoding
    - Converts to JPEG

    Returns:
        Sanitized JPEG bytes

    Raises:
        ValueError on invalid input
    """
    if len(image_bytes) > MAX_FILE_SIZE:
        raise ValueError(f"Image too large: {len(image_bytes)} bytes (max {MAX_FILE_SIZE})")

    try:
        img = PILImage.open(io.BytesIO(image_bytes))
        img.verify()  # verify it's a real image
    except Exception:
        raise ValueError("Invalid image file") from None

    # Re-open (verify() closes the file) and re-encode to strip EXIF
    img = PILImage.open(io.BytesIO(image_bytes))
    width, height = img.size
    if width <= 0 or height <= 0 or (width * height) > MAX_IMAGE_PIXELS:
        raise ValueError("Image dimensions are too large")
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def shop_photo(image_bytes):
    """A design's photo as the shop keeps it: upright (phones often store a photo
    sideways, with a note in its EXIF), at most MAX_PHOTO_SIDE on its longest
    side, then through validate_image. The phone app and AI agents (MCP) both
    use it. ValueError, in words for the person, if it can't be used."""
    try:
        img = PILImage.open(io.BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img)
        img.thumbnail((MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=88)
    except Exception:
        raise ValueError("That file is not a photo.") from None
    return validate_image(buffer.getvalue())
