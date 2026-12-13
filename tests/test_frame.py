"""The takeover frame: one rounded neon line with a narrow glow."""

import sys
import types
import unittest
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
import cairo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bluecursor.config import resolve_ai_theme
from bluecursor.overlay import MonitorOverlayWindow, OverlayState

W, H = 800, 500


def render(now=1.0, profile="claude", alpha=1.0):
    fake = types.SimpleNamespace(state=OverlayState(active=True, alpha=alpha, theme=resolve_ai_theme(profile)))
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    MonitorOverlayWindow._draw_blue_frame(fake, cairo.Context(surf), float(W), float(H), alpha, now)
    surf.flush()
    data = bytes(surf.get_data())

    def pixel(x, y):
        b, g, r, a = data[(y * W + x) * 4 : (y * W + x) * 4 + 4]
        return r, g, b, a

    return pixel


class TestFrame(unittest.TestCase):
    def test_line_is_solid_along_every_edge_without_beads(self):
        px = render()
        top = [px(x, 2)[3] for x in range(40, W - 40)]
        left = [px(2, y)[3] for y in range(40, H - 40)]
        for edge in (top, left):
            self.assertGreater(min(edge), 200)
            self.assertLess(max(abs(a - b) for a, b in zip(edge, edge[1:])), 3)

    def test_corners_are_rounded(self):
        px = render()
        for x, y in ((0, 0), (W - 1, 0), (0, H - 1), (W - 1, H - 1)):
            self.assertLess(px(x, y)[3], 60)

    def test_glow_is_narrow_and_the_screen_stays_clear(self):
        px = render()
        self.assertGreater(px(W // 2, 10)[3], 0)
        self.assertEqual(px(W // 2, 40)[3], 0)
        self.assertEqual(px(W // 2, H // 2)[3], 0)

    def test_a_highlight_travels_around(self):
        def brightest(now):
            px = render(now)
            return max(range(20, W - 20), key=lambda x: sum(px(x, 2)[:3]))

        self.assertGreater(abs(brightest(0.0) - brightest(1.5)), 50)

    def test_colour_follows_the_agent_and_fade(self):
        r, g, b, _ = render(profile="codex")(40, 2)
        self.assertGreater(g, r)
        self.assertLess(render(alpha=0.3)(40, 2)[3], render()(40, 2)[3] / 2)  # line + glow fade together


if __name__ == "__main__":
    unittest.main()
