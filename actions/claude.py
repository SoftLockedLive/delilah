"""Claude Code, the coding assistant in the terminal: reading its last reply
out and sending it prompts.

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import re
import time

import commands
import claudecode
import llm
import persona
import voice
from commands import action, CL, CLAUDE_ASKED, clean, DICTATION, PENDING, Sorry


def summarize(text):
    """Three short sentences from the "quick" brain (llm.ROLES: the local
    one); the opening paragraph if no model answers."""
    body = {"model": commands.MODEL, "stream": False, "think": False,
            "options": {"temperature": 0, "num_ctx": commands.NUM_CTX},
            "messages": [
                {"role": "system", "content":
                 "Summarize this message from a coding assistant for someone "
                 "who will hear it read aloud. At most three short plain "
                 "sentences: what was done, whether it worked, and anything "
                 "the listener is asked to do or decide. No lists, no "
                 "markdown, no preamble."},
                {"role": "user", "content": text[:6000]}]}
    try:
        out = llm.chat(body, 60, role="quick")
        return out["message"]["content"].strip()
    except Exception:
        return " ".join(re.split(r"(?<=[.!?]) +", text)[:3])


@action("Read out the last message Claude Code (the coding assistant in the "
        "terminal) wrote. Only when the user mentions Claude or 'the last "
        "message'.",
        how="optional: 'full' to read all of it, 'summary' for the gist",
        needs=("claude",))
def read_claude(how="full"):
    # the session she just said was done, when there was one lately
    done = claudecode.LAST_DONE
    path = done["path"] if done["path"] and time.time() - done["at"] < 3600 else None
    try:
        _, text = claudecode.last_message(path)
    except claudecode.NoClaude as e:
        raise Sorry(str(e))
    spoken = claudecode.to_speech(text)
    if "sum" in clean(how or ""):
        spoken = summarize(spoken)
        return "Claude said", spoken, spoken
    return "Claude's last message", spoken[:300] + "…", spoken


def _send_to_claude(message):
    try:
        claudecode.send(message)
    except claudecode.NoClaude as e:
        commands.notify(str(e), message)
        return
    CLAUDE_ASKED[0] = time.time()
    commands.notify("Sent to Claude", message)


@action("Send a message (a prompt) to Claude Code, the coding assistant in "
        "the terminal. Only when the user explicitly says to tell, ask or "
        "message Claude.",
        message="optional: what to tell Claude, in the user's words",
        needs=("claude",), sends_off_device=True)
def tell_claude(message=""):
    # The model once took "Ask Sam what she's doing" for a message to
    # Claude and typed it into the terminal. Without Claude (or the
    # terminal) being named in what was said, this is not that.
    if not re.search(r"\b(?:%s|terminal|coding|code)" % CL, clean(commands.RAW)) and not PENDING:
        raise Sorry("I'm not sure who that's for. Say “text” and a name, or “tell Claude”.")
    # use the words as heard (capitals, punctuation), not the cleaned copy
    raw = re.search(r"\b" + CL + r"\b(?:'s)?(?: code)?[,:.]?\s*(.*)$", commands.RAW,
                    re.I | re.S)
    if raw and clean(raw[1]):
        message = raw[1].strip()
    if clean(message or ""):
        # what was meant, not how it was said: no second "Claude", no
        # "to/that", no "..., Delilah" on the end
        message = re.sub(r"^(?:%s\b(?:'s)?[,:.]?\s+|(?:to|that)\s+)+" % CL,
                         "", message, flags=re.I)
        message = message.strip()
        # "ask Claude for help" once sent Claude just "For help":
        # a request for help with nothing said yet means listen for it;
        # "for help with X" is the message "Help me with X"
        message = re.sub(r"^(?:for |to get )?(?:some )?help(?: me)? (?=with |on )",
                         "Help me ", message, flags=re.I)
        if re.fullmatch(r"(?:for |about |to )?(?:some |a little |a bit of |a )?"
                        r"(?:help|something|question|favou?r|sec(?:ond)?|minute|"
                        r"thing)(?: (?:please|real quick|quickly|now))?",
                        clean(message)):
            message = ""
        message = message[:1].upper() + message[1:]
    if clean(message or ""):
        _send_to_claude(message)
        return None
    try:
        claudecode.claude_window()          # fail now, not after dictating
    except claudecode.NoClaude as e:
        raise Sorry(str(e))
    voice.speak(persona.say("Listening for Claude"))
    DICTATION.put(_send_to_claude)
    return None
