"""The daily check (ops.selftest) with every part faked: what it writes, that
it notifies only on a failure, skips (private mode, no network), a brain
that hangs; the settings page's view of it; and the Waybar chip's states
(running, stopped, crashed, a failed check).

    .venv/bin/python tests/test_selftest.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import importlib.util
import io
import json
import os
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import ops
import settings

CHIP = os.path.join(_home.ROOT, "extras", "waybar", "delilah-chip.py")


def load_chip():
    spec = importlib.util.spec_from_file_location("delilah_chip", CHIP)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Fakes(unittest.TestCase):
    """Everything fine unless a test says otherwise."""

    def setUp(self):
        settings.load()
        self.saved = open(settings.FILE).read()
        self.notes = []
        self.state = "active"
        self.web = (True, "her web server answers on port 8379")
        self.reply = lambda conf, timeout: {"message": {"content": "ok"}}
        self.status = {"state": "idle"}
        here = os.path.join(os.environ["HOME"], "repo")
        for rel in ("kokoro/kokoro-v1.0.onnx", "kokoro/voices-v1.0.bin", "kws/m/tokens.txt"):
            os.makedirs(os.path.dirname(os.path.join(here, rel)), exist_ok=True)
            open(os.path.join(here, rel), "w").close()
        for p in (mock.patch.object(ops, "notify", lambda t, b="": self.notes.append(t)),
                  mock.patch.object(ops, "unit_state", lambda unit="": self.state),
                  mock.patch.object(ops, "never_started", lambda unit="": False),
                  mock.patch.object(ops, "web_answers", lambda timeout=4: self.web),
                  mock.patch.object(ops, "_ask_brain", lambda c, t: self.reply(c, t)),
                  mock.patch.object(ops, "load_voice", lambda: None),
                  mock.patch.object(ops, "load_wake", lambda: None),
                  mock.patch.object(ops, "HERE", here),
                  mock.patch.object(ops, "SELFTEST_WAIT", 0),
                  mock.patch.object(ops, "_online", lambda url, timeout=3: True)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        with open(settings.FILE, "w") as f:
            f.write(self.saved)
        settings._cache["mtime"] = None
        for path in (ops.selftest_file(), ops.status_file()):
            try:
                os.remove(path)
            except OSError:
                pass

    def run_selftest(self):
        with open(ops.status_file(), "w") as f:
            json.dump(self.status, f)
        out = io.StringIO()
        with redirect_stdout(out):
            code = ops.selftest([])
        with open(ops.selftest_file()) as f:
            return code, out.getvalue(), json.load(f)

    def check(self, result, name):
        return next(c for c in result["checks"] if c["name"] == name)


class SelftestTest(Fakes):
    def test_all_fine_is_quiet(self):
        code, out, result = self.run_selftest()
        self.assertEqual(code, 0, out)
        self.assertTrue(result["ok"])
        self.assertEqual([c["name"] for c in result["checks"]],
                         ["service", "mic", "brain", "wake", "voice", "disk"])
        self.assertEqual(self.notes, [])
        self.assertEqual(os.stat(ops.selftest_file()).st_mode & 0o777, 0o600)
        self.assertTrue(ops.selftest_line()[0])

    def test_silent_mic(self):
        self.status["deaf"] = True
        code, out, result = self.run_selftest()
        self.assertEqual(code, 1)
        self.assertFalse(result["ok"])
        self.assertFalse(self.check(result, "mic")["ok"])
        self.assertEqual(len(self.notes), 1)
        self.assertTrue(self.notes[0].startswith("Delilah's daily check: the mic is silent"),
                        self.notes[0])
        ok, line = ops.selftest_line()
        self.assertFalse(ok)
        self.assertIn("the mic is silent", line)

    def test_not_running(self):
        self.state = "inactive"
        code, out, result = self.run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("isn't running", self.check(result, "service")["detail"])
        self.assertTrue(self.check(result, "mic")["skipped"])

    def test_running_but_web_server_silent(self):
        self.web = (False, "her web server doesn't answer on port 8379")
        code, out, result = self.run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("doesn't answer", self.check(result, "service")["detail"])

    def test_waits_while_she_starts(self):
        states = iter(["activating", "activating", "active"])
        with mock.patch.object(ops, "unit_state", lambda unit="": next(states, "active")), \
                mock.patch.object(ops, "SELFTEST_WAIT", 60), \
                mock.patch.object(ops.time, "sleep", lambda s: None):
            ok, detail = ops.check_service()
        self.assertTrue(ok, detail)

    def test_brain_error_and_hang(self):
        def boom(conf, timeout):
            raise ConnectionRefusedError("connection refused")
        self.reply = boom
        code, out, result = self.run_selftest()
        self.assertEqual(code, 1)
        self.assertIn("connection refused", self.check(result, "brain")["detail"])
        self.reply = lambda conf, timeout: time.sleep(2) or {}
        with mock.patch.object(ops, "BRAIN_WAIT", 0.2):
            ok, detail = ops.check_brain()
        self.assertFalse(ok)
        self.assertIn("didn't answer within", detail)

    def test_brain_skipped_without_network(self):
        settings.change(brain="openai")
        with mock.patch.object(ops, "_online", lambda url, timeout=3: False), \
                mock.patch.object(settings, "key", lambda conf: "sk-test"):
            ok, detail = ops.check_brain()
        self.assertIsNone(ok)
        self.assertIn("no network", detail)

    def test_private_mode_tests_only_a_local_brain(self):
        settings.change(brain="openai", private=True)
        asked = []
        self.reply = lambda conf, timeout: asked.append(conf["kind"]) or {"message": {}}
        ok, detail = ops.check_brain()
        self.assertTrue(ok)
        self.assertEqual(asked, ["ollama"])
        self.assertIn("private mode", detail)

    def test_models_missing_or_broken(self):
        os.remove(os.path.join(ops.HERE, "kokoro", "voices-v1.0.bin"))
        self.assertFalse(ops.check_voice()[0])
        open(os.path.join(ops.HERE, "kokoro", "voices-v1.0.bin"), "w").close()

        def bad():
            raise RuntimeError("bad model file")
        with mock.patch.object(ops, "load_wake", bad):
            ok, detail = ops.check_wake()
        self.assertFalse(ok)
        self.assertIn("bad model file", detail)

    def test_low_disk(self):
        with mock.patch.object(ops, "_free", lambda p: 100 * 1024 * 1024):
            ok, detail = ops.check_disk()
        self.assertFalse(ok)
        self.assertIn("nearly full", detail)

    def test_settings_page_sees_it(self):
        import webapi
        self.status["deaf"] = True
        self.run_selftest()
        got = webapi._selftest()
        self.assertFalse(got["ok"])
        self.assertEqual(got["failed"], ["the mic is silent (muted or unplugged?)"])
        self.assertTrue(got["when"])


class ChipTest(Fakes):
    def setUp(self):
        super().setUp()
        self.chip = load_chip()

    def write_selftest(self, ok, detail="the mic is silent"):
        os.makedirs(os.path.dirname(ops.selftest_file()), exist_ok=True)
        with open(ops.selftest_file(), "w") as f:
            json.dump({"at": "2026-11-28T09:00:00", "ok": ok,
                       "checks": [{"name": "mic", "ok": ok, "detail": detail}]}, f)

    def classes(self, out):
        return out["class"] if isinstance(out["class"], list) else out["class"].split()

    def test_running(self):
        out = self.chip.chip("active")
        self.assertNotIn("error", self.classes(out))
        self.assertIn("idle", self.classes(out))

    def test_stopped_is_off_not_error(self):
        for state in ("inactive", False, ""):
            out = self.chip.chip(state)
            self.assertEqual(self.classes(out), ["off"])
            self.assertIn("isn't running", out["tooltip"])

    def test_crashed_is_red(self):
        out = self.chip.chip("failed")
        self.assertEqual(self.classes(out), ["error", "failed"])
        self.assertIn("journalctl --user -u delilah", out["tooltip"])

    def test_failed_check_is_red_with_why(self):
        self.write_selftest(False)
        out = self.chip.chip("active")
        self.assertIn("error", self.classes(out))
        self.assertIn("Daily check failed: the mic is silent", out["tooltip"])
        out = self.chip.chip("inactive")
        self.assertEqual(self.classes(out), ["off", "error"])
        self.write_selftest(True, "the mic sends sound")
        self.assertNotIn("error", self.classes(self.chip.chip("active")))

    def test_button_hidden_unless_running(self):
        self.assertEqual(self.chip.button("failed")["class"], "hidden")


class UnitsTest(unittest.TestCase):
    def test_service_says_when_it_gives_up(self):
        unit = ops.render_unit(ops.HERE, "delilah.service")
        self.assertIn("OnFailure=delilah-failed@%n.service", unit)
        self.assertIn("StartLimitBurst=", unit)
        failed = ops.render_unit(ops.HERE, "delilah-failed@.service")
        self.assertIn('"Delilah stopped (crashed)" "see journalctl --user -u delilah"', failed)
        self.assertIn("OnCalendar=*-*-* 09:00:00", ops.render_unit(ops.HERE, "delilah-selftest.timer"))
        self.assertIn("ops.py selftest", ops.render_unit(ops.HERE, "delilah-selftest.service"))


if __name__ == "__main__":
    unittest.main()
