// Delilah's settings page: talks to /api/state (read), /api/do (change),
// /api/say (the chat box) and /api/talk (hold to talk), all served by
// webserver.py. Everything is built with textContent: nothing from the
// server is ever parsed as HTML.
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const el = (tag, props = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  for (const k of kids) if (k != null) e.append(k);
  return e;
};
let S = null;            // the last state.json
let lastMode = null;

// ---- talking to the PC ----
async function getState() {
  const r = await fetch("/api/state", { cache: "no-store" });
  if (!r.ok) throw new Error("state " + r.status);
  return r.json();
}
async function act(body, button) {
  if (button) button.disabled = true;
  try {
    const r = await fetch("/api/do", { method: "POST", headers: { "Content-Type": "application/json" },
                                           body: JSON.stringify(body) });
    const out = await r.json().catch(() => ({ error: "No answer from the PC." }));
    if (!r.ok || out.error) { toast(out.error || "That didn't work.", true); return null; }
    if (out.msg) toast(out.msg);
    await refresh(true);
    return out;
  } catch (e) {
    toast("Can't reach the PC.", true);
    return null;
  } finally {
    if (button) button.disabled = false;
  }
}
let toastTimer;
function toast(msg, bad = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = bad ? "bad" : ""; t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), bad ? 6000 : 3500);
}

// ---- what she's doing (same rules as the HUD) ----
function modeOf(st) {
  const now = Date.now() / 1000;
  if (!st || !st.at || now - st.at > 900) return "idle";
  const working = st.working && now - (st.working_at || 0) < 120;
  if (st.speaking) return "talk";
  if (working) return "work";
  if (st.state === "thinking") return "think";
  if (st.state === "listening" || st.state === "live") return "listen";
  return "idle";
}
const WORDS = { idle: "waiting for “hey %”", listen: "listening", think: "thinking", work: "working", talk: "talking" };

// ---- the core: the HUD's animation, drawn on a canvas ----
const core = $("#core"), cx = core.getContext("2d");
function colour(name) { return getComputedStyle(document.documentElement).getPropertyValue("--" + name).trim() || "#0ff"; }
function drawCore(t) {
  const st = S && S.status, mode = modeOf(st);
  const live = S && (S.brains.find(b => b.name === S.brain) || {}).kind === "realtime";
  let accent = colour(live ? "magenta" : "cyan");
  if (mode === "think" || mode === "work") accent = colour("yellow");
  if (mode === "idle") accent = colour("overlay0");
  const W = core.width, R = W * 0.36, c = W / 2;
  cx.clearRect(0, 0, W, W);
  cx.lineCap = "round";
  cx.beginPath(); cx.arc(c, c, R, 0, 7); cx.fillStyle = colour("surface1"); cx.fill();
  const ring = (r, a0, a1, w, alpha) => { cx.globalAlpha = alpha; cx.lineWidth = w; cx.strokeStyle = accent;
    cx.beginPath(); cx.arc(c, c, r, a0, a1); cx.stroke(); cx.globalAlpha = 1; };
  if (mode === "listen") {
    for (let k = 0; k < 3; k++) { const p = (t * 0.55 + k / 3) % 1; ring(R * (0.55 + 0.6 * p), 0, 7, 3, 0.55 * (1 - p)); }
    ring(R * (0.82 + 0.06 * (0.5 + 0.5 * Math.sin(t * 5.6))), 0, 7, 5, 0.95);
  } else if (mode === "think" || mode === "work") {
    for (let k = 0; k < 3; k++) { const a = t * (2.6 - k * 0.7) + k * 2.1; ring(R * (0.86 - k * 0.17), a, a + 1.6 - k * 0.3, 6 - k, 0.95 - k * 0.25); }
  } else if (mode === "talk") {
    const n = 44;
    for (let k = 0; k < n; k++) {
      const a = k * 2 * Math.PI / n - Math.PI / 2;
      let e = 0.5 + 0.25 * Math.sin(t * 9.1 + k * 0.7) + 0.2 * Math.sin(t * 5.3 - k * 1.3) + 0.15 * Math.sin(t * 13.7 + k * 2.9);
      e = Math.max(0.08, Math.min(1, e));
      cx.globalAlpha = 0.45 + 0.55 * e; cx.strokeStyle = accent; cx.lineWidth = 4;
      cx.beginPath(); cx.moveTo(c + R * 0.48 * Math.cos(a), c + R * 0.48 * Math.sin(a));
      cx.lineTo(c + R * (0.55 + 0.45 * e) * Math.cos(a), c + R * (0.55 + 0.45 * e) * Math.sin(a)); cx.stroke();
    }
    cx.globalAlpha = 1;
  } else {
    ring(R * 0.84, 0, 7, 3, 0.35 + 0.15 * Math.sin(t * 0.8));
  }
  ring(R, 0, 7, 2, 0.35);
  if (S && S.private) {                       // a small padlock in the middle
    cx.strokeStyle = cx.fillStyle = colour("green"); cx.lineWidth = 4;
    cx.beginPath(); cx.arc(c, c - 4, 10, Math.PI, 0); cx.stroke();
    cx.fillRect(c - 15, c - 4, 30, 22);
  } else if (mode !== "talk") {
    cx.beginPath(); cx.arc(c, c, 6, 0, 7); cx.fillStyle = accent; cx.fill();
  }
}
const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
function loop(ts) { drawCore(still ? 1 : ts / 1000); requestAnimationFrame(loop); }

