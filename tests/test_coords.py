"""MCP callers work in the pixel space of the last screenshot they were shown."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon
from PIL import Image

from bluecursor import daemon as daemon_mod
from bluecursor import kwin_bridge, mcp_server
from bluecursor.coords import ShotSpace, localize

KATE = {"cls": "kate", "caption": "Kate", "x": 100, "y": 50, "w": 200, "h": 100, "cx": 200, "cy": 100, "active": True}


class TestShotSpace(unittest.TestCase):
    def test_roundtrip(self):
        s = ShotSpace(100, 50, 0.5)
        self.assertEqual(s.to_desktop(10, 20), (120, 90))
        self.assertEqual(s.to_image(120, 90), (10, 20))

    def test_localize_converts_every_coordinate_key(self):
        out = localize({"m": [{"x": 120, "y": 90, "bbox": [100, 50, 40, 20]}], "norm_x": 0.5}, ShotSpace(100, 50, 0.5))
        self.assertEqual(out, {"m": [{"x": 10, "y": 20, "bbox": [0, 0, 20, 10]}], "norm_x": 0.5})


class TestDaemonSpace(unittest.TestCase):
    def setUp(self):
        self.d, _ = make_daemon()
        patcher = mock.patch.object(daemon_mod, "capture_screenshot", side_effect=lambda p, **k: p)
        self.shot = patcher.start()
        self.addCleanup(patcher.stop)
        self.d.kwin.list_windows.return_value = [dict(KATE)]

    def mcp(self, req):
        return self.d.handle_command({"space": "screenshot", "client_id": 1, **req})

    def clicked(self):
        return self.d.driver.click.call_args.args[:2]

    def test_click_uses_last_screenshot(self):
        self.mcp({"cmd": "screenshot", "region": "100,50,200,100"})
        res = self.mcp({"cmd": "click", "x": 10, "y": 20})
        self.assertEqual(self.clicked(), (110, 70))
        self.assertEqual((res["x"], res["y"]), (10, 20))

    def test_scaled_screenshot_and_drag(self):
        self.mcp({"cmd": "screenshot", "scale": 0.5})
        self.mcp({"cmd": "drag", "x1": 10, "y1": 10, "x2": 20, "y2": 30, "duration_ms": 30})
        self.assertEqual(self.d.driver.move_abs.call_args_list[0].args, (20, 20))

    def test_outputs_share_the_same_space(self):
        self.mcp({"cmd": "screenshot", "region": "100,50,200,100"})
        win = self.mcp({"cmd": "windows"})["windows"][0]
        self.assertEqual((win["x"], win["y"], win["cx"], win["cy"]), (0, 0, 100, 50))
        self.mcp({"cmd": "click", "x": win["cx"], "y": win["cy"]})
        self.assertEqual(self.clicked(), (200, 100))

    def test_context_screenshot_sets_the_space(self):
        fake = {"ok": True, "screenshot_path": "/tmp/x.png", "active_window": dict(KATE), "visible_windows": []}
        with mock.patch.object(daemon_mod, "collect_context", return_value=fake) as ctx:
            res = self.mcp({"cmd": "context", "screenshot": "/tmp/x.png"})
        self.assertTrue(ctx.call_args.kwargs["grid_local"])
        self.assertEqual(res["active_window"]["x"], 0)
        self.mcp({"cmd": "click", "x": 5, "y": 5})
        self.assertEqual(self.clicked(), (105, 55))

    def test_cli_and_window_relative_stay_as_they_were(self):
        self.mcp({"cmd": "screenshot", "region": "100,50,200,100"})
        self.d.handle_command({"cmd": "click", "x": 10, "y": 20})
        self.assertEqual(self.clicked(), (10, 20))
        self.d.kwin.resolve_window_point.return_value = (111, 222, None)
        self.mcp({"cmd": "click", "x": 10, "y": 20, "window": "kate"})
        self.assertEqual(self.d.kwin.resolve_window_point.call_args.args[:2], (10, 20))

    def test_zoom_magnifies_without_moving_the_space(self):
        self.mcp({"cmd": "screenshot", "region": "100,50,200,100"})
        res = self.mcp({"cmd": "zoom", "region": "0,0,100,50"})
        self.assertEqual(self.shot.call_args.kwargs["region"], (100, 50, 100, 50))
        self.assertEqual(self.shot.call_args.kwargs["scale_out"], 4.0)
        self.assertTrue(res["image"])
        self.mcp({"cmd": "click", "x": 10, "y": 20})
        self.assertEqual(self.clicked(), (110, 70))

    def test_memory_hints_are_localized(self):
        self.mcp({"cmd": "screenshot", "region": "100,50,200,100"})
        self.assertEqual(self.mcp({"cmd": "localize", "obj": [{"x": 150, "y": 60}]})["obj"], [{"x": 50, "y": 10}])


class TestGridAndMcp(unittest.TestCase):
    def test_local_grid_is_labelled_in_image_pixels(self):
        img = Image.new("RGB", (200, 100))
        with mock.patch.object(kwin_bridge, "capture_screen_image", return_value=img), \
             mock.patch.object(kwin_bridge, "draw_coordinate_grid", return_value=img) as grid:
            kwin_bridge.capture_screenshot(Path("/tmp/bluecursor-test.png"), grid=True,
                                           region=(100, 50, 200, 100), grid_local=True)
        self.assertEqual(grid.call_args.kwargs, {})

    def test_mcp_declares_its_space_and_offers_zoom(self):
        client = mock.Mock()
        client.request.return_value = {"ok": True}
        mcp_server._call_tool(client, "bluecursor_click", {"x": 1, "y": 2})
        body = client.request.call_args.args[0]
        self.assertEqual(body["space"], "screenshot")
        self.assertIsInstance(body["client_id"], int)
        self.assertIn("bluecursor_zoom", [t["name"] for t in mcp_server.TOOLS])


if __name__ == "__main__":
    unittest.main()
