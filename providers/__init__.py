"""Calendar, school work, grades, reminders and email: where they come from.

Off by default. Settings:

    "planner": {"provider": ""}                 off: those actions are not offered
    "planner": {"provider": "json_file"}        providers/json_file.py (a JSON file
                                                you or a sync script keep up to date)
    "planner": {"provider": "~/my_planner.py"}  your own module

A provider is a Python module with any of these functions. Leave out what
you don't have; the matching action then says it can't.

    events(day) -> list[str]
        What is on the calendar that day, in order, one string each:
        "3:30 PM - Dentist (Main St)" for a timed event (the "H:MM AM/PM - "
        start is what the 10-minute heads-up reads), "all day - Holiday".

    assignments(today) -> list[(date, str)]
        School work around today, as (date, line) with line one of
        "Due 11:59 PM: Essay draft (English)", "MISSING: Worksheet 4 (Math)",
        "PAST DUE: Lab report (Chemistry)".

    grades() -> dict[str, str]
        {"English": "A94", "Math": "B+87"}.

    reminders() -> list[(datetime, str, bool)]
        Reminders due from today on: (when, text, repeats).

    add_event(title, day, at)
        Write an event ("add dentist to my calendar on Friday at 3"); at is
        a datetime.time or None for all day. She asks before calling it.

    refresh()
        Re-read the school sources now ("I turned in my homework"); return
        at once and tell the user the result yourself (a notification).

    email(days) -> list[str]
        An inbox digest, already short: first line "3 new emails", then one
        line per message that matters ("From X: subject"), "Also: ..." for
        the rest. Read out only, never shown on screen.

Everything a provider returns is read by her and, with a cloud brain, may be
sent to that brain as a tool result. Private mode keeps it on the PC.
"""

import importlib
import importlib.util
import os

import settings

_cache = {"which": None, "module": None}


def get():
    """The provider module, or None when none is set up (or it failed to
    load: the reason is printed once)."""
    which = (settings.section("planner").get("provider") or "").strip()
    if which == _cache["which"]:
        return _cache["module"]
    module = None
    if which:
        try:
            if which.endswith(".py") or "/" in which:
                path = os.path.expanduser(which)
                spec = importlib.util.spec_from_file_location("delilah_planner", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            else:
                module = importlib.import_module("providers." + which)
        except Exception as e:
            print("planner provider %r didn't load: %r" % (which, e), flush=True)
            module = None
    _cache.update(which=which, module=module)
    return module
