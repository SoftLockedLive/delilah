# Delilah architecture: where it stands and where it goes

Status: proposal for review (28 Nov 2026). Progress is in section 11.
Short on purpose: what's good, what's in the way, the few interfaces worth
adding, the order, and the decisions the owner has to make.

## Decisions already made

- **Linux + Android first.** Windows, macOS and iOS are not targets now; the
  design just must not block them.
- **The phone works without the PC.** It gets its own brain (a cloud AI it
  calls directly) plus offline basics (music, volume, time and other small
  phone tasks). Pairing with the PC adds PC actions and PC data; it is not
  required.
- **Incremental.** No rewrite, no new services, no new dependencies. Each
  step ships on its own and keeps today's behaviour.
- **Python stays the PC core.** The phone stays Kotlin. They share contracts
  and test phrases, not code.

## 1. How it works today (one screen)

```
 mic ─► wake.py (keyword spotter) ─► speaker.py (whose voice) ─► Whisper (delilah.py Ears)
                                                                        │ text
                          rules (commands.RULES) ◄──────────────────────┤
                          brain (llm.py / realtime.py, tools = ACTIONS) ◄┘ if no rule
                                         │
                ACTIONS registry ── actions/*.py, plugins, planner provider
                                         │
          voice.py (Kokoro) ◄────────────┴────► status file ─► hud.py + face.py, Waybar chip
 proactive.py + modes.py ── heads-ups (Claude hooks, notifications, calendar, nudges)
 webserver.py ── settings page (web/, webapi.py), phone talk + pairing ─► a Session per device
 Android app ── own rules for music/volume/time, talks to webserver.py when paired
```

About 14,000 lines of Python. `commands.py` (2,200) is the hub: rules,
the agent loop, the action registry, conversation state, `notify()`/`status()`.

## 2. What is good and should be kept

- **A fixed action registry, rules first.** She can only do what's in
  `ACTIONS`; common phrases never reach a model. This is the safety model
  and the speed model. Keep it.
- **One settings file with defaults** (`settings.py`), re-read on change.
- **The seams that already exist:** brains as data (`brainconf.py`), the
  planner provider interface (`providers/`), plugins (`settings["plugins"]`),
  skills as recipes, `face.py` as the single source of her look.
- **The phone link:** pairing with a pinned certificate, per-device tokens,
  a conversation per device (once `chat.py` workers, now in-process
  sessions) so a phone's conversation is separate and never speaks on the PC; lock-screen rule (locked = phone-only commands).
- **Privacy defaults that are already right:** texts drafted by the local
  model only; typing/keys only from spoken rules, never a model's choice.
- **Tests that use the real pipeline:** `tests/replay.py` (the owner's own
  recordings), `tests/agenteval.py`, the speed log.

## 3. What is in the way (most important first)

1. **Linux calls are spread through the actions.** `hyprctl`, `wpctl`,
   `playerctl`, `makoctl`, `grim`, `kdeconnect-cli`, `notify-send` are called
   directly from `actions/pc.py` (~22 places), `actions/media.py`,
   `commands.py`, `proactive.py`, `texts.py`. There is no seam where another
   desktop (KDE, GNOME, Windows) could plug in, and actions can't be tested
   without a live Hyprland session.
2. **Global state in `commands.py`.** The conversation, the pending yes/no
   question, `notify`, `status` are module globals; `chat.py` works by
   replacing `commands.notify` for its whole process. It works, but every
   new entry point (phone, page, a second phone) needs a new process, and
   it's the hardest part of the code to change safely.
3. **Actions don't say what they need.** Availability is guessed
   (`not_set_up()`), confirmation is hand-written per action (`PENDING`),
   nothing records "needs a desktop", "sends data off the PC" or "runs on
   Android too". So the brain can be offered an action the device can't do.
4. **Brains are three hard-coded kinds** (`ollama`, `openai`, `realtime`)
   chosen by `if kind == ...`, with no record of what each can do (tools,
   vision, streaming, audio). "Use the local model for this" is a one-off
   flag (`llm.chat(local=True)`), not a setting.
5. **Phone and PC duplicate logic with no shared contract.** The phone has
   its own rule matcher, face port and presence logic in Kotlin. That
   duplication is acceptable (different languages), but nothing stops them
   drifting apart.
