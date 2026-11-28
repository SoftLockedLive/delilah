"""Talk to whichever brain is set, in one format.

Every model call in Delilah builds an Ollama-style /api/chat body
({"model", "messages", "tools", "options": {temperature, num_predict,
num_ctx}, "format": "json", "stream"}) and gets back Ollama's shape
({"message": {"content", "tool_calls"}}). For an "openai" brain the body is
translated to the OpenAI chat-completions format and the answer translated
back, so the rest of the code never needs to know which it was.

    chat(body, timeout, role="default")    -> {"message": {...}}
    stream(body, timeout, role="default")  -> yields text pieces as they arrive

Roles say which brain does which job (settings "roles", ROLES below):
"default" is the brain chosen; "texts" drafts texts (never a cloud brain
unless you set it so); "quick" small background jobs (summaries, picking
facts to remember); "voice" the live voice brain; "vision" looking at the
screen; "private" what every role uses in private mode. Each brain kind
has capabilities (KIND_CAPS; a brain's "caps" setting overrides them): a
role whose brain can't do what the request needs falls back to the
default brain.
"""

import json
import urllib.error
import urllib.request

import settings

# Parameters some OpenAI-format servers refuse (reasoning models take no
# temperature, older servers no max_completion_tokens...). When one is
# refused it is dropped and the call made again; remembered per model.
_refused = {}


# What each kind of brain can do. "tools": calls her actions; "stream":
# answers a piece at a time; "vision": takes images; "audio": hears and
# speaks itself (the live brain); "json": can be held to a JSON reply. A
# brain's own settings may say otherwise: "caps": ["tools", "stream"] for
# an Ollama model that can't see, or one that can (add "vision").
KIND_CAPS = {"ollama": ("tools", "stream", "json"),
             "openai": ("tools", "stream", "vision", "json"),
             "realtime": ("tools", "audio", "vision")}
# Which brain does which job (settings "roles" overrides any of them). None
# = the default brain. "vision" is the default brain when it can see, else
# none; "private" is what every role uses while private mode is on.
ROLES = {"default": None, "texts": "local", "private": "local", "quick": "local",
         "voice": "live", "vision": None}
ROLE_NEEDS = {"voice": {"audio"}, "vision": {"vision"}}
# Jobs that are on the local brain because of what they carry (their texts):
# when it fails they fail, they are never handed to a cloud brain instead.
PRIVATE_ROLES = {"texts", "private"}


def caps(conf):
    """The capabilities of one brain (its "caps" setting, else its kind's)."""
    own = conf.get("caps")
    if isinstance(own, (list, tuple)):
        return set(own)
    return set(KIND_CAPS.get(conf.get("kind"), ()))


def roles():
    """Every role -> the brain name set for it (None = the default brain)."""
    got = settings.load().get("roles")
    return {**ROLES, **(got if isinstance(got, dict) else {})}


def role_brain(role="default", needs=()):
    """The brain settings for one job, or None when no brain can do it
    (vision on a brain that can't see). needs: capabilities this request
    needs on top of the role's own (tools, json, ...)."""
    want = set(ROLE_NEEDS.get(role, ())) | set(needs)
    data = settings.load()
    if settings.get("private"):             # nothing to a cloud AI: a brain on this network
        name = roles().get("private") or "local"
        conf = settings.brain(name)
        if conf.get("kind") != "ollama":
            conf = settings.brain("local")
        return conf if want <= caps(conf) else None
    name = roles().get(role) if role != "default" else None
    if name and name != "default" and (name in data["brains"] or name == "local"):
        conf = settings.brain(name)         # ("local" is there even when not listed)
        if want <= caps(conf):
            return conf
    if role in PRIVATE_ROLES:               # never "the default" for these: that may be a cloud
        conf = settings.brain("local")
        return conf if want <= caps(conf) else None
    if role == "voice":                     # the voice brain is a live one or nothing
        return None
    conf = target()                         # the default brain (a text brain)
    return conf if want <= caps(conf) else None


