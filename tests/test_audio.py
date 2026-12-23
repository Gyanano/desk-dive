"""Deterministic microphone, segmentation and voice handoff checks. No device or network."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

import asyncio
import base64
import io
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import wave

from capture.audio_driver import BLOCK, RATE, RING_BYTES, Recorder, encode_wav
from core.voice import VoiceInput
from executor.interrupt_guard import Op
from handler import Handler


CFG = dict(pre_roll_ms=400, silence_ms=600, threshold=0.5, max_seconds=15, device=None)
ZERO = bytes(BLOCK * 2)
SPEECH = b"\x00\x10" * BLOCK


def decode(clip):
    with wave.open(io.BytesIO(base64.b64decode(clip.wav_b64, validate=True))) as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, RATE, 2)
        return wav.readframes(wav.getnframes())


class Segments(unittest.TestCase):
    def setUp(self):
        self.events = []

    def emit(self, name, value):
        self.events.append((name, value))

    def test_ptt_keeps_exact_prefix_across_ring_wrap(self):
        r = Recorder("ptt", CFG, self.emit)
        blocks = [i.to_bytes(2, "little") * BLOCK for i in range(65)]
        for block in blocks:
            r.feed(block)
        self.assertEqual(len(r.ring), 48000)
        self.assertEqual(r.ring, b"".join(blocks)[-RING_BYTES:])
        r.begin()
        for _ in range(6):
            r.feed(SPEECH)
            r.begin()  # auto-repeat
        stop = time.perf_counter()
        r.finish(stop)
        r.finish(stop)
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.events[0], ("listening", 400))
        clip = self.events[1][1]
        self.assertEqual(clip.stopped, stop)
        self.assertEqual(decode(clip), b"".join(blocks)[-12800:] + SPEECH * 6)
        self.assertFalse(r.ring)

    def test_vad_debounce_prefix_and_end_at_first_block_after_600ms(self):
        detector = Mock(side_effect=lambda block: 0.99 if block == SPEECH else 0)
        r = Recorder("vad", CFG, self.emit, detector)
        for block in [SPEECH] + [ZERO] * 50 + [SPEECH]:
            r.feed(block)
        self.assertFalse(self.events)
        for block in [SPEECH] * 7 + [ZERO] * 18:
            r.feed(block)
        self.assertEqual(self.events, [("listening", 400)])
        r.feed(ZERO)
        name, clip = self.events[-1]
        self.assertEqual((name, clip.trigger), ("clip", "vad"))
        self.assertEqual(decode(clip), bytes(12800 - len(SPEECH)) + SPEECH * 8 + ZERO * 19)
        self.assertEqual(detector.reset.call_count, 2)

    def test_discard_taps_silence_and_long_commands(self):
        r = Recorder("ptt", dict(CFG, max_seconds=1), self.emit)
        for block, count in ((SPEECH, 2), (ZERO, 10), (SPEECH, 32)):
            r.begin()
            for _ in range(count):
                r.feed(block)
            r.finish(time.perf_counter())
        self.assertEqual([v for k, v in self.events if k != "listening"],
                         ["short_or_silent", "short_or_silent", "duration_limit"])

    def test_invalid_config_and_bad_block(self):
        for invalid in (dict(pre_roll_ms=200), dict(threshold=1), dict(max_seconds=0)):
            with self.assertRaises(ValueError):
                Recorder("ptt", {**CFG, **invalid}, self.emit)
        with self.assertRaises(ValueError):
            Recorder("ptt", CFG, self.emit).feed(b"short")


class Handoff(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        cfg = dict(audio=CFG, hotkeys=dict(run="F8", quit="F9", confirm="F7"),
                   safety=dict(preview_ms=120, takeover_px=35))
        with patch("handler.Overlay"):
            self.h = Handler(cfg, Mock())
        self.h.guard = SimpleNamespace(hwnd=1, send=AsyncMock())
        self.voice = VoiceInput(self.h, "ptt")
        self.addAsyncCleanup(self.voice.close)

    async def test_text_never_opens_audio(self):
        with patch("core.voice.AudioDriver") as driver:
            await VoiceInput(self.h, "text").open()
            driver.assert_not_called()
        self.h.on_event("run", None)
        self.assertTrue(await self.h.wait_run())

    async def test_shutdown_origin(self):
        self.h.on_event("quit", time.perf_counter())
        self.assertEqual(self.h.exit_reason, "hotkey_F9")
        self.h.on_event("quit", None, origin="sigint")
        self.assertEqual(self.h.exit_reason, "hotkey_F9")

    async def test_sigint_origin(self):
        self.h.on_event("quit", None, origin="sigint")
        self.assertEqual(self.h.exit_reason, "sigint")

    async def test_failed_stream_start_keeps_text_hotkey(self):
        with patch("sounddevice.RawInputStream", side_effect=OSError("no microphone")):
            await self.voice.open()
        self.assertIsNone(self.voice.driver)
        self.h.guard.send.assert_awaited_with(Op.AUDIO_MODE, 0)
        self.h.on_event("run", None)
        self.assertTrue(await self.h.wait_run())
        self.assertIsNone(self.voice.take())

    async def test_cancel_woken_voice_request_does_not_open_text_dialog(self):
        self.h.voice = self.voice
        self.voice.enabled = True
        waiter = asyncio.create_task(self.h.wait_run())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.voice.on_audio("listening", 400)
        self.voice.on_audio("clip", encode_wav(SPEECH * 8, "ptt", time.perf_counter()))
        self.h.on_event("esc", time.perf_counter())
        await asyncio.sleep(.02)
        self.assertFalse(waiter.done())
        self.assertIsNone(self.voice.take())
        self.h.on_event("run", None)
        self.assertTrue(await asyncio.wait_for(waiter, 1))

    async def test_worker_stale_frames_escape_and_device_loss(self):
        with patch("sounddevice.RawInputStream") as stream:
            stream.return_value.__enter__.return_value = SimpleNamespace(active=True, device=0, latency=.032)
            await self.voice.open()
            self.h.guard.send.assert_awaited_with(Op.AUDIO_MODE, 1)
            push = stream.call_args.kwargs["callback"]

            def feed(n, overflow=False):
                for _ in range(n):
                    push(SPEECH, BLOCK, None, SimpleNamespace(input_overflow=overflow))

            for _ in range(2):
                self.h.on_event("ptt_down", time.perf_counter())
                feed(8)
                self.h.on_event("ptt_up", time.perf_counter())
                self.h.on_event("esc", time.perf_counter())
            await asyncio.sleep(.05)
            self.assertFalse(self.h.request.is_set())
            self.assertEqual(self.h.state, "IDLE")
            self.h.on_event("ptt_down", time.perf_counter())
            feed(8)
            self.h.on_event("ptt_up", time.perf_counter())
            await asyncio.wait_for(self.h.request.wait(), 2)
            self.assertEqual(self.h.state, "LISTENING")
            self.assertEqual(decode(self.voice.pending), SPEECH * 8)
            self.h.on_event("esc", time.perf_counter())
            self.assertIsNone(self.voice.take())
            self.assertFalse(self.h.request.is_set())
            feed(1, overflow=True)
            async with asyncio.timeout(2):
                while not self.voice.fallback_task:
                    await asyncio.sleep(.005)
                await self.voice.fallback_task
            self.assertIsNone(self.voice.driver)
            self.h.on_event("run", None)
            self.assertTrue(await self.h.wait_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
