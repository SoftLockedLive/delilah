#!/usr/bin/env bash
# Install Delilah for the current user (no sudo; nothing outside your home).
#
#   scripts/install.sh [--gpu] [--hud] [--echo-cancel] [--waybar] [--no-start]
#   scripts/install.sh --units
#
#   --gpu          Whisper on an NVIDIA GPU (pip CUDA 12 libraries, ~1 GB)
#   --hud          the on-screen HUD service (needs system packages, see README)
#   --echo-cancel  a PipeWire echo-cancelled mic, so you can talk over her on speakers
#   --waybar       copy the Waybar chip script to ~/.local/share/delilah/
#   --no-start     set everything up but don't start the service
#   --units        only the systemd units and timers again (and a new copy of the
#                  Waybar chip beside yours, if it changed): after an update, or
#                  after changing "backup"/"selftest" in settings.json; no restart
#
# Steps: .venv with uv + requirements.txt, the models (scripts/fetch-models.sh),
# the Whisper models warmed up, a `delilah` command in ~/.local/bin, and
# systemd --user units from systemd/ (the daily check's timer on; the nightly
# backup timer only when settings.json has "backup": {"to": ...}). Safe to run again.
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
cd "$HERE"

GPU=0 HUD=0 EC=0 WAYBAR=0 START=1 ONLY_UNITS=0
for a in "$@"; do
  case $a in
    --gpu) GPU=1 ;; --hud) HUD=1 ;; --echo-cancel) EC=1 ;; --waybar) WAYBAR=1 ;;
    --no-start) START=0 ;; --units) ONLY_UNITS=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }
need() { command -v "$1" >/dev/null || { echo "missing: $1 ($2)" >&2; exit 1; }; }
UNITS="$HOME/.config/systemd/user"
# a template from systemd/ with the repo path and the timers' times filled in (ops.py)
render() { .venv/bin/python ops.py render-unit "$1" > "$UNITS/$1"; echo "  $UNITS/$1"; }

timers() {
  render delilah-failed@.service
  render delilah-selftest.service
  render delilah-selftest.timer
  render delilah-backup.service
  render delilah-backup.timer
  systemctl --user daemon-reload
  systemctl --user enable $1 delilah-selftest.timer
  echo "  daily check at $(.venv/bin/python -c 'import ops; print(ops.calendar_time("selftest")[:5])') (delilah selftest by hand any time)"
  to=$(.venv/bin/python -c 'import ops; print(ops.backup_conf()["to"])')
  if [[ -n $to ]]; then
    systemctl --user enable $1 delilah-backup.timer
    echo "  nightly backup to $to (delilah backup by hand any time)"
  else
    systemctl --user disable --now delilah-backup.timer 2>/dev/null || true
    echo "  nightly backup off (set \"backup\": {\"to\": \"/a/folder\"} in settings.json, then --units)"
  fi
}

if (( ONLY_UNITS )); then
  [[ -x .venv/bin/python ]] || { echo "not installed yet: run scripts/install.sh first" >&2; exit 1; }
  say "systemd --user units (again)"
  mkdir -p "$UNITS"
  render delilah.service
  [[ -f $UNITS/delilah-hud.service ]] && render delilah-hud.service
  [[ -f $UNITS/delilah-echo-cancel.service ]] && render delilah-echo-cancel.service
  timers --now
  chip="$HOME/.local/share/delilah/delilah-chip.py"
  if [[ -f $chip ]] && ! cmp -s <(sed "s#os.path.expanduser(\"~/delilah\")#\"$HERE\"#" \
      extras/waybar/delilah-chip.py) "$chip"; then
    sed "s#os.path.expanduser(\"~/delilah\")#\"$HERE\"#" extras/waybar/delilah-chip.py > "$chip.new"
    echo "  the Waybar chip changed: the new one is $chip.new"
    echo "  (yours is left alone, it may have your own changes: diff them, then move it over)"
  fi
  echo "  (nothing restarted: systemctl --user restart delilah to use a changed delilah.service)"
  exit 0
fi

say "checking the system"
need uv "install it: curl -LsSf https://astral.sh/uv/install.sh | sh"
need parec "PulseAudio or PipeWire's pulse layer (pulseaudio-utils / pipewire-pulse)"
need paplay "same package as parec"
need pactl "same package as parec"
need systemctl "a systemd user session"
for opt in wpctl playerctl notify-send grim wl-copy fd hyprctl makoctl ollama openssl; do
  command -v "$opt" >/dev/null || { [[ $opt == fd ]] && command -v fdfind >/dev/null; } \
    || echo "  (optional, not found: $opt; README 'Requirements' says what it is for)"
done

say "Python environment (.venv, Python 3.12)"
[[ -d .venv ]] || uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
if (( GPU )); then
  uv pip install --python .venv/bin/python -r requirements-gpu.txt
fi

say "models"
scripts/fetch-models.sh

say "Whisper models (downloaded once from Hugging Face)"
.venv/bin/python - <<PY
from faster_whisper import WhisperModel
for name in ("base.en", "small.en"):
    WhisperModel(name, device="cpu", compute_type="int8")
    print("  ok  ", name)
if $GPU:
    from huggingface_hub import snapshot_download
    snapshot_download("mobiuslabsgmbh/faster-whisper-large-v3-turbo")
    print("  ok   large-v3-turbo (GPU)")
PY

say "the delilah command"
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/delilah" <<SH
#!/bin/sh
exec "$HERE/.venv/bin/python" "$HERE/delilah.py" "\$@"
SH
chmod +x "$HOME/.local/bin/delilah"
echo "  ~/.local/bin/delilah -> $HERE/delilah.py"
case :$PATH: in *:$HOME/.local/bin:*) ;; *) echo "  (add ~/.local/bin to your PATH)";; esac

say "systemd --user units"
mkdir -p "$UNITS" "$HOME/.config/delilah"
chmod 700 "$HOME/.config/delilah"
render delilah.service
(( HUD )) && render delilah-hud.service
if (( EC )); then
  render delilah-echo-cancel.service
  mic=$(.venv/bin/python -c 'import settings; print(settings.load().get("mic") or "")')
  [[ -n $mic ]] || mic=$(pactl get-default-source)
  sed "s#@MIC@#$mic#" extras/pipewire/echo-cancel.conf > "$HOME/.config/delilah/echo-cancel.conf"
  touch "$HOME/.config/delilah/echo-cancel"
  echo "  echo cancel on mic: $mic"
fi
systemctl --user daemon-reload

if (( WAYBAR )); then
  mkdir -p "$HOME/.local/share/delilah"
  sed "s#os.path.expanduser(\"~/delilah\")#\"$HERE\"#" extras/waybar/delilah-chip.py \
    > "$HOME/.local/share/delilah/delilah-chip.py"
  chmod +x "$HOME/.local/share/delilah/delilah-chip.py"
  echo "  ~/.local/share/delilah/delilah-chip.py (add the modules from its top comment to Waybar)"
fi

if (( START )); then
  say "starting"
  (( EC )) && systemctl --user enable --now delilah-echo-cancel.service
  systemctl --user enable --now delilah.service
  (( HUD )) && systemctl --user enable --now delilah-hud.service
fi

say "timers"
if (( START )); then timers --now; else timers; fi

say "done"
cat <<TXT
Next:
  delilah check                      what is found and what is missing
  ollama pull qwen3.5:9b             the default local brain (or: delilah brain add ...)
  journalctl --user -u delilah -f    watch her listen
  delilah web                        her settings page (https://127.0.0.1:8379 on this PC)
  delilah pair                       pair the phone app
Then say "hey Delilah, learn my voice" (README: First run).
TXT
