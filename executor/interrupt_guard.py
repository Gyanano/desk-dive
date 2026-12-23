"""Async adapter for the C++ low-level mouse and keyboard hooks."""
import asyncio
import ctypes as ct
from enum import IntEnum
from pathlib import Path
import threading

from paths import resource_root
from telemetry import log


class Op(IntEnum):
    ARM = 1
    END = 2
    MOVE = 3
    CLICK = 4
    TEST_ESCAPE = 5
    TEST_MOTION = 6
    TEST_INJECTED = 7
    STOP = 8
    CHORD = 9
    CHARACTER = 10
    WHEEL = 11
    DRAG_DOWN = 12
    DRAG_UP = 13
    PAUSE = 14
    AUDIO_MODE = 15


_EVENTS = ("ready", "run", "quit", "esc", "mouse", "test_esc", "test_mouse", "confirm",
           "ptt_down", "ptt_up", "draw_toggle")
_NOTIFY = ct.WINFUNCTYPE(None, ct.c_void_p, ct.c_int, ct.c_double)


def function_key(key):
    if key not in {f"F{i}" for i in range(1, 13)}:
        raise ValueError("Hotkeys must be F1–F12")
    return 0x6F + int(key[1:])


class InterruptGuard:
    def __init__(self, hotkeys, threshold):
        self._keys = (function_key(hotkeys["run"]), function_key(hotkeys["quit"]),
                      function_key(hotkeys.get("confirm", "F7")))
        if len(set(self._keys)) != 3 or not 1 <= threshold <= 1000:
            raise ValueError("Invalid hotkeys or takeover threshold")
        self.threshold = threshold
        self._hwnd = None
        self._lib = None
        self._ready_event = threading.Event()
        self._thread = threading.Thread(target=self._listen, daemon=True, name="Win32-hooks")
        self._closing = False
        self._serial = 0
        self.lease = 0
        self.focus = None
        self.injected_count = 0
        self._revoked = asyncio.Event()

    async def start(self, handler):
        self._loop = asyncio.get_running_loop()
        self._handler = handler
        self._ready = self._loop.create_future()
        self._ready_event.clear()
        path = resource_root() / "native" / "driver.dll"
        if not path.exists():
            raise FileNotFoundError("Build native/driver.dll with native/build.ps1")
        if self._lib is None:
            lib = await asyncio.to_thread(ct.WinDLL, str(path))
            lib.listen.argtypes = [_NOTIFY] + [ct.c_int] * 4
            lib.command.argtypes = [ct.c_void_p] + [ct.c_int] * 4 + [ct.c_void_p]
            self._lib = lib
        self._thread.start()
        try:
            await asyncio.wait_for(self._ready, 15)
        except TimeoutError:
            if self._ready_event.is_set() and self._hwnd:
                log("hooks_ready_late", hwnd=int(self._hwnd))
            else:
                raise
        log("hooks_ready", threshold_px=self.threshold)

    @property
    def hwnd(self):
        return self._hwnd

    def _listen(self):
        try:
            lib = self._lib
            if lib is None:
                path = resource_root() / "native" / "driver.dll"
                if not path.exists():
                    raise FileNotFoundError("Build native/driver.dll with native/build.ps1")
                lib = ct.WinDLL(str(path))
                lib.listen.argtypes = [_NOTIFY] + [ct.c_int] * 4
                lib.command.argtypes = [ct.c_void_p] + [ct.c_int] * 4 + [ct.c_void_p]
                self._lib = lib

            @_NOTIFY
            def notify(hwnd, code, timestamp):
                if code == 0:
                    # Publish hwnd immediately before posting to Qt so close()
                    # can always send Op.STOP even if the Qt loop lagged.
                    self._hwnd = hwnd
                    self._ready_event.set()
                try:
                    self._loop.call_soon_threadsafe(self._dispatch, hwnd, _EVENTS[code], timestamp)
                except RuntimeError:
                    pass

            error = lib.listen(notify, *self._keys, self.threshold)
            if error:
                raise ct.WinError(error)
            if not self._closing:
                raise RuntimeError("Unexpected hook shutdown")
        except Exception as exc:
            try:
                self._loop.call_soon_threadsafe(self._failed, exc)
            except RuntimeError:
                pass

    def _failed(self, exc):
        log("hook_error", reason=repr(exc))
        if not self._ready.done():
            self._ready.set_exception(exc)
        else:
            self._hwnd = None
            self._handler("fault", None)

    def _dispatch(self, hwnd, event, timestamp):
        if event == "ready":
            self._hwnd = hwnd
            if not self._ready.done():
                self._ready.set_result(None)
        elif not self._closing:
            if event not in ("run", "confirm", "ptt_down", "ptt_up", "draw_toggle"):
                self._revoked.set()
            self._handler(event, timestamp)

    async def arm(self):
        if self.lease:
            raise RuntimeError("Already acting")
        self._serial += 1
        self._revoked.clear()
        self.lease = self._serial
        await self.send(Op.ARM)

    async def send(self, op, x=0, y=0):
        if not self._hwnd:
            raise RuntimeError("Input hooks offline")
        # Capture the lease before scheduling. A queued worker cannot use a
        # newer action's authority after cancellation.
        result = await asyncio.to_thread(self._lib.command, self._hwnd, op, self.lease, x, y, self.focus)
        if result < 0:
            raise OSError(f"Native driver rejected {op.name}")
        if not result and op not in (Op.END, Op.STOP):
            # A denied request can race the queued notice. Wait for the
            # cancellation reason, without ever retrying the input.
            await asyncio.wait_for(self._revoked.wait(), 0.25)
            raise asyncio.CancelledError("Input lease revoked")
        if op in (Op.MOVE, Op.CLICK, Op.CHORD, Op.CHARACTER, Op.WHEEL, Op.DRAG_DOWN, Op.DRAG_UP):
            self.injected_count += 1

    async def end(self):
        if self.lease and self._hwnd:
            await self.send(Op.END)
        self.lease = 0

    async def close(self):
        self._closing = True
        hwnd = self._hwnd
        if hwnd and self._lib is not None:
            try:
                await self.send(Op.STOP)
            except (OSError, RuntimeError):
                ct.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        if self._thread.is_alive() and not hwnd and self._thread.ident:
            ct.windll.user32.PostThreadMessageW(self._thread.ident, 0x0012, 0, 0)  # WM_QUIT
        if self._thread.is_alive():
            await asyncio.to_thread(self._thread.join, 3)
        if self._thread.is_alive():
            raise RuntimeError("Hook shutdown timed out")
        self._hwnd = None
        log("hooks_stopped")
