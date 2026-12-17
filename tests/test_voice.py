"""Hold a key, say what to do, and an agent does it: no mic, model or account needed here."""

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import FakeLock, make_daemon

from bluecursor import daemon as daemon_mod
from bluecursor import voice as voice_mod


class FakeRecorder:
    def __init__(self):
        self.on = False
        self.path = None
        self.problem = None
        self.sound = threading.Event()
        self.sound.set()

    def missing(self):
        return self.problem

    def hears(self):
        return self.sound.is_set()

    def start(self):
        self.on = True
        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
        handle.close()
        self.path = Path(handle.name)

    def stop(self):
        self.on = False
        return self.path


class FakeTranscriber:
    def __init__(self, text="firefox aç"):
        self.text, self.problem = text, None

    def missing(self):
        return self.problem

    def __call__(self, path):
        return self.text


class FakeAgent:
    profile = "claude"

    def __init__(self):
        self.ran: list[tuple[str, str | None]] = []
        self.killed = 0
        self.problem = None
        self.hold = None  # an Event to keep the run going

    def missing(self):
        return self.problem

    def run(self, text, resume, on_status, cancelled):
        self.ran.append((text, resume))
        on_status("Firefox açılıyor…")
        if self.hold:
            self.hold.wait(5)
        return {"ok": True, "text": "Açıldı.", "session_id": "abc"}

    def kill(self):
        self.killed += 1
        if self.hold:
            self.hold.set()


class FakeUi:
    def __init__(self):
        self.shown: list[str] = []
        self.closed = 0
        self.esc_heard = True
        self.visible = True

    def open(self):
        if not self.esc_heard:
            return "esc"
        return None if self.visible else "screen"

    def show(self, text):
        self.shown.append(text)

    def close(self):
        self.closed += 1


def make_voice(**parts):
    recorder, transcriber, agent, ui = FakeRecorder(), FakeTranscriber(), FakeAgent(), FakeUi()
    now = [1000.0]
    v = voice_mod.Voice(
        recorder, transcriber, agent, ui, clock=lambda: now[0], confirm_s=0.0, linger_s=0.0, **{"tap_s": 0.0, **parts},
    )
    return v, recorder, transcriber, agent, ui, now


