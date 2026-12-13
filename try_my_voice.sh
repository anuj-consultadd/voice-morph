#!/bin/bash
# Record your voice, convert it with one of your trained models, and play both.
#
#   ./try_my_voice.sh female_voice 12          record 10 seconds from the microphone
#   ./try_my_voice.sh male_voice 0 20          record 20 seconds
#   ./try_my_voice.sh female_voice 12 me.m4a   use an existing recording instead
#
# The second value is the pitch shift in semitones: 12 when a man speaks into the female
# model, -12 when a woman speaks into the male model, 0 when the voices are of similar pitch.
set -euo pipefail
cd "$(dirname "$0")"

MODEL="${1:-}"
PITCH="${2:-0}"
SOURCE="${3:-10}"

if [ -z "$MODEL" ] || [ ! -f "assets/weights/$MODEL.pth" ]; then
  echo "Usage: ./try_my_voice.sh <model> [pitch] [seconds or audio file]"
  echo "Models available:"
  ls assets/weights | sed -n 's/\.pth$//p' | sed 's/^/  /'
  exit 1
fi

mkdir -p my_voice_tests
STAMP="$(date +%H%M%S)"
INPUT="my_voice_tests/${STAMP}_me.wav"
RESULT="my_voice_tests/${STAMP}_${MODEL}.wav"

if [ -f "$SOURCE" ]; then
  ffmpeg -y -hide_banner -loglevel error -i "$SOURCE" -ac 1 "$INPUT"
else
  echo "Recording $SOURCE seconds. Speak now..."
  ffmpeg -y -hide_banner -loglevel error -f avfoundation -i ":default" -t "$SOURCE" -ac 1 "$INPUT" || {
    echo "Could not record. Allow microphone access for this terminal in"
    echo "System Settings > Privacy & Security > Microphone, then try again."
    exit 1
  }
  echo "Recording done."
fi

echo "Converting with $MODEL (pitch $PITCH)..."
OMP_NUM_THREADS=1 PYTHONPATH="$PWD" PYTHONSAFEPATH=1 .venv/bin/python infer/cli.py \
  --model "$MODEL.pth" --input "$INPUT" --output "$RESULT" \
  --pitch "$PITCH" --index-rate 0.75 --overwrite

echo "Saved: $RESULT"
if [ -z "${NO_PLAY:-}" ]; then
  echo "Playing your recording..."
  afplay "$INPUT"
  echo "Playing the converted voice..."
  afplay "$RESULT"
fi
