"""Bounded, credential-free checks of source images after a proven image rejection."""

from __future__ import annotations

import hashlib
import http.client
from io import BytesIO
from time import monotonic
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from app.modules.woocommerce_config.client import (
    ProbeFailure,
    _PinnedHTTPSConnection,
    _resolve_public_ips,
)

from .auto_publish_policy import valid_image

IMAGE_REJECTIONS = frozenset({"WOO_CREATE_IMAGE_UPLOAD_ERROR", "WOO_CREATE_INVALID_IMAGE_ID"})
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 12_000_000
MAX_SOURCES = 16
CHECK_SECONDS = 30


def _download(url, deadline):
    if not valid_image(url) or "\\" in url or any(ord(c) <= 32 for c in url):
        raise ValueError("invalid image URL")
    parts = urlsplit(url)
    host = parts.hostname
    address = _resolve_public_ips(host)[0]
    conn = _PinnedHTTPSConnection(host, address)
    try:
        conn.timeout = min(5, max(0.1, deadline - monotonic()))
        path = parts.path + ("?" + parts.query if parts.query else "")
        conn.request("GET", path, headers={"Accept": "image/*", "Accept-Encoding": "identity"})
        response = conn.getresponse()
        # Do not follow redirects or pass store credentials to the image host.
        if response.status != 200 or int(response.getheader("Content-Length") or 0) > MAX_BYTES:
            raise ValueError("image unavailable")
        data = bytearray()
        while len(data) <= MAX_BYTES:
            if monotonic() >= deadline:
                raise TimeoutError
            chunk = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > MAX_BYTES:
            raise ValueError("oversized image")
        return data
    finally:
        conn.close()


def _digest(raw):
    # Compare decoded pixels, including transparency, not URLs or file metadata.
    with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP", "GIF")) as image:
        if image.width * image.height > MAX_PIXELS or getattr(image, "is_animated", False):
            raise ValueError("unsupported image")
        image.load()
        ImageOps.exif_transpose(image, in_place=True)
        digest = hashlib.sha256()
        with image.convert("RGBA") as rgba:
            for y in range(0, rgba.height, 64):
                with rgba.crop((0, y, rgba.width, min(y + 64, rgba.height))) as strip:
                    digest.update(strip.tobytes())
        return image.size, digest.digest()


def repair_candidates(urls, original, heartbeat):
    """Keep source order. A later source may replace a duplicate in the first eight."""
    deadline = monotonic() + CHECK_SECONDS
    seen = set()
    good = []
    for url in list(dict.fromkeys(urls))[:MAX_SOURCES]:
        if monotonic() >= deadline or len(good) == 8:
            break
        heartbeat()
        try:
            key = _digest(_download(url, deadline))
        except (
            ProbeFailure,
            OSError,
            ValueError,
            SyntaxError,
            http.client.HTTPException,
            Image.DecompressionBombError,
        ):
            continue
        if key not in seen:
            seen.add(key)
            good.append(url)
    if not good:
        return []
    # Avoid identical retries unless a single validated image is the only option.
    candidates = []
    for count in (len(good), 3, 1):
        subset = good[:count]
        if subset != original and subset not in candidates:
            candidates.append(subset)
    return candidates or [good]
