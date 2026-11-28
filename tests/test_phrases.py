"""tests/phrases.json through the rules (commands.match): each phrase must
give the action listed, with at least the arguments listed.

The same file is the contract for the Android app's own rules (the entries
marked "phone"), so a change here is a change there too. With the default
settings (tests/_home.py), so the owner's apps, outputs and plugins don't
change the answers.

    .venv/bin/python tests/test_phrases.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import json
import os
import unittest

import commands

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "phrases.json")
PHRASES = json.load(open(FILE, encoding="utf-8"))["phrases"]


def calls_of(entry):
    if entry["action"] is None:
        return None
    return [(entry["action"], entry.get("args") or {})] + [
        (m["action"], m.get("args") or {}) for m in entry.get("more") or []]


class Phrases(unittest.TestCase):
    def test_phrases(self):
        for entry in PHRASES:
            with self.subTest(say=entry["say"]):
                got = commands.match(entry["say"])
                want = calls_of(entry)
                if want is None:
                    self.assertIsNone(got, "a rule took it: %r" % (got,))
                    continue
                self.assertIsNotNone(got, "no rule fits")
                self.assertEqual([n for n, _ in got], [n for n, _ in want])
                for (_, args), (_, wanted) in zip(got, want):
                    for k, v in wanted.items():
                        self.assertEqual(args.get(k), v, "argument %s" % k)

    def test_file_shape(self):
        names = set(commands.ACTIONS)
        for entry in PHRASES:
            self.assertTrue(entry["say"].strip())
            for name, _ in calls_of(entry) or []:
                self.assertIn(name, names, entry["say"])
            if entry.get("phone"):
                # the phone handles these offline: music, volume, time/date
                self.assertTrue({n for n, _ in calls_of(entry)} <= {"media", "volume", "time_now", "text_person"},   # the phone does these itself (texting since app 0.8)
                                entry["say"])

    def test_every_rule_action_has_a_phrase(self):
        ruled = {name for _, name, _ in commands.RULES}
        have = {e["action"] for e in PHRASES}
        self.assertEqual(ruled - have, set())


if __name__ == "__main__":
    unittest.main()
