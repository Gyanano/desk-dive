"""Offline tests for Skydive live mode, SpeechGate, ConversationMemory, and MicDock UI."""
import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

import httpx
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

from capture.audio_driver import BLOCK, Recorder
from capture.ui_driver import _IGNORED_HWNDS
from core.memory import ConversationMemory
from core.session import _handle_live_clip
from core.types import AudioClip
from inference.speech_gate import SpeechGate
from ui.dock import MicDock, _GWL_EXSTYLE, _WS_EX_NOACTIVATE, _WS_EX_TOOLWINDOW, _user

_APP = QApplication.instance() or QApplication(sys.argv[:1])


class SkydiveOfflineTests(unittest.IsolatedAsyncioTestCase):
    def test_memory_multi_turn_messages_and_outcomes(self):
        mem = ConversationMemory(max_turns=6)
        mem.record("打开维基百科", "桌面", "ptc", "已打开", actions=['open_app("https://zh.wikipedia.org")'])
        mem.record("点确定", "浏览器", "ask_user", "有2个同名确定按钮，请说明位置")
        self.assertEqual(mem.last_outcome, "ask_user")
        msgs = mem.as_messages()
        self.assertEqual(len(msgs), 4)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertIn("打开维基百科", msgs[0]["content"])
        self.assertIn("open_app", msgs[1]["content"])
        self.assertIn("ask_user", msgs[3]["content"])
        ctx = mem.format_context()
        self.assertIn("ask_user", ctx)

    def test_continuous_vad_emits_multiple_clips(self):
        clips = []
        speech_flag = [False]

        def fake_vad(_block):
            return 0.9 if speech_flag[0] else 0.05

        fake_vad.reset = lambda: None
        cfg = {"pre_roll_ms": 400, "silence_ms": 160, "threshold": 0.5, "max_seconds": 10}
        rec = Recorder("live", cfg, lambda ev, val: clips.append((ev, val)) if ev == "clip" else None, vad=fake_vad)
        block = b"\x10\x00" * BLOCK
        for _ in range(2):
            speech_flag[0] = True
            for _ in range(8):
                rec.feed(block)
            speech_flag[0] = False
            for _ in range(8):
                rec.feed(block)
        self.assertEqual(len(clips), 2)
        self.assertEqual(clips[0][1].trigger, "vad")

    async def test_live_intake_ignore_barge_in_confirm_mute(self):
        events = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def fake_run(utt, voice_stopped=None):
            events.append(("run", utt))
            if utt in ("first", "second"):
                started.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    events.append(("cancelled", utt))
                    raise
            return "done"

        memory = ConversationMemory()
        h = SimpleNamespace(
            quit=False, dialog=None, state="ACTING", action=None,
            confirmation=asyncio.Event(),
            overlay=SimpleNamespace(notice=lambda t: events.append(("notice", t))),
        )

        def on_event(ev, ts, origin=None):
            events.append(("event", ev, origin))
            if ev == "esc" and h.action and not h.action.done():
                h.action.cancel()

        h.on_event = on_event
        asr = SimpleNamespace(available=True, transcribe=AsyncMock())
        gate = SimpleNamespace(classify=AsyncMock())
        machine = SimpleNamespace(run=fake_run, error_notice="err")
        voice = SimpleNamespace(set_listening=lambda active: events.append(("mic", active)))
        holder = {"run": None}
        clip = AudioClip(wav_b64="AA==", trigger="vad", stopped=time.perf_counter(), duration_ms=500, encode_ms=0.2)

        holder["run"] = asyncio.create_task(fake_run("first"))
        h.action = holder["run"]
        await asyncio.wait_for(started.wait(), 1.0)

        # 1. Bystander speech -> ignored, task keeps running.
        asr.transcribe.return_value = ("你一会儿吃什么", 50.0)
        gate.classify.return_value = "ignore"
        await _handle_live_clip(h, clip, asr=asr, gate=gate, machine=machine,
                                voice=voice, memory=memory, task_holder=holder)
        self.assertFalse(holder["run"].done())

        # 2. Correction barge-in -> cancels first task and runs corrected command.
        asr.transcribe.return_value = ("不对，改成保存设置", 50.0)
        gate.classify.return_value = "direct"
        await _handle_live_clip(h, clip, asr=asr, gate=gate, machine=machine,
                                voice=voice, memory=memory, task_holder=holder)
        await asyncio.wait_for(holder["run"], 1.0)
        self.assertIn(("cancelled", "first"), events)
        self.assertIn(("run", "不对，改成保存设置"), events)

        # 3. Voice confirm during PAUSED releases confirmation.
        h.state = "PAUSED"
        h.confirmation.clear()
        asr.transcribe.return_value = ("确认执行", 40.0)
        gate.classify.return_value = "confirm"
        await _handle_live_clip(h, clip, asr=asr, gate=gate, machine=machine,
                                voice=voice, memory=memory, task_holder=holder)
        self.assertTrue(h.confirmation.is_set())

        # 4. Saying "退出" (mute) cancels running task and exits voice mode without quitting.
        release.clear()
        holder["run"] = asyncio.create_task(fake_run("second"))
        h.action = holder["run"]
        await asyncio.sleep(0.02)
        asr.transcribe.return_value = ("退出", 40.0)
        gate.classify.return_value = "mute"
        await _handle_live_clip(h, clip, asr=asr, gate=gate, machine=machine,
                                voice=voice, memory=memory, task_holder=holder)
        self.assertIn(("cancelled", "second"), events)
        self.assertIn(("mic", False), events)
        self.assertFalse(h.quit)

    def test_mic_dock_non_activating_seamless_input_and_caption(self):
        toggled = []
        opened = []
        dock = MicDock(
            on_toggle_mic=lambda: toggled.append(True),
            on_open_prompt=lambda: opened.append(True),
            on_toggle_draw=lambda: None,
            on_open_settings=lambda: None,
        )
        try:
            dock.show()
            _APP.processEvents()
            hwnd = int(dock.winId())
            style = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            self.assertEqual(style & (_WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW),
                             _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
            self.assertIn(hwnd, _IGNORED_HWNDS)
            self.assertLessEqual(dock.y(), 24)
            self.assertFalse(hasattr(dock, "cmd_btn"))
            self.assertTrue(dock.input_bar.isHidden())
            self.assertFalse(dock._spacer.isHidden())

            dock.set_mic(False)
            _APP.processEvents()
            self.assertEqual(dock.status_label.text(), "已静音")
            self.assertFalse(dock.input_bar.isHidden())
            self.assertTrue(dock._spacer.isHidden())
            self.assertTrue(dock._dormant_sep.isVisible())
            self.assertTrue(dock.input_bar.icon().isNull())
            self.assertIn("background: transparent", dock.input_bar.styleSheet())
            self.assertIn("border: none", dock.input_bar.styleSheet())
            self.assertGreaterEqual(dock.input_bar.width(), 140)
            dock.input_bar.click()
            self.assertEqual(opened, [True])

            dock.set_agent_state("ACTING")
            self.assertFalse(dock.stop_btn.isHidden())
            self.assertTrue(dock.input_bar.isHidden())
            self.assertFalse(dock._spacer.isHidden())
            dock.set_agent_state("IDLE")
            self.assertFalse(dock.input_bar.isHidden())
            dock.set_mic(True)
            self.assertTrue(dock.input_bar.isHidden())

            base_w = dock.width()
            dock.set_transcript("打开 Clash，这是一段非常长的实时语音识别测试文字内容", partial=True)
            _APP.processEvents()
            self.assertEqual(dock.width(), base_w)
            self.assertTrue(dock.caption_bar.isVisible())
            self.assertTrue(dock.caption_label.text().endswith("…"))
            cap_hwnd = int(dock.caption_bar.winId())
            cap_style = _user.GetWindowLongW(cap_hwnd, _GWL_EXSTYLE)
            self.assertEqual(cap_style & (_WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW),
                             _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
            self.assertTrue(bool(cap_style & 0x20))  # WS_EX_TRANSPARENT
            dock.mic_btn.click()
            self.assertEqual(toggled, [True])
        finally:
            hwnd = int(dock.winId())
            dock.close()
            _APP.processEvents()
        self.assertNotIn(hwnd, _IGNORED_HWNDS)

    def test_mic_dock_unified_loading_and_vector_icons(self):
        dock = MicDock(
            initial_state="LOADING",
            on_toggle_draw=lambda: None,
            on_open_settings=lambda: None,
        )
        try:
            dock.show()
            _APP.processEvents()
            self.assertFalse(dock._spinner.isHidden())
            self.assertTrue(dock._wave.isHidden())
            self.assertFalse(dock.mic_btn.isEnabled())
            self.assertEqual(dock.settings_btn.text(), "")
            self.assertFalse(dock.settings_btn.icon().isNull())
            dock.set_agent_state("LOADING", "加载语音模型...  ·  F9 退出")
            self.assertEqual(dock.status_label.text(), "启动中")
            dock.set_agent_state("IDLE")
            self.assertTrue(dock._spinner.isHidden())
            self.assertFalse(dock._wave.isHidden())
            self.assertTrue(dock.mic_btn.isEnabled())
            dock.set_agent_state("PAUSED", "确认「删除文件」    F7 允许    Esc 放弃")
            self.assertFalse(dock.confirm_btn.isHidden())
            self.assertFalse(dock.stop_btn.isHidden())
        finally:
            dock.close()
            _APP.processEvents()

    async def test_speech_gate_prefilter_and_cloud_cancel_guard(self):
        gate = SpeechGate(None)
        self.assertEqual(await gate.classify("", state="IDLE"), "ignore")
        self.assertEqual(await gate.classify("嗯", state="IDLE"), "ignore")
        for phrase in ("退出", "退出吧", "退出语音", "退出监听", "切回输入框", "关闭麦克风"):
            self.assertEqual(await gate.classify(phrase, state="IDLE"), "mute", phrase)
        for phrase in (
            "打开 Clash", "关掉 Clash", "关闭窗口", "打开我的电脑",
            "帮我点一下确定", "不对，改成保存", "这个报错什么意思？", "双击屏幕上的图标",
        ):
            self.assertEqual(await gate.classify(phrase, state="IDLE"), "direct", phrase)
        for chatter in ("你一会儿吃什么", "等一下我马上过去拿快递", "今天天气真好", "哎呀好累"):
            self.assertIsNone(SpeechGate._prefilter(chatter), chatter)
        self.assertIsNone(SpeechGate._prefilter("退出浏览器"))
        self.assertIsNone(SpeechGate._prefilter("退出全屏"))

        def fake_cancel(_req):
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"decision":"cancel"}'}}]})

        fake_cloud = SimpleNamespace(
            configured=True,
            api_key="test-key",
            config={"url": "http://127.0.0.1:9999/v1", "model": "gpt-5"},
        )
        gate_cloud = SpeechGate(fake_cloud)
        gate_cloud._http = httpx.AsyncClient(transport=httpx.MockTransport(fake_cancel))
        self.assertEqual(await gate_cloud.classify("把那个停掉", state="IDLE"), "direct")
        self.assertEqual(await gate_cloud.classify("别动", state="ACTING"), "cancel")
        await gate_cloud.close()
        await gate.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
