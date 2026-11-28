"""Sessions (session.py): each conversation keeps its own state and outputs.

Two phones (or a phone and the PC's voice) talking at once must not answer
each other's questions: a draft text waiting in one is sent only by a "yes"
in that one. A phone's session never reaches the PC's voice, its
notifications or the HUD. The old module globals (commands.PENDING ...)
still read and write the current session. And webserver.py answers two
paired devices at once, in this process.

Everything outside is faked: the platform (adapters.fake), the voice, the
brain (llm.chat), the phone link (texts.*), Claude Code.

    .venv/bin/python tests/test_session.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import http.client
import json
import socket
import ssl
import threading
import time
import unittest
from unittest import mock

import adapters
from adapters.fake import Platform
import claudecode
import commands
import llm
import session
import settings
import texts
import voice


def fake_chat(body, timeout=60, **k):
    """The brain: no tool calls, "CHAT" when asked to sort, a line otherwise."""
    if body.get("tools") or body.get("options", {}).get("num_predict") == 4:
        return {"message": {"content": "CHAT"}}
    return {"message": {"content": "Nice, tell me more."}}


def fake_prepare(model, words):
    """texts.prepare: "sam that I'm on my way" -> a draft for Sam."""
    name, _, what = words.partition(" ")
    what = commands.re.sub(r"^(?:that|to say) ", "", what)
    return {"name": name.capitalize(), "number": "+1555" + name, "what": what,
            "mine": [], "draft": what, "conv": None}


class Faked(unittest.TestCase):
    def setUp(self):
        self.fake = adapters.use(Platform())
        self.addCleanup(adapters.use, None)
        self.spoken, self.sent = [], []
        patches = [
            mock.patch("voice.speak", side_effect=lambda text, *a, **k: self.spoken.append(text)),
            mock.patch("voice.stop", return_value=False),
            mock.patch("voice.ticking"),
            mock.patch("voice.fresh"),
            mock.patch("llm.chat", side_effect=fake_chat),
            mock.patch("texts.first_names", return_value=["sam", "alex"]),
            mock.patch("texts.prepare", side_effect=fake_prepare),
            mock.patch("texts.send", side_effect=lambda number, text, conv=None:
                       self.sent.append((number, text)) or True),
            mock.patch("claudecode.claude_window"),
            mock.patch("claudecode.send"),
            mock.patch.object(commands, "hud_shows_lines", return_value=False),
            mock.patch.object(commands, "_write_status"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        commands.VOICE.reset()
        self.addCleanup(commands.VOICE.reset)

    def shown(self):
        return [c for c in self.fake.calls if c[0] == "notify.show"]


class TwoConversations(Faked):
    def test_a_draft_waits_in_its_own_session(self):
        a, b = session.text("phone-a"), session.text("phone-b")
        commands.handle("text sam that I'm on my way", session=a)
        self.assertEqual(a.pending.get("kind"), "text")
        self.assertEqual(a.out.take(), [{"text": "im on my way", "detail": ""}])  # the draft, as written
        commands.handle("what time is it", session=b)    # B: a plain command
        self.assertEqual(b.pending, {})
        self.assertTrue(b.out.take()[0]["text"].startswith("It's "))
        self.assertEqual(a.pending.get("kind"), "text")  # A's draft still waits
        commands.handle("send it", follow=True, session=a)
        self.assertEqual(self.sent, [("+1555sam", "Im on my way")])
        self.assertEqual([l["text"] for l in a.out.take()], ["Sent."])
        self.assertEqual(a.pending, {})

    def test_another_sessions_yes_sends_nothing(self):
        a, b = session.text("phone-a"), session.text("phone-b")
        commands.handle("text alex see you at 6", session=a)
        commands.handle("send it", follow=True, session=b)
        self.assertEqual(self.sent, [])
        self.assertEqual(a.pending.get("kind"), "text")
        commands.handle("send it", follow=True, session=commands.VOICE)  # the PC's mic
        self.assertEqual(self.sent, [])
        self.assertEqual(a.pending.get("kind"), "text")

    def test_the_voice_offer_is_not_the_phones(self):
        # a heads-up offer on the PC (proactive.py), outside any request
        commands.PENDING.update(kind="read note", text="", lines=["Sam: hi"], at=time.monotonic())
        phone = session.text("phone")
        commands.handle("yes", follow=True, session=phone)
        self.assertEqual(commands.VOICE.pending.get("kind"), "read note")
        self.assertEqual(phone.pending, {})

    def test_a_phone_draft_is_not_the_voices(self):
        phone = session.text("phone")
        commands.handle("text sam on my way", session=phone)
        commands.handle("text alex running late", session=commands.VOICE)
        self.assertEqual(phone.pending["job"]["name"], "Sam")
        self.assertEqual(commands.VOICE.pending["job"]["name"], "Alex")
        commands.handle("send it", follow=True)          # no session given: the voice
        self.assertEqual(self.sent, [("+1555alex", "Running late")])
        self.assertEqual(phone.pending["job"]["name"], "Sam")

    def test_each_has_its_own_conversation(self):
        a, b = session.text("a"), session.text("b")
        commands.handle("hello", session=a)
        commands.handle("I'm so tired today", session=a)
        self.assertEqual(len(a.convo), 4)
        self.assertEqual(len(b.convo), 0)
        self.assertEqual(len(commands.VOICE.convo), 0)
        commands.handle("goodbye", session=b)
        self.assertEqual(len(a.convo), 4)                # b's goodbye ends b's only
        self.assertTrue(b.done.is_set())
        self.assertFalse(a.done.is_set())


class Outputs(Faked):
    def test_a_phone_never_reaches_the_pc(self):
        phone, lines = session.text("phone"), {}
        for text in ("hello", "skip this song", "text sam on my way", "tell claude",
                     "stop", "gaming mode", "normal mode", "thanks"):
            commands.handle(text, session=phone)
            lines[text] = [l["text"] for l in phone.out.take()]
        self.assertEqual(self.spoken, [])
        voice.stop.assert_not_called()
        voice.ticking.assert_not_called()
        voice.fresh.assert_not_called()
        self.assertEqual(self.shown(), [])
        # the HUD: only the mode (PC state) was written, never what was said
        for call in commands._write_status.call_args_list:
            self.assertEqual(set(call.kwargs) - {"mode"}, set(), call)
        self.assertEqual(len(lines["tell claude"]), 1)  # said(): a line, not her voice
        self.assertEqual(lines["text sam on my way"], ["on my way"])
        self.assertEqual(lines["normal mode"], ["Back to normal."])
        self.assertEqual(lines["stop"], [])
        self.assertEqual(phone.dictation.qsize(), 1)     # the phone types Claude's message

    def test_the_voice_speaks_and_shows(self):
        commands.handle("what time is it", session=commands.VOICE)
        self.assertEqual(len(self.spoken), 1)
        self.assertTrue(self.spoken[0].startswith("It's "))
        self.assertEqual(len(self.shown()), 1)
        states = [c.args[0] for c in commands._write_status.call_args_list if c.args and c.args[0]]
        self.assertEqual(states[0], "thinking")

    def test_callbacks(self):
        got = []
        s = session.Session("custom", say=lambda t, n, f: got.append(("say", t)),
                            show=lambda *a: got.append(("show", a[0], a[4])),
                            status=lambda state, who, **m: got.append(("status", state)))
        commands.handle("what time is it", session=s)
        kinds = [g[0] for g in got]
        self.assertEqual(kinds, ["status", "show", "status"])
        self.assertEqual(got[0][1], "thinking")

    def test_a_thread_stays_in_its_session(self):
        phone, seen = session.text("phone"), []
        with session.use(phone):
            phone.spawn(lambda: seen.append(commands.current())).join()
            t = threading.Thread(target=lambda: seen.append(commands.current()))
            t.start()
            t.join()
        self.assertEqual(seen, [phone, commands.VOICE])

    def test_a_brain_fallback_in_a_phone_is_not_said_on_the_pc(self):
        phone = session.text("phone")
        with session.use(phone):
            llm._notice("openai")
            commands.notify("Hi")
        commands.notify("Hello there")              # the voice, next
        self.assertEqual(self.spoken, ["Hello there"])
        with session.use(commands.VOICE):
            llm._notice("openai")
        commands.notify("Hi")
        self.assertIn("OpenAI isn't answering, so I'm on the local model.", self.spoken)

    def test_live_mode_quiets_the_voice_only(self):
        commands.VOICE.quiet = True
        self.addCleanup(setattr, commands.VOICE, "quiet", False)
        commands.notify("Shown, not said")
        self.assertEqual(self.spoken, [])
        self.assertEqual(len(self.shown()), 1)
        phone = session.text("phone")
        with session.use(phone):
            commands.notify("To the phone")
        self.assertEqual(phone.out.take()[0]["text"], "To the phone")


class OldNames(Faked):
    def test_reads_follow_the_current_session(self):
        phone = session.text("phone")
        commands.handle("text sam on my way", session=phone)
        self.assertFalse(commands.PENDING)               # outside: the voice's
        with session.use(phone):
            self.assertEqual(commands.PENDING.get("kind"), "text")
            self.assertEqual(commands.PENDING["kind"], "text")
            self.assertIn("kind", commands.PENDING)
            self.assertEqual(dict(commands.PENDING)["job"]["name"], "Sam")
            self.assertEqual(commands.RAW, "text sam on my way")
            self.assertEqual(len(commands.CONVO), 2)
            self.assertEqual(list(commands.CONVO), list(phone.convo))
        commands.handle("hello", session=commands.VOICE)
        self.assertEqual(commands.RAW, "hello")
        self.assertTrue(commands.FOLLOW_UP.is_set())
        self.assertGreater(commands._convo_at, 0)
        self.assertEqual(commands.DEEP_UNTIL[0], 0.0)
        self.assertEqual(commands.CONFUSED[0], 0)
        self.assertIsNone(commands.SAID[0])
        self.assertTrue(commands.DICTATION.empty())

    def test_writes_land_in_the_session(self):
        commands.DEEP_UNTIL[0] = 5.0
        commands.PRIVATE_SHOW[0] = "Reading your message"
        commands.PENDING.update(kind="digest", text="", at=time.monotonic())
        commands.CONVO.append({"role": "user", "content": "hi"})
        commands._convo_at = time.monotonic()           # (realtime.py used to)
        commands.RAW = ""
        self.assertEqual(commands.VOICE.deep_until, 5.0)
        self.assertEqual(commands.VOICE.private_show, "Reading your message")
        self.assertEqual(commands.VOICE.pending["kind"], "digest")
        self.assertEqual(commands.convo(), [{"role": "user", "content": "hi"}])
        was = commands.VOICE.stream
        commands.STREAM = True                           # (delilah.py used to)
        self.addCleanup(setattr, commands.VOICE, "stream", was)
        self.assertTrue(commands.VOICE.stream)
        with self.assertRaises(AttributeError):          # rebinding would hide it
            commands.PENDING = {}

    def test_from_import_follows_too(self):
        from commands import PENDING, TEXT_SENT     # as a plugin would
        phone = session.text("phone")
        with session.use(phone):
            PENDING.update(kind="x", at=time.monotonic())
            TEXT_SENT.set()
        self.assertEqual(phone.pending["kind"], "x")
        self.assertTrue(phone.text_sent.is_set())
        self.assertFalse(commands.VOICE.pending)
        self.assertFalse(commands.VOICE.text_sent.is_set())

    def test_chat_py_answers_in_lines(self):
        import chat
        s = chat.new_session("t")
        out = chat.ask(s, {"text": "skip this song", "device": "phone"})
        self.assertEqual(out, {"lines": [{"text": "Next song.", "detail": ""}], "listen": False,
                               "phone": [{"action": "media", "do": "next"}]})
        out = chat.ask(s, {"text": "text sam on my way"})
        self.assertEqual(out["lines"], [{"text": "on my way", "detail": ""}])
        self.assertTrue(out["listen"])          # "Send it?": the phone listens for the answer
        self.assertEqual(chat.ask(s, {"text": "send it"})["lines"], [{"text": "Sent.", "detail": ""}])
        self.assertEqual(self.spoken, [])


# --- the web server, in-process, two devices at once ------------------------

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeEars:
    """What was "said" is picked by the length of the audio (whole seconds)."""
    SAID = {1: "text sam that I'm on my way", 2: "what time is it", 3: "send it",
            4: "skip this song", 5: "yes"}

    def hear(self, audio):
        return self.SAID.get(round(len(audio) / 16000), "")


class WebServer(Faked):
    @classmethod
    def setUpClass(cls):
        import webserver
        cls.ws = webserver
        cls.port = free_port()
        settings.change(web={"port": cls.port})
        cls.app = webserver.start(FakeEars())
        if not cls.app.servers:
            raise unittest.SkipTest("the server didn't start (openssl?): %s" % cls.app.errors)
        cls.a = webserver.add_device("Phone A")[1]
        cls.b = webserver.add_device("Phone B")[1]

    @classmethod
    def tearDownClass(cls):
        for s in cls.app.servers.values():
            s.shutdown()
            s.server_close()

    def setUp(self):
        super().setUp()
        p = mock.patch.object(self.ws, "tts", return_value="")    # no Kokoro here
        p.start()
        self.addCleanup(p.stop)
        self.assertIsInstance(self.app.workers, self.ws.Chats)

    def talk(self, token, seconds, phone=True):
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=30)
        headers = {"Authorization": "Bearer " + token, "Host": "127.0.0.1:%d" % self.port,
                   "Content-Type": "application/octet-stream"}
        if phone:
            headers["X-Delilah-Device"] = "phone"
        c.request("POST", "/api/talk", body=b"\0\0" * 16000 * seconds, headers=headers)
        r = c.getresponse()
        out = json.loads(r.read())
        c.close()
        self.assertEqual(r.status, 200, out)
        return out

    def test_two_devices_at_once(self):
        slow = threading.Event()
        real = fake_prepare

        def slow_prepare(model, words):
            slow.wait(5)                    # A's draft is still being written...
            return real(model, words)
        texts.prepare.side_effect = slow_prepare
        got = {}
        ta = threading.Thread(target=lambda: got.update(a=self.talk(self.a, 1)))
        ta.start()
        time.sleep(0.3)
        got["b"] = self.talk(self.b, 2)     # ...while B asks the time: answered now
        self.assertTrue(ta.is_alive(), "B waited for A")
        slow.set()
        ta.join(10)
        self.assertEqual(got["a"]["heard"], "text sam that I'm on my way")
        self.assertEqual(got["a"]["lines"], [{"text": "im on my way", "detail": ""}])
        self.assertTrue(got["b"]["lines"][0]["text"].startswith("It's "))
        texts.prepare.side_effect = real

        # B's "send it" is not an answer to A's draft; A's is
        self.assertEqual(self.sent, [])
        self.talk(self.b, 3)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.talk(self.a, 3)["lines"], [{"text": "Sent.", "detail": ""}])
        self.assertEqual(self.sent, [("+1555sam", "Im on my way")])

        # music said into a phone is the phone's to do; nothing on the PC
        out = self.talk(self.b, 4)
        self.assertEqual(out["phone"], [{"action": "media", "do": "next"}])
        self.assertEqual(self.spoken, [])
        self.assertEqual(self.shown(), [])
        self.assertNotIn(("media.control", ("next",)), self.fake.calls)

    def test_forgetting_a_device_drops_its_conversation(self):
        texts.prepare.side_effect = fake_prepare
        did = self.app.devices.check(self.a)["id"]
        self.talk(self.a, 1)
        self.assertEqual(self.app.workers.get(did).pending.get("kind"), "text")
        self.app.workers.drop(did)
        self.assertEqual(self.app.workers.get(did).pending, {})


if __name__ == "__main__":
    unittest.main()