6. **The phone has no brain of its own.** Without the PC it only does
   music, volume and time.

## 4. The target, kept small

```
 Core (Python, PC)                         Phone runtime (Kotlin)
  ├─ Session (one conversation, its        ├─ offline rules (music, volume, time,
  │   pending question, how to speak)      │   timers, alarms, ...)
  ├─ Actions (registry + metadata)         ├─ own brain (cloud, user's key)
  ├─ Brains (registry + capabilities       ├─ phone actions (Android intents)
  │   + roles)                             └─ PC as an optional remote:
  ├─ Heads-ups (events → modes → speech)        "this needs the PC" → webserver.py
  └─ Settings
 Adapters (per platform, PC)
  ├─ desktop: windows, apps, workspaces, screenshot, lock, typing
  ├─ media: play/pause/next, volume, audio outputs
  ├─ notify: show a notification, read the notification list
  └─ phone link: send a text (KDE Connect today)
 Contracts shared by both: actions.json (ids, params, needs, confirm),
 tests/phrases.json (phrase → expected action), docs/SERVER-API.md
```

## 5. The interfaces worth adding

**Action metadata** (extends today's `@action`, backwards compatible):

```python
@action("Skip, pause or play the music.",
        do="one of: play, pause, next, previous",
        needs=("media",),          # adapter capabilities it requires
        confirm=False,             # True: she asks first (today's PENDING cases)
        sends_off_device=False)    # True: content may go to a cloud service
def media(do): ...
```
The tool list offered to a brain = actions whose `needs` the current device
has. `actions.json` is generated from this registry for the phone and docs.

**Adapters** (plain Python classes, one module per platform):

```python
class Media:            # adapters/linux.py implements it with playerctl / wpctl
    def control(self, do: str) -> None: ...
    def volume(self, change: str) -> int: ...
    def outputs(self) -> dict[str, str]: ...
class Desktop: ...      # windows, apps, workspaces, screenshot, lock, type_text
class Notify: ...       # show(title, body), recent() for heads-ups
```
`settings["platform"]` picks the module; a `fake` adapter records calls for
tests. Today's code moves behind these one area at a time.

**Brains with capabilities and roles:**

```python
class Brain:
    caps: set[str]          # {"tools", "stream", "vision", "audio", "json"}
    def chat(self, messages, tools=None, stream=False): ...
```
Kinds stay data in settings (`ollama`, `openai`-compatible covers OpenAI,
Anthropic, Gemini, OpenRouter, llama.cpp server, LM Studio; `realtime`).
Roles replace one-off flags:

```json
"roles": {"default": "openai", "private": "local", "texts": "local",
          "quick": "local", "voice": "live", "vision": "openai"}
```
A role whose brain lacks a needed capability falls back to `default`, and
`private` mode maps every role to a local brain.

**Session** (replaces the globals in `commands.py`, done last): one object
per conversation holding its history, pending question and a `say()`
callback. The voice loop, each phone and the settings page each get one, in
one process. Until then the `chat.py` workers stay.

## 6. Phone without the PC

- **Offline, always:** the rule set the app already has (music, volume,
  time) plus timers, alarms, a stopwatch and opening apps, using Android
  intents. Spoken with Android's text-to-speech.
- **Its own brain:** an OpenAI-compatible client with the user's key, stored
  with the Android Keystore. Used when the PC isn't reachable (or set to
  always). It gets the phone's own actions as tools, not the PC's.
- **With the PC paired:** requests that need PC actions or PC data (school,
  calendar, notes, Claude, the desktop) go to `webserver.py` as today.
- **Sync (later, optional):** the phone reads USER.md, notes and the
  personality from the PC when paired, read-only at first. No server needed
  in between.

## 7. Security boundaries

- **What leaves a device** is decided by roles: texts, email and anything
  marked `sends_off_device` only go to a cloud brain if its role allows it;
  private mode allows none.
