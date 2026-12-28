"""Keeps photo files.

Every photo is opened and saved again as a new JPEG. That proves it is a picture,
keeps it a sensible size, and drops hidden details such as where it was taken.
"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageCms, ImageOps

MAX_UPLOAD = 15 * 1024 * 1024
_MAX_PIXELS = 60_000_000
_MAX_SIDE = 2048
_ID = re.compile(r"[A-Za-z0-9-]{8,64}")


class NotAPhoto(ValueError):
    """The file is not a photo that can be kept."""


def is_photo_id(photo_id: str) -> bool:
    """Whether the ID is safe to use as a file name."""
    return _ID.fullmatch(photo_id) is not None


def _to_srgb(photo: Image.Image) -> Image.Image:
    """Convert to the standard colours, since the saved copy carries no colour profile."""
    profile = photo.info.get("icc_profile")
    if profile and photo.mode == "RGB":
        try:
            source = ImageCms.ImageCmsProfile(BytesIO(profile))
            return ImageCms.profileToProfile(photo, source, ImageCms.createProfile("sRGB"))
        except (OSError, ImageCms.PyCMSError):
            pass  # A damaged profile only means slightly different colours.
    return photo.convert("RGB")


class PhotoFolder:
    """The folder that holds the photos."""

    def __init__(self, folder: Path) -> None:
        """Create the folder if needed, and clear anything half written."""
        folder.mkdir(mode=0o700, exist_ok=True)
        self._folder = folder
        for part in folder.glob("*.part"):
            part.unlink()

    def path(self, photo_id: str) -> Path:
        """Return where a photo is kept."""
        if not is_photo_id(photo_id):
            raise NotAPhoto("the photo ID is not valid")
        return self._folder / f"{photo_id}.jpg"

    def save(self, photo_id: str, content: bytes) -> None:
        """Save a photo, unless it is already here."""
        path = self.path(photo_id)
        if path.exists():
            return
        try:
            with Image.open(BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as opened:
                if opened.width * opened.height > _MAX_PIXELS:
                    raise NotAPhoto("the photo is too large")
                photo = _to_srgb(ImageOps.exif_transpose(opened))
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as err:
            if isinstance(err, NotAPhoto):
                raise
            raise NotAPhoto("the file is not a JPEG, PNG or WebP photo") from err
        photo.thumbnail((_MAX_SIDE, _MAX_SIDE))
        # Written under another name first, so a crash cannot leave half a photo.
        part = self._folder / f"{photo_id}-{uuid4().hex}.part"
        photo.save(part, "JPEG", quality=85, exif=b"", icc_profile=None)
        part.replace(path)

    def remove(self, photo_id: str) -> None:
        """Delete a photo that was never used."""
        self.path(photo_id).unlink(missing_ok=True)
