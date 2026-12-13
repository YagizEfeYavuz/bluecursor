"""Thread-safe input injection driver backed by the persistent bluecursor-ei helper."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from typing import Any

from .config import BTN_LEFT, BUTTON_MAP, DEFAULT_CLICK_HOLD_MS, EI_HELPER_BIN, WL_HELPER_BIN


class InputDriver:
    """Manages the persistent input helper subprocess (EIS for KWin, Wayland virtual input for Hyprland)."""

    def __init__(self, kwin: Any) -> None:
        self._kwin = kwin
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self.screen_origin_x = 0
        self.screen_origin_y = 0
        self.screen_width = 1366
        self.screen_height = 768
        self.keyboard_layout = "unknown"

    def refresh_geometry(self) -> tuple[int, int, int, int]:
        """Refresh logical desktop bounding box from active backend if supported."""
        if hasattr(self._kwin, "get_desktop_geometry"):
            try:
                ox, oy, w, h = self._kwin.get_desktop_geometry()
                if w > 0 and h > 0:
                    changed = (
                        int(ox) != self.screen_origin_x
                        or int(oy) != self.screen_origin_y
                        or int(w) != self.screen_width
                        or int(h) != self.screen_height
                    )
                    self.screen_origin_x = int(ox)
                    self.screen_origin_y = int(oy)
                    self.screen_width = int(w)
                    self.screen_height = int(h)
                    # Restart Wayland virtual pointer helper when monitor layout changes
                    if changed and getattr(self._kwin, "backend_name", "kwin") == "hyprland":
                        with self._lock:
                            if self._proc is not None and self._proc.poll() is None:
                                self._start_helper_locked()
            except Exception:
                pass
        return (self.screen_origin_x, self.screen_origin_y, self.screen_width, self.screen_height)

    def ensure_connected(self) -> dict[str, Any]:
        """Ensure the EIS helper process is alive and ready."""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return {"ok": True, "w": self.screen_width, "h": self.screen_height}
            return self._start_helper_locked()

    def _start_helper_locked(self) -> dict[str, Any]:
        self._stop_helper_locked()
        backend = getattr(self._kwin, "backend_name", "kwin")
        helper = WL_HELPER_BIN if backend == "hyprland" else EI_HELPER_BIN
        if not helper.exists():
            raise RuntimeError(f"{helper.name} is not built; run: bluecursor-setup")
        if backend == "hyprland":
            ox, oy, w, h = self._kwin.get_desktop_geometry()
            self.screen_origin_x = int(ox)
            self.screen_origin_y = int(oy)
            layout, variant = self._kwin.get_keyboard_layout()
            cmd = [
                str(WL_HELPER_BIN),
                "--width",
                str(w),
                "--height",
                str(h),
                "--origin-x",
                str(ox),
                "--origin-y",
                str(oy),
            ]
            if layout:
                cmd.extend(["--layout", layout])
            if variant:
                cmd.extend(["--variant", variant])
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            helper_name = "bluecursor-wl"
        else:
            fd = self._kwin.connect_eis()
            try:
                proc = subprocess.Popen(
                    [str(EI_HELPER_BIN), "--fd", str(fd)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    pass_fds=(fd,),
                    text=True,
                    bufsize=1,
                )
            finally:
                os.close(fd)
            helper_name = "bluecursor-ei"

        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        if not ready_line:
            err = proc.stderr.read() if proc.stderr else ""
            proc.kill()
            raise RuntimeError(f"{helper_name} failed to initialize: {err}")

        info = json.loads(ready_line)
        if not info.get("ok"):
            proc.kill()
            raise RuntimeError(f"{helper_name} init error: {info}")

        self._proc = proc
        if info.get("w"):
            self.screen_width = int(info["w"])
        if info.get("h"):
            self.screen_height = int(info["h"])
        self.keyboard_layout = str(info.get("layout", "unknown"))
        return info

    def _stop_helper_locked(self) -> None:
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            try:
                if proc.poll() is None and proc.stdin:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
                    proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
        if hasattr(self._kwin, "disconnect_eis"):
            self._kwin.disconnect_eis()

    def _send_cmd(self, line: str) -> dict[str, Any]:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start_helper_locked()
            assert self._proc is not None
            assert self._proc.stdin is not None
            assert self._proc.stdout is not None
            try:
                self._proc.stdin.write(line + "\n")
                self._proc.stdin.flush()
                resp_line = self._proc.stdout.readline().strip()
                if not resp_line:
                    raise EOFError("empty response from bluecursor-ei")
                return json.loads(resp_line)
            except (BrokenPipeError, EOFError):
                # Auto-reconnect once if KWin restarted the EIS stream
                self._start_helper_locked()
                assert self._proc is not None and self._proc.stdin and self._proc.stdout
                self._proc.stdin.write(line + "\n")
                self._proc.stdin.flush()
                resp_line = self._proc.stdout.readline().strip()
                return json.loads(resp_line) if resp_line else {"ok": False, "error": "helper eof"}

    def move_abs(self, x: float, y: float) -> dict[str, Any]:
        return self._send_cmd(f"MOVE {x:.2f} {y:.2f}")

    def button(self, button_name: str, pressed: bool) -> dict[str, Any]:
        code = BUTTON_MAP.get(button_name, BTN_LEFT)
        return self._send_cmd(f"BUTTON {code} {1 if pressed else 0}")

    def click(
        self,
        x: float,
        y: float,
        button_name: str = "left",
        count: int = 1,
        hold_ms: int = DEFAULT_CLICK_HOLD_MS,
        restore_to: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        code = BUTTON_MAP.get(button_name, BTN_LEFT)
        restore_flag = 1 if restore_to is not None else 0
        rx, ry = restore_to if restore_to is not None else (0.0, 0.0)
        return self._send_cmd(
            f"CLICK {x:.2f} {y:.2f} {code} {int(count)} {int(hold_ms)} {restore_flag} {rx:.2f} {ry:.2f}"
        )

    def scroll(
        self,
        x: float,
        y: float,
        dx: int,
        dy: int,
        restore_to: tuple[float, float] | None = None,
    ) -> dict[str, Any]:
        restore_flag = 1 if restore_to is not None else 0
        rx, ry = restore_to if restore_to is not None else (0.0, 0.0)
        return self._send_cmd(
            f"SCROLL {x:.2f} {y:.2f} {int(dx)} {int(dy)} {restore_flag} {rx:.2f} {ry:.2f}"
        )

    def key_combo(self, combo: str) -> dict[str, Any]:
        return self._send_cmd(f"COMBO {combo.strip()}")

    def key_state(self, key: str, pressed: bool) -> dict[str, Any]:
        return self._send_cmd(f"KEYSTATE {key.strip()} {1 if pressed else 0}")

    def can_type(self, text: str) -> bool:
        if not text:
            return True
        res = self._send_cmd("CAN_TYPE " + text.encode("utf-8").hex())
        return bool(res.get("ok") and res.get("can_type"))

    def type_text(self, text: str, paste_mode: bool = False) -> dict[str, Any]:
        if not text:
            return {"ok": True, "typed": 0}
        if paste_mode:
            return self._paste_text(text)

        # Fast-path: check entire string in one IPC call before falling back to per-char split
        if self.can_type(text):
            chunks: list[tuple[bool, str]] = [(True, text)]
        else:
            chunks = []
            buf: list[str] = []
            buf_typeable: bool | None = None
            for ch in text:
                ok = self.can_type(ch)
                if buf_typeable is None or ok == buf_typeable:
                    buf.append(ch)
                    buf_typeable = ok
                else:
                    chunks.append((buf_typeable, "".join(buf)))
                    buf = [ch]
                    buf_typeable = ok
            if buf and buf_typeable is not None:
                chunks.append((buf_typeable, "".join(buf)))

        total_typed = 0
        for is_typeable, chunk in chunks:
            if is_typeable:
                # Send in safe segments up to 4000 bytes
                raw = chunk.encode("utf-8")
                for i in range(0, len(raw), 4000):
                    part = raw[i : i + 4000].hex()
                    res = self._send_cmd(f"TYPEHEX {part}")
                    if not res.get("ok"):
                        return res
                    total_typed += int(res.get("typed", 0))
            else:
                res = self._paste_text(chunk)
                if not res.get("ok"):
                    return res
                total_typed += len(chunk)
        return {"ok": True, "typed": total_typed}

    def _snapshot_text_clipboard(self) -> tuple[str, bytes] | None:
        """Read current Wayland text clipboard (mime, bytes) so paste can restore it."""
        try:
            types_proc = subprocess.run(
                ["wl-paste", "--list-types"],
                capture_output=True,
                text=True,
                timeout=0.4,
            )
            if types_proc.returncode != 0:
                return None
            mimes = [m.strip() for m in types_proc.stdout.splitlines() if m.strip()]
            text_mime = next(
                (m for m in mimes if m.lower().startswith("text/plain")),
                next((m for m in mimes if m.lower().startswith("text/") or "utf8" in m.lower()), None),
            )
            if not text_mime:
                return None
            data_proc = subprocess.run(
                ["wl-paste", "--no-newline", "--type", text_mime],
                capture_output=True,
                timeout=0.5,
            )
            if data_proc.returncode != 0 or len(data_proc.stdout) > 512 * 1024:
                return None
            return (text_mime, data_proc.stdout)
        except Exception:
            return None

    def _restore_clipboard(self, saved: tuple[str, bytes] | None) -> None:
        if saved is None:
            return
        mime, payload = saved
        try:
            subprocess.run(
                ["wl-copy", "--type", mime],
                input=payload,
                timeout=0.8,
                check=False,
            )
        except Exception:
            pass

    def _paste_text(self, text: str) -> dict[str, Any]:
        saved_clip = self._snapshot_text_clipboard()
        subprocess.run(["wl-copy", "--type", "text/plain;charset=utf-8"], input=text.encode("utf-8"), check=True)
        time.sleep(0.015)
        res = self.key_combo("ctrl+v")
        time.sleep(0.06 if saved_clip is not None else 0.02)
        self._restore_clipboard(saved_clip)
        return res

    def close(self) -> None:
        with self._lock:
            self._stop_helper_locked()