class TestKeyAndMicrophone(unittest.TestCase):
    def wait_for(self, check):
        for _ in range(200):
            if check():
                return True
            time.sleep(0.01)
        return False

    def test_a_tap_keeps_listening_until_the_key_is_pressed_again(self):
        v, recorder, _, agent, ui, now = make_voice(tap_s=0.7)
        v.start()
        now[0] += 0.2
        v.stop()
        self.assertTrue(recorder.on)
        self.assertEqual(ui.shown[-1], voice_mod.t("voice_listening_tap"))
        now[0] += 3
        v.start()
        v.stop()
        v.join(5)
        self.assertFalse(recorder.on)
        self.assertEqual(len(agent.ran), 1)

    def test_a_held_key_stops_on_release(self):
        v, recorder, _, agent, _, now = make_voice(tap_s=0.7)
        v.start()
        now[0] += 2
        v.stop()
        v.join(5)
        self.assertEqual((recorder.on, len(agent.ran)), (False, 1))

    def test_listening_is_only_said_once_the_microphone_delivers(self):
        v, recorder, _, _, ui, _ = make_voice()
        recorder.sound.clear()
        v.start()
        self.assertEqual(ui.shown, [voice_mod.t("voice_opening_mic")])
        recorder.sound.set()
        self.assertTrue(self.wait_for(lambda: ui.shown[-1] == voice_mod.t("voice_listening")))
        v.cancel()

    def test_silence_from_an_opening_headset_is_not_sound(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = voice_mod.Recorder(Path(tmp))
            r._path = Path(tmp) / "x.wav"
            header = b"RIFF\0\0\0\0WAVEfmt " + b"\x10\0\0\0" + b"\x01\0" * 8 + b"data\0\0\0\0"
            r._path.write_bytes(header + bytes(6400))
            self.assertFalse(r.hears())
            r._path.write_bytes(header + bytes(6400) + b"\x05\x00" * 100)
            self.assertTrue(r.hears())


def clip(level: int, seconds: float = 2.0) -> bytes:
    """A recording as pw-record writes it, every sample at `level`."""
    header = b"RIFF\0\0\0\0WAVEfmt " + b"\x10\0\0\0" + b"\x01\0" * 8 + b"data\0\0\0\0"
    return header + level.to_bytes(2, "little", signed=True) * int(16000 * seconds)


class ClipRecorder(FakeRecorder):
    def __init__(self, data: bytes):
        super().__init__()
        self.data = data

    def start(self):
        super().start()
        self.path.write_bytes(self.data)


class TestSilentMicrophone(unittest.TestCase):
    def test_a_silent_recording_is_never_turned_into_a_command(self):
        for level in (0, 5, -5):  # a transcriber makes words up out of these
            recorder = ClipRecorder(clip(level))
            v, _, _, agent, ui, _ = make_voice()
            v.recorder = recorder
            say(v)
            self.assertEqual(agent.ran, [], level)
            self.assertIn(voice_mod.t("voice_mic_silent"), ui.shown, level)
            self.assertFalse(recorder.path.exists())

    def test_a_recording_with_sound_is_run(self):
        for level in (3000, -3000):
            v, _, _, agent, _, _ = make_voice()
            v.recorder = ClipRecorder(clip(level))
            say(v)
            self.assertEqual(len(agent.ran), 1, level)

    def test_listening_is_not_claimed_while_the_microphone_stays_silent(self):
        v, recorder, _, _, ui, _ = make_voice()
        recorder.sound.clear()
        with mock.patch.object(voice_mod, "MIC_WAIT_S", 0.1):
            v.start()
            time.sleep(0.5)
            self.assertEqual(ui.shown[-1], voice_mod.t("voice_mic_waiting"))
            self.assertNotIn(voice_mod.t("voice_listening"), ui.shown)
            recorder.sound.set()  # the headset was only slow
            time.sleep(0.3)
            self.assertEqual(ui.shown[-1], voice_mod.t("voice_listening"))
        v.cancel()

    def test_a_tap_on_a_silent_microphone_does_not_claim_to_listen(self):
        v, recorder, _, _, ui, now = make_voice(tap_s=0.7)
        recorder.sound.clear()
        v.start()
        now[0] += 0.2
        v.stop()
        self.assertNotIn(voice_mod.t("voice_listening_tap"), ui.shown)
        v.cancel()


def say(v):
    v.start()
    v.stop()
    v.join(5)


class TestVoice(unittest.TestCase):
    def test_what_was_heard_is_shown_and_then_run(self):
        v, recorder, _, agent, ui, _ = make_voice()
        say(v)
        self.assertEqual(agent.ran, [("firefox aç", None)])
        heard = next(i for i, s in enumerate(ui.shown) if "firefox aç" in s)
        self.assertLess(heard, next(i for i, s in enumerate(ui.shown) if "açılıyor" in s))
        self.assertIn("Açıldı.", ui.shown[-1])
        self.assertEqual(ui.closed, 1)
        self.assertFalse(recorder.path.exists())  # the audio is not kept
        self.assertFalse(v.busy)

    def test_cancel_during_the_confirm_time_runs_nothing(self):
        v, _, _, agent, ui, _ = make_voice()
        v.confirm_s = 5.0
        v.start()
        v.stop()
        v.cancel()
        v.join(5)
        self.assertEqual(agent.ran, [])
        self.assertFalse(v.busy)

    def test_cancel_stops_a_running_agent(self):
        v, _, _, agent, ui, _ = make_voice()
        agent.hold = threading.Event()
        v.start()
        v.stop()
        for _ in range(500):
            if agent.ran:
                break
            threading.Event().wait(0.01)
        v.cancel()
        v.join(5)
        self.assertEqual(agent.killed, 1)
        self.assertNotIn("Açıldı.", " ".join(ui.shown))

    def test_cancel_while_listening_drops_the_recording(self):
        v, recorder, _, agent, _, _ = make_voice()
        v.start()
        v.cancel()
        v.stop()  # the key comes up afterwards
        v.join(5)
        self.assertEqual((recorder.on, agent.ran), (False, []))
        self.assertFalse(recorder.path.exists())

    def test_a_follow_up_continues_the_session_for_ten_minutes(self):
        v, _, _, agent, _, now = make_voice()
        say(v)
        now[0] += 60
        say(v)
        now[0] += voice_mod.RESUME_SEC + 1
        say(v)
        self.assertEqual([r for _, r in agent.ran], [None, "abc", None])

    def test_a_key_release_that_never_comes_does_not_leave_the_mic_on(self):
        v, recorder, _, agent, _, _ = make_voice()
        v.max_listen_s = 0.05
        v.start()
        for _ in range(500):
            if agent.ran:
                break
            threading.Event().wait(0.01)
        v.join(5)
        self.assertEqual((recorder.on, len(agent.ran)), (False, 1))

    def test_shutting_down_stops_the_agent_without_touching_the_screen(self):
        v, _, _, agent, ui, _ = make_voice()
        agent.hold = threading.Event()
        v.start()
        v.stop()
        for _ in range(500):
            if agent.ran:
                break
            threading.Event().wait(0.01)
        closed = ui.closed
        v.shutdown()
        self.assertEqual((agent.killed, ui.closed), (1, closed))
        v.join(5)

    def test_another_agent_gets_its_own_session(self):
        v, _, _, claude, _, _ = make_voice()
        say(v)
        agy = FakeAgent()
        v.start(agy)
        v.stop()
        v.join(5)
        self.assertEqual(agy.ran, [("firefox aç", None)])
        self.assertEqual(len(claude.ran), 1)

    def test_silence_runs_nothing(self):
        v, _, transcriber, agent, ui, _ = make_voice()
        transcriber.text = ""
        say(v)
        self.assertEqual(agent.ran, [])
        self.assertTrue(ui.shown)

    def test_nothing_is_recorded_without_the_tools_the_sign_or_esc(self):
        for break_it in ("recorder", "transcriber", "agent", "esc", "screen"):
            v, recorder, transcriber, agent, ui, _ = make_voice()
            if break_it == "esc":
                ui.esc_heard = False
            elif break_it == "screen":
                ui.visible = False
            else:
                {"recorder": recorder, "transcriber": transcriber, "agent": agent}[break_it].problem = "x"
            res = v.start()
            v.join(5)
            self.assertFalse(res["ok"], break_it)
            self.assertFalse(recorder.on, break_it)
            self.assertEqual(agent.ran, [], break_it)
            self.assertFalse(v.busy, break_it)


class TestTranscriber(unittest.TestCase):
    def test_noise_markers_are_not_speech(self):
        for heard, meant in (("[BLANK_AUDIO]\n", ""), (" (müzik) Firefox aç.\n", "Firefox aç."), ("\n a\n b \n", "a b")):
            self.assertEqual(voice_mod.clean_transcript(heard), meant)


class TestAgyTranscriber(unittest.TestCase):
    def hear(self, stdout="Firefox aç.", size=64000, fail_with_model=False):
        calls = []

        def run(args, **kw):
            calls.append((args, kw, sorted(p.name for p in Path(kw["cwd"]).iterdir())))
            if fail_with_model and "--model" in args:
                raise voice_mod.subprocess.CalledProcessError(1, args)
            return mock.Mock(stdout=stdout)

        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "voice-x.wav"
            clip.write_bytes(b"0" * size)
            with mock.patch.object(voice_mod.subprocess, "run", run):
                text = voice_mod.AgyTranscriber(executable="/bin/agy")(clip)
        return text, calls

    def test_agy_hears_the_clip_alone_and_cannot_act_on_it(self):
        text, [(args, kw, files)] = self.hear()
        self.assertEqual((text, files), ("Firefox aç.", ["clip.wav"]))
        self.assertEqual(args[args.index("--mode") + 1], "plan")
        self.assertIn("--sandbox", args)
        self.assertNotIn("--dangerously-skip-permissions", args)

    def test_a_model_that_is_gone_is_not_the_end(self):
        text, calls = self.hear(fail_with_model=True)
        self.assertEqual((text, len(calls)), ("Firefox aç.", 2))

    def test_silence_and_a_tap_on_the_key_are_nothing(self):
        self.assertEqual(self.hear(stdout="NO_AUDIO\n")[0], "")
        self.assertEqual(self.hear(size=1000), ("", []))


def agy_step(kind, state="DONE", **more):
    return {"event": "step_update", "step_update": {"step_type": kind, "state": state, **more}}


class TestAgyAgent(unittest.TestCase):
    def run_with(self, events, resume=None):
        seen, statuses = {}, []

        class Proc:
            pid = 1

            def __init__(self, args, **kw):
                seen.update(args=args, kw=kw)
                self.stdin = None
                self.stdout = io.StringIO("".join(json.dumps(e) + "\n" for e in events))

            def wait(self, timeout=None):
                return 0

            def poll(self):
                return 0

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(voice_mod.subprocess, "Popen", Proc):
            agent = voice_mod.AgyAgent(Path(tmp), executable="/bin/agy")
            res = agent.run("Firefox aç", resume, statuses.append, threading.Event())
        return res, seen, statuses

    def test_a_quick_model_does_the_errand(self):
        _, seen, _ = self.run_with([{"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}])
        args = seen["args"]
        self.assertEqual(args[args.index("--model") + 1], voice_mod.AGY_MODEL)

    def test_a_model_that_is_gone_is_left_out(self):
        calls = []

        class Proc:
            pid = 1

            def __init__(self, args, **kw):
                calls.append(args)
                self.stdin = None
                status = "ERROR" if "--model" in args else "SUCCESS"  # what agy does with an unknown model
                self.stdout = io.StringIO(
                    json.dumps({"event": "result", "result": {"status": status, "response": "ok"}}) + "\n")

            def wait(self, timeout=None):
                return 0

            def poll(self):
                return 0

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(voice_mod.subprocess, "Popen", Proc):
            res = voice_mod.AgyAgent(Path(tmp), executable="/bin/agy").run("x", None, lambda s: None, threading.Event())
        self.assertEqual((res["ok"], res["text"], len(calls)), (True, "ok", 2))

    def test_only_bluecursor_may_leave_the_sandbox(self):
        _, seen, _ = self.run_with([], resume="abc")
        args = seen["args"]
        self.assertEqual(
            json.loads(args[args.index("--settings") + 1]), {"permissions": {"allow": ["command(bluecursor)"]}})
        self.assertNotIn("--dangerously-skip-permissions", args)
        self.assertEqual(args[args.index("--conversation") + 1], "abc")
        prompt = args[args.index("-p") + 1]
        self.assertTrue(prompt.startswith(voice_mod.t("voice_prefix", text="Firefox aç")), prompt)
        self.assertTrue(seen["kw"]["start_new_session"])

    def test_events_become_statuses_and_a_result(self):
        command = lambda line: agy_step("tool", "ACTIVE", tool_name="run_command",
                                        tool_info={"parameters": {"CommandLine": line}})
        res, _, statuses = self.run_with([
            {"event": "init", "conversation_id": "c1"},
            command("bluecursor --profile antigravity launch firefox"),
            command("bluecursor --profile antigravity type 'secret words'"),
            agy_step("agent_response", "ACTIVE", step_index=3, text_delta="Buldum"),
            agy_step("agent_response", "DONE", step_index=3, text_delta=".\n"),
            {"event": "result", "result": {"status": "SUCCESS", "response": "Arıyorum.\nŞarkı çalıyor.\n"}},
        ])
        self.assertIn("firefox", statuses[0])
        self.assertNotIn("secret", " ".join(statuses))
        self.assertEqual(statuses[-1], "Buldum.")
        self.assertEqual(res, {"ok": True, "text": "Şarkı çalıyor.", "session_id": "c1"})


class TestClaudeAgent(unittest.TestCase):
    def test_a_cancel_that_came_while_starting_still_stops_it(self):
        cancelled = threading.Event()
        cancelled.set()
        with mock.patch.object(voice_mod.ClaudeAgent, "kill") as kill:
            self.run_with([], cancelled=cancelled)
        kill.assert_called()

    def run_with(self, lines, env=None, resume=None, cancelled=None):
        seen = {}
        statuses = []

        class Proc:
            pid = 1
            returncode = 0

            def __init__(self, args, **kw):
                seen.update(args=args, kw=kw)
                self.stdin = io.StringIO()
                self.stdin.close = lambda: seen.update(prompt=self.stdin.getvalue())
                self.stdout = io.StringIO("".join(json.dumps(e) + "\n" for e in lines))

            def wait(self, timeout=None):
                return 0

            def poll(self):
                return 0

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(voice_mod.subprocess, "Popen", Proc):
            agent = voice_mod.ClaudeAgent(Path(tmp), executable="/bin/claude", env=env or {})
            res = agent.run("--help me", resume, statuses.append, cancelled or threading.Event())
            seen["mcp"] = json.loads((Path(tmp) / "mcp.json").read_text())
        return res, seen, statuses

    def test_the_agent_gets_only_bluecursor_and_the_words_on_stdin(self):
        _, seen, _ = self.run_with([], resume="abc")
        args = seen["args"]
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertEqual(args[args.index("--allowedTools") + 1], "mcp__bluecursor")
        self.assertEqual(args[args.index("--setting-sources") + 1], "")
        self.assertEqual(args[args.index("--resume") + 1], "abc")
        for flag in ("-p", "--strict-mcp-config", "--disable-slash-commands"):
            self.assertIn(flag, args)
        self.assertEqual(seen["prompt"], voice_mod.t("voice_prefix", text="--help me"))
        self.assertFalse(any("--help me" in a for a in args))
        self.assertTrue(seen["kw"]["start_new_session"])  # so Esc can take its children too
        self.assertEqual(list(seen["mcp"]["mcpServers"]), ["bluecursor"])

    def test_a_surrounding_claude_session_is_not_passed_on(self):
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "ANTHROPIC_BASE_URL": "u",
               "CLAUDE_CONFIG_DIR": "c", "HOME": "h"}
        _, seen, _ = self.run_with([], env=env)
        self.assertEqual(set(seen["kw"]["env"]), {"CLAUDE_CONFIG_DIR", "HOME"})
        _, seen, _ = self.run_with([], env={"ANTHROPIC_BASE_URL": "mine", "HOME": "h"})
        self.assertIn("ANTHROPIC_BASE_URL", seen["kw"]["env"])

    def test_events_become_short_statuses_and_a_result(self):
        tool = lambda name, **i: {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": f"mcp__bluecursor__bluecursor_{name}", "input": i}]}}
        res, _, statuses = self.run_with([
            {"type": "system", "subtype": "init", "session_id": "s1"},
            tool("launch", app="firefox"),
            tool("type", text="secret words"),
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Buldum.\nAyrıntı"}]}},
            {"type": "result", "result": "Şarkı çalıyor.", "session_id": "s1", "is_error": False},
        ])
        self.assertIn("firefox", statuses[0])
        self.assertNotIn("secret", " ".join(statuses))
        self.assertEqual(statuses[-1], "Buldum.")
        self.assertEqual(res, {"ok": True, "text": "Şarkı çalıyor.", "session_id": "s1"})

    def test_no_result_is_a_failure(self):
        res, _, _ = self.run_with([])
        self.assertFalse(res["ok"])


class TestDaemonVoice(unittest.TestCase):
    def setUp(self):
        self.d, self.lock = make_daemon()
        self.d._voice_watch = self.watch = FakeLock()
        self.watch.grabs = False
        v = self.d._voice
        v.recorder, v.transcriber = FakeRecorder(), FakeTranscriber()
        self.claude, self.agy = FakeAgent(), FakeAgent()
        self.agy.profile = "antigravity"
        self.d._voice_agents = {"claude": self.claude, "agy": self.agy}
        v.confirm_s = v.linger_s = v.tap_s = 0.0

    def send(self, cmd):
        return self.d.handle_command({"cmd": cmd})

    def test_the_key_listens_for_esc_and_shows_the_sign_while_recording(self):
        self.assertTrue(self.send("voice_start")["ok"])
        self.assertTrue(self.watch.held)
        self.assertTrue(self.d.overlay.state.active)
        self.d.overlay.set_voice_hint.assert_called()
        self.assertIsNone(self.d._lease.holder())  # the agent takes it itself
        self.send("voice_stop")
        self.d._voice.join(5)
        self.assertEqual(self.claude.ran, [("firefox aç", None)])
        self.assertFalse(self.watch.held)
        self.assertFalse(self.d.overlay.state.active)

    def test_esc_ends_the_voice_session(self):
        self.send("voice_start")
        self.d._on_lock_released("esc")
        self.d._voice.join(5)
        self.assertFalse(self.d._voice.busy)
        self.assertEqual(self.claude.ran, [])

    def test_a_new_command_is_not_blocked_by_an_earlier_esc(self):
        self.d._on_lock_released("esc")
        self.assertTrue(self.send("voice_start")["ok"])
        self.assertTrue(self.d.handle_command({"cmd": "key", "combo": "a", "profile": "claude"})["ok"])
        self.d._voice.cancel()

    def test_the_key_can_name_the_agent(self):
        self.d.handle_command({"cmd": "voice_start", "agent": "agy"})
        self.send("voice_stop")
        self.d._voice.join(5)
        self.assertEqual((len(self.agy.ran), self.claude.ran), (1, []))
        self.assertFalse(self.d.handle_command({"cmd": "voice_start", "agent": "yok"})["ok"])

    def test_listening_is_not_idle(self):
        self.send("voice_start")
        self.d.now[0] += daemon_mod.SESSION_IDLE_SEC + 1
        self.d._tick_lock()
        self.assertTrue(self.d.overlay.state.active)
        self.d._voice.cancel()


if __name__ == "__main__":
    unittest.main()
