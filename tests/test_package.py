"""What the npm package promises: one version, Linux, working commands, a helper build."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bluecursor import __version__
from bluecursor.input_driver import InputDriver


def manifest():
    return json.loads((ROOT / "package.json").read_text(encoding="utf-8"))


class TestPackage(unittest.TestCase):
    def test_one_version_everywhere(self):
        out = subprocess.run(
            [str(ROOT / "bin" / "bluecursor-mcp"), "--profile", "claude"],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n",
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout
        served = json.loads(out.splitlines()[0])["result"]["serverInfo"]["version"]
        self.assertEqual({manifest()["version"], __version__, served}, {"1.0.0"})

    def test_linux_only_and_every_command_is_executable(self):
        pkg = manifest()
        self.assertEqual(pkg["os"], ["linux"])
        self.assertIn("bluecursor-setup", pkg["bin"])
        for path in pkg["bin"].values():
            self.assertTrue(os.access(ROOT / path, os.X_OK), path)
            self.assertIn(path, pkg["files"])

    def test_setup_builds_both_helpers_and_reports_failures(self):
        def run(make):
            return subprocess.run([str(ROOT / "bin" / "bluecursor-setup")], env={**os.environ, "MAKE": make},
                                  capture_output=True, text=True, timeout=30)

        ok = run("true")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        failed = run("false")
        self.assertEqual(failed.returncode, 1)
        for text in ("bluecursor-wl", "bluecursor-ei", "README"):
            self.assertIn(text, failed.stderr)

    def test_missing_helper_says_how_to_build_it(self):
        bridge = mock.Mock(backend_name="hyprland")
        bridge.get_desktop_geometry.return_value = (0, 0, 1366, 768)
        bridge.get_keyboard_layout.return_value = ("tr", "")
        driver = InputDriver(bridge)
        with mock.patch("bluecursor.input_driver.WL_HELPER_BIN", ROOT / "bin" / "nope"):
            with self.assertRaisesRegex(RuntimeError, "bluecursor-setup"):
                driver._start_helper_locked()


if __name__ == "__main__":
    unittest.main()
