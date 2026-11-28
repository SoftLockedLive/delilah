# Delilah's own server (the phone app and the settings page)

Delilah serves her own small HTTPS server from the running `delilah` process
(it shares her loaded ears, Whisper on the GPU). Nothing else is needed: no
reverse proxy, no domain, no cloud. A phone is paired once with a code and
then trusts exactly this PC's certificate (pinned), so a self-signed
certificate is safe and no public domain is required.

Code: `webserver.py` (server + CLI), `web/` (the page), `webapi.py` (the
page's backend), `chat.py` + `session.py` (a conversation per paired device).

## Where it listens

settings.json:

    "web": {"port": 8379, "listen": ["127.0.0.1"], "lan": false}

- `listen`: addresses to bind. 127.0.0.1 is always there (the settings page on
  this PC). Add the PC's Tailscale or LAN address to reach it from a phone.
  `delilah pair` offers to add one (it lists this PC's addresses: Tailscale
  100.64.0.0/10 first, then private LAN ranges; container/VM bridges are
  left out) if none is set.
- `lan`: true = also listen on every private LAN address this PC has right
  now (for DHCP addresses that change). Default false.
- A Tailscale address may not exist yet when she starts at login, so the
  sockets are bound with `IP_FREEBIND`.
- TLS always, even on 127.0.0.1. The certificate is self-signed, made on first
  start with the `openssl` command line tool: `~/.config/delilah/web/cert.pem`
  + `key.pem` (key mode 600, folder mode 700), EC P-256, 10 years, CN
  "Delilah", subjectAltName `DNS:localhost` + every `listen` address, plus
  this machine's MagicDNS name (from `tailscale status --json`) when a
  Tailscale address is listened on.
- It is remade only when an address being served is **not already covered**
  (the covered names are kept in `web/cert-names.json`); the key is kept.
  Why not "whenever the list changes", as first planned: phones pin the
  certificate's fingerprint, so every remake means pairing every phone
  again. Removing an address, or adding one that's already covered, changes
  nothing. When it is remade, the log says so and `delilah pair` names the
  phones paired before it.
- The certificate's SHA-256 fingerprint (of the DER certificate, lowercase hex,
  no colons) is what phones pin. For people it is shown as the first 16 hex
  characters in 4 groups of 4 (`511d bb96 3713 5b88`), with the full 64 on a
  second line; the CLI, the settings page and the app all show it that way.

## Pairing

`delilah pair` (CLI) prints:

    Pair a phone with Delilah
    1. In the Delilah app: Settings > Pair with your PC
    2. Address: https://100.101.102.103:8379
       Code:    482913        (valid 5 minutes, works once)
       Check:   511d bb96 3713 5b88        (the app shows this when you type the address)
                511dbb9637135b88...(all 64)
    Or open this link on the phone:
       delilah://pair?u=https%3A%2F%2F100.101.102.103%3A8379&fp=<fingerprint>&c=482913

and, with `--send` and KDE Connect available, sends that link to the phone
(`kdeconnect-cli --share <link>` to the first reachable paired device, or
`--device NAME`, which implies `--send`). The code is 6 random digits; up to
5 wrong tries, then a new `delilah pair` is needed. A new `delilah pair`
replaces any code still pending. Pending codes live in memory of the running
service (the CLI asks the service over the local unix socket
`$XDG_RUNTIME_DIR/delilah-web.sock`, mode 600, peer uid checked, request
`{"op": "pair"}`). The settings page can start pairing too, but only for a
browser on this PC (`POST /api/do {"action": "pair"}`).

    POST /api/pair
    Content-Type: application/json
    {"code": "482913", "name": "Galaxy S25"}
    -> 200 {"token": "<43 url-safe chars>", "name": "Delilah", "device_id": "d_5f2a"}
    -> 403 {"error": "That code is wrong or has expired. Run delilah pair again."}
    -> 429 {"error": "..."}   (more than 10 tries a minute from one address)

