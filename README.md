<p align="center">
  <img src="design/logo-typewriter.png" alt="Delilah, drawn as typewriter text" width="300">
</p>

# Delilah

A desktop voice assistant for Linux. Say **"hey Delilah"** (the name is a
setting), say what you want, and the PC does it and answers out loud.

- **Local ears**: Whisper (faster-whisper) reads what you say, on an NVIDIA
  GPU if you have one, else on the CPU. A tiny always-on keyword spotter
  listens for her name, so idle listening costs about 1% of a core.
- **Local voice**: Kokoro text-to-speech, a dozen English voices.
- **Swappable brains**: a local model through Ollama (the default), any
  OpenAI-compatible API (OpenAI, Gemini, OpenRouter, Anthropic, LM Studio,
  vLLM...), or OpenAI's realtime voice-to-voice model. If a brain stops
  answering she falls back to the local one and says so.
- **A fixed list of actions**: she can only do what is written in
  `actions/` (open and arrange apps, search, music and volume, timers,
  weather, notes, texts, Claude Code...). No brain can run anything else.
- **Skills**: step-by-step recipes made of those actions ("game night" =
  open Discord, open Steam, ask which game). Teach new ones by voice.
- **Memory**: "remember that...", plus a few facts she picks up from
  conversations, a `USER.md` profile you edit, and a searchable history.
- **Modes**: normal, gaming, focus, quiet. Gaming turns on by itself while a
  game runs: no pop-ups, and she asks before reading a message out.
- **Private texts**: texting through your phone (KDE Connect), drafted by
  the local model in your own style, sent only after you say "send it";
  their words are spoken but never put on screen.
- **She only listens to you**: a voice print of your voice (learned in two
  minutes) keeps the TV, friends on a call and other people from waking her.
- **A HUD** with her face drawn as text, and a Waybar chip (both optional).
- **Her own settings page and phone app server**: HTTPS from the running
  service, for a browser on this PC or a phone you paired with a code. No
  domain, no cloud: the phone pins this PC's certificate.
- **Timing and replay tests**, so you can tell whether a change made her
  slower or worse at hearing you.

