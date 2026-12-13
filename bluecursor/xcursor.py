"""Minimal Xcursor binary parser returning Cairo ARGB32 image surfaces."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

import cairo

_XCURSOR_MAGIC = b"Xcur"
_XCURSOR_IMAGE_TYPE = 0xFFFD0002


@dataclass
class XcursorSprite:
    """Premultiplied ARGB32 cursor sprite backed by an owned byte buffer."""

    surface: cairo.ImageSurface
    width: int
    height: int
    xhot: int
    yhot: int
    _buffer: bytearray


def load_xcursor_sprite(path: Path, target_size: int = 28) -> XcursorSprite | None:
    """Load the closest nominal-size frame from an Xcursor file into a Cairo surface."""
    if not path.is_file():
        return None
    data = path.read_bytes()
    if len(data) < 16 or data[:4] != _XCURSOR_MAGIC:
        return None

    _magic, hdr_size, _ver, ntoc = struct.unpack_from("<4sIII", data, 0)
    best: tuple[int, int] | None = None
    for i in range(ntoc):
        off = hdr_size + i * 12
        if off + 12 > len(data):
            break
        ctype, subtype, pos = struct.unpack_from("<III", data, off)
        if ctype == _XCURSOR_IMAGE_TYPE:
            if best is None or abs(subtype - target_size) < abs(best[0] - target_size):
                best = (subtype, pos)

    if best is None:
        return None

    _, pos = best
    if pos + 36 > len(data):
        return None
    _csize, _ct, _csub, _cver, w, h, xhot, yhot, _delay = struct.unpack_from("<IIIIIIIII", data, pos)
    px_start = pos + 36
    px_end = px_start + w * h * 4
    if w == 0 or h == 0 or px_end > len(data):
        return None

    buf = bytearray(data[px_start:px_end])
    surface = cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_ARGB32, w, h, w * 4)
    return XcursorSprite(surface=surface, width=w, height=h, xhot=xhot, yhot=yhot, _buffer=buf)


def tint_sprite(sprite: XcursorSprite, rgb: tuple[float, float, float], grayscale: float = 0.0) -> XcursorSprite:
    """Recolor a blue-bodied XcursorSprite cleanly while keeping white outline and alpha intact."""
    buf = bytearray(sprite._buffer)
    tr, tg, tb = rgb
    for i in range(0, len(buf), 4):
        b = buf[i]
        g = buf[i + 1]
        r = buf[i + 2]
        a = buf[i + 3]
        if a == 0:
            continue
        # Preserve neutral white outline and dark drop shadow
        chroma = max(r, g, b) - min(r, g, b)
        is_blue_body = (b > r + 14) and (b >= g)
        if not is_blue_body and chroma < 24:
            continue

        # Normalized premultiplied strength along the sprite's original blue body
        intensity = min(1.0, (0.20 * r + 0.30 * g + 0.50 * b + 0.22 * (b - r)) / float(a))
        if grayscale >= 0.99:
            luma = min(1.0, (0.28 * r + 0.44 * g + 0.28 * b) / float(a))
            nr = tr * (0.45 + 0.65 * luma)
            ng = tg * (0.45 + 0.65 * luma)
            nb = tb * (0.45 + 0.65 * luma)
        else:
            boost = 0.35 + 0.85 * intensity
            nr = min(1.0, tr * boost)
            ng = min(1.0, tg * boost)
            nb = min(1.0, tb * boost)

        buf[i] = max(0, min(a, int(round(nb * a))))
        buf[i + 1] = max(0, min(a, int(round(ng * a))))
        buf[i + 2] = max(0, min(a, int(round(nr * a))))

    surface = cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_ARGB32, sprite.width, sprite.height, sprite.width * 4)
    return XcursorSprite(surface=surface, width=sprite.width, height=sprite.height, xhot=sprite.xhot, yhot=sprite.yhot, _buffer=buf)


def tint_cursor_pack(
    pack: dict[str, XcursorSprite],
    rgb: tuple[float, float, float],
    grayscale: float = 0.0,
) -> dict[str, XcursorSprite]:
    """Create a themed copy of every sprite in a cursor pack."""
    return {k: tint_sprite(sp, rgb, grayscale=grayscale) for k, sp in pack.items()}


def load_cursor_pack(theme_dir: Path, target_size: int = 28) -> dict[str, XcursorSprite]:
    """Load core cursor sprites (left_ptr, hand2, grabbing) from a cursor directory."""
    pack: dict[str, XcursorSprite] = {}
    for name in ("left_ptr", "hand2", "grabbing", "xterm"):
        sprite = load_xcursor_sprite(theme_dir / name, target_size=target_size)
        if sprite is not None:
            pack[name] = sprite
    return pack