The name is cleaned (letters, digits, spaces and `.'()+-`, 40 characters).

When the phone pairs by typing the address (no link, so no fingerprint), the
app shows the certificate's fingerprint (the 4 groups of 4) and the CLI
prints the same; the user confirms they match before the app pins it.

A `delilah://pair` link can be fired by any app or web page, so the phone
always asks the user once before pairing with it. The real protection is
the code: one use, 5 tries, 5 minutes, and it only exists after someone at
the PC ran `delilah pair`.

Tokens: stored hashed (SHA-256) in `~/.config/delilah/web/devices.json`
(mode 600) with name, created and last-used times (last-used written at most
once a minute). `delilah devices` lists them, `delilah devices forget ID`
revokes one (at once: the server re-reads the file when it changes). The
settings page lists them too, with a Forget button.

    POST /api/forget          (Bearer only)  -> 200 {"ok": true}

revokes the calling device's own token: "Forget this PC" on the phone also
removes it on the PC.

## Talking (the phone app)

    POST /api/talk
    Authorization: Bearer <token>
    X-Delilah-Device: phone
    Content-Type: application/octet-stream
    body: 16 kHz mono 16-bit little-endian PCM, at most 30 s

    -> 200 {"heard": "skip this song",
            "lines": [{"text": "Next song.", "detail": ""}],
            "phone": [{"action": "media", "do": "next"}],      (only when every command was music/volume)
            "wav": "<base64 WAV of her answer in her voice>"}
    -> 200 {"heard": "", "lines": [], "error": "I didn't catch that. ..."}
    -> 200 {"heard": "...", "lines": [], "error": "..."}  (her answer failed or timed out, 150 s)
    -> 400 {"error": "Nothing was sent."}                   (empty body)
    -> 413 {"error": "That was too long (30 seconds at most)."}
    -> 415 {"error": "..."}                                  (wrong Content-Type)
    -> 401 {"error": "This phone isn't paired (or was forgotten). Pair it again."}
    -> 429 {"error": "Slow down a little: too many requests this minute."}
    -> 503 {"error": "Her ears aren't loaded yet. ..."}     (just after start)

Every error body is `{"error": "<a sentence to show>"}`; the app shows it.

`phone` instructions: `{"action": "media", "do": "play|pause|next|previous"}`
or `{"action": "volume", "change": "up|down|mute|unmute|<0-100>"}`.

Same meaning as before: with `X-Delilah-Device: phone`, music and volume are
the phone's (`phone` instructions, not run on the PC); everything else runs
on the PC like a typed request (no speech on the PC speakers; her answer comes
back as text + WAV). The conversation with a phone is its own thread of talk
(separate from what is said at the PC), kept per device for a few minutes.

How: the audio is read by the service's own Whisper (one request at a time);
the words go to a conversation of that device's own, in the service's own
process (a text session, `session.py`: made on first use, dropped after 20
minutes of quiet, when an answer takes over 150 s, or when the device is
forgotten). `chat.take()` runs the same `commands.handle()` in it; its
outputs are lines of text, so nothing is said or shown on the PC, and a
yes/no she is waiting on in one device's conversation (a text draft, "want
to hear it?") is never answered from another device or the PC's microphone.
The WAV is made in the service with the Kokoro voice it already has loaded.
(settings `"web": {"chat_workers": true}` goes back to the old way: one
`chat.py` subprocess per device.)

    POST /api/say             (any allowed caller) {"text": "...", "voice": false}
    -> {"lines": [...], "phone": [...]?, "wav": "..."?}   (wav only with "voice": true)
    GET  /api/hello           (Bearer) -> {"name": "Delilah", "version": "1.0", "brain": "openai", "private": false}

## The settings page

    GET /                     the settings page (HTML, CSS, JS from web/ in the repo)
    GET /app.js, /style.css   (only these three files are ever served)
    GET /api/state            what the page shows (webapi.state() + colours,
                              phones, web addresses, fingerprint, who's asking)
    POST /api/do              one change (webapi.act(); plus "pair" (this PC
                              only) and "forget_device" {"id"})
    POST /api/say             a typed line -> {"lines": [...]}
    POST /api/talk            the page's hold-to-talk button (same as above,
                              without the phone header)

