"""Qt-side ownership of a single pending voice command."""
import asyncio

from capture.audio_driver import AudioDriver
from executor.interrupt_guard import Op
from telemetry import log


class VoiceInput:
    def __init__(self, handler, mode, *, on_live_clip=None, on_state_change=None,
                 on_level=None, on_partial_pcm=None):
        self.h = handler
        self.mode = mode
        self.driver = None
        self.enabled = False
        self.live_active = (mode == "live")
        self.pending = None
        self.fallback_task = None
        self.on_live_clip = on_live_clip
        self.on_state_change = on_state_change
        self.on_level = on_level
        self.on_partial_pcm = on_partial_pcm

    @property
    def label(self):
        if not self.driver:
            return "Idle"
        if self.mode == "live":
            return "Idle    ·    持续监听中" if self.live_active else "Idle    ·    静默模式 (画面监控已暂停)"
        return "Idle    ·    按住 Alt+Space 说话" if self.mode == "ptt" else "Idle    ·    VAD 监听中"

    def _notify_ui(self):
        if self.on_state_change:
            self.on_state_change(self.live_active)

    async def open(self):
        if self.mode == "text":
            log("input_ready", mode="text")
            return
        if self.mode not in ("vad", "ptt", "live"):
            raise ValueError("input_mode must be text, ptt, vad or live")
        self.h.voice = self
        self.driver = AudioDriver(
            self.mode, self.h.config["audio"], self.on_audio,
            continuous=(self.mode == "live"),
            on_level=self.on_level,
        )
        try:
            await self.driver.start()
        except Exception as exc:
            await self.fallback(exc)
            return
        if self.driver and not self.h.quit:
            # live and vad both use audioMode=2 (Esc cancels, Alt+Space not swallowed)
            await self.h.guard.send(Op.AUDIO_MODE, 1 if self.mode == "ptt" else 2)
            self.enabled = True
            self.live_active = (self.mode == "live")
            self.h.idle()
            self._notify_ui()
            log("input_ready", mode=self.mode)

    def set_listening(self, active):
        if self.mode != "live" or not self.driver:
            return
        self.live_active = bool(active)
        self.enabled = self.live_active
        self.driver.enable(self.live_active)
        if not self.h.action and not self.h.dialog:
            self.h.idle()
        self._notify_ui()
        log("live_listening", active=self.live_active)

    def toggle_listening(self):
        self.set_listening(not self.live_active)
        return self.live_active

    async def fallback(self, error):
        log("audio_fallback", mode="text", reason=type(error).__name__, detail=str(error)[:200])
        if self.pending and not self.h.quit:
            self.h.request.clear()
        self.pending = None
        self.enabled = False
        driver, self.driver = self.driver, None
        try:
            if self.h.guard.hwnd:
                await self.h.guard.send(Op.AUDIO_MODE, 0)
        finally:
            if driver:
                await driver.close()
        if not self.h.action and not self.h.dialog:
            self.h.idle()
            self.h.overlay.notice(f"录音不可用，按 {self.h.keys['run']} 输入文字")

    async def close(self):
        if self.fallback_task:
            await self.fallback_task
        self.h.voice = None
        self.enabled = False
        self.pending = None
        if self.driver:
            try:
                if self.h.guard.hwnd:
                    await self.h.guard.send(Op.AUDIO_MODE, 0)
            finally:
                await self.driver.close()

    def suspend(self, *, force=False):
        if self.mode == "live" and self.live_active and not force:
            return
        self.enabled = False
        if self.driver:
            self.driver.enable(False)

    def resume(self):
        if self.mode == "live" and not self.live_active:
            return
        if self.driver and not self.fallback_task and not self.h.quit and not self.h.model_wait:
            self.driver.enable(True)
            self.enabled = True

    def handle(self, event, stamp):
        h = self.h
        if event in ("ptt_down", "ptt_up"):
            if self.mode == "ptt" and self.enabled and not (h.action or h.dialog or h.quit):
                self.driver.trigger(event, stamp)
            return True
        if event in ("esc", "run", "quit", "fault") and not h.action and not h.dialog:
            if self.pending:
                h.request.clear()
            self.pending = None
            self.suspend(force=(event in ("run", "quit", "fault")))
            if h.state == "LISTENING":
                log("recording_cancelled", source=event)
                h.idle()
            if event == "esc":
                self.resume()
                return True
        return False

    def on_audio(self, event, value):
        h = self.h
        if event == "error":
            self.enabled = False
            self.live_active = False
            self._notify_ui()
            self.fallback_task = asyncio.create_task(self.fallback(value))
            return
        if not self.enabled or h.quit or h.dialog:
            return
        if self.mode == "live":
            if event == "listening":
                if not h.action:
                    h.transition("LISTENING", "Listening    ·    随时说话或点上方麦克风关闭")
                log("audio_start", trigger="live", pre_roll_ms=value)
            elif event == "partial":
                if self.on_partial_pcm and not h.action:
                    self.on_partial_pcm(value)
            elif event == "discard":
                log("audio_discard", reason=value)
                if not h.action and h.state == "LISTENING":
                    h.idle()
            elif event == "clip":
                if self.on_live_clip:
                    self.on_live_clip(value)
            return
        if h.action:
            return
        if event == "listening":
            h.transition("LISTENING", "Listening    ·    Esc 取消")
            log("audio_start", trigger=self.mode, pre_roll_ms=value)
        elif event == "discard":
            log("audio_discard", reason=value)
            h.idle()
        elif event == "clip":
            self.suspend()
            self.pending = value
            h.request.set()

    def take(self):
        clip, self.pending = self.pending, None
        return clip