def target():
    """The brain the model calls go to: the chosen one when it's a text
    brain, else the local one (the live brain is a voice session; its small
    jobs, like drafting texts, run on the local model)."""
    conf = settings.brain()
    if conf.get("kind") not in ("ollama", "openai"):
        conf = settings.brain("local")
    elif conf.get("kind") == "openai" and settings.get("private"):
        conf = settings.brain("local")      # private mode: nothing to a cloud AI
    return conf


def _post(url, body, headers, timeout):
    req = urllib.request.Request(url, json.dumps(body).encode(),
                                 {"Content-Type": "application/json", **headers})
    return urllib.request.urlopen(req, timeout=timeout)


# --- Ollama ------------------------------------------------------------------

def _ollama(conf, body, timeout):
    body = {**body, "model": conf["model"]}
    return _post(conf["url"].rstrip("/") + "/api/chat", body, {}, timeout)


# --- OpenAI format ----------------------------------------------------------

def _to_openai(conf, body):
    opts = body.get("options") or {}
    out = {"model": conf["model"], "messages": [],
           "stream": bool(body.get("stream"))}
    if "temperature" in opts:
        out["temperature"] = opts["temperature"]
    if "num_predict" in opts:
        # reasoning models count their thinking in this: leave room
        out["max_completion_tokens"] = max(int(opts["num_predict"]) * 4, 400)
    if body.get("tools"):
        out["tools"] = body["tools"]
    if body.get("format") == "json":
        out["response_format"] = {"type": "json_object"}
    if conf.get("reasoning"):
        out["reasoning_effort"] = conf["reasoning"]
    ids = []                                # tool-call ids waiting for results
    for n, m in enumerate(body.get("messages") or []):
        m = dict(m)
        if m.get("role") == "assistant" and m.get("tool_calls"):
            calls = []
            for i, c in enumerate(m["tool_calls"]):
                fn = c.get("function", {})
                args = fn.get("arguments") or {}
                cid = c.get("id") or "call_%d_%d" % (n, i)
                calls.append({"id": cid, "type": "function", "function": {
                    "name": fn.get("name"),
                    "arguments": args if isinstance(args, str) else json.dumps(args)}})
            ids = [c["id"] for c in calls]
            m = {"role": "assistant", "content": m.get("content") or None,
                 "tool_calls": calls}
        elif m.get("role") == "tool":
            m = {"role": "tool", "content": str(m.get("content") or ""),
                 "tool_call_id": ids.pop(0) if ids else "call_x"}
        else:
            m.pop("tool_name", None)
            m.pop("images", None)
        out["messages"].append(m)
    for p in _refused.get(conf["model"], ()):
        out.pop(p, None)
    return out


def _openai(conf, body, timeout):
    headers = {}
    k = settings.key(conf)
    if k:
        headers["Authorization"] = "Bearer " + k
    data = _to_openai(conf, body)
    url = conf["url"].rstrip("/") + "/chat/completions"
    for _ in range(3):
        try:
            return _post(url, data, headers, timeout)
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            bad = [p for p in ("temperature", "max_completion_tokens",
                               "reasoning_effort", "response_format")
                   if p in data and p in text]
            if e.code != 400 or not bad:
                raise RuntimeError("%s said %d: %s" % (conf["name"], e.code, text[:300]))
            _refused.setdefault(conf["model"], set()).update(bad)
            if "max_completion_tokens" in bad and "max_tokens" not in text:
                data["max_tokens"] = data["max_completion_tokens"]
            for p in bad:
                data.pop(p, None)
    raise RuntimeError("%s refused the request" % conf["name"])


def _from_openai(msg):
    calls = []
    for c in msg.get("tool_calls") or []:
        fn = c.get("function") or {}
        args = fn.get("arguments") or "{}"
        try:
            args = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            args = {}
        calls.append({"id": c.get("id"), "function": {"name": fn.get("name"),
                                                      "arguments": args}})
    out = {"role": "assistant", "content": msg.get("content") or ""}
    if calls:
        out["tool_calls"] = calls
    return out


# --- the two calls the rest of the code uses ---------------------------------

# Set when a call had to fall back to the local model; commands.handle()
# says it once ("OpenAI isn't answering, I'm on the local one").
NOTICE = [None]
NOTICE_BY = [None]              # ...in whose conversation (session.py): a phone's isn't said on the PC
_down = {"name": None, "until": 0.0}


