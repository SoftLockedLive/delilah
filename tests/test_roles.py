"""Brain capabilities and roles (llm.py): which brain each job goes to.
No model is called: llm._chat is replaced by a recorder.

    .venv/bin/python tests/test_roles.py
"""

import _home  # noqa: F401  (a throwaway HOME first)

import copy
import os
import unittest
from unittest import mock

import llm
import settings

BODY = {"messages": [{"role": "user", "content": "hi"}], "options": {}}


class Roles(unittest.TestCase):
    def setUp(self):
        data = settings.load()
        self.saved = copy.deepcopy(data)
        # the owner's shape: OpenAI chosen, a local Ollama, the live voice
        data["brain"] = "openai"
        data["private"] = False
        data.pop("roles", None)
        os.makedirs(settings.DIR, exist_ok=True)
        with open(settings.path("openai.key"), "w") as f:
            f.write("sk-test\n")
        llm._down.update(name=None, until=0.0)
        self.sent = []

        def fake_chat(conf, body, timeout):
            self.sent.append(conf["name"])
            if conf["name"] in getattr(self, "broken", ()):
                raise OSError("%s is down" % conf["name"])
            return {"message": {"content": "ok"}}
        self.patch = mock.patch.object(llm, "_chat", fake_chat)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        data = settings.load()
        data.clear()
        data.update(self.saved)

    def names(self):
        return {r: (c["name"] if c else None) for r, c in
                ((r, llm.role_brain(r)) for r in llm.ROLES)}

    def test_defaults_for_the_owner(self):
        self.assertEqual(self.names(), {"default": "openai", "texts": "local", "private": "local",
                                        "quick": "local", "voice": "live", "vision": "openai"})

    def test_vision_is_none_when_the_default_cannot_see(self):
        settings.load()["brain"] = "local"
        self.assertIsNone(llm.role_brain("vision"))
        settings.load()["brains"]["local"] = {**settings.load()["brains"]["local"],
                                               "caps": ["tools", "stream", "json", "vision"]}
        self.assertEqual(llm.role_brain("vision")["name"], "local")

    def test_private_mode_puts_every_role_on_a_local_brain(self):
        settings.load()["private"] = True
        self.assertEqual(set(self.names().values()) - {None}, {"local"})
        self.assertIsNone(llm.role_brain("voice"))      # the local brain has no voice of its own

    def test_private_role_must_be_on_the_network(self):
        settings.load()["private"] = True
        settings.load()["roles"] = {"private": "openai"}    # a cloud brain: refused
        self.assertEqual(llm.role_brain("default")["name"], "local")

    def test_roles_setting_overrides(self):
        settings.load()["brains"]["lan"] = {"kind": "ollama", "url": "http://10.0.0.2:11434",
                                             "model": "big"}
        settings.load()["roles"] = {"quick": "lan", "texts": "lan"}
        self.assertEqual(llm.role_brain("quick")["name"], "lan")
        self.assertEqual(llm.role_brain("texts")["name"], "lan")
        self.assertEqual(llm.role_brain("default")["name"], "openai")

    def test_unknown_brain_falls_back(self):
        settings.load()["roles"] = {"quick": "nope", "texts": "nope"}
        self.assertEqual(llm.role_brain("quick")["name"], "openai")     # quick: the default
        self.assertEqual(llm.role_brain("texts")["name"], "local")      # texts: never a cloud

    def test_missing_capability_falls_back_to_default(self):
        settings.load()["brains"]["tiny"] = {"kind": "ollama", "url": "http://127.0.0.1:11434",
                                              "model": "tiny", "caps": ["stream"]}
        settings.load()["roles"] = {"quick": "tiny"}
        self.assertEqual(llm.role_brain("quick")["name"], "tiny")
        self.assertEqual(llm.role_brain("quick", needs=("tools",))["name"], "openai")

    def test_kind_caps(self):
        self.assertIn("vision", llm.caps({"kind": "openai"}))
        self.assertNotIn("vision", llm.caps({"kind": "ollama"}))
        self.assertIn("audio", llm.caps({"kind": "realtime"}))
        self.assertEqual(llm.caps({"kind": "openai", "caps": ["tools"]}), {"tools"})

    def test_chat_goes_where_the_role_says(self):
        llm.chat(BODY)                          # the chosen brain
        llm.chat(BODY, role="texts")
        llm.chat(BODY, local=True)              # the old spelling of role="texts"
        llm.chat(BODY, role="quick")
        self.assertEqual(self.sent, ["openai", "local", "local", "local"])

    def test_texts_never_fall_back_to_a_cloud(self):
        self.broken = {"local"}
        with self.assertRaises(OSError):
            llm.chat(BODY, role="texts")
        self.assertEqual(self.sent, ["local"])

    def test_quick_job_falls_back_to_the_default(self):
        self.broken = {"local"}
        llm.chat(BODY, role="quick")
        self.assertEqual(self.sent, ["local", "openai"])

    def test_quick_job_in_private_mode_stays_local(self):
        settings.load()["private"] = True
        self.broken = {"local"}
        with self.assertRaises(OSError):
            llm.chat(BODY, role="quick")

    def test_default_falls_back_to_local_as_before(self):
        self.broken = {"openai"}
        llm.chat(BODY)
        self.assertEqual(self.sent, ["openai", "local"])

    def test_live_name_follows_the_voice_role(self):
        import realtime
        self.assertEqual(realtime.live_name(), "live")
        settings.load()["brains"]["live2"] = {"kind": "realtime", "model": "m", "voice": "v"}
        settings.load()["roles"] = {"voice": "live2"}
        self.assertEqual(realtime.live_name(), "live2")
        settings.load()["roles"] = {"voice": "openai"}      # not a live brain: the first one
        self.assertEqual(realtime.live_name(), "live")


if __name__ == "__main__":
    unittest.main()
