"""Shared test setup. Import this BEFORE commands (or anything of hers).

settings.py reads ~/.config/delilah/settings.json and commands.status()
writes $XDG_RUNTIME_DIR/delilah-status.json (the live HUD reads it), both
found when the module is imported. So the tests get a throwaway HOME and
runtime folder first: default settings (no plugins, no planner, no
lights/theme commands), never the owner's files, never the running
service's status file. Hyprland's variable is dropped too, so nothing
talks to the live desktop (and the results don't depend on it).

Run every test:   .venv/bin/python -m unittest discover -s tests -p 'test_*.py'
"""

import atexit
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if "commands" in sys.modules:               # too late: it already read the real HOME
    raise RuntimeError("import tests/_home.py before commands")

TMP = tempfile.mkdtemp(prefix="delilah-test-")
atexit.register(shutil.rmtree, TMP, True)
os.environ["HOME"] = TMP
os.environ["XDG_RUNTIME_DIR"] = os.path.join(TMP, "run")
os.makedirs(os.environ["XDG_RUNTIME_DIR"], mode=0o700)
for var in ("HYPRLAND_INSTANCE_SIGNATURE", "DELILAH_BRAIN", "WAYLAND_DISPLAY"):
    os.environ.pop(var, None)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
