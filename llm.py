"""Talk to whichever brain is set, in one format.

Every model call in Delilah builds an Ollama-style /api/chat body
({"model", "messages", "tools", "options": {temperature, num_predict,
num_ctx}, "format": "json", "stream"}) and gets back Ollama's shape
({"message": {"content", "tool_calls"}}). For an "openai" brain the body is
translated to the OpenAI chat-completions format and the answer translated
back, so the rest of the code never needs to know which it was.

    chat(body, timeout)    -> {"message": {...}}
    stream(body, timeout)  -> yields text pieces as they arrive
"""

import json
import urllib.error
import urllib.request

import settings

# Parameters some OpenAI-format servers refuse (reasoning models take no
# temperature, older servers no max_completion_tokens...). When one is
# refused it is dropped and the call made again; remembered per model.
_refused = {}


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
_down = {"name": None, "until": 0.0}


def _fallback(conf, e):
    import time
    print("   brain %s failed (%s): local model instead" % (conf["name"], e), flush=True)
    _down.update(name=conf["name"], until=time.monotonic() + 60)
    NOTICE[0] = conf["name"]
    return settings.brain("local")


def _pick():
    import time
    conf = target()
    if conf["name"] == "local":
        return conf
    if conf["kind"] == "openai" and conf.get("key") and not settings.key(conf):
        NOTICE[0] = conf["name"]
        return settings.brain("local")      # its key file is missing
    if _down["name"] == conf["name"] and time.monotonic() < _down["until"]:
        return settings.brain("local")      # failed a moment ago: don't wait on it again
    return conf


def _chat(conf, body, timeout):
    if conf["kind"] == "openai":
        reply = json.load(_openai(conf, body, timeout))
        return {"message": _from_openai(reply["choices"][0]["message"])}
    return json.load(_ollama(conf, body, timeout))


def chat(body, timeout=60, local=False):
    """local=True: always the "local" brain, whatever is chosen (used for
    drafting texts, which must not go to a cloud AI)."""
    conf = settings.brain("local") if local else _pick()
    body = {**body, "stream": False}
    try:
        return _chat(conf, body, timeout)
    except Exception as e:
        if conf["name"] == "local":
            raise
        return _chat(_fallback(conf, e), body, timeout)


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


def stream(body, timeout=60):
    conf = _pick()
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
