"""The desktop lives in RAM. Only the producer thread ever owns a camera."""
import asyncio
import base64
import ctypes as ct
import io
from pathlib import Path
import threading
import time
import weakref
from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np

from paths import resource_root
from telemetry import elapsed_ms, log

# comtypes' first import initializes COM and registers a main-thread atexit
# uninitializer. Do that on the main thread, before starting any workers.
try:
    import comtypes
except (ImportError, OSError) as error:
    comtypes = None
    log("com_unavailable", reason=repr(error))


@dataclass(frozen=True, slots=True)
class Frame:
    timestamp: float
    width: int
    height: int
    pixels: np.ndarray  # BGR or BGRA, independently owned, read-only
    backend: str
    capture_ms: float


class DxFrames:
    """DXCam 0.3.0 adapter. Recycle storage only after the final reader leaves."""

    def __init__(self, camera):
        self.camera = camera
        self.free = deque()
        self.last = None
        self.closed = False
        self.lock = threading.Lock()
        lib = ct.WinDLL(str(resource_root() / "native" / "driver.dll"))
        self.map = lib.map_frame
        self.map.argtypes = [ct.POINTER(ct.c_void_p), ct.c_void_p, ct.c_uint, ct.c_uint,
                             ct.POINTER(ct.c_void_p), ct.POINTER(ct.c_uint)]
        self.release = lib.free_frame
        self.release.argtypes = [ct.c_void_p]
        self.release.restype = None

    def retire(self, slot):
        with self.lock:
            if self.closed:
                self.release(slot)
            else:
                self.free.append(slot)

    def close(self):
        self.last = None
        with self.lock:
            self.closed = True
            while self.free:
                self.release(self.free.pop())

    def __call__(self):
        cam = self.camera
        h, w = cam.height, cam.width
        if cam.rotation_angle:
            return cam.grab(copy=True, new_frame_only=False)
        if not cam._acquire_new_frame():
            return self.last
        with self.lock:
            slot = self.free.pop() if self.free else ct.c_void_p()
        data, pitch = ct.c_void_p(), ct.c_uint()
        try:
            hr = self.map(ct.byref(slot), cam._duplicator.texture, w, h,
                          ct.byref(data), ct.byref(pitch))
            if hr < 0:
                raise OSError(f"D3D11 map failed: {hr:#x}")
            raw = (ct.c_ubyte * (h * pitch.value)).from_address(data.value)
            # Any NumPy view keeps its backing object alive. Returning the
            # slot on deque eviction alone could overwrite a slow reader.
            weakref.finalize(raw, self.retire, slot)
        except BaseException:
            self.release(slot)
            raise
        finally:
            cam._duplicator.release_frame()
        self.last = np.ndarray((h, w, 4), np.uint8, buffer=raw, strides=(pitch.value, 4, 1))
        return self.last


def frame_diff(a, b):
    """Mean absolute luminance delta on a tiny 96x54 grayscale thumbnail (~0.15 ms)."""
    ga = cv2.cvtColor(a, cv2.COLOR_BGRA2GRAY) if a.shape[2] == 4 else cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    gb = cv2.cvtColor(b, cv2.COLOR_BGRA2GRAY) if b.shape[2] == 4 else cv2.cvtColor(b, cv2.COLOR_BGR2GRAY)
    ta = cv2.resize(ga, (96, 54), interpolation=cv2.INTER_AREA)
    tb = cv2.resize(gb, (96, 54), interpolation=cv2.INTER_AREA)
    return float(np.mean(np.abs(ta.astype(np.int16) - tb.astype(np.int16))))


_DXGI_RETRY_CODES = ("-0x7ff8ffa9", "0x887a0026", "0x887a0001")


def _is_transient_dxgi_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(code in msg for code in _DXGI_RETRY_CODES) or "access lost" in msg