Allowed for: a browser on this PC (peer 127.0.0.1 **and** the connection
owned by the same user, looked up in `/proc/net/tcp`, so other accounts on a
shared PC are out), or a paired device's token, or the page's cookie
`delilah` (HttpOnly, Secure, SameSite=Strict, a year). The app gets the
cookie without ever putting its token in a URL:

    POST /api/login-link      (Bearer only) -> {"url": "/login?once=<random>"}
    GET  /login?once=...      sets the cookie, 303 to /   (single use, 60 s)

The cookie is its own secret (stored hashed next to the device; a new login
replaces it; forgetting the device ends it), not the app's token.

POSTs also require `Origin` to match the host (`https://` + Host). A request
without Origin is accepted only with a Bearer token or from this PC's own
user (browsers always send Origin on POST; the app and local tools needn't).
Every request's `Host` must be one of the served addresses (or
`localhost:PORT`, or the MagicDNS name), against DNS rebinding.
Everything else: 401 with a short page saying how to pair.

The page uses the colours of the HUD's theme file (`"hud": {"colors":
PATH}`, GTK `@define-color` lines) when one is set, else #080b0f / #00ffff /
#ff2bd6 and the rest of the HUD's defaults.

## Rules

- Standard library only on the server side (http.server + ssl + threading).
  The TLS handshake happens in each connection's own thread; at most 32
  connections at once.
- Bodies: JSON 24 KB max, talk 30 s of audio max (960,000 bytes).
- Rate limit: 30 POSTs a minute per device (this PC's browser counts as one
  device); GETs 120 a minute (the page polls its state every 2.5 s, which
  would not fit in 30); unauthorised requests 20 a minute per address;
  pairing 10 tries a minute per address and 5 tries per code.
- Logs never contain tokens, audio, or what was said by the phone beyond the
  same `heard ...` line the voice loop prints (and the matching
  `'...' -> [...]` line, as for typed requests).
- Security headers on everything: a strict Content-Security-Policy (no
  inline script), `X-Frame-Options: DENY`, `nosniff`, `no-referrer`,
  `Cache-Control: no-store`.

## CLI

    delilah pair [--send] [--device NAME]
    delilah devices [forget ID]
    delilah web               addresses, fingerprint, running or not
    delilah web serve         only the server, with ears + voice, no microphone (testing)
    delilah check             includes the web server's state

## The phone's own brain and profile (added 28 Nov 2026)

    GET /api/profile          (Bearer, or this PC)
    -> {"name": "Delilah", "personality": "warm", "style": "<her character brief>",
        "user": "<USER.md text>", "notes": ["...", ...]}

What a paired phone may copy for its own brain, read-only. History is not
shared: each device keeps its own.

    POST /api/brain-key       (Bearer only: the app itself)
    -> 200 {"url": "https://api.openai.com/v1", "model": "gpt-5.4-mini", "key": "..."}
    -> 403 {"error": "Your PC doesn't share its brain key (settings web.share_brain_key)."}
    -> 429 {"error": "..."}  (same limit as pairing)

Only when settings "web": {"share_brain_key": true}. Only an https
OpenAI-compatible brain with a key (the default brain, else the first such
brain); never a local one. Logged as "brain key sent to <phone>", never the
key. `GET /api/hello` also says "personality" and "share_brain_key".

`/api/talk` and `/api/say` replies also carry `"listen": true|false` (added
28 Nov 2026): true when she asked a question ("Send it?") or expects a
follow-up, so the app listens again by itself, as the PC does.

`GET /api/hello` also says `"at_pc": true|false` and `"last_spoken_ago":
<seconds|null>` (added 28 Nov 2026): whether someone talked to her at the PC
in the last 10 minutes, so the phone doesn't announce a text the PC already did.
