#!/usr/bin/env python
"""Live voice changer: a small local web page that controls real-time voice conversion.

Start it with ./start_live.sh, which opens http://127.0.0.1:7866 in the browser.
The page only talks to this program on this Mac. No audio leaves the machine.

How the sound flows:
  microphone -> short audio callback -> input queue -> worker (converts one block at a time)
             -> output queue -> the same callback -> headphones
The callback never waits for the conversion, so the meters stay live and a slow block shows up
as a counted dropout instead of freezing everything.
"""
import os
import sys

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ["OMP_NUM_THREADS"] = "4"   # same as the app's own real-time window

import argparse
import collections
import json
import select
import subprocess
import threading
import time
import traceback
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 7866
API = "/api/v2/"      # raised whenever the page and the program must change together: a page left open
                      # from before can then no longer send commands, and tells you to reload it
WEIGHTS = os.path.join(HERE, "assets", "weights")
PAGE = os.path.join(HERE, "live_voice.html")
SETTINGS_FILE = os.path.join(HERE, "live_voice_settings.json")
HELPER = os.path.join(HERE, "mic_echo_cancel")     # speaker mode: reads the microphone through macOS's
HELPER_SOURCE = HELPER + ".swift"                   # own echo canceller. Built from this file when needed.

# One block is converted at a time. Shorter blocks mean less delay but more work per second.
#   block:  seconds of speech converted per step
#   extra:  seconds of earlier speech the model also hears, for a steadier voice
#   margin: seconds of safety buffer that absorbs a block that takes longer than usual
#   about:  the delay measured on this Mac (M5), shown on the page before you go live
MODES = {
    "fast":     {"label": "Fast",     "block": 0.20, "extra": 2.0, "margin": 0.10, "f0": "rmvpe", "about": "0.45 s"},
    "balanced": {"label": "Balanced", "block": 0.30, "extra": 2.0, "margin": 0.10, "f0": "rmvpe", "about": "0.6 s"},
    "stable":   {"label": "Stable",   "block": 0.50, "extra": 2.0, "margin": 0.15, "f0": "rmvpe", "about": "0.85 s"},
}
CROSSFADE = 0.05      # seconds blended between one block and the next
DEVICE_LATENCY = (0.01, 0.01)   # asks the sound devices for small buffers: about 55 ms in and out together
LOUDNESS_FOLLOW = 0.5  # 0 = output loudness copies your voice exactly, 1 = the model's own loudness
# Speaker mode only. The echo canceller leaves a faint trace of the other people's voices. Sound
# quieter than GATE_LEVEL is not converted at all, unless someone at this Mac spoke within the
# last GATE_HOLD seconds.
GATE_LEVEL = 10 ** (-42 / 20)
GATE_HOLD = 0.3
DEFAULTS = {"model": "", "pitch": 0, "input": "", "output": "", "mode": "balanced",
            "speaker_mode": False, "speaker": ""}


class UserError(Exception):
    """A problem worth showing on the page as it is."""


class Fifo:
    """A queue of audio samples shared by the audio callback and the worker."""

    def __init__(self):
        self.chunks = collections.deque()
        self.size = 0
        self.changed = threading.Condition()

    def put(self, samples):
        with self.changed:
            self.chunks.append(samples)
            self.size += len(samples)
            self.changed.notify()

    def get(self, count):
        """Exactly `count` samples, or None if that many are not here yet."""
        with self.changed:
            if self.size < count:
                return None
            out = np.empty(count, dtype=np.float32)
            filled = 0
            while filled < count:
                chunk = self.chunks[0]
                take = min(len(chunk), count - filled)
                out[filled:filled + take] = chunk[:take]
                if take == len(chunk):
                    self.chunks.popleft()
                else:
                    self.chunks[0] = chunk[take:]
                filled += take
            self.size -= count
            return out

    def wait(self, count, timeout):
        with self.changed:
            return self.changed.wait_for(lambda: self.size >= count, timeout)


def to_db(level):
    return round(20 * float(np.log10(level)), 1) if level > 1e-5 else -100.0