class ScreenDriver:
    def __init__(self, backend, fps, max_edge, jpeg_quality):
        if backend not in ("auto", "mss") or not 10 <= fps <= 15:
            raise ValueError("Expected auto/mss and 10–15 FPS")
        if not 1 <= max_edge <= 2560 or not 1 <= jpeg_quality <= 100:
            raise ValueError("Invalid encoding settings")
        self.fps, self.edge, self.quality = fps, max_edge, jpeg_quality
        self.backend = backend
        self.frames = deque(maxlen=30)
        self.samples = deque(maxlen=300)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._wake = threading.Event()
        self._pending = None
        self._thread = threading.Thread(target=self._run, name="capture", daemon=True)
        self.error = None

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    def pause(self):
        """Pause continuous screen capture and release queued frames from RAM."""
        if self._paused.is_set():
            return
        self._paused.set()
        self._clear()
        log("capture_paused")

    def resume_nowait(self):
        """Wake the capture thread without waiting for the next frame."""
        if not self._paused.is_set():
            return
        self._paused.clear()
        self._wake.set()
        log("capture_resumed")

    async def resume(self):
        """Resume capture and wait for one fresh frame when the thread is alive."""
        self.resume_nowait()
        if self._thread.is_alive():
            await self.after(time.perf_counter())

    async def start(self):
        loop = asyncio.get_running_loop()
        self._ready = asyncio.Event()
        self._signal = lambda: loop.call_soon_threadsafe(self._ready.set)
        self._thread.start()
        await asyncio.wait_for(self._ready.wait(), timeout=25)
        self.check()

    def check(self):
        if self.error:
            raise RuntimeError(f"Capture failed: {self.error}") from self.error

    async def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            await asyncio.to_thread(self._thread.join, 3)
        if self._thread.is_alive():
            raise RuntimeError("Capture shutdown timed out")
        await asyncio.to_thread(self._clear)

    def _clear(self):
        with self._lock:
            old, self.frames = self.frames, deque(maxlen=30)
        old.clear()

    def latest(self):
        self.check()
        with self._lock:
            return self.frames[-1]  # immutable metadata and shallow pixel reference

    async def after(self, timestamp):
        """Wait for a sample started after the previous action, without polling."""
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        with self._lock:
            if self.frames:
                last = self.frames[-1]
                if last.timestamp - last.capture_ms / 1000 > timestamp:
                    return
            self._pending = (timestamp, lambda: loop.call_soon_threadsafe(ready.set))
        try:
            await asyncio.wait_for(ready.wait(), timeout=2)
        finally:
            with self._lock:
                self._pending = None

    def measurements(self, start, end):
        with self._lock:
            samples = tuple(self.samples)
        return [s for s in samples if start <= s[0] < end]

    def _run(self):
        if self.backend == "auto":
            try:
                if comtypes is None:
                    raise RuntimeError("COM unavailable")
                comtypes.CoInitialize()
                try:
                    for attempt in range(3):
                        if self._stop.is_set():
                            return
                        had_frames = bool(self.frames)
                        try:
                            self._run_dxcam()
                            return
                        except Exception as exc:
                            can_retry = (
                                attempt < 2
                                and not self._stop.is_set()
                                and (had_frames or _is_transient_dxgi_error(exc))
                            )
                            if not can_retry:
                                raise
                            log("capture_retry", source="dxcam", attempt=attempt + 1, reason=repr(exc))
                            if self._stop.wait(0.20):
                                return
                finally:
                    comtypes.CoUninitialize()
                return
            except Exception as exc:
                log("capture_fallback", source="dxcam", target="mss", reason=repr(exc))
        if self._stop.is_set():
            return
        try:
            import mss
            with mss.MSS() as camera:
                primary = next(m for m in camera.monitors[1:] if m["left"] == m["top"] == 0)
                self._produce("mss", lambda: np.asarray(camera.grab(primary)))
        except Exception as exc:
            self.error = exc
            log("capture_failed", reason=repr(exc))
            self._signal()

    def _run_dxcam(self):
        import dxcam
        with dxcam.create(output_color="BGRA", backend="dxgi") as camera:
            frames = DxFrames(camera)
            try:
                self._produce("dxcam", frames)
            finally:
                frames.close()

    def _produce(self, backend, grab):
        log("capture_started", backend=backend, target_fps=self.fps)
        due = last_valid = time.perf_counter()
        previous = None
        while not self._stop.is_set():
            if self._paused.is_set():
                previous = None
                self._clear()
                while self._paused.is_set() and not self._stop.is_set():
                    self._wake.wait(0.2)
                    self._wake.clear()
                due = last_valid = time.perf_counter()
                continue
            start = time.perf_counter()
            pixels = grab()
            duration = elapsed_ms(start)
            if pixels is not None:
                reused = pixels is previous
                previous = pixels
                last_valid = time.perf_counter()
                pixels.flags.writeable = False
                h, w = pixels.shape[:2]
                frame = Frame(last_valid, w, h, pixels, backend, duration)
                with self._lock:
                    first = not self.frames
                    self.frames.append(frame)
                    self.samples.append((last_valid, duration, backend, reused))
                    wake = self._pending if self._pending and start > self._pending[0] else None
                    if wake:
                        self._pending = None
                if wake:
                    wake[1]()
                if first:
                    self._signal()
                log("frame", backend=backend, capture_frame_ms=duration, width=w, height=h,
                    reused=reused)
            elif time.perf_counter() - last_valid > 2:
                raise TimeoutError("No frames from camera")
            due += 1 / self.fps
            now = time.perf_counter()
            if due < now:
                due = now + 1 / self.fps
            self._stop.wait(due - now)

    def encoded_size(self, frame) -> tuple[int, int]:
        ratio = min(1, self.edge / max(frame.width, frame.height))
        return tuple(max(1, round(v * ratio)) for v in (frame.width, frame.height))

    def encode_frame(self, frame):
        start = time.perf_counter()
        ratio = min(1, self.edge / max(frame.width, frame.height))
        size = tuple(max(1, round(v * ratio)) for v in (frame.width, frame.height))
        pixels = frame.pixels
        if ratio < 1:
            pixels = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
        success, jpeg = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not success:
            raise RuntimeError("JPEG encoder failed")
        with io.BytesIO() as buf:
            buf.write(jpeg)
            payload = base64.b64encode(buf.getbuffer()).decode("ascii")
        duration = elapsed_ms(start)
        log("encoded", encode_1280_ms=duration, size=size, quality=self.quality,
            frame_age_ms=elapsed_ms(frame.timestamp), backend=frame.backend)
        return payload, duration

    def encode_latest(self):
        return self.encode_frame(self.latest())

    def temporal_keyframes(self, *, max_frames=5, window_s=2.0, diff_threshold=3.0):
        """Return up to max_frames deduplicated chronological (rel_s, Frame) pairs."""
        self.check()
        with self._lock:
            if not self.frames:
                return []
            latest = self.frames[-1]
            cutoff = latest.timestamp - window_s
            recent = [f for f in self.frames if f.timestamp >= cutoff]
        if len(recent) <= 1 or max_frames <= 1:
            return [(0.0, latest)]
        if len(recent) <= max_frames:
            picks = recent
        else:
            step = (len(recent) - 1) / (max_frames - 1)
            picks = [recent[round(i * step)] for i in range(max_frames)]
        selected = [picks[0]]
        for frame in picks[1:-1]:
            if frame_diff(selected[-1].pixels, frame.pixels) >= diff_threshold:
                selected.append(frame)
        # Always include the newest frame so grounding matches the live screen.
        if selected[-1] is not latest:
            if frame_diff(selected[-1].pixels, latest.pixels) < diff_threshold:
                if len(selected) > 1:
                    selected[-1] = latest
                else:
                    return [(0.0, latest)]
            else:
                selected.append(latest)
        end_ts = latest.timestamp
        return [(round(f.timestamp - end_ts, 2), f) for f in selected]

    def encode_temporal(self, keyframes, *, context_edge=768, context_quality=65):
        """Encode older context frames lighter and the newest frame at full settings."""
        start = time.perf_counter()
        out = []
        last_idx = len(keyframes) - 1
        for idx, (rel_s, frame) in enumerate(keyframes):
            edge = self.edge if idx == last_idx else min(self.edge, context_edge)
            quality = self.quality if idx == last_idx else min(self.quality, context_quality)
            ratio = min(1, edge / max(frame.width, frame.height))
            size = tuple(max(1, round(v * ratio)) for v in (frame.width, frame.height))
            pixels = frame.pixels
            if ratio < 1:
                pixels = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
            success, jpeg = cv2.imencode(".jpg", pixels, [cv2.IMWRITE_JPEG_QUALITY, quality])
            if not success:
                raise RuntimeError("Temporal JPEG encoder failed")
            with io.BytesIO() as buf:
                buf.write(jpeg)
                payload = base64.b64encode(buf.getbuffer()).decode("ascii")
            out.append((rel_s, payload))
        duration = elapsed_ms(start)
        log("temporal_encoded", frames=len(out), encode_ms=duration)
        return out, duration
