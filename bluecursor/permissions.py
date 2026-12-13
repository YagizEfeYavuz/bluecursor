"""Which app an input would land in, and what the user has said about it.

Accident prevention, not a security boundary: panels and other layer-shell
surfaces are not windows, so a click on one is credited to what lies under it.
"""

from __future__ import annotations

from typing import Any

UNNAMED_APP = "bilinmeyen uygulama"


def _name(win: dict[str, Any]) -> str:
    return str(win.get("cls") or win.get("caption") or UNNAMED_APP)


def app_at(windows: list[dict[str, Any]], x: float, y: float) -> str | None:
    """App of the topmost visible window covering desktop point (x, y)."""
    hits = [
        w
        for w in windows
        if not w.get("minimized")
        and w.get("on_screen", True)
        and w["x"] <= x < w["x"] + w["w"]
        and w["y"] <= y < w["y"] + w["h"]
    ]
    if not hits:
        return None
    top = min(
        hits,
        key=lambda w: (
            not w.get("special"),  # an open special workspace covers the normal one
            not w.get("fullscreen"),
            not w.get("floating"),
            w.get("focus_rank", 0 if w.get("active") else 1),
        ),
    )
    return _name(top)


def active_app(windows: list[dict[str, Any]]) -> str | None:
    """App holding keyboard focus, or None when that cannot be told."""
    return next((_name(w) for w in windows if w.get("active") and not w.get("minimized")), None)


class AppPermissions:
    """Answers given during the current session."""

    def __init__(self) -> None:
        self._answers: dict[str, bool] = {}

    def check(self, app: str) -> bool | None:
        return self._answers.get(app)

    def record(self, app: str, allowed: bool) -> None:
        self._answers[app] = bool(allowed)

    def reset(self) -> None:
        self._answers.clear()