- **Typing and key presses** stay rule-only.
- **Plugins run with full rights** (they're Python in her process). There is
  no sandbox; document it, and show loaded plugins on the settings page.
- **Phone:** locked = phone-only commands and nothing sent; tokens revocable
  from both sides; the cloud key never leaves the phone.
- **Settings page and phone API:** as in `docs/SERVER-API.md`.

## 8. Testing

- `tests/phrases.json`: one phrase list with expected actions, run by both
  the Python rules and the Kotlin rules (stops drift).
- The `fake` adapter: actions tested without Hyprland.
- Keep `replay` (real voice), `agenteval` (brains), the speed log; add a
  check that every action's `needs` is met on the platform it claims.

## 9. Order (each step ships alone)

1. **Action metadata** (`needs`, `confirm`, `sends_off_device`) + generated
   `actions.json` + `tests/phrases.json`. No behaviour change.
2. **Adapters, media first** (smallest), then notify, then desktop; the
   fake adapter and tests come with each.
3. **Brain capabilities + roles**, replacing `local=True`.
4. **Phone runtime:** offline tasks (timers, alarms), its own brain, the
   shared phrase tests in Kotlin.
5. **Session object** replacing `commands.py` globals (largest; after the
   tests from steps 1–2 exist).
6. **Optional sync** of profile/notes to the phone.
7. Later, if wanted: KDE/GNOME adapters, then Windows.

## 10. Decisions (made 28 Nov 2026)

1. **The phone's own brain:** OpenAI's small model (gpt-5.4-mini) through
   the same OpenAI-compatible client. The key is the user's: they can paste
   it on the phone, or the PC can hand its key over during pairing (opt-in,
   over the pinned connection; stored with the Android Keystore). Paying
   per request from the phone is accepted.
2. **Offline phone tasks:** music, volume, time and date (have), plus timers,
   alarms, a stopwatch, the flashlight, opening an app, and battery level.
3. **Roles defaults:** `default` = the chosen brain; `texts`, `private` and
   `quick` = local; `voice` = live; `vision` = the default brain if it can see,
   else none.
4. **Plugins:** full rights, listed on the settings page with what each one
   adds.
5. **Sync:** the phone copies the profile (USER.md), personality, name and
   notes from the PC when paired, read-only; history stays on each device.

## 11. Progress

- **Step 1, action metadata: done** (branch arch-steps). `@action` takes
  `needs`, `confirm`, `sends_off_device`; the capability names are
  `commands.CAPABILITIES`; `device_caps()` says which this device has and
  `not_set_up()` is now worked out from the actions' `needs` (the tool
  lists offered to every brain are byte-for-byte the same as before).
  `docs/actions.json` (`delilah actions --json`, regenerated by
  `tests/test_actions_json.py --write`), `tests/phrases.json` +
  `tests/test_phrases.py` (155 phrases, every rule-reached action; 29
  marked `"phone"`).
- **Step 2, adapters: done for media, volume, audio outputs and
  notifications; desktop helpers moved.** `adapters/` (`base.py` the
  interface, `linux.py`, `fake.py`; `settings["platform"]`, default
  `linux`). Behind it now: every playerctl / wpctl / pactl call (the media,
  volume and audio_output actions, holding the music while she listens,
  "is it on headphones"), every notify-send and makoctl call (her
  notifications, texts on screen, reading the notification list), and the
  shared desktop helpers: `hyprctl dispatch` (`commands.hypr`), Hyprland
  detection (`on_hyprland`), monitors / clients / the active window, grim
  screenshots, launching programs (uwsm / gtk-launch / gio). The same
  argv as before (tests/test_adapters.py; a side-by-side run of 40 action
  calls against the old and new code with every program faked gave the
  identical list of commands).

  Still calling programs directly (TODO, in order of use):
  1. The window data shape: `Desktop.monitors()/clients()/active_window()`
     return Hyprland's JSON and `actions/pc.py` reads its keys (address,
     workspace.id, activeWorkspace). A second desktop needs a neutral
     window record (id, app, title, workspace, monitor) first.
  2. `close_app` off Hyprland (`pkill -TERM -i -x`), typing and keys
     (`wl-paste`/`wl-copy` + evdev uinput in `actions/pc.py`).
  3. `find_file` (`fd`, `nautilus --select`), `pc_status` (`sensors`,
     `nvidia-smi`, /proc).
  4. Lock detection in `proactive.py` (`pgrep hyprlock / swaylock`), the
     HUD-running check (`systemctl --user is-active`), sounds (`paplay` in
     `cue_sound`, the live voice player in `realtime.py`).
  5. The phone link (`kdeconnect-cli`, busctl in `texts.py`,
     `webserver.py`): a `PhoneLink` adapter.
  6. Separate processes not moved: `hud.py` and `webapi.py` read
     `hyprctl monitors` themselves (webapi with its own timeout),
     `extras/waybar/delilah-chip.py` runs notify-send.
  7. `device_caps()` still checks Hyprland through `on_hyprland()`; the
     other capability checks are settings, not platform, and stay there.