// ---- rendering ----
function renderHero() {
  const st = S.status || {}, mode = modeOf(st);
  if ($("#name").textContent !== S.name) $("#name").textContent = S.name;
  document.title = S.name;
  if (mode !== lastMode) {
    if (lastMode !== null) { $("#name").classList.remove("split"); void $("#name").offsetWidth; $("#name").classList.add("split"); }
    lastMode = mode;
  }
  const live = (S.brains.find(b => b.name === S.brain) || {}).kind === "realtime";
  document.documentElement.style.setProperty("--accent", colour(live ? "magenta" : "cyan"));
  let words = WORDS[mode].replace("%", S.name);
  if (mode === "work" && st.working) words = st.working.toLowerCase();
  if (!S.running.delilah) words = "not running";
  $("#doing").textContent = words;
  $("#stop").hidden = !(mode === "talk" || mode === "listen" || mode === "think");
  // brain bar
  const bar = $("#brainbar");
  const sig = JSON.stringify([S.brain, S.private, S.brains.map(b => [b.name, b.has_key])]);
  if (bar.dataset.sig !== sig) {
    bar.dataset.sig = sig; bar.replaceChildren();
    for (const b of S.brains) {
      const btn = el("button", { role: "radio", textContent: b.name, title: b.model || b.kind });
      btn.setAttribute("aria-checked", b.name === S.brain);
      btn.disabled = (S.private && b.cloud) || !b.has_key;
      btn.onclick = () => act({ action: "brain", name: b.name }, btn);
      bar.append(btn);
    }
  }
  $("#private").checked = S.private;
}

function renderSelf() {
  $("#rename").value = S.name;
  document.querySelectorAll(".nm").forEach(n => (n.textContent = S.name));
  const ps = $("#personalities"); ps.replaceChildren();
  for (const [key, brief] of Object.entries(S.personalities)) {
    const b = el("button", { role: "radio" }, el("b", { textContent: key }),
                 el("span", { textContent: brief.replace(/^Your character: [^.]+\.\s*/, "") }));
    b.setAttribute("aria-checked", key === S.personality);
    b.onclick = () => act({ action: "personality", value: key }, b);
    ps.append(b);
  }
  const v = $("#voice"); v.replaceChildren(...S.voices.map(([id, label]) => el("option", { value: id, textContent: label })));
  v.value = S.voice;
  const live = S.brains.find(b => b.kind === "realtime");
  $("#livevoicerow").hidden = !live;
  if (live) {
    const lv = $("#livevoice"); lv.replaceChildren(...S.live_voices.map(x => el("option", { value: x, textContent: x })));
    lv.value = live.voice || "marin";
  }
  $("#hudon").checked = S.hud.on;
  $("#hudnote").checked = S.hud.notifications;
  const mons = $("#hudmon"), monSig = JSON.stringify(S.monitors || []);
  if (mons.dataset.sig !== monSig) {          // "" = whichever screen, then Hyprland's monitor names
    mons.dataset.sig = monSig; mons.replaceChildren();
    for (const [name, label] of [["", "Any screen"], ...(S.monitors || []).map(m => [m, m])]) {
      const b = el("button", { textContent: label, role: "radio" }); b.dataset.mon = name;
      b.onclick = () => act({ action: "hud", monitor: name }, b); mons.append(b);
    }
  }
  mons.hidden = !(S.monitors || []).length;
  document.querySelectorAll("#hudmon button").forEach(b => b.setAttribute("aria-checked", b.dataset.mon === (S.hud.monitor || "")));
  const faces = $("#hudface");
  if (!faces.children.length)
    for (const [key, label] of Object.entries(S.faces || {})) {
      const b = el("button", { textContent: label, role: "radio" }); b.dataset.face = key;
      b.onclick = () => act({ action: "hud", face: key }, b); faces.append(b);
    }
  document.querySelectorAll("#hudface button").forEach(b => b.setAttribute("aria-checked", b.dataset.face === (S.hud.face || "name")));
  $("#svc").textContent = S.running.delilah ? (S.running.hud || !S.hud.on ? "" : "The HUD isn't running.")
                                             : S.name + " isn't running. Start her with: systemctl --user start delilah";
}

