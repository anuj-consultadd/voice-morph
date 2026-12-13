#!/bin/bash
# One-time setup on a Mac (Apple Silicon): Python environment + the base files the app needs.
#   ./setup_mac.sh
set -euo pipefail
cd "$(dirname "$0")"

command -v ffmpeg >/dev/null || { echo "Install ffmpeg first:  brew install ffmpeg"; exit 1; }
command -v python3.12 >/dev/null || { echo "Install Python 3.12 first:  brew install python@3.12"; exit 1; }

[ -x .venv/bin/python ] || python3.12 -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r requirments_macos_py312.txt

# Speech features and pitch detection (about 350 MB), from the RVC authors' Hugging Face repo
.venv/bin/python - <<'EOF'
from huggingface_hub import hf_hub_download
for name, folder in [("hubert_base/config.json", "assets"), ("hubert_base/preprocessor_config.json", "assets"),
                     ("hubert_base/pytorch_model.bin", "assets"), ("rmvpe.pt", "assets/rmvpe")]:
    print("ready:", hf_hub_download("lj1995/VoiceConversionWebUI", name, local_dir=folder))
EOF

mkdir -p assets/weights assets/indices models
echo "Setup done. Put your *_rvc_model.zip files in models/ and run ./install_models.sh"
