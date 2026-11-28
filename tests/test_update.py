"""`delilah update` (ops.update) against a throwaway git repo and its own
fake upstream: refusing local changes, --check, a good update, failing
tests, bad health after the restart (rolled back), requirements, units.
systemd and the journal are faked; nothing of the real install is touched.

    .venv/bin/python tests/test_update.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import io
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import ops

ENV = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
       "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
       "GIT_CONFIG_NOSYSTEM": "1"}
PASS = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n"
FAIL = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.fail('broken')\n"
UNIT = "[Service]\nExecStart=@DELILAH_HOME@/delilah.py run\n"


def sh(cwd, *cmd):
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True)


class FakeSystemd:
    """Stands in for systemctl: every unit loaded and active; notes restarts."""

    def __init__(self, units=("delilah.service",)):
        self.units, self.calls = set(units), []

    def systemctl(self, *args, timeout=120):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    def state(self, unit="delilah.service"):
        return "active" if unit in self.units else "inactive"

    def exists(self, unit):
        return unit in self.units

    def restarts(self):
        return [a[1] for a in self.calls if a[0] == "restart"]


class UpdateTest(unittest.TestCase):
    def setUp(self):
        for k, v in ENV.items():
            os.environ[k] = v
        self.tmp = tempfile.mkdtemp(dir=os.environ["HOME"])
        self.up = os.path.join(self.tmp, "up.git")
        self.dev = os.path.join(self.tmp, "dev")          # where "upstream" work is done
        self.repo = os.path.join(self.tmp, "install")     # her install
        sh(self.tmp, "git", "init", "-q", "--bare", "-b", "main", self.up)
        sh(self.tmp, "git", "clone", "-q", self.up, self.dev)
        self.write("tests/test_ok.py", PASS)
        self.write("requirements.txt", "numpy\n")
        self.write("systemd/delilah.service", UNIT)
        self.commit("first")
        sh(self.tmp, "git", "clone", "-q", self.up, self.repo)
        self.old = self.head()
        self.sd = FakeSystemd()
        self.journal = ""
        patches = [mock.patch.object(ops, "systemctl", self.sd.systemctl),
                   mock.patch.object(ops, "unit_state", self.sd.state),
                   mock.patch.object(ops, "unit_exists", self.sd.exists),
                   mock.patch.object(ops, "journal_cursor", lambda unit="": ""),
                   mock.patch.object(ops, "journal_after", lambda c, unit="": self.journal),
                   mock.patch.object(ops, "web_answers", lambda timeout=4: (True, "")),
                   mock.patch.object(ops, "SETTLE", 0),
                   mock.patch.object(ops.time, "sleep", lambda s: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write(self, name, text, where=None):
        path = os.path.join(where or self.dev, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def commit(self, msg):
        sh(self.dev, "git", "add", "-A")
        sh(self.dev, "git", "commit", "-q", "-m", msg)
        sh(self.dev, "git", "push", "-q", "origin", "main")

    def head(self, repo=None):
        return subprocess.run(["git", "-C", repo or self.repo, "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()

    def run_update(self, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = ops.update(list(args), repo=self.repo)
        return code, out.getvalue()

    def test_up_to_date(self):
        code, out = self.run_update("--yes")
        self.assertEqual(code, 0)
        self.assertIn("Up to date with origin/main", out)
        self.assertEqual(self.sd.restarts(), [])

    def test_check_only_reports(self):
        self.write("NEWS", "x")
        self.commit("a new thing")
        code, out = self.run_update("--check")
        self.assertEqual(code, 0)
        self.assertIn("1 new on origin/main", out)
        self.assertIn("a new thing", out)
        self.assertEqual(self.head(), self.old)
        ok, line = ops.update_line(self.repo)
        self.assertFalse(ok)
        self.assertIn("1 new on origin/main", line)

    def test_refuses_local_changes(self):
        self.write("NEWS", "x")
        self.commit("a new thing")
        self.write("requirements.txt", "numpy\nmine\n", where=self.repo)
        code, out = self.run_update("--yes")
        self.assertEqual(code, 1)
        self.assertIn("local changes", out)
        self.assertIn("requirements.txt", out)
        self.assertEqual(self.head(), self.old)

    def test_refuses_root(self):
        with mock.patch.object(ops.os, "geteuid", lambda: 0):
            code, out = self.run_update("--yes")
        self.assertEqual(code, 1)
        self.assertIn("root", out)

    def test_no_terminal_needs_yes(self):
        self.write("NEWS", "x")
        self.commit("a new thing")
        with mock.patch.object(ops.sys.stdin, "isatty", lambda: False):
            code, out = self.run_update()
        self.assertEqual(code, 1)
        self.assertIn("--yes", out)
        self.assertEqual(self.head(), self.old)

    def test_good_update_restarts(self):
        self.write("NEWS", "x")
        self.commit("a new thing")
        code, out = self.run_update("--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.head(), self.head(self.dev))
        self.assertEqual(self.sd.restarts(), ["delilah.service"])
        self.assertIn("Updated %s -> " % self.old[:7], out)

    def test_hud_restarted_echo_cancel_only_when_its_unit_changed(self):
        self.sd.units |= {"delilah-hud.service", ops.EC_UNIT}
        self.write("NEWS", "x")
        self.commit("a new thing")
        self.run_update("--yes")
        self.assertEqual(self.sd.restarts(), ["delilah.service", "delilah-hud.service"])
        self.sd.calls.clear()
        self.write("systemd/" + ops.EC_UNIT, "[Service]\n")
        self.commit("echo cancel changed")
        self.run_update("--yes")
        self.assertEqual(self.sd.restarts(), [ops.EC_UNIT, "delilah.service", "delilah-hud.service"])

    def test_failing_tests_roll_back(self):
        self.write("tests/test_ok.py", FAIL)
        self.commit("breaks a test")
        code, out = self.run_update("--yes")
        self.assertEqual(code, 1)
        self.assertIn("the tests failed", out)
        self.assertIn("rolling back to %s" % self.old[:7], out)
        self.assertEqual(self.head(), self.old)
        self.assertEqual(self.sd.restarts(), [])

    def test_bad_health_rolls_back_and_restarts(self):
        self.write("NEWS", "x")
        self.commit("crashes at start")
        self.journal = "loading...\nTraceback (most recent call last):\n  boom\n"
        code, out = self.run_update("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.head(), self.old)
        self.assertEqual(self.sd.restarts(), ["delilah.service", "delilah.service"])
        self.assertIn("a Traceback in her log", out)
        self.assertIn("isn't healthy on it either", out)     # the fake log keeps its Traceback

    def test_requirements_installed_and_put_back(self):
        self.write("requirements.txt", "numpy\nrequests\n")
        self.commit("a new package")
        calls = []
        with mock.patch.object(ops, "install_requirements",
                               lambda repo, files: calls.append(files) or (True, "")):
            code, out = self.run_update("--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(calls, [["requirements.txt"]])
        # a failed install: back to the old commit, the old packages again
        self.write("requirements.txt", "numpy\nrequests\nbroken\n")
        self.commit("a broken package")
        before, calls[:] = self.head(), []
        with mock.patch.object(ops, "install_requirements",
                               lambda repo, files: calls.append(files) or (len(calls) > 1, "nope")):
            code, out = self.run_update("--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.head(), before)
        self.assertEqual(calls, [["requirements.txt"], ["requirements.txt"]])

    def test_changed_unit_rendered_again_and_put_back(self):
        os.makedirs(ops.unit_dir(), exist_ok=True)
        installed = os.path.join(ops.unit_dir(), "delilah.service")
        with open(installed, "w") as f:
            f.write("old\n")
        self.write("systemd/delilah.service", UNIT + "Nice=5\n")
        self.commit("unit changed")
        code, out = self.run_update("--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(open(installed).read(),
                         "[Service]\nExecStart=%s/delilah.py run\nNice=5\n" % self.repo)
        self.assertIn(("daemon-reload",), self.sd.calls)
        # rolled back: the installed unit is what it was
        with open(installed, "w") as f:
            f.write("old\n")
        self.write("systemd/delilah.service", UNIT + "Nice=6\n")
        self.commit("unit changed again")
        self.journal = "Traceback"
        self.run_update("--yes")
        self.assertEqual(open(installed).read(), "old\n")
        os.remove(installed)


class HealthTest(unittest.TestCase):
    def test_healthy_needs_active_and_web(self):
        states = iter(["activating", "active", "active", "active"])
        web = iter([(True, "")])
        with mock.patch.object(ops, "unit_state", lambda unit="": next(states)), \
                mock.patch.object(ops, "web_answers", lambda timeout=4: next(web)), \
                mock.patch.object(ops, "journal_after", lambda c, unit="": "ok"), \
                mock.patch.object(ops, "SETTLE", 0), \
                mock.patch.object(ops.time, "sleep", lambda s: None):
            ok, detail = ops.healthy("")
        self.assertTrue(ok, detail)

    def test_failed_unit_is_unhealthy(self):
        with mock.patch.object(ops, "unit_state", lambda unit="": "failed"), \
                mock.patch.object(ops, "journal_after", lambda c, unit="": ""):
            self.assertEqual(ops.healthy(""), (False, "delilah.service failed"))

    def test_gives_up_after_the_wait(self):
        clock = iter(range(0, 1000, 10))
        with mock.patch.object(ops, "unit_state", lambda unit="": "active"), \
                mock.patch.object(ops, "web_answers", lambda timeout=4: (False, "")), \
                mock.patch.object(ops, "journal_after", lambda c, unit="": ""), \
                mock.patch.object(ops.time, "monotonic", lambda: next(clock)), \
                mock.patch.object(ops.time, "sleep", lambda s: None):
            ok, detail = ops.healthy("", wait=90)
        self.assertFalse(ok)
        self.assertIn("within 90 s", detail)


if __name__ == "__main__":
    unittest.main()