- **Step 3, brain capabilities and roles: done.** `llm.KIND_CAPS`
  (ollama: tools, stream, json; openai: + vision; realtime: tools, audio,
  vision; a brain's `"caps"` overrides), `llm.ROLES` / settings `"roles"`
  with the defaults of decision 3, `llm.role_brain(role)`, and
  `llm.chat(..., role=...)` / `llm.stream(..., role=...)`. `local=True`
  became `role="texts"` (the old keyword still works). Summaries of
  Claude's replies and memory extraction use `role="quick"` (local; the
  default brain steps in only when the local one fails, never in private
  mode); `texts` never falls back to a cloud brain. `realtime.live_name()`
  follows the `voice` role. The settings page shows the roles read-only
  (Brains tab, "Which brain does what"); `delilah settings` prints them.
  Not routed by role yet: `vision` has no caller (screen questions go to
  Claude Code or the live brain itself); `parse_event` (adding a calendar
  event) still uses the default brain.

- **Step 5, the Session object: done** (branch session-step).
  `session.py`: `Session` holds one conversation (`convo`/`convo_at`,
  `history`, `pending`, `raw`, `follow_up`, `follow_soft`, `claude_only`,
  `done`, `end_after`, `text_sent`, `enroll`/`enroll_other`, `dictation`,
  `said`, `private_show`, `deep_until`, `confused`, `stream`) and how it
  answers: `say(text)`, `show(title, body, ...)` (what `commands.notify()`
  did), `status(...)`, `aloud` (her real voice: streaming, ticks, "stop"),
  `hear` hooks, `spawn()` (a thread that stays in the session).
  `commands.current()` is the session of the request being handled (a
  contextvar; `commands.handle(text, session=s)` or `with session.use(s)`),
  and outside any request the voice session `commands.VOICE` (speaker,
  HUD, notifications; `HEARD` is its hooks list). `session.text(name)` is a
  session whose outputs are lines (`s.out.take()`). The old names
  (`commands.PENDING`, `CONVO`, `FOLLOW_UP`, `DEEP_UNTIL[0]`, `RAW`,
  `STREAM`, `_convo_at` ...) still work and follow the current session
  (module `__getattr__` + live proxies, so `from commands import PENDING`
  in a plugin does too); assigning `commands.RAW`/`STREAM`/`_convo_at` sets
  the current session's, rebinding a container name raises. Writers moved
  to the API: delilah.py (`VOICE.stream`), realtime.py (`commands.keep()`,
  `VOICE.quiet` instead of patching `commands.notify`, its threads keep
  the session), chat.py (no more patching of `commands.notify` /
  `voice.speak`: a text session), actions/*.py (`current().pending` ...;
  their direct `voice.speak`/`voice.stop` calls are `current().say()` /
  `stop_talking()`).
  `webserver.py` answers each device in its own process now (`Chats`: a
  text session per device key, `chat.ask()` in a thread, given up on after
  150 s); `"web": {"chat_workers": true}` keeps the old chat.py processes.
  Tests: `tests/test_session.py` (interleaved sessions, outputs, the old
  names, the server with two devices at once).
  Still global, on purpose: `MODEL`/`NUM_CTX`/`AGENT` (re-set from settings
  before every request, the same for everyone), `HEARD`/`SERVICE`/the HUD
  status (the voice session's, the PC's), `CLAUDE_ASKED` (Claude Code is
  the PC's), high mode (a file), notes, modes. A brain fallback notice
  (`llm.NOTICE`) records which session it happened in, so a phone's isn't
  said on the PC.
