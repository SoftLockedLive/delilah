#!/usr/bin/env bash
# Download the models Delilah needs into the repo, from their official
# release pages, and check each one against the SHA-256 it was tested with.
#
#   scripts/fetch-models.sh          all three (about 400 MB)
#   scripts/fetch-models.sh --check  only check what is already there
#   scripts/fetch-models.sh --small  also the int8 Kokoro (voice.py prefers it:
#                                    ~250 MB less RAM, slightly faster)
#
#   kokoro/   Kokoro v1.0 text-to-speech (her voice)        github.com/thewh1teagle/kokoro-onnx
#   kws/      sherpa-onnx keyword spotter, zipformer
#             gigaspeech 3.3M (the always-on "hey <name>")  github.com/k2-fsa/sherpa-onnx
#   speaker/  WeSpeaker CAM++ (VoxCeleb) voice print model  github.com/k2-fsa/sherpa-onnx
#
# The Whisper models (speech to text) are not here: faster-whisper fetches
# them from Hugging Face on first use (scripts/install.sh warms them up).
set -euo pipefail
cd "$(dirname "$0")/.."

KOKORO=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
SHERPA=https://github.com/k2-fsa/sherpa-onnx/releases/download
KWS=sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01

# path  sha256  url
FILES=(
  "kokoro/kokoro-v1.0.onnx 7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5 $KOKORO/kokoro-v1.0.onnx"
  "kokoro/voices-v1.0.bin bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d $KOKORO/voices-v1.0.bin"
  "speaker/campp.onnx 7acd352a0372de23ce49379b02864833b7f3f501b4ea25248fc977389f08e5fc $SHERPA/speaker-recongition-models/wespeaker_en_voxceleb_CAM%2B%2B.onnx"
)
KWS_SHA=f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a
KWS_URL=$SHERPA/kws-models/$KWS.tar.bz2

ok()   { printf '  ok   %s\n' "$1"; }
fail() { printf '  FAIL %s\n' "$1" >&2; exit 1; }

check_sum() {   # file sha
  [[ -f $1 ]] && [[ $(sha256sum "$1" | cut -d' ' -f1) == "$2" ]]
}

if [[ ${1:-} == --small ]]; then
  FILES+=("kokoro/kokoro-v1.0.int8.onnx 6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb $KOKORO/kokoro-v1.0.int8.onnx")
fi

if [[ ${1:-} == --check ]]; then
  bad=0
  for f in "${FILES[@]}"; do
    read -r path sha _ <<<"$f"
    if check_sum "$path" "$sha"; then ok "$path"; else echo "  missing/bad $path"; bad=1; fi
  done
  [[ -f kws/$KWS/tokens.txt ]] && ok "kws/$KWS" || { echo "  missing kws/$KWS"; bad=1; }
  exit $bad
fi

command -v curl >/dev/null || fail "curl is needed"
mkdir -p kokoro kws speaker

for f in "${FILES[@]}"; do
  read -r path sha url <<<"$f"
  if check_sum "$path" "$sha"; then ok "$path (already there)"; continue; fi
  echo "  get  $path"
  curl -fL --retry 3 --progress-bar -o "$path.part" "$url"
  check_sum "$path.part" "$sha" || { rm -f "$path.part"; fail "$path: checksum does not match"; }
  mv "$path.part" "$path"
  ok "$path"
done

if [[ -f kws/$KWS/tokens.txt ]]; then
  ok "kws/$KWS (already there)"
else
  echo "  get  kws/$KWS"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fL --retry 3 --progress-bar -o "$tmp/kws.tar.bz2" "$KWS_URL"
  check_sum "$tmp/kws.tar.bz2" "$KWS_SHA" || fail "kws: checksum does not match"
  tar -xjf "$tmp/kws.tar.bz2" -C kws "$KWS"
  ok "kws/$KWS"
fi
echo "models ready."
