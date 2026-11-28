"""`delilah backup` / `delilah restore` (ops.py) in the throwaway HOME: what
goes in (and what doesn't: keys), mode 600, keeping the newest N, a
destination that isn't there (skipped, one notification a day), a share
that hangs, and a backup -> change -> restore round trip.

    .venv/bin/python tests/test_backup.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import ops
import settings

CONF = {"USER.md": "# me\n", "notes.json": "[]", "voiceprint.npz": "vp",
        "voiceprint.npz.bak-old": "old", "voices-others.npz": "others",
        "text-names.json": "{}", "openai.key": "sk-secret", "groq.key": "gk-secret",
        "web/devices.json": "[]", "web/key.pem": "PRIVATE", "web/cert.pem": "CERT",
        "skills/game-night.json": "{}", "live-usage.json": "{}", "echo-cancel.conf": "x"}
DATA = {"history/2026-11-01.jsonl": "{}\n", "timing.jsonl": "{}\n",
        "replay/phrase-01.wav": "RIFF", "ask/scratch.txt": "x"}


def put(base, files):
    for rel, text in files.items():
        path = os.path.join(base, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)


def names(path):
    with tarfile.open(path) as tar:
        return sorted(tar.getnames())


class BackupTest(unittest.TestCase):
    def setUp(self):
        settings.load()
        self.saved = open(settings.FILE).read()
        put(settings.DIR, CONF)
        put(ops.data_dir(), DATA)
        self.dest = tempfile.mkdtemp(dir=os.environ["HOME"])
        self.notes = []
        self.calls = []
        for p in (mock.patch.object(ops, "notify", lambda t, b="": self.notes.append((t, b))),
                  mock.patch.object(ops, "systemctl", self.systemctl),
                  mock.patch.object(ops, "unit_state", lambda unit="": "active")):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        with open(settings.FILE, "w") as f:
            f.write(self.saved)
        settings._cache["mtime"] = None
        for rel in CONF:
            try:
                os.remove(os.path.join(settings.DIR, rel))
            except OSError:
                pass
        shutil.rmtree(ops.data_dir(), ignore_errors=True)
        shutil.rmtree(self.dest, ignore_errors=True)

    def systemctl(self, *args, timeout=120):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    def run_ops(self, fn, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            code = fn(list(args))
        return code, out.getvalue()

    def archives(self):
        return sorted(n for n in os.listdir(self.dest) if ops.NAME.fullmatch(n))

    def test_what_goes_in(self):
        code, out = self.run_ops(ops.backup, "--to", self.dest)
        self.assertEqual(code, 0, out)
        [name] = self.archives()
        path = os.path.join(self.dest, name)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        got = names(path)
        for want in ("config/settings.json", "config/USER.md", "config/voiceprint.npz",
                     "config/voices-others.npz", "config/skills/game-night.json",
                     "config/web/devices.json", "config/text-names.json",
                     "data/history/2026-11-01.jsonl", "data/timing.jsonl",
                     "data/replay/phrase-01.wav", ops.MANIFEST):
            self.assertIn(want, got)
        for never in ("config/openai.key", "config/groq.key", "config/web/key.pem",
                      "config/voiceprint.npz.bak-old", "data/ask/scratch.txt",
                      "config/echo-cancel.conf"):
            self.assertNotIn(never, got)
        self.assertIn("not included", out)

    def test_keys_only_when_asked(self):
        self.run_ops(ops.backup, "--to", self.dest, "--with-keys")
        got = names(os.path.join(self.dest, self.archives()[0]))
        for want in ("config/openai.key", "config/groq.key", "config/web/key.pem",
                     "config/web/cert.pem"):
            self.assertIn(want, got)
        shutil.rmtree(self.dest)
        os.makedirs(self.dest)
        settings.change(backup={"to": self.dest, "keys": True})
        self.run_ops(ops.backup)
        self.assertIn("config/openai.key", names(os.path.join(self.dest, self.archives()[0])))

    def test_keeps_the_newest(self):
        settings.change(backup={"to": self.dest, "keep": 3})
        for day in range(1, 6):
            put(self.dest, {"delilah-2026-10-0%d-0230.tar.gz" % day: "old"})
        put(self.dest, {"my-own-file.tar.gz": "mine", "delilah-notes.txt": "mine"})
        code, out = self.run_ops(ops.backup)
        self.assertEqual(code, 0, out)
        left = self.archives()
        self.assertEqual(len(left), 3)
        self.assertEqual(left[:2], ["delilah-2026-10-04-0230.tar.gz", "delilah-2026-10-05-0230.tar.gz"])
        self.assertTrue(os.path.exists(os.path.join(self.dest, "my-own-file.tar.gz")))
        self.assertTrue(os.path.exists(os.path.join(self.dest, "delilah-notes.txt")))

    def test_two_in_one_minute(self):
        self.run_ops(ops.backup, "--to", self.dest)
        self.run_ops(ops.backup, "--to", self.dest)
        self.assertEqual(len(self.archives()), 2)

    def test_off(self):
        code, out = self.run_ops(ops.backup)
        self.assertEqual(code, 0)
        self.assertIn("Backups are off", out)
        self.assertFalse(ops.backup_line()[0])

    def test_missing_destination_skips_and_notifies_once_a_day(self):
        gone = os.path.join(self.dest, "share-not-mounted", "delilah")
        settings.change(backup={"to": gone})
        code, out = self.run_ops(ops.backup)
        self.assertEqual(code, 0)
        self.assertIn("Backup skipped", out)
        self.assertFalse(os.path.exists(gone))          # never made: it'd fill the local disk
        self.run_ops(ops.backup)
        self.assertEqual(len(self.notes), 1)
        self.assertIn("backup skipped", self.notes[0][0])
        ok, line = ops.backup_line()
        self.assertFalse(ok)
        self.assertIn("skipped", line)
        os.makedirs(gone)
        self.run_ops(ops.backup)
        self.assertTrue(ops.backup_line()[0], ops.backup_line())

    def test_a_share_that_hangs_is_given_up_on(self):
        class Hung:
            def poll(self):
                return None

            def kill(self):
                self.killed = True
        hung = Hung()
        with mock.patch.object(ops.subprocess, "Popen", lambda *a, **k: hung):
            ok, why = ops.reachable("/somewhere", wait=0.3)
        self.assertFalse(ok)
        self.assertIn("didn't answer", why)
        self.assertTrue(hung.killed)

    def test_round_trip(self):
        self.run_ops(ops.backup, "--to", self.dest)
        archive = os.path.join(self.dest, self.archives()[0])
        put(settings.DIR, {"USER.md": "# changed\n"})
        os.remove(os.path.join(settings.DIR, "skills", "game-night.json"))
        shutil.rmtree(os.path.join(ops.data_dir(), "history"))
        put(settings.DIR, {"openai.key": "sk-new"})
        code, out = self.run_ops(ops.restore, archive, "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(open(os.path.join(settings.DIR, "USER.md")).read(), "# me\n")
        self.assertTrue(os.path.exists(os.path.join(settings.DIR, "skills", "game-night.json")))
        self.assertTrue(os.path.exists(os.path.join(ops.data_dir(), "history", "2026-11-01.jsonl")))
        self.assertEqual(open(os.path.join(settings.DIR, "openai.key")).read(), "sk-new")  # not in it: left
        self.assertEqual([c for c in self.calls if c[0] in ("stop", "start")],
                         [("stop", "delilah.service"), ("start", "delilah.service")])
        saved = os.path.join(ops.data_dir(), "before-restore")
        [copy] = os.listdir(saved)
        with tarfile.open(os.path.join(saved, copy)) as tar:
            self.assertEqual(tar.extractfile("config/USER.md").read(), b"# changed\n")
        self.assertIn("Undo: delilah restore", out)

    def test_restore_asks_without_yes(self):
        self.run_ops(ops.backup, "--to", self.dest)
        archive = os.path.join(self.dest, self.archives()[0])
        with mock.patch.object(ops.sys.stdin, "isatty", lambda: False):
            code, out = self.run_ops(ops.restore, archive)
        self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])

    def test_restore_refuses_a_strange_archive(self):
        bad = os.path.join(self.dest, "bad.tar.gz")
        with tarfile.open(bad, "w:gz") as tar:
            info = tarfile.TarInfo("config/../../.bashrc")
            data = b"echo hi\n"
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        code, out = self.run_ops(ops.restore, bad, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("isn't one of her backups", out)
        link = os.path.join(self.dest, "link.tar.gz")
        with tarfile.open(link, "w:gz") as tar:
            info = tarfile.TarInfo("config/USER.md")
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)
        code, out = self.run_ops(ops.restore, link, "--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])

    def test_manifest(self):
        self.run_ops(ops.backup, "--to", self.dest)
        manifest, members = ops.read_archive(os.path.join(self.dest, self.archives()[0]))
        self.assertEqual(manifest["files"], len(members))
        self.assertFalse(manifest["keys"])
        json.dumps(manifest)


class TimerTest(unittest.TestCase):
    def test_calendar_time(self):
        saved = open(settings.FILE).read()
        try:
            settings.change(backup={"at": "3:05"})
            self.assertEqual(ops.calendar_time("backup"), "03:05:00")
            settings.change(backup={"at": "25:00"})
            self.assertEqual(ops.calendar_time("backup"), "02:30:00")
            self.assertIn("OnCalendar=*-*-* 02:30:00",
                          ops.render_unit(ops.HERE, "delilah-backup.timer"))
            self.assertIn("%s/ops.py backup" % ops.HERE,
                          ops.render_unit(ops.HERE, "delilah-backup.service"))
        finally:
            with open(settings.FILE, "w") as f:
                f.write(saved)
            settings._cache["mtime"] = None


if __name__ == "__main__":
    unittest.main()
