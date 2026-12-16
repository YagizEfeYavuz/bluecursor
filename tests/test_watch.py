"""Frame comparison and waiting for the screen to stop moving."""

import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bluecursor.watch import blank, compare, effect, ruled, view_box, wait_until_still


def frame(*boxes, size=(400, 300)):
    im = Image.new("RGB", size, "black")
    for x, y, w, h in boxes:
        im.paste((255, 255, 255), (x, y, x + w, y + h))
    return im


class Screen:
    """Frames on a fake clock: `at(seconds)` says what is on screen then."""

    def __init__(self, at):
        self.now = 0.0
        self.at = at

    def wait(self, **kw):
        kw.setdefault("interrupted", lambda: False)
        return wait_until_still(
            lambda: self.at(self.now), clock=lambda: self.now,
            sleep=lambda s: setattr(self, "now", self.now + s), **kw,
        )


class TestCompare(unittest.TestCase):
    def test_identical_frames(self):
        self.assertIsNone(compare(frame(), frame()))

    def test_a_caret_sized_blink_is_ignored(self):
        self.assertIsNone(compare(frame(), frame((100, 100, 2, 20))))

    def test_bbox_and_percent(self):
        res = compare(frame(), frame((100, 50, 40, 30)))
        self.assertEqual(res["bbox"], [100, 50, 40, 30])
        self.assertEqual(res["percent"], 1.0)

    def test_a_pure_colour_change_counts(self):
        blue = frame()
        blue.paste((0, 0, 200), (10, 10, 30, 30))
        self.assertEqual(compare(frame(), blue)["bbox"], [10, 10, 20, 20])

    def test_size_change(self):
        self.assertEqual(compare(frame(), frame(size=(200, 100)))["bbox"], [0, 0, 200, 100])


class TestEffect(unittest.TestCase):
    """Before against after an action: one typed letter is only a few pixels."""

    def test_a_single_letter_counts(self):
        self.assertEqual(effect(frame(), frame((100, 100, 5, 5)))["bbox"], [100, 100, 5, 5])

    def test_a_blinking_caret_does_not(self):
        self.assertIsNone(effect(frame(), frame((100, 100, 2, 20))))
        self.assertIsNone(effect(frame((100, 100, 1, 16)), frame()))

    def test_identical_frames(self):
        self.assertIsNone(effect(frame(), frame()))


class TestWaitUntilStill(unittest.TestCase):
    def test_still_screen_returns_after_react_time(self):
        screen = Screen(lambda now: frame())
        self.assertIs(screen.wait(), True)
        self.assertAlmostEqual(screen.now, 0.5, delta=0.1)

    def test_waits_for_a_late_reaction(self):
        screen = Screen(lambda now: frame((100, 100, 50, 50)) if now >= 0.4 else frame())
        self.assertIs(screen.wait(), True)
        self.assertGreaterEqual(screen.now, 0.55)

    def test_never_still_times_out(self):
        screen = Screen(lambda now: frame((int(now * 100) % 200 + 50, 100, 50, 50)))
        self.assertIs(screen.wait(), False)
        self.assertAlmostEqual(screen.now, 3.0, delta=0.1)

    def test_pulsing_edge_is_ignored(self):
        screen = Screen(lambda now: frame((int(now * 100) % 200, 2, 80, 10)))
        self.assertIs(screen.wait(), True)

    def test_interrupted(self):
        screen = Screen(lambda now: frame())
        self.assertIsNone(screen.wait(interrupted=lambda: screen.now > 0.2))
        self.assertLess(screen.now, 0.4)


class TestBlankAndRuled(unittest.TestCase):
    def test_blanked_boxes_do_not_differ_but_the_kept_one_does(self):
        boxes, keep = [(0, 0, 200, 300)], (150, 0, 100, 300)
        a = blank(frame(), boxes, keep)
        self.assertIsNone(compare(a, blank(frame((20, 20, 50, 50)), boxes, keep)))
        self.assertEqual(compare(a, blank(frame((160, 20, 30, 30)), boxes, keep))["bbox"], [160, 20, 30, 30])

    def test_rulers_stay_off_the_content(self):
        view = frame((0, 0, 40, 30), size=(240, 160))
        out = ruled(view, 860, 390)
        width, height = out.width - view.width, out.height - view.height
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)
        corner = out.crop((width, height, width + 40, height + 30))
        self.assertGreater(min(corner.getpixel((x, y))[0] for x in range(40) for y in range(30)), 200)


class TestViewBox(unittest.TestCase):
    def test_view_box_is_padded_and_clamped(self):
        self.assertEqual(view_box([200, 150, 10, 10], (400, 300)), (85, 75, 240, 160))
        self.assertEqual(view_box([0, 0, 10, 10], (400, 300)), (0, 0, 240, 160))
        self.assertEqual(view_box([390, 290, 10, 10], (400, 300)), (160, 140, 240, 160))
        self.assertEqual(view_box([0, 0, 400, 300], (400, 300)), (0, 0, 400, 300))


if __name__ == "__main__":
    unittest.main()
