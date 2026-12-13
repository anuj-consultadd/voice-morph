#!/bin/bash
# Open the live voice changer: a small page in your browser at http://127.0.0.1:7866
#
#   ./start_live.sh
#
# Pick the voice, pitch and devices on the page, then press Start. Use headphones.
#
# For a meeting (Zoom, Meet, Slack): on the page set "Play the converted voice through" to
# BlackHole 2ch, and in the meeting app choose BlackHole 2ch as the microphone.
# If you listen to the meeting through loudspeakers instead of headphones, tick "Speaker mode".
# To quit, press Ctrl+C here or click Quit on the page.
set -euo pipefail
cd "$(dirname "$0")"
PYTHONPATH="$PWD" exec .venv/bin/python live_voice.py "$@"
