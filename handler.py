"""Shared action lifetime and cancellation on the Qt/asyncio thread."""
import asyncio
import time

from core.safety_policy import SafetyPolicy
from executor.interrupt_guard import InterruptGuard
from executor.os_driver import OSDriver, cursor, dimensions
from telemetry import elapsed_ms, log
from ui.overlay import Overlay


class Handler:
    def __init__(self, config, screen, *, dock_mode: bool = False):
        self.screen = screen
        self.config = config
        self.keys = config["hotkeys"]
        self.delay = config["safety"]["preview_ms"]
        if self.delay < 120:
            raise ValueError("Preview must last at least 120 ms")
        self.safety = SafetyPolicy.from_config(config)
        self.guard = InterruptGuard(self.keys, config["safety"]["takeover_px"])
        self.os = OSDriver(self.guard, policy=self.safety)
        self.overlay = Overlay()
        if dock_mode:
            self.overlay.dock_active = True
        self.request = asyncio.Event()
        self.confirmation = asyncio.Event()
        self.dialog = None
        self.voice = None
        self.dock = None
        self.ink_canvas = None
        self.quit = False
        self.exit_reason = None
        self.fault = False
        self.action = None
        self.model_wait = None
        self.interrupt = None
        self.state = None
        if dock_mode:
            self.transition("LOADING", "正在启动...")
        else:
            self.idle()

    def transition(self, state, label):
        previous, self.state = self.state, state
        self.overlay.status(label)
        if self.dock:
            self.dock.set_agent_state(state, label)
        log("state", previous=previous, state=state)

    def idle(self):
        label = self.voice.label if self.voice else "Idle"
        self.transition("IDLE", f"{label}    ·    {self.keys['run']} 文本    {self.keys['quit']} 退出")

    def on_event(self, event, timestamp, *, origin=None):
        if self.voice and self.voice.handle(event, timestamp):
            return
        if event == "draw_toggle":
            if self.ink_canvas is not None:
                self.ink_canvas.toggle_drawing()
            return
        if event == "confirm":
            if self.state == "PAUSED":
                self.confirmation.set()
            return
        if event == "esc" and not (self.action and not self.action.done()):
            cleared = False
            if self.ink_canvas is not None and (self.ink_canvas.is_drawing or self.ink_canvas.has_ink()):
                self.ink_canvas.clear()
                self.ink_canvas.set_drawing(False)
                cleared = True
            if hasattr(self.overlay, "has_annotations") and self.overlay.has_annotations():
                self.overlay.clear_annotations()
                cleared = True
            if self.dock is not None and hasattr(self.dock, "clear_caption") and getattr(self.dock, "caption_visible", False):
                self.dock.clear_caption()
                cleared = True
            if cleared:
                log("annotations_cleared", origin=origin or "esc")
                return
        if event == "run":
            if not self.action and not self.dialog and not self.model_wait:
                self.request.set()
            return
        if event in ("quit", "fault"):
            if event == "fault":
                origin = "hook_fault"
            elif origin is None:
                origin = "hotkey_" + self.keys["quit"] if timestamp is not None else "internal"
            self.exit_reason = self.exit_reason or origin
            self.quit = True
            self.fault = event == "fault"
            self.request.set()
            if self.model_wait:
                self.model_wait.cancel()
            if self.dialog:
                self.dialog.reject()
        if self.action and not self.action.done():
            self.interrupt = event, timestamp
            self.action.cancel()
        log("input_event", source=event, state=self.state, origin=origin)

    async def wait_run(self):
        log("waiting_for_hotkey", **self.keys)
        while not self.quit:
            self.screen.check()
            try:
                await asyncio.wait_for(self.request.wait(), 0.5)
            except TimeoutError:
                continue
            # Esc can invalidate a voice clip after Event.set woke this
            # waiter but before it resumed. Don't open an unwanted dialog.
            if not self.request.is_set():
                continue
            self.request.clear()
            return not self.quit
        return False

    async def execute(self, operation, *, demo=True):
        if self.quit:
            return None
        self.interrupt = None
        started = time.perf_counter()

        async def guarded():
            await self.guard.arm()
            if demo:
                self.transition("ACTING", "Acting    ·    Esc 或移动鼠标接管")
            await operation()

        self.action = asyncio.create_task(guarded())
        try:
            await self.action
        except asyncio.CancelledError:
            if not self.interrupt:
                raise
        finally:
            self.action = None
            try:
                await self.guard.end()
            finally:
                self.idle()
                stopped = time.perf_counter()
                log("action_end", elapsed_ms=elapsed_ms(started))
        if self.interrupt:
            reason, stamp = self.interrupt
            if stamp is not None:
                latency = round((stopped - stamp) * 1000, 3)
                log("takeover", source=reason.removeprefix("test_"),
                    simulated=reason.startswith("test_"), state=self.state,
                    interrupt_latency_ms=latency, target_met=0 <= latency < 30)
                return reason, latency
        return None

    async def preview_move(self, target):
        drawn = await self.overlay.preview(target, self.delay)
        await self.os.move(target)
        await asyncio.sleep(0.035)
        landed = cursor()
        log("landing", target=target, drawn=drawn, actual=landed)
        return drawn, landed

    async def sweep(self, steps=480):
        w, h = dimensions()
        center = w // 2, h // 2
        amplitude = min(80, w // 8)
        for i in range(steps):
            self.screen.check()
            if dimensions() != (w, h):
                raise RuntimeError("Display changed during movement")
            dx = round(amplitude * (1 - abs((i + 15) % 60 - 30) / 15))
            await self.os.move((center[0] + dx, center[1]))
            await asyncio.sleep(0.025)

    async def demo(self):
        await asyncio.to_thread(self.screen.encode_latest)
        w, h = dimensions()
        await self.preview_move((w // 2, h // 2))
        await self.sweep()

    async def serve(self):
        while await self.wait_run():
            await self.execute(self.demo)
