"""No cursor movement, real desktop reads. Run on an interactive Windows desktop."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import asyncio
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

import numpy as np
import pywintypes
from capture.screen_driver import ScreenDriver
from core.types import TypeText
from executor.clipboard import NonTextClipboardError
from executor.interrupt_guard import InterruptGuard, Op
from executor.os_driver import OSDriver, cursor, focus_window_safe, physical


class Drivers(unittest.IsolatedAsyncioTestCase):
    def test_coordinates(self):
        for size in [(1921, 1081), (3840, 2160), (1440, 2560)]:
            self.assertEqual(physical(0, 0, size), (0, 0))
            self.assertEqual(physical(1000, 1000, size), tuple(v - 1 for v in size))
            self.assertEqual(physical(500, 500, size), tuple(round(v/2) for v in size))
        for v in [-1, 1001, 0.5, False]:
            with self.assertRaises(ValueError):
                physical(v, 0)

    async def test_dxcam_init_fallback(self):
        screen = ScreenDriver("auto", 12, 1280, 80)
        fake = types.ModuleType("dxcam")
        def unavailable(**kwargs):
            raise OSError("simulated DXGI failure")
        fake.create = unavailable
        try:
            with patch.dict(sys.modules, dxcam=fake):
                await screen.start()
            self.assertEqual(screen.latest().backend, "mss")
            jpeg, _ = await asyncio.to_thread(screen.encode_latest)
            self.assertTrue(jpeg.startswith("/9j/"))
        finally:
            await screen.close()

    async def test_reader_outlives_ring_and_producer(self):
        screen = ScreenDriver("auto", 15, 1280, 80)
        try:
            await screen.start()
            frame = screen.latest()
            self.assertEqual(frame.backend, "dxcam")
            self.assertFalse(frame.pixels.flags.writeable)
            view = frame.pixels[::8, ::8]
            expected = view.copy()
            timestamp = frame.timestamp
            del frame
            await asyncio.sleep(2.7)
            self.assertEqual(len(screen.frames), 30)
            self.assertGreater(screen.frames[0].timestamp, timestamp)
        finally:
            await screen.close()
        np.testing.assert_array_equal(view, expected)

    async def test_native_revocation(self):
        guard = InterruptGuard({"run": "F8", "quit": "F9"}, 35)
        events = asyncio.Queue()
        try:
            await guard.start(lambda source, _: events.put_nowait(source))
            await guard.arm()
            old = guard.lease
            await guard.send(Op.TEST_INJECTED, 300)
            await guard.send(Op.TEST_MOTION, 35)
            await guard.send(Op.TEST_MOTION, 36)
            self.assertEqual(await asyncio.wait_for(events.get(), 1), "test_mouse")
            with self.assertRaises(asyncio.CancelledError):
                await guard.send(Op.TEST_ESCAPE)
            await guard.end()
            await guard.arm()
            await guard.send(Op.PAUSE)
            with self.assertRaises(OSError):
                await guard.send(Op.MOVE, *cursor())
            denied = await asyncio.to_thread(guard._lib.command, guard._hwnd,
                                             Op.TEST_ESCAPE, old, 0, 0, None)
            self.assertEqual(denied, 0)
            await guard.send(Op.TEST_ESCAPE)
            self.assertEqual(await asyncio.wait_for(events.get(), 1), "test_esc")
            await guard.end()
        finally:
            await guard.close()

    async def test_guard_ready_race_recovers_and_closes_cleanly(self):
        guard = InterruptGuard({"run": "F8", "quit": "F9"}, 35)
        original_dispatch = guard._dispatch
        # Drop the queued Ready dispatch to simulate a stalled Qt event loop.
        guard._dispatch = lambda hwnd, ev, ts: None if ev == "ready" else original_dispatch(hwnd, ev, ts)
        async def delayed_timeout(coro, *_args):
            coro.cancel()
            await asyncio.to_thread(guard._ready_event.wait, 2.0)
            raise TimeoutError

        try:
            with patch("executor.interrupt_guard.asyncio.wait_for", side_effect=delayed_timeout):
                await guard.start(lambda *_: None)
            self.assertTrue(guard._ready_event.is_set())
            self.assertIsNotNone(guard.hwnd)
        finally:
            await guard.close()
        self.assertFalse(guard._thread.is_alive())
        self.assertIsNone(guard.hwnd)

    async def test_screen_driver_pause_and_resume(self):
        screen = ScreenDriver("mss", 12, 1280, 80)
        try:
            await screen.start()
            self.assertGreaterEqual(len(screen.frames), 1)
            screen.pause()
            self.assertTrue(screen.paused)
            self.assertEqual(len(screen.frames), 0)
            await asyncio.sleep(0.35)
            self.assertEqual(len(screen.frames), 0)
            await screen.resume()
            self.assertFalse(screen.paused)
            self.assertGreaterEqual(len(screen.frames), 1)
            # Closing while paused must exit immediately without hanging.
            screen.pause()
        finally:
            await screen.close()

    async def test_unicode_direct_typing_and_clipboard_fallback(self):
        sent = []
        class FakeGuard:
            hwnd = 1
            focus = None
            async def send(self, op, x=0, y=0):
                sent.append((op, x))
        driver = OSDriver(FakeGuard())
        # Short Chinese text types directly via KEYEVENTF_UNICODE (zero clipboard touch).
        with patch("executor.os_driver.paste", side_effect=AssertionError("must not touch clipboard")):
            await driver.type_text(TypeText(type="type", text="你好A", enter=True))
        self.assertEqual([op for op, _ in sent], [Op.CHARACTER, Op.CHARACTER, Op.CHARACTER, Op.CHORD])
        self.assertEqual(sent[0][1], ord("你"))
        self.assertEqual(sent[1][1], ord("好"))
        self.assertEqual(sent[2][1], ord("A"))

        # Low-level helper maps newline to Enter chord.
        sent.clear()
        await driver._type_unicode_direct("你\n好")
        self.assertEqual([op for op, _ in sent], [Op.CHARACTER, Op.CHORD, Op.CHARACTER])

        # Long Chinese text tries paste first, then falls back cleanly on NonTextClipboardError.
        sent.clear()
        long_text = "测试长文本输入" * 15
        with patch("executor.os_driver.paste", side_effect=NonTextClipboardError("image")):
            await driver.type_text(TypeText(type="type", text=long_text, enter=True))
        self.assertEqual(sum(1 for op, _ in sent if op == Op.CHARACTER), len(long_text))
        self.assertEqual(sent[-1][0], Op.CHORD)

    async def test_perform_hotkey_without_foreground_window(self):
        sent = []
        class FakeGuard:
            hwnd = 1
            focus = None
            async def send(self, op, x=0, y=0):
                sent.append((op, self.focus))
        driver = OSDriver(FakeGuard())
        with patch("executor.os_driver.win32gui.GetForegroundWindow", return_value=0):
            await driver.perform(TypeText(type="type", text="hi", enter=False), (1920, 1080), lambda _: None)
        self.assertEqual(len(sent), 2)
        self.assertIsNone(sent[0][1])

    def test_focus_window_safe_handles_set_foreground_error(self):
        fake_win = {"hwnd": 12345, "title": "Clash Verge", "process": "clash-verge.exe"}
        with patch("executor.os_driver.find_matching_window", return_value=fake_win), \
             patch("executor.os_driver.win32gui.IsIconic", return_value=False), \
             patch("executor.os_driver.win32gui.ShowWindow"), \
             patch("executor.os_driver.win32gui.SetForegroundWindow", side_effect=pywintypes.error(0, "SetForegroundWindow", "denied")), \
             patch("executor.os_driver.win32gui.GetForegroundWindow", return_value=999), \
             patch("executor.os_driver.win32gui.BringWindowToTop"), \
             patch("executor.os_driver.win32gui.SetWindowPos"):
            title = focus_window_safe("clash")
        self.assertEqual(title, "Clash Verge")

    async def test_dxcam_transient_dxgi_retry(self):
        screen = ScreenDriver("auto", 12, 1280, 80)
        attempts = [0]
        def flaky_run():
            attempts[0] += 1
            if attempts[0] == 1:
                raise OSError("D3D11 map failed: -0x7ff8ffa9")
            # Emit one fake frame on retry and let close() stop cleanly.
            frame_pixels = np.zeros((1080, 1920, 4), dtype=np.uint8)
            screen._produce("dxcam", lambda: frame_pixels)
        try:
            with patch.object(screen, "_run_dxcam", side_effect=flaky_run):
                await screen.start()
            self.assertEqual(attempts[0], 2)
            self.assertEqual(screen.latest().backend, "dxcam")
        finally:
            await screen.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
