"""One conversation with her: what was said, the question she is waiting on,
and how she answers (out loud on the PC, or as lines of text for a phone).

The voice loop (delilah.py) has one session, commands.VOICE, whose outputs
are her voice, the HUD and the desktop notifications. Each paired phone and
the settings page get a text session of their own (webserver.py, chat.py):
the same commands.handle(), but what she would say comes back as lines, and
a phone's "want to hear it?" or text draft can't be answered by the PC's
microphone (or the other way round).

    s = session.text("phone-1")
    with session.use(s):            # or commands.handle(text, session=s)
        commands.handle("text sam I'm on my way")
    s.out.take()                    # [{"text": "...", "detail": ""}]

commands.current() is the session of the request being handled (a
contextvar, set around handle()); outside any request (the voice loop,
heads-ups in proactive.py) it is the voice session. Threads started for a
request with Session.spawn() stay in its session; a plain threading.Thread
starts in the voice session.
"""

import collections
import contextlib
import contextvars
import queue
import re
import threading

_CURRENT = contextvars.ContextVar("delilah_session", default=None)
DEFAULT = [None]                # the voice session (commands.py sets it)


def current():
    """The session of the request being handled; the voice session otherwise."""
    return _CURRENT.get() or DEFAULT[0]


@contextlib.contextmanager
def use(session):
    """Run a block as this session (None: leave it as it is)."""
    if session is None:
        yield current()
        return
    token = _CURRENT.set(session)
    try:
        yield session
    finally:
        _CURRENT.reset(token)


class Silent:
    """Stands in for voice.Stream where nothing is spoken."""
    def __init__(self, *a, **k):
        pass

    def feed(self, piece):
        pass

    def close(self):
        pass


class Session:
    """One conversation's state and outputs.

    say(text, name=None, force=False): something said right now ("Let me
      find out.").
    show(title, body="", cue=False, aloud=True, say=None): her answer to a
      request (what commands.notify() did): shown and said.
    status(state=None, who=None, **more): the HUD / Waybar state; None for
      a session that has no HUD (a phone).
    aloud: this session's outputs are the PC's speakers (the voice loop):
      replies may be streamed into her voice, "working" ticks play, "stop"
      stops her voice. A text session never touches the PC's voice.
    hear: callbacks(role, text) for every remembered line (history.py,
      memory.py); the voice session uses commands.HEARD.
    """

    def __init__(self, name, say=None, show=None, status=None, aloud=False, hear=None):
        self.name = name
        self._say, self._show, self._status = say, show, status
        self.aloud = aloud
        self.stream = False         # speak model replies as they're written (delilah.py)
        self.quiet = False          # the live voice is talking: nothing said here (realtime.py)
        self.hear = [] if hear is None else hear
        self.lock = threading.RLock()   # one request at a time (webserver.py)
        self.extra = {}             # what a caller keeps per session (chat.py)
        self.reset()

    def reset(self):
        # the running conversation (commands.convo()), and when it was last added to
        self.convo = collections.deque(maxlen=24)
        self.convo_at = 0.0
        self.history = collections.deque(maxlen=3)   # (what was said, what was done)
        self.pending = {}           # an offer she made and is waiting on
        self.raw = ""               # the sentence being handled, as it was heard
        self.follow_up = threading.Event()   # keep listening for a reply
        self.follow_soft = threading.Event()  # ...she only stays near, nothing asked
        self.claude_only = threading.Event()  # only words about Claude's reply
        self.done = threading.Event()        # the conversation just ended (the beep)
        self.end_after = threading.Event()   # "not now" to a heads-up offer
        self.text_sent = threading.Event()   # a text just went out
        self.enroll = threading.Event()      # "learn my voice": needs the microphone
        self.enroll_other = None             # ...or whose voice instead
        self.dictation = queue.Queue()       # "message Claude": the next words are it
        self.said = None            # a reply already spoken while it was written
        self.private_show = None    # shown instead of the words of a text being read
        self.deep_until = 0.0       # follow-ups go to the bigger model until then
        self.confused = 0           # replies in a row she couldn't make sense of

    def __repr__(self):
        return "<Session %s>" % self.name

    # --- outputs ---------------------------------------------------------------
    def say(self, text, name=None, force=False):
        if self.quiet or not self._say:
            return
        with use(self):
            self._say(text, name, force)

    def show(self, title, body="", cue=False, aloud=True, say=None):
        if self.quiet:
            aloud, say = False, None
        try:
            if self._show:
                with use(self):
                    self._show(title, body, cue, aloud, say)
        finally:
            self.said = None

    def status(self, state=None, who=None, **more):
        if self._status:
            self._status(state, who, **more)

    def voice_stream(self):
        """Where a reply goes while it is being written (stream=True)."""
        if self.aloud and not self.quiet:
            import voice
            return voice.Stream()
        return Silent()

    def fresh(self):
        """A new request: an earlier "stop" no longer mutes her."""
        if self.aloud:
            import voice
            voice.fresh()

    def stop_talking(self):
        """"Stop": her voice stops now. True if she was talking."""
        if not self.aloud:
            return False
        import voice
        return voice.stop()

    def spawn(self, target, *args):
        """A thread that stays in this session (an action's later line goes
        to the same place as its first)."""
        def run():
            with use(self):
                target(*args)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t


class Lines:
    """A text session's outputs: what she would have said, as lines.
    (What chat.py used to do by replacing commands.notify for its process.)"""

    def __init__(self):
        self.lines = []
        self.lock = threading.Lock()

    def add(self, text, detail=""):
        text = " ".join(str(text or "").split())
        detail = str(detail or "").strip()
        if not text:
            return
        with self.lock:
            if self.lines and self.lines[-1]["text"] == text:
                return
            self.lines.append({"text": text, "detail": "" if detail == text else detail})

    def say(self, text, name=None, force=False):
        self.add(text)                      # "Let me find out."

    def show(self, title, body="", cue=False, aloud=True, say=None):
        import persona
        import llm
        s = current()
        s.private_show = None               # the phone shows its own words
        if llm.NOTICE_BY[0] is s:           # a brain fell back during this chat: not said on the PC
            llm.NOTICE[0] = llm.NOTICE_BY[0] = None
        if cue:
            return
        # the body is either the user's own words in quotes (not worth showing
        # back) or the detail of the answer (a homework list, a file path)
        text, detail = say or persona.say(title), "" if body.startswith("“") else body
        if "\n" in detail.strip():             # a list: said in one line, then shown
            text = re.split(r"(?<=[.!?]) ", text)[0]
            if text[:8] == detail.strip()[:8]:  # no summary, just the list read out
                text = title
        elif say and detail:                    # the written form reads better than
            text, detail = detail, ""           # the spoken one ("36°C", not "36 degrees")
        self.add(text, detail)

    def take(self):
        with self.lock:
            got, self.lines[:] = list(self.lines), []
        return got


def text(name, hear=None):
    """A session that answers in text (a phone, the settings page, chat.py).
    Its lines: session.out.take()."""
    out = Lines()
    s = Session(name, say=out.say, show=out.show, status=None, aloud=False, hear=hear)
    s.out = out
    return s
