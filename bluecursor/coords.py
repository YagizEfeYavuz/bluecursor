"""Translate between desktop coordinates and the pixels of a screenshot."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ShotSpace:
    """Image pixel (0, 0) sits at desktop (origin_x, origin_y); `scale` image px per desktop px."""

    origin_x: float = 0.0
    origin_y: float = 0.0
    scale: float = 1.0

    def to_desktop(self, x: float, y: float) -> tuple[float, float]:
        return (self.origin_x + float(x) / self.scale, self.origin_y + float(y) / self.scale)

    def to_image(self, x: float, y: float) -> tuple[float, float]:
        return ((float(x) - self.origin_x) * self.scale, (float(y) - self.origin_y) * self.scale)

    def region_to_desktop(self, region: Any) -> tuple[int, int, int, int]:
        parts = region.split(",") if isinstance(region, str) else region
        x, y, w, h = (float(v) for v in parts)
        dx, dy = self.to_desktop(x, y)
        return (round(dx), round(dy), round(w / self.scale), round(h / self.scale))


def localize(obj: Any, space: ShotSpace) -> Any:
    """Copy of `obj` with every desktop coordinate rewritten into `space`."""
    if isinstance(obj, list):
        return [localize(v, space) for v in obj]
    if not isinstance(obj, dict):
        return obj
    out = {k: localize(v, space) for k, v in obj.items()}
    for kx, ky in (("x", "y"), ("cx", "cy")):
        if isinstance(obj.get(kx), (int, float)) and isinstance(obj.get(ky), (int, float)):
            out[kx], out[ky] = (round(v, 1) for v in space.to_image(obj[kx], obj[ky]))
    for key in ("w", "h"):
        if isinstance(obj.get(key), (int, float)):
            out[key] = round(obj[key] * space.scale, 1)
    box = obj.get("bbox")
    if isinstance(box, (list, tuple)) and len(box) == 4:
        x, y = space.to_image(box[0], box[1])
        out["bbox"] = [round(x), round(y), round(box[2] * space.scale), round(box[3] * space.scale)]
    return out
