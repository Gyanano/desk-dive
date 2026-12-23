"""16 kHz PCM. PortAudio only copies blocks into a bounded queue.
The capture worker owns all segmentation, ONNX state and WAV encoding.
"""
import asyncio
import base64
import io
from pathlib import Path
import queue
import threading
import time
import wave

import numpy as np

from core.types import AudioClip
from paths import app_root
from telemetry import elapsed_ms, log

RATE = 16000
BLOCK = 512
SAMPLE_BYTES = 2
RING_BYTES = RATE * SAMPLE_BYTES * 3 // 2
MODEL = app_root() / ".runtime" / "silero_vad_16k_op15.onnx"


def encode_wav(pcm, mode, stopped):
    with io.BytesIO() as memory:
        with wave.open(memory, "wb") as wav:
            wav.setparams((1, SAMPLE_BYTES, RATE, 0, "NONE", "not compressed"))
            wav.writeframes(pcm)
        data = base64.b64encode(memory.getbuffer()).decode("ascii")
    clip = AudioClip(wav_b64=data, trigger=mode, stopped=stopped,
                     duration_ms=len(pcm) * 1000 / (RATE * SAMPLE_BYTES),
                     encode_ms=elapsed_ms(stopped))
    log("audio_clip", source=mode, duration_ms=clip.duration_ms,
        audio_wav_encode_ms=clip.encode_ms, target_met=clip.encode_ms < 10)
    return clip


class Silero:
    def __init__(self):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])
        if self.session.get_providers() != ["CPUExecutionProvider"]:
            raise RuntimeError("VAD requires CPU-only inference")
        self.sr = np.array(RATE, np.int64)
        self.reset()
        log("vad_ready", provider="CPUExecutionProvider", threads=1)

    def reset(self):
        self.state = np.zeros((2, 1, 128), np.float32)
        self.window = np.zeros((1, BLOCK + 64), np.float32)

    def __call__(self, pcm):
        self.window[0, 64:] = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        out, self.state = self.session.run(None, {"input": self.window, "state": self.state,
                                                  "sr": self.sr})
        self.window[0, :64] = self.window[0, -64:]
        return float(out[0, 0])


class Recorder:
    def __init__(self, mode, config, emit, vad=None):
        if mode not in ("ptt", "vad", "live"):
            raise ValueError("Invalid audio mode")
        if not 300 <= config["pre_roll_ms"] <= 500 or not 1 <= config["max_seconds"] <= 30:
            raise ValueError("Invalid recording duration")
        self.mode, self.emit = mode, emit
        self.is_vad = mode in ("vad", "live")
        self.pre = int(config["pre_roll_ms"] * RATE * SAMPLE_BYTES / 1000)
        self.limit = int(config["max_seconds"] * RATE * SAMPLE_BYTES)
        self.silence = int(config["silence_ms"] * RATE / 1000)
        self.threshold = config["threshold"]
        if not 0 < self.threshold < 1 or not RATE//10 <= self.silence <= RATE*3:
            raise ValueError("Invalid VAD parameters")
        self.vad = (vad or Silero()) if self.is_vad else None
        self.reset()

    def reset(self):
        self.ring = bytearray()
        self.recording = None
        self.prefix = self.quiet = self.voiced = self.onset = 0
        self._partial_blocks = 0
        if self.vad:
            self.vad.reset()

    def begin(self):
        if self.recording is None:
            self.recording = self.ring[-self.pre:]
            self.prefix = len(self.recording)
            self.emit("listening", self.prefix * 1000 / RATE / SAMPLE_BYTES)

    def finish(self, stamp):
        if self.recording is None:
            return
        data = self.recording
        body = len(data) - self.prefix
        # Keep the captured silence after speech. Cutting off the tail
        # degrades short-command recognition in the audio encoder.
        if self.is_vad:
            valid = self.voiced >= RATE * 0.12
        else:
            valid = body >= RATE * SAMPLE_BYTES // 10 and (
                np.max(np.abs(np.frombuffer(data, dtype="<i2").astype(np.int32))) > 48)
        self.reset()
        if valid:
            trigger = "vad" if self.is_vad else self.mode
            self.emit("clip", encode_wav(data, trigger, stamp))
        else:
            self.emit("discard", "short_or_silent")

    def feed(self, block):
        if len(block) != BLOCK*SAMPLE_BYTES:
            raise ValueError("Expected exactly 512 int16 samples")
        if self.vad:
            speech = self.vad(block) >= self.threshold
            self.onset = self.onset+1 if speech else 0
            if self.recording is None and self.onset >= 2:
                self.begin()
            if self.recording is not None:
                self.voiced += BLOCK if speech else 0
                self.quiet = 0 if speech else self.quiet + BLOCK
        self.ring.extend(block)
        if len(self.ring) > RING_BYTES:
            del self.ring[:-RING_BYTES]
        if self.recording is None:
            return
        self.recording.extend(block)
        if self.mode == "live" and self.voiced >= RATE * 0.28:
            self._partial_blocks += 1
            if self._partial_blocks >= 12:
                self._partial_blocks = 0
                self.emit("partial", bytes(self.recording[self.prefix:]))
        if len(self.recording) - self.prefix >= self.limit:
            self.reset()
            self.emit("discard", "duration_limit")
        elif self.vad and self.quiet >= self.silence:
            self.finish(time.perf_counter())


