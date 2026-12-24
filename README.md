# Voice Morph

Real-time voice changer for macOS, built on [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)
(MIT). Speak into your microphone and be heard in a trained voice, locally or in Zoom, Meet and Slack.

No models are included. Train them with the Kaggle notebook below, or use any RVC v2 model (`.pth` + `.index`).

## 1. Set up (once)

Needs an Apple Silicon Mac with [Homebrew](https://brew.sh). Run these in Terminal, in order:

```bash
# Tools
xcode-select --install              # Apple's command line tools; skip if it says already installed
brew install git ffmpeg python@3.12

# The app
git clone https://github.com/anuj-consultadd/voice-morph.git
cd voice-morph

# Python libraries (into .venv) and the two base models, about 350 MB
./setup_mac.sh
```

That covers everything except these optional parts:

| For | Install |
|---|---|
| Meetings (Zoom, Meet, Slack) | `brew install blackhole-2ch`, then restart the Mac |
| Cleaning recordings | Nothing: `./clean_audio.sh` installs its own libraries on first use (about 2 GB with its model) |
| The original RVC real-time window | See [below](#original-rvc-screens) |

<details>
<summary>Installing the Python libraries by hand</summary>

`setup_mac.sh` and `clean_audio.sh` run these for you. Use them only if a script fails partway.

```bash
# Main app: everything in requirments_macos_py312.txt
python3.12 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirments_macos_py312.txt

# Cleaning tool: kept separate because it needs a newer PyTorch
python3.12 -m venv .venv-cleaner
.venv-cleaner/bin/python -m pip install --upgrade pip
.venv-cleaner/bin/python -m pip install audioread "audio-separator[cpu]==0.48.0"
```

Then run `./setup_mac.sh` again to download the base models.

</details>

## 2. Add trained models

Put each model's zip (the `<name>_rvc_model.zip` the Kaggle notebook produces) in `models/`, then:

```bash
./install_models.sh
```

This puts `<name>.pth` in `assets/weights/` and its `.index` in `assets/indices/`. A model from elsewhere works too:
copy the files there yourself, naming the index `<name>_added_….index`.

## 3. Use it

**Quick test**: record 10 seconds and hear it converted:

```bash
./try_my_voice.sh <name> <pitch>
```

Pitch is in semitones: `12` for a man speaking into a woman's voice, `-12` for the reverse, `0` otherwise.

**Live**: opens a control page at http://127.0.0.1:7866:

```bash
./start_live.sh
```

Pick the voice, pitch and delay mode, then press **Start**. Use headphones, or tick **Speaker mode** if you listen
through loudspeakers (it removes the other people's voices from your microphone, as meeting apps do).

### In meetings (Zoom, Meet, Slack)

1. Install the free virtual audio cable once: `brew install blackhole-2ch`, then restart the Mac.
2. On the control page set **Play the converted voice through** to **BlackHole 2ch** and press **Start**.
3. In the meeting app set the microphone to **BlackHole 2ch**.

If you hear nothing, allow microphone access for your terminal in System Settings > Privacy & Security > Microphone.

## Clean a recording before training

**Why:** the model learns everything it hears. Music behind the voice ends up in the trained voice.

**How:**

```bash
./clean_audio.sh "path/to/recording.m4a"
```

The voice alone is saved as `voice_only/recording.flac` next to the original, which is left untouched. Give it a
folder to clean every file in it. The first run installs the tool and downloads its model (about 640 MB); after that,
expect 1 to 1.5 minutes of work per minute of audio.

- **Use it for** clips with background music, such as films, videos and songs.
- **Skip it for** plain voice recordings with no music. It changes almost nothing.
- **It keeps every voice**, so cut out other people yourself. Listen to the result before training.

## Training new voices

[kaggle/rvc_train_on_kaggle.ipynb](kaggle/rvc_train_on_kaggle.ipynb) trains on a free Kaggle GPU (Accelerator:
GPU T4 x2, Internet on). Upload 10+ minutes (ideally 20–40) of clean speech per voice as a Kaggle dataset, list the
voices in Step 1, run all, and download the zips from **Output**. A Colab version is in `colab/`.

Only train on voices you have the right to use, and tell people when they are hearing a converted voice.

## What's added to RVC

| File | Purpose |
|---|---|
| `setup_mac.sh` | Environment and base model download |
| `install_models.sh` | Installs trained model zips |
| `try_my_voice.sh` | Record, convert, play back |
| `live_voice.py`, `live_voice.html`, `start_live.sh` | Live voice changer and its control page |
| `mic_echo_cancel.swift` | Speaker mode (macOS echo canceller), built automatically on first use |
| `clean_audio.sh` | Removes background music from recordings |
| `kaggle/`, `colab/` | Training notebooks |
| `requirments_macos_py312.txt` | macOS dependencies |

## Original RVC screens

Both still work, but you don't need them for anything above.

```bash
# Web UI, at http://localhost:7865
OMP_NUM_THREADS=1 .venv/bin/python webui.py

# Real-time window: needs its own Python once, because Homebrew's lacks the right window library
brew install uv
uv venv --python 3.12.6 --python-preference only-managed .venv-realtime
echo "import site; site.addsitedir('$PWD/.venv/lib/python3.12/site-packages')" \
  > .venv-realtime/lib/python3.12/site-packages/main_env.pth
./start_realtime.sh <name> <pitch>
```
