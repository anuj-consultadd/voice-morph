#!/bin/bash
# Remove background music from recordings, keeping only the voice. Runs entirely on this Mac.
#
#   ./clean_audio.sh "some file.m4a"     one file
#   ./clean_audio.sh recordings/         every audio or video file directly in a folder
#
# Results are saved as "<same name>.flac" in a "voice_only" folder next to the input. Files already
# done are skipped. The first run installs the tool (github.com/nomadkaraoke/python-audio-separator)
# and downloads its model, about 640 MB.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TOOL="$HERE/.venv-cleaner"
INPUT="${1:-}"

if [ -z "$INPUT" ] || [ ! -e "$INPUT" ]; then
  echo "Usage: ./clean_audio.sh <audio file or folder>"
  exit 1
fi
command -v ffmpeg >/dev/null || { echo "Install ffmpeg first:  brew install ffmpeg"; exit 1; }

if [ ! -x "$TOOL/bin/audio-separator" ]; then
  command -v python3.12 >/dev/null || { echo "Install Python 3.12 first:  brew install python@3.12"; exit 1; }
  echo "First run: installing the cleaning tool (a few minutes)..."
  python3.12 -m venv "$TOOL"
  "$TOOL/bin/python" -m pip install -q --upgrade pip
  "$TOOL/bin/python" -m pip install -q audioread "audio-separator[cpu]==0.48.0"
fi

if [ -d "$INPUT" ]; then FOLDER="${INPUT%/}"; else FOLDER="$(dirname "$INPUT")"; fi
OUT="$FOLDER/voice_only"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$OUT" "$TMP/in" "$TMP/out"

# Convert each input to plain WAV first: the separator cannot read every format (.m4a for one).
prepare() {
  local name
  name="$(basename "${1%.*}")"
  if [ -f "$OUT/$name.flac" ]; then
    echo "Already done, skipping: $name"
  else
    echo "Preparing: $(basename "$1")"
    ffmpeg -y -nostdin -hide_banner -loglevel error -i "$1" -vn -ar 44100 "$TMP/in/$name.wav"
  fi
}

if [ -d "$INPUT" ]; then
  while IFS= read -r -d '' file; do
    prepare "$file"
  done < <(find "$FOLDER" -maxdepth 1 -type f \( -iname '*.mp3' -o -iname '*.wav' -o -iname '*.m4a' \
      -o -iname '*.flac' -o -iname '*.ogg' -o -iname '*.opus' -o -iname '*.aac' -o -iname '*.wma' \
      -o -iname '*.mp4' -o -iname '*.mkv' -o -iname '*.mov' -o -iname '*.webm' \) -print0)
else
  prepare "$INPUT"
fi

if [ -z "$(ls -A "$TMP/in")" ]; then
  echo "Nothing to do."
  exit 0
fi

"$TOOL/bin/audio-separator" "$TMP/in" \
  --model_filename model_bs_roformer_ep_317_sdr_12.9755.ckpt \
  --model_file_dir "$HERE/.model-downloads/cleaner" --output_dir "$TMP/out" \
  --output_format FLAC --single_stem Vocals \
  --mdxc_overlap 2 --mdxc_batch_size 4

for result in "$TMP"/out/*.flac; do
  name="$(basename "$result")"
  mv "$result" "$OUT/${name%%_(Vocals)*}.flac"
done
echo "Voice-only audio saved in: $OUT"