It was built on Arch-family Linux with Hyprland, PipeWire and mako, and
those are where everything works. The core (listening, talking, brains,
apps, music, timers, weather, notes, memory, skills, texts) only needs Linux
with PipeWire or PulseAudio and a systemd user session; the desktop-specific
parts switch themselves off elsewhere (see
[Desktop-specific parts](#desktop-specific-parts)).

## Requirements

Must have:

- Linux with a **systemd user session** and **PipeWire** (with
  `pipewire-pulse`) or **PulseAudio**: `parec`, `paplay`, `pactl`
  (`pulseaudio-utils` or `libpulse` on most distributions).
- **[uv](https://docs.astral.sh/uv/)** (it fetches Python 3.12 for the
  `.venv`).
- A microphone. A USB desk mic or headset works far better than a laptop's
  built-in one.
- About 2.5 GB of disk: ~400 MB of models here, ~1 GB of Whisper models in
  `~/.cache/huggingface`, plus the packages. `--gpu` adds ~1 GB.
- A brain: **[Ollama](https://ollama.com)** with a model that can call
  tools (default `qwen3.5:9b`, about 6 GB of VRAM or RAM), or an API key
  for a cloud brain.

Good to have (each one turns on more of her):

| program | what it is for |
|---|---|
| `wpctl` (wireplumber) | volume |
| `playerctl` | play / pause / next, and pausing music while she listens |
| `notify-send` (libnotify) | her lines as notifications |
| an NVIDIA GPU + `--gpu` | Whisper large-v3-turbo: ~0.3 s to read a command instead of 1-5 s |
| `hyprctl` (Hyprland) | moving windows between monitors and workspaces, "look at my screen" |
| `makoctl` (mako) | reading notifications aloud, hiding the words of texts |
| `grim` | screenshots, "what's on my screen" |
| `wl-copy` (wl-clipboard) + `/dev/uinput` access | "type ..." into a window |
| `fd` | "find my file called ..." |
| `kdeconnect-cli` (KDE Connect) | texting from your phone; `delilah pair --send` |
| `openssl` | the certificate of her settings page and phone server |
| [Tailscale](https://tailscale.com) | talking to her from the phone away from home |
| `claude` ([Claude Code](https://claude.com/claude-code)) | hard questions, coding tasks, "Claude's done" heads-ups |
| GTK 3, gtk-layer-shell, PyGObject, pycairo (system packages) | the HUD |
| Waybar + fuzzel | the status chip |

## Install

```sh
git clone <this repo> ~/delilah
cd ~/delilah
scripts/install.sh            # add --gpu, --hud, --echo-cancel, --waybar as you like
ollama pull qwen3.5:9b        # the default local brain
delilah check                 # what is found and what is missing
```

`scripts/install.sh` installs only into your home folder (no sudo):

1. `.venv` with uv and the pinned `requirements.txt` (`requirements-gpu.txt`
   too with `--gpu`).
2. The models, with `scripts/fetch-models.sh`, from their official release
   pages, each checked against a SHA-256: Kokoro v1.0 (her voice), the
   sherpa-onnx zipformer gigaspeech 3.3M keyword spotter (her name) and the
   WeSpeaker CAM++ VoxCeleb model (your voice print).
3. The Whisper models, downloaded once from Hugging Face.
4. A `delilah` command in `~/.local/bin`.
5. systemd user units from `systemd/` (the repo path filled in), enabled and
   started unless `--no-start`: her service (which notifies when it
   crashes for good), the daily check's timer, and the nightly backup timer
   only when `"backup": {"to": ...}` is set (see [Backups](#backups) and
   [When something breaks](#when-something-breaks)).
   `scripts/install.sh --units` does only this step again.

For typing into windows she makes a virtual keyboard on `/dev/uinput`,
which needs a udev rule or the `input` group, e.g.
`KERNEL=="uinput", GROUP="input", MODE="0660"` in
`/etc/udev/rules.d/60-uinput.rules` and your user in `input`. Skip it if you
don't want that action.

## Updating

```sh
delilah update --check        # is there a new version? (git fetch + the list)
delilah update                # shows what's new, asks, then does it
```

For a git install (the `git clone` above). It refuses while files she
tracks have local changes (it lists them), and never runs as root. Then:
`git pull --ff-only`; `uv pip install -r` into `.venv` when a
`requirements*.txt` changed (the GPU one only if it was installed); the
fast unit tests (`tests/test_*.py`); installed units from `systemd/` that
changed are rendered again; and a restart of the services that run
(`delilah`, the HUD; echo cancel only when its unit changed). She then has
90 seconds to come back healthy: the service active, her web server
answering on its port, and no `Traceback` in her new log lines.

If the tests fail she stays on the old commit and nothing is restarted. If
she doesn't come back healthy she is rolled back to the old commit (and its
packages), restarted again, and the new version's last log lines are
printed. `--yes` skips the question (for scripts).

## Backups

```sh
delilah backup --to /mnt/nas/delilah     # one now (any folder)
delilah restore /mnt/nas/delilah/delilah-2026-11-28-0230.tar.gz
```

Every night, once you set a folder in `settings.json` and run
`scripts/install.sh --units` (it turns the timer on; again after changing
`"at"`):

```json
"backup": {"to": "/mnt/nas/delilah", "keep": 14, "keys": false, "at": "02:30"}
```

A backup is one `delilah-YYYY-MM-DD-HHMM.tar.gz` (mode 600) of
`~/.config/delilah` (settings, voice print, the voices she learned as not
you, `USER.md`, skills, notes, the planner file, text names, the paired
phones list) and `~/.local/share/delilah` (history, timing log, replay
recordings). The newest `keep` stay; she only ever deletes her own dated
archives.

**API keys are not in it** (`*.key`), nor her web server's private key and
certificate, unless `"keys": true` or `--with-keys`. The destination is
often a network share that other people or machines can read: leave keys
out unless that folder is yours alone. Without them a restored install needs
its key files again, and the phones pair again (the server makes a new
certificate, and the phones pin the old one).

Point `"to"` at a folder *inside* the share. When it isn't there (the share
isn't mounted, an automount times out) the night is skipped: no folder is
made on the local disk, one notification a day says so, and the timer
carries on. Persistent: a night the PC was off is made up at the next start.

`delilah restore ARCHIVE` lists what it holds and asks, stops the service,
saves the files it is about to replace in
`~/.local/share/delilah/before-restore/` (so a restore can be undone with
another restore), puts the archive's files back and starts her again. Files
that aren't in the archive are left as they are.

## When something breaks

Three things watch her, and stay quiet while all is well:

- **A crash she doesn't get over.** systemd restarts her after a crash.
  If she crashes again and again (5 starts within 5 minutes) it gives up,
  and `delilah-failed@.service` (`OnFailure=` on `delilah.service`) sends a
  desktop notification: "Delilah stopped (crashed): see journalctl --user
  -u delilah".
- **The Waybar chip** turns red (class `error`, plus `failed`) when the
  service crashed and stopped, and gets the `error` class with the reason in
  its tooltip when the last daily check failed. Stopped by hand stays the
  dim `off`. Style them in Waybar's CSS, e.g.
  `#custom-delilah.error { color: #ff4d6d; }`.
- **A daily check**, `delilah selftest`, run by `delilah-selftest.timer`
  (on by default, at `"selftest": {"at": "09:00"}`; a day the PC was off is
  checked at the next login):

  | check | fails when |
  |---|---|
  | service | `delilah.service` isn't active, or her web server doesn't answer on its port (she gets 90 s if she is still starting) |
  | mic | the mic sends pure silence (the same "deaf" flag the chip shows) |
  | brain | the default brain doesn't answer a one-word prompt within 15 s (no fallback); skipped without a network for a cloud brain; in private mode only a local brain is asked |
  | wake, voice | the wake-word model or Kokoro doesn't load |
  | disk | under 500 MB free for her logs or the journal |

  The result is `~/.local/share/delilah/selftest.json`; the settings page
  shows it in one line on the Her tab, and `delilah check` too. Only a
  failure sends a notification ("Delilah's daily check: the mic is
  silent..."). `systemctl --user disable --now delilah-selftest.timer` turns
  it off.

```sh
delilah selftest
#   ok  service  running; her web server answers on port 8379
#   ok  mic      the mic sends sound
#   ok  brain    the brain local (qwen3.5:9b) answered in 0.8 s
#   ok  wake     the wake-word model loads
#   ok  voice    her voice (Kokoro) loads
#   ok  disk     41.2 GB free for her logs
# All fine.
```

## First run

```sh
journalctl --user -u delilah -f     # watch what she hears and does
```

Wait for `listening for "hey Delilah"`, then try "hey Delilah, what time is
it?" and "hey Delilah, open Firefox". A double clap wakes her too.

She runs as a systemd user service, so she sees your desktop session only
if its variables are in the systemd user environment. uwsm and most desktop
environments do this; on a plain compositor session add this to its
autostart (Hyprland: `exec-once`):
`systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE XDG_CURRENT_DESKTOP`

Then tell her about your PC in `~/.config/delilah/settings.json` (written
with the defaults on the first run; `settings.example.json` shows every
field and `settings.py` explains them):

- `"mic"`: your microphone (`pactl list short sources`); empty = default.
- `"weather"`: `{"place": "Denver", "lat": 39.74, "lon": -104.99, "units": "F"}`.
  US coordinates use the National Weather Service; anywhere else (or as a
  fallback) wttr.in with `place`. Empty = wttr.in guesses from your IP.
- `"monitors": {"main": "DP-1"}`: which monitor is "the main one" (Hyprland).
- `"apps"`, `"sites"`: extra names ("open minecraft", "open my blog").
- `"audio_outputs"`: what "switch to headphones/speakers" means (a piece of
  the sink name from `pactl list short sinks`).
- `"commands"`: shell commands for lock, bedtime, RGB lights, desktop theme.

Settings are re-read when the file changes, so most changes need no
restart. The name, `apps`, `sites` and `audio_outputs` are read at start:
`systemctl --user restart delilah` after changing those. From the command
line:

```sh
delilah settings                   # everything at a glance
delilah set name Nova              # restarts, then say "hey Nova" a few times: she counts
delilah set personality dry        # warm or dry
delilah set voice am_michael       # Kokoro voice
delilah set private on             # nothing goes to a cloud AI
```

## Teaching her your voice

Say **"hey Delilah, learn my voice"**. She says a sentence, you repeat it:
four rounds (normal, quiet, fast, leaning back), about two minutes. From then
on she only wakes for your voice, and keeps learning from clear matches as
you use her. Say it again ("train my voice more") for a second set of
sentences.

- Someone she keeps mistaking for you? "Learn my roommate's voice"
  (brother, friend, guest...): they read a few sentences, and she learns them
  as *not you*.
- "Listen to everyone" / "only listen to me" switches it off and on;
  "forget my voice" deletes it. `delilah voice` shows the state.
- Only numbers are kept (`~/.config/delilah/voiceprint.npz`), no audio.

"Stop", "thanks" and "that's all" work from anyone's voice: being told to
stop by the wrong person costs nothing.

## Choosing a brain

| brain | what | cost | what leaves the PC |
|---|---|---|---|
| `local` (default) | Ollama on this PC (or another PC at home: `delilah brain lan`) | free | nothing |
| `openai` | any OpenAI-format chat API | per token | the text of what you say, see [Privacy](#privacy) |
| `live` | OpenAI realtime, voice to voice | per minute, with a daily cap (`cap`, default $1.00) | your voice during the conversation |

```sh
delilah brain                      # which one, and whether it answers
delilah brain use openai           # or say "use OpenAI" / "switch to local"
delilah brain add groq https://api.groq.com/openai/v1 MODEL groq.key
delilah brain test openai          # one question, timed
```

Keys are files in `~/.config/delilah` (e.g. `openai.key`, `chmod 600`),
never in `settings.json`. A brain with `"agent": true` runs as one model
that sees the conversation and calls her actions itself (good for big
models); `false` is the small-model way (instant rules, then a tool picker,
then a talker), which works well with a local 9B.

Some jobs have their own brain, the "roles" in `settings.json` (only what
you change needs to be there; `delilah settings` and the settings page show
them):

| role | default | what for |
|---|---|---|
| `default` | the brain chosen above | talking and doing things |
| `texts` | `local` | drafting your texts (never handed to a cloud brain when it fails) |
| `quick` | `local` | small background jobs: summaries of Claude's replies, picking facts to remember (the chosen brain steps in if the local one doesn't answer) |
| `voice` | `live` | the live voice |
| `vision` | the chosen brain, if it can see | looking at the screen |
| `private` | `local` | every job while private mode is on (must be an Ollama brain) |

What a brain can do comes from its kind (`ollama`: tools, stream, json;
`openai`: also vision; `realtime`: tools, audio, vision); `"caps": [...]` in
a brain's settings overrides it. A role whose brain can't do what a request
needs uses the default brain instead.

With Claude Code installed, hard questions can go to a bigger model through
your existing Claude Code login ("ask the smart model ...", or she offers
when something is past her). It gets the question and web search only.

## Calendar, school work, grades, email

Off by default; those actions are not offered until you set a provider:

```json
"planner": {"provider": "json_file"}
```

`providers/json_file.py` reads `~/.config/delilah/planner.json` (events,
assignments, grades, reminders; the shape is in the file) and writes the
events you add by voice ("add dentist to my calendar on Friday at 3": she
asks first). Keep it filled by hand or from a sync script, or write your own
provider module (`"provider": "~/my_planner.py"`): `providers/__init__.py`
lists the functions it may have (`events`, `assignments`, `grades`,
`reminders`, `add_event`, `email`). With one set up you get "what's on my
calendar tomorrow", "what's due", "how are my grades", "what does my week
look like", "check my email", a heads-up 10 minutes before timed events, the
morning rundown, and "you've been playing two hours and X is due at 11:59".

**"What matters today?"** (or "brief me", "anything important") is a
triage of all of it in a few sentences: the three things that need you
soonest (an event in the next two hours, a test today, work due today, a
test tomorrow, a reminder, at most two emails the provider's digest marks
`Personal:`, `School:` or `Security:`, missing work), then who you've left on
read (with KDE Connect: phone texts whose newest message is theirs, one to
72 hours old, from your contacts; only names, never what they wrote). Code
picks and orders it, no model, so nothing is made up. Names and subjects
are said, not shown. Slow jobs (this one with email, "check my email") say
how long they usually take, from their last runs on this PC.

## Texting

With KDE Connect paired and the phone sharing Contacts and SMS: "text Sam
that I'm on my way", "ask Alex if he's coming". She finds the contact, reads
what you have sent them before, has the **local** brain write it the way you
text them, reads the draft out and sends it only on "send it" ("make it
shorter", "say ... instead" and "no" work too). `.venv/bin/python texts.py
check` shows what the phone shares. Optional:
[gmcli](https://github.com/fdsouvenir/gmcli) in `~/.local/bin` sends through
Google Messages (RCS); review it first, it pairs like Messages for web.

## Claude Code

- "Tell Claude ..." types a prompt into the kitty window running `claude`
  (needs kitty remote control: `allow_remote_control socket-only` and
  `listen_on unix:${XDG_RUNTIME_DIR}/kitty-{kitty_pid}.sock` in kitty.conf).
- "Read Claude's last message" / "summarise it".
- "Claude's done" when a session finishes a turn, "Claude needs your OK" on
  a permission prompt: add the hooks in `extras/claude-code/hooks.json` (with
  your repo path) to `~/.claude/settings.json`.

## Heads-ups and modes

She speaks first for: calendar events (10 minutes before), finished
downloads in `~/Downloads`, Claude Code, and (with mako) notifications from
apps you pick, at most three per 30 s. "Stop telling me about downloads"
turns one off; `"heads_up"` in settings has all of it.

- **normal**: as set. **gaming**: no HUD; messages are asked about first
  ("Text from Sam. Want to hear it?"), Claude and downloads kept for later.
  **focus**: messages and downloads kept. **quiet**: nothing said unasked.
- Gaming turns on by itself while Steam/Proton, Heroic, Prism Launcher or
  Sober runs (add your own process regexes under `"games"`).
- Leaving a mode she says what you missed; "what did I miss" any time.
- **Welcome back**: when you return to the PC after 10 minutes or more
  (the screens come on, you unlock it), or sooner if something waited for
  you, she says what happened while you were gone ("While you were away:
  one Claude reply and two messages. Want to hear them?") and the next
  thing coming up. The first return of a morning gets the day's triage
  (below). While you're away, heads-ups wait for this instead of talking to
  an empty room. Never in gaming or quiet mode; short in focus mode. "Wake
  up" / "I'm back" asks for it; "stop welcoming me back" (or `"welcome":
  false` in `"heads_up"`) turns it off.

## Private texts

The words of a text or a message are spoken, never put on the HUD, the
Waybar chip or her notifications, and never written to her history. She
asks before reading one, in every mode. To also keep the *phone's own*
notifications from showing the words, use the mako rules in
`extras/mako/delilah.conf`; "show my texts" shows them for 15 minutes (or
until another voice talks to her, or the PC locks).

## The HUD and the Waybar chip

`scripts/install.sh --hud` adds `delilah-hud.service`: a panel at the bottom
of the screen while she is busy (her face as text, ripples = listening,
orbit = thinking, bars = talking, a lock = private mode). It needs a
layer-shell compositor and, on the system Python, PyGObject, pycairo, GTK 3
and gtk-layer-shell (Arch: `python-gobject python-cairo gtk-layer-shell`;
Debian/Ubuntu: `python3-gi python3-gi-cairo gir1.2-gtklayershell-0.1`) and a
Nerd Font. `python3 hud.py --preview out.png` draws every state without a
display; `"hud": {"face": "core"}` picks the plain circle.

`--waybar` copies `extras/waybar/delilah-chip.py`; its top comment has the
two Waybar modules (status chip with brain picker and private-mode toggle,
and a stop button).

## The settings page and the phone app

The service serves her settings page and the phone app's API over HTTPS
(`webserver.py`, spec in [docs/SERVER-API.md](docs/SERVER-API.md)):

- **On this PC**: `delilah web` prints the address, by default
  `https://127.0.0.1:8379`. The certificate is her own (self-signed), so the
  browser asks once whether to trust it. Name, personality, voice, brains,
  heads-ups, skills, what she knows about you, history, phones; a chat box
  and a hold-to-talk button.
- **From a phone** (the Delilah Android app): run `delilah pair`. If she
  only listens on 127.0.0.1 it offers this PC's Tailscale and home-network
  addresses and adds the one you pick to `"web": {"listen": [...]}`. Then it
  prints an address, a 6-digit code (5 minutes, one use, 5 wrong tries) and
  a `delilah://pair?...` link (`--send` sends that link to the phone with
  KDE Connect). The app keeps a token and trusts only this PC's
  certificate. What you say into it is read here and handled like anything
  said at the PC, but in its own conversation and answered on the phone,
  not the speakers; music and volume said into the phone control the
  phone. The app's "Open settings" opens this page on the phone.
- `delilah devices` lists paired phones, `delilah devices forget ID` (or
  Forget on the page) cuts one off at once.

Who gets in: a browser on this PC run by your own user, or a paired device.
Everyone else gets "pair this phone first". Use a Tailscale address rather
than opening a port on your router.

## Talking over her (echo cancel)

On headphones you can interrupt her any time. On speakers her own voice is
in the mic, so `scripts/install.sh --echo-cancel` adds a PipeWire
echo-cancelled mic (`extras/pipewire/echo-cancel.conf`) that takes her voice
and your music back out.

## Privacy

What stays on this PC, always: the microphone stream (nothing is recorded
to disk except replay tests you record yourself), your voice print, the
notes, `USER.md`, the history (`~/.local/share/delilah/history/`, mode 600,
30 days, `delilah history forget` deletes it), timing logs, and the drafting
of texts (always the local brain). Summaries of Claude's replies and picking
facts to remember from a conversation also run on the local brain (the
`quick` role); only when it isn't answering does the chosen brain do them.

What leaves it, and when:

- **With the `openai` brain**: the text of each request after her name, the
  last few turns of the conversation, `USER.md`, your notes (not those made
  in private mode), her skills list, and the results of actions she calls
  (weather, file names found, calendar items if you set up a planner...).
- **With the `live` brain**: your voice for the length of the conversation,
  plus the same context; and a screenshot of the window in focus when you
  ask her to look at your screen.
- **Bigger-model answers** (Claude Code, only when you said yes to her
  offer, asked for "the smart model", or turned on high mode): the
  question, the last ten lines of conversation, `USER.md` and notes; a
  screenshot of the focused window for "what's on my screen".
- **Lookups**: weather (your coordinates to api.weather.gov, or a place
  name / your IP to wttr.in), "who is ..." (the topic to Wikipedia), web
  searches (opened in your browser), Minecraft status (your server).
- **Setup**: models from GitHub and Hugging Face; set
  `HF_HUB_OFFLINE=1` in `delilah.service` afterwards so nothing checks again.

**Private mode** ("go offline", `delilah set private on`, right-click on the
Waybar chip) switches to the local brain and refuses anything that would
need a cloud AI; what is said in it is marked private and never reaches a
cloud brain later.

## The safety model: a fixed list of actions

- Everything she can do is an `@action` function in `actions/`. A brain is
  shown that list as tools and can only pick from it, with plain-string
  arguments that the action itself checks. There is no "run a shell
  command" action, and a skill is only a list of those same actions.
- Rules come first: everyday commands ("open steam", "volume 40") are
  matched by regular expressions in `commands.py`, without any model.
- Anything that reaches other people or keeps something is read back and
  waits for your yes: sending a text, adding a calendar event, saving a
  skill, adding to `USER.md`, renaming her, forgetting all notes, handing a
  job to Claude Code.
- Typing into the focused window (which may be a terminal) and pressing
  keys only happen when *you* say "type ..." / "press enter"; a brain cannot
  do it on its own unless you set `"agent_can_type": true`.
- "Tell Claude ..." only goes to Claude Code when your own words name
  Claude (or the terminal), and Claude Code's own permission prompts still
  apply to whatever it then does.
- Your `settings.json` commands (lock, lights, theme, bedtime) run exactly
  as you wrote them; a brain can trigger them but not change them.

To add an action: write an `@action` function in the right `actions/*.py`,
then (optionally) a rule in `commands.RULES`. Say what it needs and how it
behaves in the decorator (plugins too):

```python
@action("Control whatever music or video is playing.",
        do="one of: play, pause, next, previous",
        needs=("media",),          # capabilities it can't work without
        confirm=False,             # True: she asks first (texts, events, ...)
        sends_off_device=False)    # True: what was said leaves the PC (a text, a web query, Claude)
```

The capability names are a short fixed list (`commands.CAPABILITIES`):
desktop, windows, keyboard, screen, media, volume, audio_outputs,
notifications, phone_link, planner, email, web, claude, lights, theme,
minecraft. An action whose needs this PC doesn't have is never offered to a
brain (`delilah actions` shows which). `docs/actions.json` is the whole
registry as data for the phone app; regenerate it with
`.venv/bin/python tests/test_actions_json.py --write` after changing an action.

## Desktop-specific parts

The programs below are run from `adapters/linux.py` (sound, notifications,
windows, screenshots, launching); a different desktop is a new module there
(`adapters/base.py` lists what it must provide) and `"platform"` in
settings picks it.

| part | works on | elsewhere |
|---|---|---|
| move/swap/place windows, workspaces, "the right monitor" | Hyprland (`hyprctl`, `.lua` or `.conf` config) | not offered to the brain; "open X" still works |
| close an app | Hyprland closes its windows | asks the process to quit by name |
| screens off at bedtime, the "screens are off" check for heads-ups | Hyprland | bedtime just locks; heads-ups assume someone is there |
| "what's on my screen", screenshots | Hyprland + grim | screenshots of all screens with grim on other wlroots compositors |
| reading notifications, hiding texts | mako | off |
| lock | `loginctl lock-session` (works with most lockers), or `"commands": {"lock": ...}` | |
| lights, theme | whatever commands you set | not offered |
| HUD | layer-shell compositors | don't install it |
| Waybar chip | Waybar | don't install it |
| launching apps | through uwsm when the session uses it, else `gtk-launch` | |
| echo cancel | PipeWire | not available |

## Command line

```
delilah run                  the service (systemd runs this)
delilah check                what's installed, found and reachable; updates, last backup, last daily check
delilah actions [--json]     every action, what it needs, whether this PC has it
delilah say "TEXT"           act on TEXT as if it was heard
delilah dry "TEXT"           only print what it WOULD do
delilah announce "TEXT"      say TEXT and show it
delilah listen | stop        listen now / stop talking (for keybinds)
delilah claps                tune the double-clap detector
delilah settings | set ...   who she is
delilah brain [...]          what she thinks with
delilah live [...]           the realtime brain's model, voice and daily cap
delilah voice [forget|me|everyone]
delilah skills [show NAME|rm NAME]
delilah history [DAYS|forget]
delilah web                  the settings page / phone server: addresses, fingerprint, running?
delilah pair [--send] [--device NAME]   pair a phone (a code + a link)
delilah devices [forget ID]  paired phones
delilah web serve            only the web server, no microphone (for testing)
delilah speed [N]            the last N requests timed (goal: under 1.5 s)
delilah record-tests         say 22 everyday phrases + 10 wake-word clips once (she pauses meanwhile)
delilah replay               run them through her ears and rules: what changed
delilah replay --tune-wake   try wake-word settings on your own voice, suggest the best
delilah update [--check] [--yes]   pull the new version, test it, restart; rolls back if she breaks
delilah backup [--to DIR] [--with-keys]   her settings and data as a dated .tar.gz
delilah restore ARCHIVE      put a backup back (asks; keeps a copy of what it replaces)
delilah selftest             the daily check: running, mic, brain, models, disk
```

`chat.py` is the same assistant by keyboard (JSON lines on stdin/stdout);
the web server uses the same code in its own process, one conversation
(`session.py`) per paired phone.

## Tests

- `delilah record-tests`, then `delilah replay` after every change: your
  own recordings through Whisper and the rules, nothing done, no brain asked.
  It also checks the wake word: 6 ways of saying "hey Delilah" must wake her,
  4 sound-alikes must not. `delilah replay --tune-wake` tries 30 spotter
  settings (BOOST / THRESHOLD in wake.py) on those recordings and suggests
  the best for your voice. Recordings stay in `~/.local/share/delilah/replay/`.
- `.venv/bin/python tests/agenteval.py agent [BRAIN]`: ~30 phrases, scored by
  which actions the brain calls (results faked, nothing done). Phrases for
  actions you haven't set up are skipped.
- `.venv/bin/python tests/skilleval.py [BRAIN]`: skills, learning a skill,
  recall, the profile.
- `.venv/bin/python -m unittest discover -s tests -p 'test_*.py'`: no mic,
  no network, no brain, default settings in a throwaway HOME. The rules
  against `tests/phrases.json` (which the phone app's rules share),
  `docs/actions.json` being current, the actions' metadata.

## Files

```
delilah.py        listening: mic, wake word, claps, recording, voice checks, the main loop
commands.py       rules, matching, the brains' prompts, handle(); imports actions/
actions/          everything she can do, by topic
providers/        calendar / school / email sources (off by default)
llm.py            one call format for Ollama and OpenAI-style brains
realtime.py       the OpenAI realtime (live) brain
voice.py          Kokoro text-to-speech and playback
wake.py           the keyword spotter; speaker.py the voice print
persona.py        her personalities and stock lines; settings.py every setting
proactive.py      heads-ups; modes.py the modes
ops.py            keeping her running: update, backup and restore, the daily check
memory.py, history.py, skills.py, texts.py, claudecode.py, timing.py
hud.py, face.py   the HUD
webserver.py      HTTPS for the settings page and the phone app; web/ the page;
                  webapi.py its backend; chat.py typed talk (a session per phone,
                  session.py); docs/SERVER-API.md
systemd/          unit templates; extras/ Waybar, mako, PipeWire, Claude Code snippets
```

Your data: `~/.config/delilah/` (settings, keys, voice print, notes,
`USER.md`, skills, `web/`: the server's certificate and key and the paired
phones, tokens stored hashed) and `~/.local/share/delilah/` (history, timing, replay
recordings).

## License

MIT: see [LICENSE](LICENSE). The voice and speech models fetched by `scripts/fetch-models.sh` come with their own licenses.
