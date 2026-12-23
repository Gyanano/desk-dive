"""Offline tests for temporal keyframes, memory, URL/app safety, AST sandbox, and PTC loop."""
import asyncio
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

from capture.screen_driver import Frame, ScreenDriver, frame_diff
from core.memory import ConversationMemory
from core.ptc import NeedReplanError, PTCContext, PTCExecutor, PTCValidationError, validate_script
from core.safety_policy import SafetyPolicy
from core.state_machine import StateMachine
from core.types import OpenApp, TypeText
from executor.os_driver import AppNotFoundError, _SAFE_APPS, open_app_safe, resolve_app_target
from inference.cloud_client import CloudBrainClient


def _sse_body(payload_dict):
    content = json.dumps(payload_dict, ensure_ascii=False, separators=(",", ":"))
    mid = max(1, len(content) // 2)
    events = [
        {"choices": [{"delta": {"content": content[:mid]}}]},
        {"choices": [{"delta": {"content": content[mid:]}, "finish_reason": "stop"}],
         "usage": {"completion_tokens": 30, "prompt_cache_hit_tokens": 200, "prompt_cache_miss_tokens": 80}},
    ]
    return "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) + "data: [DONE]\n\n"


def _fake_screen(frames):
    driver = ScreenDriver("mss", 12, 1280, 80)
    driver.frames.extend(frames)
    driver.after = AsyncMock()
    return driver


class TemporalAndSafetyTests(unittest.TestCase):
    def test_temporal_keyframes_dedup_static_and_capture_motion(self):
        base = np.full((180, 320, 4), 40, np.uint8)
        moved = base.copy()
        moved[20:140, 80:260] = 220
        t = time.perf_counter()

        static_frames = [Frame(t - 1.5 + i * 0.3, 320, 180, base, "dxcam", 1.0) for i in range(6)]
        s_driver = _fake_screen(static_frames)
        keys = s_driver.temporal_keyframes(max_frames=5, window_s=2.0, diff_threshold=3.0)
        self.assertEqual(len(keys), 1)
        self.assertEqual(keys[0][0], 0.0)

        moving_frames = [
            Frame(t - 1.6, 320, 180, base, "dxcam", 1.0),
            Frame(t - 1.2, 320, 180, base, "dxcam", 1.0),
            Frame(t - 0.8, 320, 180, moved, "dxcam", 1.0),
            Frame(t - 0.4, 320, 180, base, "dxcam", 1.0),
            Frame(t, 320, 180, moved, "dxcam", 1.0),
        ]
        m_driver = _fake_screen(moving_frames)
        m_keys = m_driver.temporal_keyframes(max_frames=5, window_s=2.0, diff_threshold=3.0)
        self.assertGreaterEqual(len(m_keys), 3)
        self.assertLessEqual(len(m_keys), 5)
        self.assertEqual(m_keys[-1][0], 0.0)
        encoded, ms = m_driver.encode_temporal(m_keys)
        self.assertEqual(len(encoded), len(m_keys))
        self.assertGreater(frame_diff(base, moved), 20.0)
        self.assertLess(ms, 100.0)

    def test_conversation_memory_format(self):
        mem = ConversationMemory(max_turns=3)
        mem.record("打开记事本", "桌面", "done", "已打开")
        mem.record("输入你好", "记事本", "done", "已输入")
        ctx = mem.format_context()
        self.assertIn("打开记事本", ctx)
        self.assertIn("输入你好", ctx)

    def test_open_app_and_url_safety(self):
        self.assertEqual(_SAFE_APPS["我的电脑"], "explorer.exe")
        self.assertEqual(resolve_app_target("控制面板"), ("alias", "control.exe"))
        self.assertEqual(
            resolve_app_target("https://www.bing.com/search?q=v2ex&setlang=zh"),
            ("url", "https://www.bing.com/search?q=v2ex&setlang=zh"),
        )
        self.assertEqual(
            resolve_app_target("v2ex.com/mission/daily"),
            ("url", "https://v2ex.com/mission/daily"),
        )
        for bad in (
            "calc.exe & whoami", "cmd.exe; dir", "C:\\temp\\evil.bat",
            "powershell.exe", "..\\evil.lnk", "cmd", "pwsh.exe",
            "javascript:alert(1)", "file:///C:/Windows/cmd.exe", "data:text/html,<script>",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                open_app_safe(bad)

        fake_shortcuts = [
            (0, "qq", "QQ", Path("C:/ProgramData/StartMenu/QQ.lnk")),
            (0, "qq音乐", "QQ音乐", Path("C:/ProgramData/StartMenu/QQ音乐.lnk")),
            (0, "微信", "微信", Path("C:/ProgramData/StartMenu/微信.lnk")),
            (0, "clashverge", "Clash Verge", Path("C:/ProgramData/StartMenu/Clash Verge.lnk")),
        ]
        with patch("executor.os_driver._scan_shortcuts", return_value=fake_shortcuts):
            self.assertEqual(Path(resolve_app_target("QQ")[1]).name.casefold(), "qq.lnk")
            self.assertEqual(Path(resolve_app_target("微信")[1]).name, "微信.lnk")
            for q in ("clash", "cash"):
                self.assertEqual(Path(resolve_app_target(q)[1]).name.casefold(), "clash verge.lnk")
            with self.assertRaises(AppNotFoundError):
                resolve_app_target("不存在的测试应用XYZ999")

        wl_policy = SafetyPolicy(whitelist_apps=["powershell"])
        ps_kind, ps_path = resolve_app_target("powershell.exe", policy=wl_policy)
        self.assertIn(ps_kind, ("shortcut", "registry", "path"))
        self.assertIn("powershell", ps_path.casefold())
        with self.assertRaises(ValueError):
            resolve_app_target("powershell.exe & whoami", policy=wl_policy)


class PTCSandboxTests(unittest.IsolatedAsyncioTestCase):
    def test_ast_rejects_unsafe_code(self):
        for bad in (
            "import os\nos.system('calc')",
            "eval('1+1')",
            "open('a.txt')",
            "x = ().__class__.__bases__",
            "def f():\n    pass",
            "lambda x: x",
        ):
            with self.subTest(bad=bad), self.assertRaises(PTCValidationError):
                validate_script(bad)

    async def test_ptc_multi_step_confirm_and_limits(self):
        size = (1280, 720)
        performed = []
        confirmed = []

        async def fake_perform(action, sz, preview):
            performed.append(action)

        async def fake_confirm(label):
            confirmed.append(label)

        h = SimpleNamespace(
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            screen=SimpleNamespace(check=Mock()),
            os=SimpleNamespace(perform=fake_perform),
            overlay=SimpleNamespace(reply=Mock()),
        )
        ctx = PTCContext(h, AsyncMock(), size, confirm_fn=fake_confirm)
        script = (
            'type_into((400, 100), "DeskDive", enter=True, clear=True)\n'
            'hotkey("win", "e")\n'
            'hotkey("alt", "f4")\n'
            'hotkey("delete")\n'
            'reply("已完成操作")\n'
        )
        with patch("core.ptc.dimensions", return_value=size), \
                patch.object(ctx, "_foreground_title", return_value="Google Chrome"):
            res = await PTCExecutor().run(script, ctx)
            self.assertEqual(res["reply"], "已完成操作")
            self.assertTrue(any(isinstance(a, TypeText) and a.text == "DeskDive" for a in performed))
            # Only alt+f4 and delete require confirmation.
            self.assertEqual(len(confirmed), 2)
            h.overlay.reply.assert_called_once_with("已完成操作")

            confirmed.clear()
            term_ctx = PTCContext(h, AsyncMock(), size, confirm_fn=fake_confirm, utterance="在终端执行命令")
            with patch.object(term_ctx, "_foreground_title", return_value="Windows PowerShell"):
                await PTCExecutor().run('type_text("echo hi", enter=True)', term_ctx)
            self.assertEqual(len(confirmed), 1)

            with self.assertRaises(ValueError):
                await ctx.hotkey("f9")

            with self.assertRaises(RuntimeError):
                await PTCExecutor(max_loop_iters=5).run("while True:\n    pass\n", ctx)

            missing_os = SimpleNamespace(perform=AsyncMock(side_effect=AppNotFoundError("未找到：ZZZ")))
            miss_h = SimpleNamespace(keys=h.keys, screen=h.screen, os=missing_os, overlay=h.overlay)
            miss_ctx = PTCContext(miss_h, AsyncMock(), size, confirm_fn=fake_confirm)
            with self.assertRaises(NeedReplanError):
                await miss_ctx.open_app("ZZZ")

    async def test_ptc_whitelist_and_close_window(self):
        size = (1280, 720)
        confirmed = []

        async def fake_confirm(label):
            confirmed.append(label)

        policy = SafetyPolicy(whitelist_hotkeys=["alt+f4"])
        h = SimpleNamespace(
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            screen=SimpleNamespace(check=Mock()),
            os=SimpleNamespace(perform=AsyncMock()),
            overlay=SimpleNamespace(reply=Mock()),
        )
        ctx = PTCContext(h, AsyncMock(), size, confirm_fn=fake_confirm, policy=policy)
        with patch("core.ptc.dimensions", return_value=size), \
                patch("core.ptc.close_window_safe", return_value="Browser") as mock_close:
            await PTCExecutor().run('hotkey("alt", "f4")\nhotkey("delete")\nclose_window("Browser")\n', ctx)
        mock_close.assert_called_once_with("Browser")
        self.assertEqual(len(confirmed), 1)

    async def test_ptc_replan_blocks_duplicate_open_url(self):
        captured = []
        url = "https://example.com/page"
        responses = [
            {"status": "ptc", "intent": "打开网页", "reply": "",
             "script": f'open_url("{url}")\nneed_screen("检查页面")'},
            {"status": "ptc", "intent": "再次尝试", "reply": "",
             "script": f'open_url("{url}")\nreply("已打开")'},
        ]

        def respond(request):
            captured.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, text=_sse_body(responses[len(captured) - 1]))

        cfg = {
            "url": "http://127.0.0.1:8999/v1/chat/completions",
            "model": "deepseek-flash", "api_key_env": "DEEPSEEK_API_KEY",
            "thinking": "disabled", "timeout_s": 10, "max_tokens": 512, "max_replans": 2,
        }
        cloud = CloudBrainClient(cfg, api_key="test-key")
        cloud.http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        base = np.full((720, 1280, 4), 30, np.uint8)
        screen = _fake_screen([Frame(time.perf_counter(), 1280, 720, base, "dxcam", 1.0)])
        performed = []
        h = SimpleNamespace(
            config={"brain": cfg, "temporal": {"max_frames": 5}},
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            confirmation=asyncio.Event(),
            guard=SimpleNamespace(send=AsyncMock(), arm=AsyncMock(), end=AsyncMock(), lease=None),
            overlay=SimpleNamespace(notice=Mock(), reply=Mock(), wait_status=AsyncMock(),
                                    preview=AsyncMock(return_value=(100, 100)), first_paint=0.0),
            transition=Mock(),
            os=SimpleNamespace(perform=AsyncMock(side_effect=lambda a, *_: performed.append(a))),
            screen=screen, action=None, state="IDLE", interrupt=None, delay=120,
        )
        h.execute = lambda op, demo=False: op()
        machine = StateMachine(h, cloud)
        with patch("core.state_machine.dimensions", return_value=(1280, 720)), \
                patch("core.ptc.dimensions", return_value=(1280, 720)), \
                patch.object(machine, "_wait_post_action_settle", AsyncMock()):
            outcome = await machine.run("打开网页并总结")
        await cloud.http.aclose()

        self.assertEqual(outcome, "done")
        self.assertEqual(len(captured), 2)
        second_prompt = json.dumps(captured[1]["messages"], ensure_ascii=False)
        self.assertIn("本轮已经执行过的步骤", second_prompt)
        self.assertIn(url, second_prompt)
        self.assertEqual(sum(isinstance(a, OpenApp) for a in performed), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
