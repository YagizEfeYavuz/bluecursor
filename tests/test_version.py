"""An upgraded client must not trust the daemon that was already running."""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_daemon

from bluecursor import __version__, mcp_server

EXPECTING = {"steps": [{"cmd": "key", "combo": "Return", "expect": {"change": True}}]}


def client(version):
    status = {"ok": True} if version is None else {"ok": True, "version": version}
    fake = mock.Mock()
    fake.request.side_effect = lambda body, timeout=0: dict(status) if body["cmd"] == "status" else {"ok": True}
    return fake


def sent(fake):
    return [c[0][0]["cmd"] for c in fake.request.call_args_list]


def reply(out):
    return json.loads(out["content"][0]["text"])


class TestVersionSkew(unittest.TestCase):
    def test_status_names_the_version_and_the_modes(self):
        d, lock = make_daemon()
        res = d.handle_command({"cmd": "status"})
        self.assertEqual((res["version"], res["locks_input"], res["asks_apps"]), (__version__, True, True))

    def test_old_daemon_is_not_trusted_with_expect(self):
        for version in (None, "1.0.2"):
            fake = client(version)
            out = mcp_server._call_tool(fake, "bluecursor_batch", EXPECTING)
            self.assertTrue(out["isError"], version)
            self.assertIn("bluecursor daemon restart", reply(out)["error"])
            self.assertNotIn("batch", sent(fake))

    def test_old_daemon_still_takes_plain_input_with_a_warning(self):
        fake = client(None)
        out = mcp_server._call_tool(fake, "bluecursor_click", {"x": 1, "y": 1})
        self.assertFalse(out["isError"])
        self.assertIn("bluecursor daemon restart", reply(out)["warning"])

    def test_current_daemon_is_asked_once(self):
        fake = client(__version__)
        for _ in range(2):
            out = mcp_server._call_tool(fake, "bluecursor_batch", EXPECTING)
            self.assertFalse(out["isError"])
            self.assertNotIn("warning", reply(out))
        self.assertEqual(sent(fake).count("status"), 1)


if __name__ == "__main__":
    unittest.main()