function renderBrains() {
  const ul = $("#brains"); ul.replaceChildren();
  for (const b of S.brains) {
    const where = b.kind === "realtime" ? "OpenAI live voice, " + (b.voice || "") + (b.cap ? `, $${(+b.cap).toFixed(2)} a day ($${S.spent.toFixed(2)} today)` : "")
                : b.kind === "ollama" ? (b.url.includes("127.0.0.1") ? "on this PC" : b.url) : b.url.replace(/^https?:\/\//, "");
    const tags = [];
    if (b.name === S.brain) tags.push(el("span", { className: "tag on", textContent: "in use" }));
    tags.push(el("span", { className: "tag", textContent: b.cloud ? "cloud" : "your network" }));
    if (!b.has_key) tags.push(el("span", { className: "tag warn", textContent: "no key" }));
    const test = el("button", { className: "ghost", textContent: "Test" });
    test.onclick = () => { toast("Asking " + b.name + "…"); act({ action: "test_brain", name: b.name }, test); };
    const kids = [el("div", { className: "main" }, el("b", { textContent: b.name + "  " }), ...tags,
                     el("p", { textContent: (b.model ? b.model + ", " : "") + where }))];
    if (b.kind !== "realtime") kids.push(test);
    if (b.kind !== "realtime") {
      const edit = el("button", { className: "ghost", textContent: "Edit" });
      edit.onclick = () => openBrainForm({ name: b.name, kind: b.kind, url: b.url, model: b.model, agent: b.agent });
      kids.push(edit);
    }
    if (b.name !== "local") {
      const rm = el("button", { className: "danger", textContent: "Remove" });
      rm.onclick = () => confirm(`Remove the ${b.name} brain?`) && act({ action: "remove_brain", name: b.name }, rm);
      kids.push(rm);
    }
    ul.append(el("li", {}, ...kids));
  }
  const pr = $("#presets"); pr.replaceChildren();
  const label = { ollama: "Ollama on another PC", openai: "OpenAI", gemini: "Gemini", openrouter: "OpenRouter", anthropic: "Claude (API key)" };
  for (const [k, p] of Object.entries(S.presets)) {
    const b = el("button", { className: "ghost", textContent: label[k] || k });
    b.onclick = () => openBrainForm({ name: k === "ollama" ? "lan" : k, ...p, agent: true });
    pr.append(b);
  }
  const blank = el("button", { className: "ghost", textContent: "Something else" });
  blank.onclick = () => openBrainForm({ name: "", kind: "openai", url: "", model: "", agent: true });
  pr.append(blank);
}
function openBrainForm(b) {
  const f = $("#brainform"); f.hidden = false;
  $("#bname").value = b.name; $("#bkind").value = b.kind; $("#burl").value = b.url;
  $("#bmodel").value = b.model; $("#bkey").value = ""; $("#bagent").checked = b.agent !== false;
  $("#bname").focus();
}

function renderSkills() {
  const ul = $("#skills"); ul.replaceChildren();
  if (!S.skills.length) ul.append(el("li", {}, el("p", { className: "hint", textContent: "No skills yet." })));
  for (const s of S.skills) {
    const li = el("li", { className: "skill", tabIndex: 0 },
      el("div", { className: "main" }, el("b", { textContent: s.name.replace(/-/g, " ") }), el("p", { textContent: s.description })));
    li.onclick = li.onkeydown = e => { if (e.type === "click" || e.key === "Enter") openSkill(s); };
    ul.append(li);
  }
}
function openSkill(s) {
  const f = $("#skillform"); f.hidden = false;
  $("#sold").value = s ? s.name : ""; $("#sname").value = s ? s.name : "";
  $("#sdesc").value = s ? s.description : ""; $("#ssteps").value = s ? s.steps : "";
  $("#sdelete").hidden = !s;
  $("#sname").focus();
}

function renderYou() {
  if (document.activeElement !== $("#about")) $("#about").value = S.about;
  const ul = $("#notes"); ul.replaceChildren();
  if (!S.notes.length) ul.append(el("li", {}, el("p", { className: "hint", textContent: "Nothing yet. Say “remember that…”." })));
  for (const n of [...S.notes].reverse()) {
    const forget = el("button", { className: "ghost", textContent: "Forget" });
    forget.onclick = () => act({ action: "forget_note", i: n.i, text: n.text }, forget);
    ul.append(el("li", {}, el("div", { className: "main" },
      el("b", { textContent: (n.private ? "🔒 " : "") + n.text }),
      el("p", { textContent: (n.auto ? "picked up " : "you told her ") + n.on })), forget));
  }
}

function renderHistory() {
  const ol = $("#recent"); ol.replaceChildren();
  if (!S.recent.length) ol.append(el("li", { className: "hint", textContent: S.history.on ? "Nothing in the last two days." : "History is off." }));
  for (const r of S.recent.slice(-40)) {
    ol.append(el("li", { className: r.who }, el("time", { textContent: r.when }),
      el("span", { textContent: (r.who === "you" ? "you: " : S.name + ": ") + r.text })));
  }
  ol.scrollTop = ol.scrollHeight;
  $("#histon").checked = S.history.on;
  $("#histdays").textContent = S.history.days;
}

const APP_NAMES = { "kde connect": "Phone (KDE Connect)" };
function renderHeads() {
  const H = S.heads_up;
  const seg = (id, v) => document.querySelectorAll(id + " button").forEach(b => b.setAttribute("aria-checked", b.dataset.v === v));
  const auto = H.mode === "normal" && S.mode_now === "gaming";
  seg("#hmode", auto ? "gaming" : H.mode);
  $("#hmodehint").textContent = {
    normal: "Everything below, as set.",
    gaming: (auto ? "A game is running. " : "") + "No pop-ups. Asks before reading a message; Claude and downloads wait.",
    focus: "Messages and downloads wait until you're done.",
    quiet: "Says nothing unless you ask. Everything waits.",
  }[auto ? "gaming" : H.mode] + (H.mode === "normal" && !auto ? "" : " Say “what did I miss” after.");
  $("#hauto").checked = H.auto_gaming;
  $("#hnudge").checked = H.nudges !== false;
  seg("#hclaude", H.claude); seg("#hclauderead", H.claude_read); seg("#hnotes", H.notifications);
  $("#hclauderead").hidden = $("#hwaiting").closest("label").hidden = H.claude === "off";
  $("#hwaiting").checked = H.claude_waiting;
  $("#hcal").checked = H.calendar; $("#hdown").checked = H.downloads;
  const picked = new Set(H.notify_apps.map(a => a.toLowerCase()));
  const list = $("#happs"); list.replaceChildren();
  list.hidden = $("#happshint").hidden = H.notifications !== "some";
  for (const app of S.apps_seen) {
    const box = el("input", { type: "checkbox", checked: picked.has(app.toLowerCase()) });
    box.onchange = () => act({ action: "heads_up", app, on: box.checked });
    list.append(el("li", {}, el("label", { className: "switch main" }, box, el("span", { className: "track" }),
                                el("span", { textContent: APP_NAMES[app.toLowerCase()] || app }))));
  }
}

async function refresh(full = false) {
  try { S = await getState(); }
  catch (e) { $("#doing").textContent = "can't reach the PC"; return; }
  for (const [k, v] of Object.entries(S.colours || {}))      // the theme (only plain #rrggbb colours)
    if (/^[a-z][a-z0-9_]{0,23}$/.test(k) && /^#[0-9a-fA-F]{6}$/.test(v)) document.documentElement.style.setProperty("--" + k, v);
  renderHero();
  renderPhones();
  $("#saymic").hidden = !(S.me && (S.me.local || S.me.device)) || !(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  if (full) { renderSelf(); renderHeads(); renderBrains(); renderSkills(); renderYou(); renderHistory(); }
}

// ---- tabs ----
function show(tab) {
  document.body.classList.toggle("talking", tab === "talk");
  document.querySelectorAll("#tabs button").forEach(b => b.setAttribute("aria-selected", b.dataset.tab === tab));
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("on", t.id === "tab-" + tab));
  try { localStorage.setItem("delilah-tab", tab); } catch {}
}
document.querySelectorAll("#tabs button").forEach(b => (b.onclick = () => show(b.dataset.tab)));

// ---- chat ----
const IDEAS = ["game night", "what do I need for tomorrow", "what did we talk about yesterday", "how's my PC doing"];
function addLine(who, text) {
  const li = el("li", { className: who, textContent: text });
  $("#talk").append(li); $("#talk").scrollTop = $("#talk").scrollHeight; return li;
}
function renderIdeas() {
  const box = $("#ideas"); box.replaceChildren();
  if ($("#talk").children.length) return;
  for (const i of IDEAS) { const b = el("button", { type: "button", textContent: i }); b.onclick = () => { $("#sayin").value = i; $("#say").requestSubmit(); }; box.append(b); }
}
$("#say").onsubmit = async e => {
  e.preventDefault();
  const text = $("#sayin").value.trim();
  if (!text) return;
  $("#sayin").value = ""; addLine("you", text); renderIdeas();
  const wait = addLine("her wait", "…");
  $("#saygo").disabled = true;
  try {
    const r = await fetch("/api/say", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
    const out = await r.json().catch(() => ({ error: "No answer from the PC." }));
    wait.remove();
    if (out.error) addLine("her err", out.error);
    else if (!out.lines || !out.lines.length) addLine("her", "Done.");
    else for (const l of out.lines) addLine("her", l.text + (l.detail ? "\n" + l.detail : ""));
  } catch { wait.remove(); addLine("her err", "Can't reach the PC."); }
  finally { $("#saygo").disabled = false; $("#sayin").focus(); }
};

// ---- hold to talk: this browser records, her ears on the PC read it ----
// 16 kHz mono 16-bit audio goes to /api/talk; her answer comes back as
// text (shown like typed talk) and her voice (played here, not on the PC).
const talk = { stream: null, ctx: null, node: null, chunks: [], rate: 48000, busy: false };
async function talkStart(e) {
  e.preventDefault();
  if (talk.busy || talk.node) return;
  try {
    talk.stream = talk.stream || await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  } catch { addLine("her err", "Allow the microphone for this page to talk to her."); return; }
  talk.ctx = talk.ctx || new (window.AudioContext || window.webkitAudioContext)();
  await talk.ctx.resume();
  talk.rate = talk.ctx.sampleRate; talk.chunks = [];
  const src = talk.ctx.createMediaStreamSource(talk.stream);
  talk.node = talk.ctx.createScriptProcessor(4096, 1, 1);
  talk.node.onaudioprocess = ev => talk.chunks.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
  src.connect(talk.node); talk.node.connect(talk.ctx.destination);
  talk.src = src;
  $("#saymic").classList.add("on");
}
function to16k(chunks, rate) {
  const len = chunks.reduce((n, c) => n + c.length, 0), all = new Float32Array(len);
  let o = 0; for (const c of chunks) { all.set(c, o); o += c.length; }
  const step = rate / 16000, out = new Int16Array(Math.floor(len / step));
  for (let i = 0; i < out.length; i++) {
    const a = Math.floor(i * step), b = Math.min(len, Math.floor((i + 1) * step));
    let s = 0; for (let j = a; j < b; j++) s += all[j];
    const v = Math.max(-1, Math.min(1, s / Math.max(1, b - a)));
    out[i] = v * 32767;
  }
  return out;
}
async function talkStop(e) {
  if (e) e.preventDefault();
  if (!talk.node) return;
  $("#saymic").classList.remove("on");
  talk.node.disconnect(); talk.src.disconnect(); talk.node = null;
  const pcm = to16k(talk.chunks, talk.rate);
  if (pcm.length < 16000 * 0.4) return;               // a tap, not a sentence
  talk.busy = true; $("#saymic").disabled = true;
  const you = addLine("you", "…"); renderIdeas();
  const wait = addLine("her wait", "…");
  try {
    const r = await fetch("/api/talk", { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: pcm.buffer });
    const out = await r.json().catch(() => ({ error: "No answer from the PC." }));
    wait.remove();
    you.textContent = out.heard || "(nothing heard)";
    if (out.error) addLine("her err", out.error);
    else if (!out.lines || !out.lines.length) addLine("her", "Done.");
    else for (const l of out.lines) addLine("her", l.text + (l.detail ? "\n" + l.detail : ""));
    if (out.wav) new Audio("data:audio/wav;base64," + out.wav).play().catch(() => {});
  } catch { wait.remove(); addLine("her err", "Can't reach the PC."); }
  finally { talk.busy = false; $("#saymic").disabled = false; }
}
$("#saymic").addEventListener("pointerdown", talkStart);
for (const ev of ["pointerup", "pointercancel", "pointerleave"]) $("#saymic").addEventListener(ev, talkStop);
$("#saymic").addEventListener("contextmenu", e => e.preventDefault());


// ---- phones: the paired ones, and pairing a new one (from this PC only) ----
const ago = t => {
  if (!t) return "never";
  const s = Date.now() / 1000 - t;
  if (s < 90) return "just now";
  if (s < 5400) return Math.round(s / 60) + " minutes ago";
  if (s < 129600) return Math.round(s / 3600) + " hours ago";
  return new Date(t * 1000).toLocaleDateString();
};
function renderPhones() {
  const ul = $("#phones"), sig = JSON.stringify([S.phones, S.me]);
  if (ul.dataset.sig !== sig) {
    ul.dataset.sig = sig; ul.replaceChildren();
    if (!S.phones.length) ul.append(el("li", {}, el("p", { className: "hint", textContent: "No phones paired yet." })));
    for (const p of S.phones) {
      const forget = el("button", { className: "danger", textContent: "Forget" });
      forget.onclick = () => confirm(`Forget ${p.name || p.id}? It will have to pair again.`) &&
        act({ action: "forget_device", id: p.id }, forget);
      const tags = p.id === S.me.device ? [el("span", { className: "tag on", textContent: "this one" })] : [];
      ul.append(el("li", {}, el("div", { className: "main" }, el("b", { textContent: (p.name || "Phone") + "  " }), ...tags,
        el("p", { textContent: `paired ${new Date(p.created * 1000).toLocaleDateString()}, last used ${ago(p.last_used)}` })), forget));
    }
  }
  $("#pairbtn").hidden = !S.me.local;
  $("#pairremote").hidden = S.me.local;
  const info = $("#webinfo"), isig = JSON.stringify(S.web);
  if (info.dataset.sig !== isig) {
    info.dataset.sig = isig; info.replaceChildren();
    for (const a of S.web.addresses || [])
      info.append(el("li", {}, el("div", { className: "main" }, el("b", { textContent: a }),
        el("p", { textContent: a.includes("127.0.0.1") ? "this PC only" : "phones reach her here" }))));
    for (const [a, err] of Object.entries(S.web.errors || {}))
      info.append(el("li", {}, el("div", { className: "main" }, el("b", { textContent: a }),
        el("p", { className: "bad", textContent: "not listening: " + err }))));
    info.append(el("li", {}, el("div", { className: "main" }, el("b", { textContent: "Certificate " + (S.web.fingerprint_short || "") }),
      el("p", { className: "fp", textContent: S.web.fingerprint || "" }),
      el("p", { textContent: "The app shows these characters when you type the address: they must match." }))));
  }
}
let pairTimer;
$("#pairbtn").onclick = async e => {
  const out = await act({ action: "pair" }, e.currentTarget);
  if (!out || !out.code) return;
  $("#pairbox").hidden = false;
  $("#paddr").textContent = out.url; $("#pcode").textContent = out.code;
  $("#pfp").replaceChildren(out.fingerprint_short, el("small", { className: "fp", textContent: out.fingerprint }));
  $("#plink").value = out.link;
  $("#pwarn").hidden = out.reachable;
  const until = Date.now() + out.life * 1000;
  clearInterval(pairTimer);
  const tick = () => {
    const left = Math.max(0, Math.round((until - Date.now()) / 1000));
    $("#pleft").textContent = left ? `Works once, for ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} more.` : "That code has expired.";
    if (!left) { clearInterval(pairTimer); $("#pcode").classList.add("gone"); }
  };
  $("#pcode").classList.remove("gone"); tick(); pairTimer = setInterval(tick, 1000);
};
$("#pcopy").onclick = async () => {
  try { await navigator.clipboard.writeText($("#plink").value); toast("Copied."); }
  catch { $("#plink").select(); toast("Select it and copy.", true); }
};

// ---- the controls ----
$("#stop").onclick = e => act({ action: "stop" }, e.currentTarget);
$("#private").onchange = e => act({ action: "private", on: e.target.checked });
$("#renameform").onsubmit = e => { e.preventDefault(); act({ action: "name", name: $("#rename").value }, $("#renameform button")); };
$("#voice").onchange = e => act({ action: "voice", value: e.target.value });
$("#hear").onclick = e => act({ action: "hear" }, e.currentTarget);
$("#livevoice").onchange = e => act({ action: "live_voice", value: e.target.value });
$("#hudon").onchange = e => act({ action: "hud", on: e.target.checked });
$("#hudnote").onchange = e => act({ action: "hud", notifications: e.target.checked });
for (const [id, key] of [["#hclaude", "claude"], ["#hclauderead", "claude_read"], ["#hnotes", "notifications"]])
  document.querySelectorAll(id + " button").forEach(b => (b.onclick = () => act({ action: "heads_up", [key]: b.dataset.v }, b)));
document.querySelectorAll("#hmode button").forEach(b => (b.onclick = () => act({ action: "heads_up", mode: b.dataset.v }, b)));
$("#hauto").onchange = e => act({ action: "heads_up", auto_gaming: e.target.checked });
$("#hnudge").onchange = e => act({ action: "heads_up", nudges: e.target.checked });
$("#hwaiting").onchange = e => act({ action: "heads_up", claude_waiting: e.target.checked });
$("#hcal").onchange = e => act({ action: "heads_up", calendar: e.target.checked });
$("#hdown").onchange = e => act({ action: "heads_up", downloads: e.target.checked });
$("#brainform").onsubmit = async e => {
  e.preventDefault();
  const ok = await act({ action: "add_brain", name: $("#bname").value, kind: $("#bkind").value, url: $("#burl").value,
                         model: $("#bmodel").value, key: $("#bkey").value, agent: $("#bagent").checked }, $("#brainform button"));
  if (ok) $("#brainform").hidden = true;
};
$("#bcancel").onclick = () => ($("#brainform").hidden = true);
$("#newskill").onclick = () => openSkill(null);
$("#scancel").onclick = () => ($("#skillform").hidden = true);
$("#skillform").onsubmit = async e => {
  e.preventDefault();
  const ok = await act({ action: "save_skill", old: $("#sold").value, name: $("#sname").value,
                         description: $("#sdesc").value, steps: $("#ssteps").value }, $("#skillform button"));
  if (ok) $("#skillform").hidden = true;
};
$("#sdelete").onclick = async e => {
  if (!confirm("Delete this skill?")) return;
  if (await act({ action: "delete_skill", name: $("#sold").value }, e.currentTarget)) $("#skillform").hidden = true;
};
$("#saveabout").onclick = e => act({ action: "about", text: $("#about").value }, e.currentTarget);
$("#searchform").onsubmit = async e => {
  e.preventDefault();
  const out = await act({ action: "history", q: $("#q").value, when: $("#when").value }, $("#searchform button"));
  if (out) { $("#results").hidden = false; $("#results").textContent = out.results; }
};
$("#histon").onchange = e => act({ action: "history", on: e.target.checked });
$("#forgetall").onclick = e => confirm("Delete everything she has kept of your conversations?") && act({ action: "history", forget: true }, e.currentTarget);

// ---- start ----
let start = "self";
try { start = localStorage.getItem("delilah-tab") || start; } catch {}
if (start === "talk" && innerWidth > 860) start = "self";
const TABS = new Set([...document.querySelectorAll("#tabs button")].map(b => b.dataset.tab));
const pick = t => (TABS.has(t) ? t : "self");
show(pick(location.hash.slice(1) || start));
addEventListener("hashchange", () => location.hash && show(pick(location.hash.slice(1))));
refresh(true).then(renderIdeas);
setInterval(() => refresh(false), 2500);
requestAnimationFrame(loop);
