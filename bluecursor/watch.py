"""Say what changed on screen, and wait until it stops changing."""

from __future__ import annotations

from typing import Any, Callable

from PIL import Image, ImageChops, ImageDraw

PIXEL_THRESHOLD = 24  # per channel: below this it is compression or antialiasing noise
MIN_CHANGED_PX = 48  # more than a blinking text caret
EDGE_BAND_PX = 24  # our own frame pulses in here
CARET_MAX_W, CARET_MIN_H = 3, 8
VIEW_PAD_PX = 12
VIEW_MIN = (240, 160)
RULER_W, RULER_H, RULER_STEP = 36, 16, 50
Box = tuple[int, int, int, int]  # x, y, w, h


def compare(before: Image.Image, after: Image.Image, min_px: int = MIN_CHANGED_PX) -> dict[str, Any] | None:
    """{"bbox": [x, y, w, h], "percent"} of what differs, or None if nothing does."""
    if before.size != after.size:
        return {"bbox": [0, 0, *after.size], "percent": 100.0}
    r, g, b = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > PIXEL_THRESHOLD else 0)
    count = mask.histogram()[255]
    if count < max(1, min_px):
        return None
    x0, y0, x1, y1 = mask.getbbox()
    return {"bbox": [x0, y0, x1 - x0, y1 - y0], "percent": round(100.0 * count / (mask.width * mask.height), 1)}


def effect(before: Image.Image, after: Image.Image) -> dict[str, Any] | None:
    """What an action did: down to a single letter, but not a caret that blinked.

    Captures are lossless, so there is no pixel noise to allow for here.
    """
    diff = compare(before, after, min_px=1)
    if diff and diff["bbox"][2] <= CARET_MAX_W and diff["bbox"][3] >= CARET_MIN_H:
        return None
    return diff


def wait_until_still(
    capture: Callable[[], Image.Image],
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    interrupted: Callable[[], bool],
    react_s: float = 0.5,
    quiet_s: float = 0.15,
    timeout_s: float = 3.0,
    interval_s: float = 0.08,
) -> bool | None:
    """True once the screen is still, False if it never was, None if interrupted.

    `react_s` is how long an app gets to start reacting before stillness counts.
    """

    def look() -> Image.Image:
        im = capture()
        return im.crop((EDGE_BAND_PX, EDGE_BAND_PX, im.width - EDGE_BAND_PX, im.height - EDGE_BAND_PX))

    start = still_since = clock()
    previous = look()
    while True:
        if interrupted():
            return None
        sleep(interval_s)
        current = look()
        now = clock()
        if compare(previous, current):
            previous, still_since = current, now
        if now - start >= react_s and now - still_since >= quiet_s:
            return True
        if now - start >= timeout_s:
            return False


def blank(frame: Image.Image, boxes: list[Box], keep: Box | None = None) -> Image.Image:
    """`frame` with `boxes` painted out, except where `keep` lies over them."""
    if not boxes:
        return frame
    out = frame.copy()
    for x, y, w, h in boxes:
        out.paste((0, 0, 0), (x, y, x + w, y + h))
    if keep:
        x, y, w, h = keep
        out.paste(frame.crop((x, y, x + w, y + h)), (x, y))
    return out


def ruled(view: Image.Image, left: int, top: int) -> Image.Image:
    """`view` with coordinate rulers beside it, so no label hides what changed.

    `left`, `top` are the coordinates of the view's first pixel.
    """
    out = Image.new("RGB", (view.width + RULER_W, view.height + RULER_H), (24, 28, 40))
    out.paste(view.convert("RGB"), (RULER_W, RULER_H))
    draw = ImageDraw.Draw(out, "RGBA")
    for x in range(-(-left // RULER_STEP) * RULER_STEP, left + view.width, RULER_STEP):
        px = RULER_W + x - left
        draw.line([(px, RULER_H - 4), (px, out.height)], fill=(56, 189, 248, 60))
        draw.text((px + 2, 2), str(x), fill=(186, 230, 253))
    for y in range(-(-top // RULER_STEP) * RULER_STEP, top + view.height, RULER_STEP):
        py = RULER_H + y - top
        draw.line([(RULER_W - 4, py), (out.width, py)], fill=(56, 189, 248, 60))
        draw.text((2, py - 6), str(y), fill=(186, 230, 253))
    return out


def view_box(bbox: list[int], screen: tuple[int, int]) -> tuple[int, int, int, int]:
    """The changed box with enough around it to recognise the place."""
    out = []
    for start, size, least, limit in zip(bbox[:2], bbox[2:], VIEW_MIN, screen):
        length = min(limit, max(size + 2 * VIEW_PAD_PX, least))
        origin = min(max(0, start + size // 2 - length // 2), limit - length)
        out.append((origin, length))
    (x, w), (y, h) = out
    return (x, y, w, h)