def build_helper():
    """Compile the microphone helper if it is missing or older than its source."""
    if os.path.exists(HELPER) and os.path.getmtime(HELPER) >= os.path.getmtime(HELPER_SOURCE):
        return
    try:
        done = subprocess.run(["swiftc", "-O", "-swift-version", "5", HELPER_SOURCE, "-o", HELPER],
                              capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UserError(f"Speaker mode needs Apple's command line tools. Run  xcode-select --install  first. ({error})")
    if done.returncode != 0:
        raise UserError("Speaker mode could not be built: " + done.stderr.strip()[-300:])


class EchoCancelledStream:
    """Speaker mode. The microphone comes through the helper, which uses macOS's own echo
    canceller to remove what the loudspeakers are playing. The converted voice goes out through
    an ordinary output stream."""

    def __init__(self, engine, rate, microphone, speaker, output_device, output_channels):
        build_helper()
        self.engine, self.closed, self.out = engine, False, None
        self.chunk = 4 * (rate // 100)                        # 10 ms of samples at a time
        self.helper = subprocess.Popen([HELPER, str(rate), "cancel", microphone, speaker],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        waiting, _, _ = select.select([self.helper.stderr], [], [], 10)
        said = self.helper.stderr.readline().decode("utf8", "replace").strip() if waiting else ""
        if not said.startswith("READY"):
            self.close()
            raise UserError("Speaker mode could not start: " + (said.replace("ERROR ", "") or "the microphone did not open."))
        self.out = sd.OutputStream(samplerate=rate, blocksize=0, latency=DEVICE_LATENCY[1], dtype="float32",
                                   device=output_device, channels=output_channels, callback=self.play)
        self.latency = (0.03, self.out.latency)               # the canceller adds roughly 30 ms

    def play(self, outdata, frames, time_info, status):
        try:
            self.engine.fill(outdata, frames, status)
        except Exception:
            outdata.fill(0)
            traceback.print_exc()

    def listen(self):
        while not self.closed:
            data = self.helper.stdout.read(self.chunk)
            if len(data) < self.chunk:
                break
            self.engine.feed(np.frombuffer(data, dtype=np.float32))
        if not self.closed:
            self.engine.fail_live("The microphone stopped unexpectedly.")

    def start(self):
        threading.Thread(target=self.listen, daemon=True).start()
        self.out.start()

    def abort(self):
        self.close()

    def close(self):
        self.closed = True
        out, self.out = self.out, None
        if out is not None:
            try:
                out.abort()
                out.close()
            except Exception:
                pass
        if self.helper.poll() is None:
            self.helper.terminate()
            try:
                self.helper.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.helper.kill()


class Engine:
    def __init__(self, stream_factory=None):
        self.stream_factory = stream_factory     # tests pass a stand-in for the sound devices
        self.status, self.message, self.error = "booting", "Starting up…", ""
        self.going_live = False
        self.settings = self.load_settings()
        self.models, self.inputs, self.outputs = [], [], []
        self.default_input = self.default_output = ""
        self.rvc = None
        self.loaded_model = None
        self.ready = None            # (model, mode) that is loaded, warmed up and ready to go live
        self.stream = None
        self.worker = None
        self.running = False
        self.token = 0
        self.live_since = 0.0
        self.gating, self.gate_hold, self.loudness_follow = False, 0, LOUDNESS_FOLLOW
        self.input_name = self.output_name = self.speaker_name = ""
        self.reset_meters()
        self.pending = None
        self.wake = threading.Condition()
        threading.Thread(target=self.control_loop, daemon=True).start()

    # ---------- settings ----------

    def load_settings(self):
        settings = dict(DEFAULTS)
        try:
            with open(SETTINGS_FILE, encoding="utf8") as f:
                settings.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
        except Exception:
            pass
        return settings

    def clean(self, values):
        """Merge values from the page into the current settings, keeping only valid ones."""
        settings = dict(self.settings)
        if values.get("model") in self.models:
            settings["model"] = values["model"]
        if settings["model"] not in self.models:
            settings["model"] = self.models[0] if self.models else ""
        if values.get("mode") in MODES:
            settings["mode"] = values["mode"]
        if "pitch" in values:
            try:
                settings["pitch"] = max(-24, min(24, int(round(float(values["pitch"])))))
            except (TypeError, ValueError):
                pass
        if isinstance(values.get("speaker_mode"), bool):
            settings["speaker_mode"] = values["speaker_mode"]
        for key, known in (("input", self.inputs), ("output", self.outputs), ("speaker", self.outputs)):
            if values.get(key) in known or values.get(key) == "":
                settings[key] = values[key]
            if settings[key] not in known:
                settings[key] = ""          # "" means the system default device
        self.settings = settings
        try:
            with open(SETTINGS_FILE, "w", encoding="utf8") as f:
                json.dump(settings, f, indent=1)
        except OSError:
            pass
        return settings

    # ---------- commands from the page ----------

    def submit(self, command, values=None):
        if self.status == "booting":
            return
        settings = self.clean(values or {})
        if command == "start":
            self.set_status("loading", "Starting…", going_live=True)
        elif command == "stop" and self.status == "loading":
            self.message = "Stopping…"
        with self.wake:
            self.pending = (command, settings)
            self.wake.notify()

    def set_pitch(self, values):
        settings = self.clean({"pitch": values.get("pitch")})
        if self.rvc is not None:
            self.rvc.change_key(settings["pitch"])

    def control_loop(self):
        try:
            self.boot()
        except Exception as error:
            traceback.print_exc()
            self.status, self.message = "failed", ""
            self.error = f"The conversion engine could not start: {error}"
            return
        while True:
            with self.wake:
                while self.pending is None:
                    self.wake.wait()
                command, settings = self.pending
                self.pending = None
            try:
                if command == "stop":
                    self.stop_stream()
                    self.set_status("idle", "")
                elif command == "prepare":
                    if self.status != "live":
                        self.prepare(settings)
                        self.set_status("idle", "")
                elif command == "start":
                    self.start(settings)
                elif command == "devices":
                    if self.status != "live":
                        self.refresh_lists()
            except Exception as error:
                if not isinstance(error, UserError):
                    traceback.print_exc()
                self.stop_stream()
                self.set_status("idle", "")
                self.error = str(error) if isinstance(error, UserError) else f"Something went wrong: {error}"

    def set_status(self, status, message, going_live=False):
        self.status, self.message, self.going_live = status, message, going_live
        if status != "idle":
            self.error = ""

    def interrupted(self):
        """True when the page has asked for something else while a slow step was running."""
        return self.pending is not None

    # ---------- start-up ----------

    def boot(self):
        global torch, F, tat, librosa, sd, rtrvc
        self.message = "Loading the conversion engine…"
        import librosa
        import sounddevice as sd
        import torch
        import torch.nn.functional as F
        import torchaudio.transforms as tat
        from configs.config import Config
        from infer import rtrvc
        self.config = Config()
        self.refresh_lists()
        self.clean({})
        if self.settings["model"]:
            self.prepare(self.settings)      # load the last used voice now, so Start is instant
        self.set_status("idle", "")

    def refresh_lists(self):
        self.models = sorted(name[:-4] for name in os.listdir(WEIGHTS) if name.endswith(".pth"))
        if self.stream is None:
            sd._terminate()                  # PortAudio only notices new devices after a restart
            sd._initialize()
        devices = sd.query_devices()
        self.inputs = [d["name"] for d in devices
                       if d["max_input_channels"] > 0 and "blackhole" not in d["name"].lower()]
        self.outputs = [d["name"] for d in devices if d["max_output_channels"] > 0]
        try:
            self.default_input = sd.query_devices(kind="input")["name"]
            self.default_output = sd.query_devices(kind="output")["name"]
        except Exception:
            self.default_input = self.default_output = ""

    # ---------- loading a voice ----------

    def prepare(self, settings):
        model, mode = settings["model"], settings["mode"]
        if not model:
            raise UserError("No voice models found in assets/weights. Install one with ./install_models.sh.")
        going_live = self.going_live
        if self.ready != (model, mode):
            self.stop_stream()
            self.ready = None
            if self.loaded_model != model:
                self.set_status("loading", f"Loading voice “{model}”…", going_live)
                voice = rtrvc.RVC(settings["pitch"], 0, os.path.join(WEIGHTS, model + ".pth"), "", 0,
                                  self.config, self.rvc)
                if getattr(voice, "net_g", None) is None:
                    raise UserError(f"The voice “{model}” could not be loaded. The terminal shows the details.")
                self.rvc, self.loaded_model = voice, model
            self.set_status("loading", "Warming up…", going_live)
            self.build(mode)
            for _ in range(3):               # the first conversions are slow; get them out of the way
                self.process(np.zeros(self.block_frame, dtype=np.float32))
            self.reset_buffers()
            self.ready = (model, mode)
        self.rvc.change_key(settings["pitch"])

    def build(self, mode):
        choice, device = MODES[mode], self.config.device
        self.sr = sr = self.rvc.tgt_sr
        self.zc = zc = sr // 100

        def frames(seconds):
            return int(np.round(seconds * sr / zc)) * zc

        self.block_frame = frames(choice["block"])
        self.block_frame_16k = 160 * self.block_frame // zc
        self.extra_frame = frames(choice["extra"])
        self.margin = choice["margin"]
        self.sola_buffer_frame = min(frames(CROSSFADE), 4 * zc)
        self.sola_search_frame = zc
        self.f0method = choice["f0"]
        self.input_wav = torch.zeros(
            self.extra_frame + frames(CROSSFADE) + self.sola_search_frame + self.block_frame,
            device=device, dtype=torch.float32)
        self.input_wav_res = torch.zeros(160 * self.input_wav.shape[0] // zc, device=device, dtype=torch.float32)
        self.sola_buffer = torch.zeros(self.sola_buffer_frame, device=device, dtype=torch.float32)
        self.sola_den_kernel = torch.ones(1, 1, self.sola_buffer_frame, device=device, dtype=torch.float32)
        self.skip_head = self.extra_frame // zc
        self.return_length = (self.block_frame + self.sola_buffer_frame + self.sola_search_frame) // zc
        self.fade_in = torch.sin(0.5 * np.pi * torch.linspace(
            0.0, 1.0, steps=self.sola_buffer_frame, device=device, dtype=torch.float32)) ** 2
        self.fade_out = 1 - self.fade_in
        self.resampler = tat.Resample(orig_freq=sr, new_freq=16000, dtype=torch.float32).to(device)

    def reset_buffers(self):
        for tensor in (self.input_wav, self.input_wav_res, self.sola_buffer,
                       self.rvc.cache_pitch, self.rvc.cache_pitchf):
            tensor.zero_()

    # ---------- converting one block ----------

    def process(self, block):
        """Convert one block of microphone audio. Same steps as the app's own real-time window."""
        size, zc = self.block_frame, self.zc
        self.input_wav[:-size] = self.input_wav[size:].clone()
        self.input_wav[-size:] = torch.from_numpy(block).to(self.config.device)
        self.input_wav_res[:-self.block_frame_16k] = self.input_wav_res[self.block_frame_16k:].clone()
        self.input_wav_res[-160 * (size // zc + 1):] = self.resampler(self.input_wav[-size - 2 * zc:])[160:]
        voice = self.rvc.infer(self.input_wav_res, self.block_frame_16k, self.skip_head,
                               self.return_length, self.f0method)

        if self.loudness_follow < 1:         # make the loudness follow the speaker
            def envelope(samples):
                rms = librosa.feature.rms(y=samples.cpu().numpy(), frame_length=4 * zc, hop_length=zc)
                rms = torch.from_numpy(rms).to(self.config.device)
                return F.interpolate(rms.unsqueeze(0), size=voice.shape[0] + 1, mode="linear",
                                     align_corners=True)[0, 0, :-1]
            mine = envelope(self.input_wav[self.extra_frame:][:voice.shape[0]])
            theirs = envelope(voice)
            theirs = torch.max(theirs, torch.zeros_like(theirs) + 1e-3)
            voice *= torch.pow(mine / theirs, 1.0 - self.loudness_follow)

        # Line this block up with the end of the previous one and blend across the join (SOLA)
        head = voice[None, None, :self.sola_buffer_frame + self.sola_search_frame]
        match = F.conv1d(head, self.sola_buffer[None, None, :])
        energy = torch.sqrt(F.conv1d(head ** 2, self.sola_den_kernel) + 1e-8)
        offset = int(torch.argmax(match[0, 0] / energy[0, 0]))
        voice = voice[offset:]
        voice[:self.sola_buffer_frame] *= self.fade_in
        voice[:self.sola_buffer_frame] += self.sola_buffer * self.fade_out
        self.sola_buffer[:] = voice[size:size + self.sola_buffer_frame]
        return np.clip(voice[:size].cpu().numpy(), -1.0, 1.0).astype(np.float32)

    # ---------- going live ----------

    def start(self, settings):
        self.set_status("loading", "Starting…", going_live=True)
        self.stop_stream()
        self.prepare(settings)
        if self.interrupted():
            return self.set_status("idle", "")
        self.reset_buffers()
        self.reset_meters()
        self.set_status("loading", "Opening the microphone…", going_live=True)
        self.refresh_lists()                 # notice devices plugged in since the last look
        devices = {d["name"]: d for d in sd.query_devices()}
        chosen = []
        for key, kind in (("input", "input"), ("output", "output")):
            name = settings[key] or (self.default_input if kind == "input" else self.default_output)
            if name not in devices or devices[name][f"max_{kind}_channels"] < 1:
                raise UserError(f"The {kind} device “{name or 'default'}” is not available. "
                                "Pick another one, or click Refresh.")
            chosen.append(devices[name])
        self.input_name, self.output_name = chosen[0]["name"], chosen[1]["name"]
        speaker_mode = bool(settings.get("speaker_mode")) and self.stream_factory is None
        self.speaker_name = (settings.get("speaker") or self.default_output) if speaker_mode else ""
        if speaker_mode and self.speaker_name not in devices:
            raise UserError("Speaker mode: the loudspeakers to cancel are not available. Pick them again.")
        # In speaker mode quiet sound is not converted, and the output is exactly as loud as the
        # voice going in, so the faint remains of other people's voices stay faint.
        self.gating, self.gate_hold = speaker_mode, 0
        self.loudness_follow = 0.0 if speaker_mode else LOUDNESS_FOLLOW
        self.fifo_in, self.fifo_out = Fifo(), Fifo()
        self.token += 1
        self.running = True
        warm = threading.Event()
        self.worker = threading.Thread(target=self.work, args=(self.token, warm), daemon=True)
        self.worker.start()
        warm.wait(timeout=30)                # the worker has done its practice blocks
        factory = self.stream_factory or sd.Stream
        try:
            if speaker_mode:
                self.stream = EchoCancelledStream(self, self.sr, self.input_name, self.speaker_name,
                                                  chosen[1]["index"], min(chosen[1]["max_output_channels"], 2))
            else:
                self.stream = factory(
                    samplerate=self.sr, blocksize=0, latency=DEVICE_LATENCY, dtype="float32",
                    device=(chosen[0]["index"], chosen[1]["index"]),
                    channels=(min(chosen[0]["max_input_channels"], 2), min(chosen[1]["max_output_channels"], 2)),
                    callback=self.callback)
            self.device_delay = float(sum(self.stream.latency))
            self.stream.start()
        except UserError:
            self.stop_stream()
            raise
        except Exception as error:
            self.stop_stream()
            raise UserError(f"The sound devices could not be opened: {error}")
        self.live_since = time.time()
        self.set_status("live", "")

    def stop_stream(self):
        self.running = False
        self.token += 1
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.abort()
                stream.close()
            except Exception:
                pass
        worker, self.worker = self.worker, None
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=3)

    def reset_meters(self):
        self.in_level = self.out_level = 0.0
        self.silent_frames = 0
        self.heard = False
        self.blocks = self.dropouts = self.overloads = self.device_warnings = self.trims = 0
        self.block_seconds = self.block_average = self.block_worst = 0.0
        self.delay = self.device_delay = 0.0
        self.playing = self.in_gap = False
        self.recent = collections.deque(maxlen=400)      # seconds each recent block took

    def callback(self, indata, outdata, frames, time_info, status):
        """Runs every few milliseconds on the sound device's thread. Must stay quick."""
        try:
            self.feed(indata[:, 0].copy() if indata.shape[1] == 1 else indata.mean(axis=1, dtype=np.float32))
            self.fill(outdata, frames, status)
        except Exception:
            outdata.fill(0)
            traceback.print_exc()

    def feed(self, mono):
        """Fresh microphone samples arrive here."""
        self.fifo_in.put(mono)
        peak = float(np.abs(mono).max()) if len(mono) else 0.0
        self.in_level = max(peak, self.in_level * 0.8)
        self.silent_frames = self.silent_frames + len(mono) if peak == 0.0 else 0
        self.heard = self.heard or peak > 0.0

    def fill(self, outdata, frames, status=None):
        """The output device asks for its next samples here."""
        ready = self.fifo_out.get(frames)
        if ready is None:
            outdata.fill(0)
            self.out_level *= 0.8
            if self.playing and not self.in_gap:         # the next block was not converted in time
                self.dropouts += 1
                self.in_gap = True
        else:
            outdata[:] = ready[:, None]
            self.playing, self.in_gap = True, False
            self.out_level = max(float(np.abs(ready).max()), self.out_level * 0.8)
        if status:
            self.device_warnings += 1

    def gate(self, block):
        """Speaker mode: silence the stretches where nobody at this Mac is talking."""
        frames = block.reshape(-1, self.zc)               # 10 ms pieces
        loud = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1)) > GATE_LEVEL
        keep = np.zeros(len(frames), dtype=bool)
        hold = self.gate_hold
        for i, is_loud in enumerate(loud):
            if is_loud:
                hold = int(GATE_HOLD * 100)
                keep[max(0, i - 3):i] = True              # and the 30 ms before: soft starts of words
            keep[i] = hold > 0
            hold = max(0, hold - 1)
        self.gate_hold = hold
        if keep.all():
            return block
        out = block.copy()
        out.reshape(-1, self.zc)[~keep] = 0
        return out

    def fail_live(self, message):
        """Something broke while live: stop and show why."""
        self.error = message
        with self.wake:
            self.pending = ("stop", self.settings)
            self.wake.notify()

    def work(self, token, warm):
        """Converts the microphone audio one block at a time."""
        # The first conversions on a new thread are slow. Do them on silence before any real
        # audio arrives, and note how long a normal block takes.
        usual = 0.0
        try:
            for _ in range(3):
                began = time.perf_counter()
                self.process(np.zeros(self.block_frame, dtype=np.float32))
                usual = time.perf_counter() - began
            self.reset_buffers()
        finally:
            warm.set()
        first = True
        while self.running and token == self.token:
            if not self.fifo_in.wait(self.block_frame, 0.2):
                continue
            if self.fifo_in.size > 2 * self.block_frame:   # falling behind: skip to the newest speech
                self.fifo_in.get(self.fifo_in.size - self.block_frame)
                self.overloads += 1
            block = self.fifo_in.get(self.block_frame)
            if block is None:
                continue
            began = time.perf_counter()
            try:
                converted = self.process(self.gate(block) if self.gating else block)
            except Exception as error:
                traceback.print_exc()
                if token == self.token:
                    self.fail_live(f"Conversion stopped: {error}")
                return
            took = time.perf_counter() - began
            if token != self.token:
                return
            if first:
                # The safety buffer, added once: enough that a later block may take `margin`
                # longer than usual before the sound runs out.
                lead = max(0.0, self.margin + usual - took)
                self.fifo_out.put(np.zeros(int(lead * self.sr), dtype=np.float32))
                first = False
            self.recent.append(took)
            waiting = self.fifo_out.size
            limit = self.block_frame + int((self.margin + 0.3) * self.sr)
            if waiting > limit:                            # the output device runs slower than the
                self.fifo_out.get(waiting - self.block_frame)   # microphone: do not let the delay creep up
                waiting = self.block_frame
                self.trims += 1
            self.fifo_out.put(converted)
            self.blocks += 1
            self.block_seconds = took
            self.block_average = took if self.blocks == 1 else 0.85 * self.block_average + 0.15 * took
            self.block_worst = max(self.block_worst, took)
            self.delay = (self.block_frame + waiting) / self.sr + took + self.device_delay

    # ---------- what the page shows ----------

    def snapshot(self):
        live = self.status == "live"
        warning = ""
        if live:
            if "blackhole" in self.input_name.lower():
                warning = ("The microphone is set to BlackHole, which is the cable to the meeting app, so there is "
                           "nothing to convert. Set Microphone to your real microphone, and set “Play the "
                           "converted voice through” to BlackHole 2ch.")
            elif self.silent_frames > 2 * self.sr and not (self.gating and self.heard):
                warning = ("The microphone is sending pure silence. macOS is probably blocking it: open System "
                           "Settings > Privacy & Security > Microphone and allow the app you started this from "
                           "(Terminal or Visual Studio Code), then start again.")
            elif self.overloads:
                warning = "This Mac cannot keep up in this mode, so some speech is being skipped. Choose a more stable mode."
            elif "speaker" in self.output_name.lower() and self.output_name != self.speaker_name:
                warning = ("The output is a loudspeaker, so the microphone hears the converted voice and "
                           "converts it again. Use headphones.")
        block = self.block_frame / self.sr if self.ready or live else 0
        return {
            "status": self.status,
            "message": self.message,
            "error": self.error,
            "warning": warning,
            "going_live": self.going_live,
            "ready": {"model": self.ready[0], "mode": self.ready[1]} if self.ready else None,
            "settings": self.settings,
            "models": self.models,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "default_input": self.default_input,
            "default_output": self.default_output,
            "page": int(os.path.getmtime(PAGE)),     # open pages reload themselves when this changes
            "modes": [{"id": key, "label": mode["label"], "about": mode.get("about", "")}
                      for key, mode in MODES.items()],
            "live": {
                "seconds": int(time.time() - self.live_since) if live else 0,
                "input": self.input_name if live else "",
                "output": self.output_name if live else "",
                "cancelling": self.speaker_name if live else "",
                "trims": self.trims,
                "in_db": to_db(self.in_level) if live else -100.0,
                "out_db": to_db(self.out_level) if live else -100.0,
                "block_ms": int(block * 1000),
                "work_ms": int(self.block_average * 1000),
                "worst_ms": int(self.block_worst * 1000),
                "delay_ms": int(self.delay * 1000),
                "device_ms": int(self.device_delay * 1000),
                "device_warnings": self.device_warnings,
                "blocks": self.blocks,
                "dropouts": self.dropouts,
                "overloads": self.overloads,
            },
        }


# ---------- the local web server ----------

ENGINE = None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def local(self):
        """Only this Mac's own browser may talk to the program."""
        host = self.headers.get("Host", "").rsplit(":", 1)[0]
        origin = self.headers.get("Origin")
        allowed = (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")
        return host in ("127.0.0.1", "localhost") and (origin is None or origin in allowed)

    def reply(self, body, kind="application/json", code=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.local():
            return self.reply({"error": "local use only"}, code=403)
        if self.path.split("?")[0] == "/":
            with open(PAGE, "rb") as f:
                return self.reply(f.read(), "text/html; charset=utf-8")
        if self.path == API + "state":
            return self.reply(ENGINE.snapshot())
        self.reply({"error": "not found"}, code=404)

    def do_POST(self):
        if not self.local() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.reply({"error": "local use only"}, code=403)
        try:
            values = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            assert isinstance(values, dict)
        except Exception:
            return self.reply({"error": "bad request"}, code=400)
        if not self.path.startswith(API):
            return self.reply({"error": "this page is out of date: reload it"}, code=404)
        action = self.path[len(API):]
        if action in ("start", "stop", "prepare", "devices"):
            ENGINE.submit(action, values)
        elif action == "pitch":
            ENGINE.set_pitch(values)
        elif action == "quit":
            self.reply({"ok": True})
            ENGINE.stop_stream()
            os._exit(0)
        else:
            return self.reply({"error": "not found"}, code=404)
        self.reply(ENGINE.snapshot())


def main():
    global ENGINE
    parser = argparse.ArgumentParser(description="Live voice changer")
    parser.add_argument("--no-browser", action="store_true", help="do not open the page automatically")
    options = parser.parse_args()
    sys.argv = sys.argv[:1]                  # the app's own settings code reads the command line too
    os.chdir(HERE)
    sys.path.insert(0, HERE)
    sys.setswitchinterval(0.002)             # lets the audio callback get its turn quickly
    url = f"http://127.0.0.1:{PORT}"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        try:
            urllib.request.urlopen(f"{url}{API}state", timeout=2)
        except Exception:
            sys.exit(f"Port {PORT} is in use by another program.")
        print(f"The live voice changer is already running: {url}")
        if not options.no_browser:
            webbrowser.open(url)
        return
    ENGINE = Engine()
    print(f"Live voice changer: {url}   (press Ctrl+C here to quit)", flush=True)
    if not options.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    ENGINE.stop_stream()


if __name__ == "__main__":
    main()
