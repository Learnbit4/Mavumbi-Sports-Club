"""Supporter photos and ID cards. Uploaded files are untrusted: decode, validate, re-encode, strip metadata."""
from __future__ import annotations

import io
import textwrap
import warnings

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from ..errors import ValidationError

Image.MAX_IMAGE_PIXELS = 25_000_000
MAX_UPLOAD_BYTES = 5_000_000
PHOTO_SIZE = 480
MIN_SIDE = 200


def process_photo(raw: bytes) -> bytes:
    """Return a clean 480x480 JPEG (no EXIF/GPS, square crop) or raise ValidationError."""
    if not raw:
        raise ValidationError("Please choose a photo")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValidationError("That photo is too large (maximum 5 MB)")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")          # decompression-bomb warnings become errors
            img = Image.open(io.BytesIO(raw))
            if img.format not in ("JPEG", "PNG", "WEBP"):
                raise ValidationError("Please use a JPEG, PNG or WebP photo")
            if getattr(img, "n_frames", 1) > 1:
                raise ValidationError("Animated images are not allowed")
            img.load()
    except ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValidationError("That file is not a valid photo") from None
    img = ImageOps.exif_transpose(img)
    if min(img.size) < MIN_SIDE:
        raise ValidationError(f"That photo is too small. Use one at least {MIN_SIDE} x {MIN_SIDE} pixels")
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.split()[-1])
        img = flat
    img = ImageOps.fit(img.convert("RGB"), (PHOTO_SIZE, PHOTO_SIZE), Image.LANCZOS, centering=(0.5, 0.4))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85, optimize=True)
    return out.getvalue()


def _font(size: int, bold: bool = False):
    for name in (("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), "arialbd.ttf" if bold else "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render_id_card(club_name: str, supporter_no: str, full_name: str, season: str, seat_label: str,
                   photo_jpeg: bytes, member_since: str) -> bytes:
    """A credit-card-sized PNG: club, photo, name, supporter number, season and seat. Not an entry ticket."""
    W, H = 1011, 638
    card = Image.new("RGB", (W, H), "#0a1f14")
    d = ImageDraw.Draw(card)
    d.rectangle([0, 0, W, 112], fill="#0b6b3a")
    d.text((40, 28), club_name.upper(), font=_font(46, True), fill="white")
    d.text((W - 40, 40), "CLUB SUPPORTER", font=_font(32), fill="#c8f3da", anchor="ra")
    photo = Image.open(io.BytesIO(photo_jpeg)).convert("RGB").resize((330, 330))
    d.rectangle([36, 156, 40 + 330 + 4, 160 + 330 + 4], outline="#3ccf82", width=4)
    card.paste(photo, (40, 160))
    y = 160
    for line in textwrap.wrap(full_name, 20)[:2]:
        d.text((410, y), line, font=_font(50, True), fill="white")
        y += 62
    y += 14
    for label, value in (("SUPPORTER NO", supporter_no), ("SEASON", season), ("SEAT", seat_label)):
        d.text((410, y), label, font=_font(22), fill="#7fd6a4")
        d.text((410, y + 24), value, font=_font(32, True), fill="white")
        y += 78
    d.text((40, H - 70), f"Member since {member_since}. Identity card only: not a match ticket.",
           font=_font(22), fill="#8fb8a0")
    d.rectangle([0, H - 14, W, H], fill="#0b6b3a")
    out = io.BytesIO()
    card.save(out, "PNG", optimize=True)
    return out.getvalue()
