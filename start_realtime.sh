#!/bin/bash
# Open the real-time voice changer window with one of your models already filled in.
#
#   ./start_realtime.sh female_voice 12     a man speaking into the female model
#   ./start_realtime.sh male_voice -12      a woman speaking into the male model
#   ./start_realtime.sh male_voice          same pitch range as the model: no shift
#
# In the window: pick your microphone and your HEADPHONES, then click "Start audio conversion".
# Use headphones, not the speakers: through speakers the microphone hears the converted voice
# and converts it again.
set -euo pipefail
cd "$(dirname "$0")"

MODEL="${1:-}"
PITCH="${2:-0}"

if [ -z "$MODEL" ] || [ ! -f "assets/weights/$MODEL.pth" ]; then
  echo "Usage: ./start_realtime.sh <model> [pitch]"
  echo "Models available:"
  ls assets/weights | sed -n 's/\.pth$//p' | sed 's/^/  /'
  exit 1
fi

INDEX="$(ls -t assets/indices/"$MODEL"_added_*.index 2>/dev/null | head -1 || true)"
if [ -z "$INDEX" ]; then
  echo "No index file for $MODEL found in assets/indices (the window needs one selected)."
  exit 1
fi

# Fill in the model and settings this Mac keeps up with. Devices chosen earlier are kept.
.venv/bin/python - "$PWD/assets/weights/$MODEL.pth" "$PWD/$INDEX" "$PITCH" <<'EOF'
import json, sys

path = "configs/config.json"
try:
    with open(path, encoding="utf8") as f:
        settings = json.load(f)
except Exception:
    settings = {}
for key, default in {
    "sg_hostapi": "Core Audio", "sg_wasapi_exclusive": False, "sg_input_device": "", "sg_output_device": "",
    "sr_type": "sr_model", "threhold": -60, "rms_mix_rate": 0, "crossfade_length": 0.05, "extra_time": 2.5,
}.items():
    settings.setdefault(key, default)
settings.update(
    pth_path=sys.argv[1],
    index_path=sys.argv[2],
    pitch=int(sys.argv[3]),
    formant=0.0,
    sr_type="sr_model",
    index_rate=0,        # keep at 0 on this Mac: using the index live makes the window freeze
    block_time=0.5,      # half-second blocks: measured to keep up on this Mac's processor
    f0method="rmvpe",
)
with open(path, "w", encoding="utf8") as f:
    json.dump(settings, f)
EOF

# The window needs Tk 8.6. Homebrew's Python ships Tk 9, which the app's window library cannot
# use, so the window runs on a second Python (.venv-realtime) that reuses the packages in .venv.
TK_BASE="$(.venv-realtime/bin/python -c 'import sys; print(sys.base_prefix)')"
export TCL_LIBRARY="$TK_BASE/lib/tcl8.6" TK_LIBRARY="$TK_BASE/lib/tk8.6"

echo "Opening the real-time window with $MODEL (pitch $PITCH)..."
PYTHONPATH="$PWD" exec .venv-realtime/bin/python realtime_gui.py
