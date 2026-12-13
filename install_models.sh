#!/bin/bash
# Install the trained models you downloaded from Kaggle.
#
#   1. Put the downloaded *_rvc_model.zip files in the "models" folder.
#   2. Run:  ./install_models.sh
#
# Each model is then ready for the web app, ./try_my_voice.sh and ./start_realtime.sh.
# A model that is already installed is left alone. A newer model with the same name
# replaces the older one.
set -euo pipefail
cd "$(dirname "$0")"
shopt -s nullglob

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p assets/weights assets/indices

bundles=(models/*.zip)
if [ ${#bundles[@]} -eq 0 ]; then
  echo "No .zip files found in the models folder."
  exit 1
fi

for bundle in "${bundles[@]}"; do
  rm -rf "$TMP/unpacked"
  mkdir "$TMP/unpacked"
  unzip -q -o "$bundle" -d "$TMP/unpacked"
  weights=("$TMP"/unpacked/*.pth)
  if [ ${#weights[@]} -ne 1 ]; then
    echo "Skipping $bundle: expected exactly one .pth file inside."
    continue
  fi
  name="$(basename "${weights[0]}" .pth)"
  if [ -f "assets/weights/$name.pth" ] && cmp -s "${weights[0]}" "assets/weights/$name.pth"; then
    echo "$name: already installed."
    continue
  fi
  mv -f "${weights[0]}" "assets/weights/$name.pth"
  rm -f assets/indices/"$name"_added_*.index
  for index in "$TMP"/unpacked/*.index; do
    mv -f "$index" "assets/indices/${name}_$(basename "$index")"
  done
  echo "$name: installed."
done

echo
echo "Models available:"
ls assets/weights | sed -n 's/\.pth$//p' | sed 's/^/  /'
