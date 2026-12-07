"""docs/actions.json is the registry as it is now, and every action's
metadata is sane.

    .venv/bin/python tests/test_actions_json.py          check
    .venv/bin/python tests/test_actions_json.py --write  regenerate the file
"""

import _home  # noqa: F401  (a throwaway HOME first)

import inspect
import json
import os
import sys
import unittest

import commands

DOC = os.path.join(_home.ROOT, "docs", "actions.json")


def generated():
    return json.dumps(commands.actions_spec(), indent=1, ensure_ascii=False) + "\n"


class ActionsJson(unittest.TestCase):
    def test_file_is_current(self):
        with open(DOC, encoding="utf-8") as f:
            committed = f.read()
        self.assertEqual(committed, generated(),
                         "docs/actions.json is out of date: run "
                         "tests/test_actions_json.py --write")

    def test_needs_are_known(self):
        for name, a in commands.ACTIONS.items():
            self.assertTrue(set(a["needs"]) <= set(commands.CAPABILITIES), name)

    def test_unknown_capability_refused(self):
        with self.assertRaises(ValueError):
            commands.action("x", needs=("teleport",))

    def test_confirm_marks_the_actions_that_ask_first(self):
        # An action that leaves a yes/no waiting (current().pending) asks first. The
        # exceptions: set_mode's "you missed X, want to hear it?" is an
        # offer made after the mode changed, not a question before it.
        asks = {name for name, a in commands.ACTIONS.items()
                if "pending.update(" in inspect.getsource(a["fn"]).lower()}
        asks.discard("set_mode")
        asks.discard("welcome_back")        # same: "while you were away: X, want to hear it?"
        marked = {name for name, a in commands.ACTIONS.items() if a["confirm"]}
        self.assertEqual(asks, marked)

    def test_every_action_is_in_the_file(self):
        with open(DOC, encoding="utf-8") as f:
            names = [a["name"] for a in json.load(f)["actions"]]
        self.assertEqual(names, list(commands.ACTIONS))


if __name__ == "__main__":
    if "--write" in sys.argv:
        with open(DOC, "w", encoding="utf-8") as f:
            f.write(generated())
        print("wrote %s (%d actions)" % (DOC, len(commands.ACTIONS)))
    else:
        unittest.main()
