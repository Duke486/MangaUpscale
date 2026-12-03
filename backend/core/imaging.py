"""Canonical image validation, hashing, and archive member naming helpers."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath

try:
    from control import check as check_stop
except ImportError:
    from backend.control import check as check_stop


def natural(s: str) -> list[int | str]:
    return [int(x) if x.isdigit() else x.casefold() for x in re.split(r"(\d+)", s)]


def validate_member(name: str) -> str:
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name:
        raise ValueError("unsafe_member")
    return name


def check_blank_result(original, result, order: int) -> None:
    extrema = result.getextrema()
    channels = (extrema,) if isinstance(extrema[0], int) else extrema
    if all(low >= 254 for low, _ in channels) and original.convert("L").getextrema()[0] < 224:
        error = ValueError("unexpected_blank_page")
        error.page = order
        raise error


def open_generated(path, size: tuple[int, int]):
    """Allow only the expected generated dimensions, never unbound input images."""
    from PIL import Image

    old = Image.MAX_IMAGE_PIXELS
    try:
        Image.MAX_IMAGE_PIXELS = max(old or 0, size[0] * size[1])
        im = Image.open(path)
    finally:
        Image.MAX_IMAGE_PIXELS = old
    if im.size != size:
        im.close()
        raise ValueError("wrong_output_size")
    return im


def sha(p: str | Path) -> str:
    h = hashlib.sha256()
    with Path(p).open("rb") as f:
        for b in iter(lambda: f.read(1048576), b""):
            check_stop()
            h.update(b)
    return h.hexdigest()