def _notice(name):
    import session
    NOTICE[0], NOTICE_BY[0] = name, session.current()


def _fallback(conf, e):
    import time
    print("   brain %s failed (%s): local model instead" % (conf["name"], e), flush=True)
    _down.update(name=conf["name"], until=time.monotonic() + 60)
    _notice(conf["name"])
    return settings.brain("local")


def _pick():
    import time
    conf = target()
    if conf["name"] == "local":
        return conf
    if conf["kind"] == "openai" and conf.get("key") and not settings.key(conf):
        _notice(conf["name"])
        return settings.brain("local")      # its key file is missing
    if _down["name"] == conf["name"] and time.monotonic() < _down["until"]:
        return settings.brain("local")      # failed a moment ago: don't wait on it again
    return conf


def _chat(conf, body, timeout):
    if conf["kind"] == "openai":
        reply = json.load(_openai(conf, body, timeout))
        return {"message": _from_openai(reply["choices"][0]["message"])}
    return json.load(_ollama(conf, body, timeout))


def _needs(body):
    """The capabilities a request body needs."""
    need = set()
    if body.get("tools"):
        need.add("tools")
    if body.get("format") == "json":
        need.add("json")
    if any(m.get("images") for m in body.get("messages") or []):
        need.add("vision")
    return need


def _for_role(role, body):
    """The brain a role's request goes to. "default" is _pick() exactly as
    before (the chosen brain, local when it's down or has no key); another
    role is its own brain when that is a text brain that can do the
    request, else the default."""
    if role == "default":
        return _pick()
    conf = role_brain(role, _needs(body))
    if conf is None or conf.get("kind") not in ("ollama", "openai"):
        # (a texts job never goes to the default brain: that may be a cloud)
        return settings.brain("local") if role in PRIVATE_ROLES else _pick()
    if conf["name"] == "local":
        return conf
    if conf["kind"] == "openai" and conf.get("key") and not settings.key(conf):
        return settings.brain("local")      # its key file is missing
    return conf


def chat(body, timeout=60, local=False, role="default"):
    """role: which job this is (ROLES): "texts" for drafting texts (the
    local brain: they must not go to a cloud AI), "quick" for small jobs.
    local=True is the old name for role="texts"."""
    if local:
        role = "texts"
    conf = _for_role(role, body)
    body = {**body, "stream": False}
    try:
        return _chat(conf, body, timeout)
    except Exception as e:
        if conf["name"] != "local":
            return _chat(_fallback(conf, e), body, timeout)
        if role == "default" or role in PRIVATE_ROLES or settings.get("private"):
            raise
        # A small job on the local brain, which isn't answering: the
        # default brain does it instead, as before roles existed.
        other = _pick()
        if other["name"] == "local":
            raise
        print("   local brain failed for a %s job (%s): %s instead" % (role, e, other["name"]),
              flush=True)
        return _chat(other, body, timeout)


def _stream(conf, body, timeout):
    if conf["kind"] == "openai":
        for line in _openai(conf, body, timeout):
            line = line.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            try:
                choices = json.loads(line[5:]).get("choices") or [{}]
            except ValueError:
                continue
            piece = (choices[0].get("delta") or {}).get("content")
            if piece:
                yield piece
        return
    for line in _ollama(conf, body, timeout):
        piece = (json.loads(line).get("message") or {}).get("content") or ""
        if piece:
            yield piece


def stream(body, timeout=60, role="default"):
    conf = _for_role(role, body)
    body = {**body, "stream": True}
    try:
        pieces = _stream(conf, body, timeout)
        first = next(pieces, None)          # a dead server fails here, before
    except Exception as e:                  # anything has been said
        if conf["name"] == "local":
            raise
        conf = _fallback(conf, e)
        pieces = _stream(conf, body, timeout)
        first = next(pieces, None)
    if first is not None:
        yield first
        yield from pieces


def agent_wanted():
    """Whether the brain in use runs the one-model agent loop."""
    return bool(_pick().get("agent"))


def ctx():
    return int(_pick().get("ctx") or 8192)