class AudioDriver:
    def __init__(self, mode, config, on_event, *, continuous=False, on_level=None):
        self.mode, self.config, self.on_event = mode, config, on_event
        self.continuous = bool(continuous)
        self.on_level = on_level
        self._queue = queue.Queue(maxsize=64)
        self._stop = threading.Event()
        self._overflow = threading.Event()
        self._generation = 0
        self._thread = threading.Thread(name="pcm", target=self._worker, daemon=True)

    async def start(self):
        self.loop = asyncio.get_running_loop()
        self.ready = self.loop.create_future()
        self._thread.start()
        await asyncio.wait_for(self.ready, 12)

    def _send(self, name, value=None):
        try:
            self._queue.put_nowait((name, value, self._generation))
        except queue.Full:
            self._overflow.set()

    def trigger(self, name, stamp):
        self._send(name, stamp)

    def enable(self, enabled):
        # Discard any pending recording/clip at modal and task boundaries.
        self._generation += 1
        self._send("enable", enabled)

    def _callback(self, data, frames, timing, status):
        if status.input_overflow:
            self._overflow.set()
        self._send("block", bytes(data))

    def _deliver(self, name, value, generation):
        if self._stop.is_set():
            return
        if name == "ready":
            if not self.ready.done():
                self.ready.set_result(True)
        elif name == "error" and not self.ready.done():
            self.ready.set_exception(value)
        elif generation == self._generation or name == "error":
            if name == "level":
                if self.on_level:
                    try:
                        self.on_level(value)
                    except Exception:
                        pass
            else:
                self.on_event(name, value)

    def _worker(self):
        try:
            import sounddevice as sd
            enabled, generation = True, 0

            def emit(name, value):
                nonlocal enabled
                if name == "clip" and not self.continuous:
                    enabled = False
                self.loop.call_soon_threadsafe(self._deliver, name, value, generation)

            recorder = Recorder(self.mode, self.config, emit)
            level_tick = 0
            with sd.RawInputStream(device=self.config["device"], samplerate=RATE, channels=1,
                                   dtype="int16", blocksize=BLOCK, latency="low",
                                   callback=self._callback) as stream:
                log("microphone_ready", mode=self.mode, rate=RATE, channels=1, dtype="int16",
                    latency_ms=round(stream.latency*1000, 2), device=stream.device)
                emit("ready", None)
                while not self._stop.is_set():
                    try:
                        name, value, gen = self._queue.get(timeout=1)
                    except queue.Empty:
                        raise OSError("Audio stream stopped delivering samples") from None
                    if self._overflow.is_set() or not stream.active:
                        raise OSError("Audio capture overflow or device disconnected")
                    if name == "enable":
                        generation, enabled = gen, value
                        recorder.reset()
                    elif enabled and gen == generation:
                        if name == "block":
                            recorder.feed(value)
                            if self.on_level is not None:
                                level_tick += 1
                                if level_tick >= 2:
                                    level_tick = 0
                                    samples = np.frombuffer(value, dtype="<i2").astype(np.float32)
                                    rms = float(np.sqrt(np.mean(samples * samples)))
                                    level = min(1.0, rms / 4500.0)
                                    self.loop.call_soon_threadsafe(self._deliver, "level", level, generation)
                        elif name == "ptt_down":
                            recorder.begin()
                        elif name == "ptt_up":
                            recorder.finish(value)
        except Exception as exc:
            if not self._stop.is_set():
                self.loop.call_soon_threadsafe(self._deliver, "error", exc, self._generation)

    async def close(self):
        self._stop.set()
        self._send("stop")
        if self._thread.is_alive():
            await asyncio.to_thread(self._thread.join, 3)
        log("audio_stopped", joined=not self._thread.is_alive())
