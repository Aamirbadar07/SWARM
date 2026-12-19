"""Strict validation, metadata stripping, and memory-only handling for photographed shopping lists."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MiB hard upload cap
MAX_IMAGE_DIM = 2048  # Max width or height in pixels
MAX_IMAGE_PIXELS = MAX_IMAGE_DIM * MAX_IMAGE_DIM
ALLOWED_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


def sanitize_image(raw: bytes) -> tuple[bytes, str, dict]:
    """Validate actual image format, byte and pixel bounds, strip EXIF/metadata, and return clean bytes."""
    if not raw:
        raise ValueError("Uploaded image is empty.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("Image exceeds 2 MiB size limit.")

    try:
        with Image.open(BytesIO(raw)) as probe:
            fmt = (probe.format or "").upper()
            if fmt not in ALLOWED_FORMATS:
                raise ValueError("Only JPEG, PNG, and WebP images are supported.")
            probe.verify()
    except ValueError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("Invalid or unsafe image file.") from exc

    try:
        with Image.open(BytesIO(raw)) as img:
            width, height = img.size
            if (
                width <= 0
                or height <= 0
                or width > MAX_IMAGE_DIM
                or height > MAX_IMAGE_DIM
            ):
                raise ValueError(
                    f"Image dimensions ({width}x{height}) exceed {MAX_IMAGE_DIM}x{MAX_IMAGE_DIM} px limit."
                )
            # Apply EXIF orientation before stripping all metadata tags.
            oriented = ImageOps.exif_transpose(img)
            clean = oriented.convert("RGB")
            # Re-encode without EXIF, ICC, GPS, or text metadata chunks.
            buf = BytesIO()
            clean.save(buf, format="JPEG", quality=85, optimize=True)
            out_bytes = buf.getvalue()
            out_w, out_h = clean.size
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ValueError("Could not process uploaded image safely.") from exc

    return (
        out_bytes,
        "image/jpeg",
        {"width": out_w, "height": out_h, "bytes": len(out_bytes)},
    )
