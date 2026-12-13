# Voice Morph

Real-time voice changer for macOS, built on [RVC](https://github.com/RVC-Project/Retrieval-based-Voice-Conversion-WebUI)
(MIT). Speak into your microphone and be heard in a trained voice, locally or in Zoom, Meet and Slack.

No models are included. Train them with the Kaggle notebook below, or use any RVC v2 model (`.pth` + `.index`).

## 1. Set up (once)

Needs an Apple Silicon Mac with [Homebrew](https://brew.sh).

```bash
brew install python@3.12 ffmpeg
git clone <this repo> voice-morph && cd voice-morph
./setup_mac.sh
```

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
| `kaggle/`, `colab/` | Training notebooks |
| `requirments_macos_py312.txt` | macOS dependencies |

The original RVC web UI (`webui.py`) and real-time window (`start_realtime.sh`) still work.
