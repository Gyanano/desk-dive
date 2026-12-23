"""Local CPU-only SenseVoiceSmall INT8 ASR via sherpa-onnx."""
import asyncio
import atexit
import base64
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import re
import time
import wave

import numpy as np

from paths import app_root
from telemetry import elapsed_ms, log

_META_TAG = re.compile(r"<\|[^|>]*\|>")
_WS = re.compile(r"\s+")
_DEFAULT_DIR = app_root() / ".runtime" / "sensevoice"


def _clean_text(text):
    text = _META_TAG.sub("", text or "")
    text = _WS.sub(" ", text).strip()
    return text


def _decode_wav_b64(wav_b64):
    raw = base64.b64decode(wav_b64)
    with io.BytesIO(raw) as buf:
        with wave.open(buf, "rb") as wf:
            rate = wf.getframerate()
            channels = wf.getnchannels()
            width = wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"Expected 16-bit PCM WAV, got {width * 8}-bit")
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return rate, np.ascontiguousarray(samples, dtype=np.float32)


class SenseVoiceASR:
    def __init__(self, model_dir=None, *, threads=4, language="auto", enabled=True):
        self.model_dir = Path(model_dir) if model_dir else _DEFAULT_DIR
        self.model_path = self.model_dir / "model.int8.onnx"
        self.tokens_path = self.model_dir / "tokens.txt"
        self.threads = max(1, int(threads))
        self.language = language or "auto"
        self.enabled = bool(enabled)
        self._recognizer = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="asr")
        atexit.register(self._executor.shutdown, wait=False)

    @property
    def available(self):
        if not self.enabled:
            return False
        if not (self.model_path.is_file() and self.tokens_path.is_file()):
            return False
        try:
            import sherpa_onnx  # noqa: F401
        except ImportError:
            return False
        return True

    def _ensure_loaded(self):
        if self._recognizer is not None:
            return self._recognizer
        if not self.available:
            raise RuntimeError("SenseVoiceSmall ASR model or sherpa-onnx unavailable")
        import sherpa_onnx

        start = time.perf_counter()
        if hasattr(sherpa_onnx.OfflineRecognizer, "from_sense_voice"):
            recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(self.model_path),
                tokens=str(self.tokens_path),
                num_threads=self.threads,
                provider="cpu",
                language=self.language,
                use_itn=True,
                debug=False,
            )
        else:
            cfg = sherpa_onnx.OfflineRecognizerConfig(
                sense_voice=sherpa_onnx.OfflineSenseVoiceModelConfig(
                    model=str(self.model_path),
                    tokens=str(self.tokens_path),
                    language=self.language,
                    use_itn=1,
                ),
                num_threads=self.threads,
                provider="cpu",
            )
            recognizer = sherpa_onnx.OfflineRecognizer(cfg)
        self._recognizer = recognizer
        log("asr_ready", engine="sensevoice", provider="cpu",
            threads=self.threads, load_ms=elapsed_ms(start))
        return recognizer

    async def warmup(self):
        if not self.available:
            log("asr_unavailable", model_exists=self.model_path.is_file())
            return False
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(self._executor, self._ensure_loaded)
            return True
        except Exception as exc:
            log("asr_error", stage="warmup", error=type(exc).__name__)
            return False

    def transcribe_pcm(self, samples, sample_rate=16000):
        start = time.perf_counter()
        recognizer = self._ensure_loaded()
        audio = np.ascontiguousarray(samples, dtype=np.float32)
        stream = recognizer.create_stream()
        stream.accept_waveform(sample_rate, audio)
        recognizer.decode_stream(stream)
        text = _clean_text(getattr(stream.result, "text", ""))
        ms = elapsed_ms(start)
        audio_s = len(audio) / max(1, sample_rate)
        rtf = round((ms / 1000.0) / audio_s, 4) if audio_s > 0 else 0.0
        log("asr_result", elapsed_ms=ms, audio_s=round(audio_s, 3), rtf=rtf, chars=len(text))
        return text, ms

    def transcribe_wav_b64(self, wav_b64):
        rate, samples = _decode_wav_b64(wav_b64)
        return self.transcribe_pcm(samples, rate)

    async def transcribe_pcm_bytes(self, pcm_bytes, sample_rate=16000, timeout_s=2.0):
        """Decode raw int16 mono PCM bytes directly (used for live streaming captions)."""
        if not self.available or not pcm_bytes:
            return ""
        samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
        loop = asyncio.get_running_loop()
        text, _ = await asyncio.wait_for(
            loop.run_in_executor(self._executor, self.transcribe_pcm, samples, sample_rate),
            timeout=timeout_s,
        )
        return text

    async def transcribe(self, clip, timeout_s=5.0):
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(
            loop.run_in_executor(self._executor, self.transcribe_wav_b64, clip.wav_b64),
            timeout=timeout_s,
        )

    def close(self):
        self._executor.shutdown(wait=False)
