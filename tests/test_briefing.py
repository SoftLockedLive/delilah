"""What matters + welcome back (actions/briefing.py, proactive.Presence) and
the time estimates of slow jobs (jobs.py).

The sources are fakes: calendar lines, school items, reminders, email
digest lines and KDE Connect threads are passed in, so nothing here reads
the owner's calendar, phone or inbox.

    .venv/bin/python tests/test_briefing.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import datetime
import os
import threading
import time
import unittest
from unittest import mock

import commands
from actions import briefing
import jobs
import modes
import proactive
import session

NOW = datetime.datetime(2026, 12, 7, 14, 0)
TODAY = NOW.date()
TOMORROW = TODAY + datetime.timedelta(days=1)


def ms(hours_ago):
    return int((NOW.timestamp() - hours_ago * 3600) * 1000)


class Candidates(unittest.TestCase):
    def test_order_and_wording(self):
        items = commands.candidates(
            NOW,
            events=["9:00 AM - Breakfast", "2:30 PM - Dentist (Main St)", "7:00 PM - Practice",
                    "all day - Holiday"],
            school=[("Calc A", "test", "Unit 5", TOMORROW, None),
                    ("English A", "due", "Essay draft", TODAY, "11:59 PM"),
                    ("Gov A", "missing", "Worksheet", TODAY, None),
                    ("Gov A", "late", "Reading", TODAY, None),
                    ("Physics", "test", "Optics", TODAY, None)],
            reminders=[(NOW + datetime.timedelta(hours=3), "Call grandma", False),
                       (NOW - datetime.timedelta(hours=1), "Gone by", False)],
            mail=["5 new in the inbox", "Personal: Sam <s@x.org> - Lunch Friday?",
                  "School: Teacher - Grades posted", "Security: Bank - New sign-in",
                  "Also: 2 promos"],
            held=[{"kind": "waiting", "line": "Claude needs you in web.", "at": 0}])
        said = [s for _, s in items]
        self.assertEqual(said[0], "Dentist at 2:30 PM, in 30 minutes")
        self.assertEqual(said[1], "Physics test today: Optics")
        self.assertEqual(said[2], "Claude needs you in web")
        self.assertEqual(said[3], "Essay draft is due today at 11:59 PM for English")
        self.assertEqual(said[4], "Calc test tomorrow: Unit 5")
        self.assertEqual(said[5], "a reminder at 5 PM: Call grandma")
        self.assertIn("an email from Sam: Lunch Friday?", said)
        self.assertIn("an email from Teacher: Grades posted", said)
        self.assertNotIn("an email from Bank: New sign-in", said)      # two emails at most
        self.assertIn("2 missing assignments", said)
        self.assertEqual(said[-1], "Practice at 7 PM")                   # later today: last
        self.assertFalse(any("Breakfast" in s or "Gone by" in s or "Holiday" in s for s in said))

    def test_nothing(self):
        self.assertEqual(commands.candidates(NOW), [])
        self.assertEqual(commands.brief_spoken([]), "Nothing needs you right now.")


class Spoken(unittest.TestCase):
    def test_three_and_left_on_read(self):
        items = [(0, "Dentist at 2:30 PM, in 30 minutes"), (1, "Physics test today"),
                 (2, "Essay is due today"), (6, "2 missing assignments")]
        line = commands.brief_spoken(items, ["Sam", "Alex", "Jo", "Kim"])
        self.assertEqual(line, "Three things matter. First, Dentist at 2:30 PM, in 30 minutes. "
                               "Second, Physics test today. Third, Essay is due today. "
                               "You've left Sam, Alex, Jo and 1 more on read.")

    def test_one(self):
        self.assertEqual(commands.brief_spoken([(1, "physics test today")], ["Sam"]),
                         "One thing matters: Physics test today. You've left Sam on read.")


class LeftOnRead(unittest.TestCase):
    PEOPLE = [("Sam Lee", ["+1 (208) 555-0101"]), ("Alex Kim", ["2085550102"]),
              ("Jo Park", ["2085550103"]), ("Kim Yu", ["2085550104"])]

    def test_unanswered(self):
        threads = [
            {"thread": 1, "to": ["2085550101"], "type": 1, "date": ms(5), "body": ""},
            {"thread": 2, "to": ["2085550102"], "type": 2, "date": ms(5), "body": ""},  # you answered
            {"thread": 3, "to": ["2085550103"], "type": 1, "date": ms(0.2), "body": ""},  # just now
            {"thread": 4, "to": ["2085550104"], "type": 1, "date": ms(100), "body": ""},  # too old
            {"thread": 5, "to": ["2085550101", "2085550102"], "type": 1, "date": ms(3), "body": ""},
            {"thread": 6, "to": ["55555"], "type": 1, "date": ms(3), "body": ""},  # not a contact
            {"thread": 7, "to": ["2085550104"], "type": 1, "date": ms(2), "body": ""},
            {"thread": 7, "to": ["2085550104"], "type": 2, "date": ms(1.5), "body": ""},  # newer: yours
        ]
        self.assertEqual(commands.unanswered(threads, self.PEOPLE, NOW.timestamp()), ["Sam"])


class Welcome(unittest.TestCase):
    MSG = {"kind": "message", "line": "Sam says: hi", "shown": "Text from Sam", "at": 0}
    CLAUDE = {"kind": "claude", "line": "Claude has replied in web.", "shown": "", "at": 0}

    def test_held_is_offered(self):
        said, offer = commands.welcome_line([self.MSG, self.CLAUDE],
                                            [(0, "Dentist at 2:30 PM, in 30 minutes")], ["Alex"],
                                            away=1800)
        self.assertTrue(offer)
        self.assertEqual(said, "Welcome back. While you were away: one Claude reply and one "
                               "message. Want to hear them? Coming up: Dentist at 2:30 PM, in "
                               "30 minutes.")
        self.assertNotIn("hi", said.split("Want")[0].split(":")[1])     # never the words

    def test_focus_is_short(self):
        said, offer = commands.welcome_line([self.MSG], [], [], away=1800, short=True)
        self.assertFalse(offer)
        self.assertEqual(said, "Welcome back. While you were away: one message.")

    def test_morning_triage(self):
        said, offer = commands.welcome_line([], [(1, "Physics test today")], ["Sam"],
                                            away=8 * 3600, morning=True)
        self.assertEqual(said, "Good morning. One thing matters: Physics test today. "
                               "You've left Sam on read.")

    def test_nothing(self):
        self.assertEqual(commands.welcome_line([], [(7, "Practice at 7 PM")], [], away=1800),
                         ("", False))                    # by itself: silence
        self.assertEqual(commands.welcome_line([], [], [])[0], "Welcome back. All quiet.")


class Presence(unittest.TestCase):
    def setUp(self):
        modes.clear()

    def test_poll(self):
        p = proactive.Presence()
        self.assertIsNone(p.poll(True))
        with mock.patch("time.time", return_value=1000.0):
            self.assertIsNone(p.poll(False))
        self.assertIsNone(p.poll(False))
        with mock.patch("time.time", return_value=1700.0):
            self.assertIsNone(p.poll(True))         # one moment to settle
            self.assertEqual(p.poll(True), 700.0)
        self.assertIsNone(p.poll(True))             # said once

    def run_welcome(self, gone, mode="normal", hour=14, held=()):
        for k in held:
            modes.keep(k["kind"], k["line"], k["shown"])
        said = []
        p = proactive.Presence()
        with mock.patch.object(modes, "current", return_value=mode), \
                mock.patch.object(commands, "gather", return_value=([(0, "Dentist at 3 PM, in 20 minutes")], [])), \
                mock.patch.object(commands, "mail_lines", return_value=None), \
                mock.patch.object(proactive, "present", return_value=True), \
                mock.patch.object(proactive, "say", side_effect=lambda line, **k: said.append(line) or True), \
                mock.patch.object(commands, "stay"):
            started = p.welcome(gone, datetime.datetime(2026, 12, 7, hour, 0))
            for t in threading.enumerate():
                if t is not threading.current_thread() and t.daemon and t.name.startswith("Thread"):
                    t.join(5)
        return started, said

    def test_long_away_is_welcomed(self):
        started, said = self.run_welcome(1800)
        self.assertTrue(started)
        self.assertEqual(said, ["Welcome back. Coming up: Dentist at 3 PM, in 20 minutes."])

    def test_short_away_with_nothing_held_is_not(self):
        self.assertEqual(self.run_welcome(120), (False, []))

    def test_short_away_with_something_held_is(self):
        started, said = self.run_welcome(120, held=[Welcome.CLAUDE])
        self.assertTrue(started)
        self.assertIn("one Claude reply", said[0])

    def test_nothing_to_tell_is_silence(self):
        with mock.patch.object(commands, "gather", return_value=([], [])):
            p = proactive.Presence()
            said = []
            with mock.patch.object(modes, "current", return_value="normal"), \
                    mock.patch.object(proactive, "present", return_value=True), \
                    mock.patch.object(proactive, "say", side_effect=lambda line, **k: said.append(line)):
                p._welcome(1800, [], False, "say")
            self.assertEqual(said, [])

    def test_left_on_read_once_a_day(self):
        said = []
        p = proactive.Presence()
        with mock.patch.object(modes, "current", return_value="normal"), \
                mock.patch.object(commands, "gather", return_value=([], ["Sam"])), \
                mock.patch.object(proactive, "present", return_value=True), \
                mock.patch.object(proactive, "say", side_effect=lambda line, **k: said.append(line) or True):
            p._welcome(1800, [], False, "say")
            p._welcome(1800, [], False, "say")
        self.assertEqual(said, ["Welcome back. You've left Sam on read."])

    def test_never_in_gaming_or_quiet(self):
        self.assertEqual(self.run_welcome(3600, mode="gaming"), (False, []))
        self.assertEqual(self.run_welcome(3600, mode="quiet"), (False, []))

    def test_morning_once(self):
        _, said = self.run_welcome(8 * 3600, hour=8)
        self.assertTrue(said[0].startswith("Good morning. One thing matters"))


class AwayKeeps(unittest.TestCase):
    def setUp(self):
        modes.clear()

    def test_heads_up_waits_while_away(self):
        with mock.patch.object(proactive, "present", return_value=False), \
                mock.patch.object(modes, "current", return_value="normal"), \
                mock.patch.object(proactive, "say") as say:
            self.assertTrue(proactive.deliver("claude", "Claude has replied."))
            say.assert_not_called()
        self.assertEqual([k["kind"] for k in modes.kept()], ["claude"])

    def test_said_when_here(self):
        with mock.patch.object(proactive, "present", return_value=True), \
                mock.patch.object(modes, "current", return_value="normal"), \
                mock.patch.object(proactive, "say", return_value=True) as say:
            proactive.deliver("download", "Download finished: x.")
            say.assert_called_once()
        self.assertEqual(modes.kept(), [])


class WhatMatters(unittest.TestCase):
    def test_action_answers_in_its_session(self):
        shown = []
        s = session.Session("test", show=lambda t, b="", cue=False, aloud=True, say=None:
                            shown.append((b, say)))
        with session.use(s), \
                mock.patch.object(briefing, "gather", return_value=(
                    [(1, "Physics test today")], ["Sam"])):
            first = commands.what_matters()
            for t in threading.enumerate():
                if t is not threading.current_thread() and t.daemon and t.name.startswith("Thread"):
                    t.join(5)
        self.assertTrue(first[2].startswith("Looking."))
        self.assertEqual(shown, [("What matters: 1 thing, 1 text waiting on you",
                                  "One thing matters: Physics test today. You've left Sam on read.")])


    def test_slow_email_comes_after(self):
        shown = []
        s = session.Session("test", show=lambda t, b="", cue=False, aloud=True, say=None:
                            shown.append((b, say)))

        class SlowMail:
            calls = []

            def wait(self, seconds):
                self.calls.append(seconds)
                return len(self.calls) > 1          # not by MAIL_FIRST; later, yes

            def items(self, now, notes):
                return [(5.0, "an email from Sam: Lunch Friday?")]
        briefing._busy.acquire()
        with session.use(s), mock.patch.object(briefing, "Mail", SlowMail), \
                mock.patch.object(briefing, "gather", return_value=([(1, "Physics test today")], [])):
            briefing._brief_now(True)
        self.assertEqual(shown, [
            ("What matters: 1 thing", "One thing matters: Physics test today. Your email is still "
                                      "being checked; I'll tell you if anything there matters."),
            ("Your email", "In your email: an email from Sam: Lunch Friday?")])
        self.assertFalse(briefing._busy.locked())


class Jobs(unittest.TestCase):
    def setUp(self):
        jobs.FILE = os.path.join(os.environ["HOME"], "jobs-%s.json" % self.id())

    def test_estimate(self):
        self.assertIsNone(jobs.estimate("email"))
        self.assertEqual(jobs.heads_up("email"), "")
        self.assertEqual(jobs.heads_up("email", 30), " That takes about 30 seconds.")
        for s in (40, 44, 200, 41, 38, 39):
            jobs.record("email", s)
        self.assertEqual(jobs.estimate("email"), 41)          # median of the last five
        self.assertEqual(jobs.heads_up("email"), " That takes about 40 seconds.")
        jobs.record("quick", 2)
        self.assertEqual(jobs.heads_up("quick", quick=" One moment."), " One moment.")

    def test_timed_skips_failures(self):
        with jobs.timed("ok"):
            pass
        with self.assertRaises(ValueError):
            with jobs.timed("bad"):
                raise ValueError
        self.assertIsNotNone(jobs.estimate("ok"))
        self.assertIsNone(jobs.estimate("bad"))

    def test_spoken(self):
        self.assertEqual(jobs.spoken(5), "a few seconds")
        self.assertEqual(jobs.spoken(23), "about 20 seconds")
        self.assertEqual(jobs.spoken(70), "about a minute")
        self.assertEqual(jobs.spoken(95), "about a minute and a half")
        self.assertEqual(jobs.spoken(200), "about 3 minutes")


if __name__ == "__main__":
    unittest.main()
