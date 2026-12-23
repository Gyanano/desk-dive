"""Offline tests for protocol parsing, safety policy, OSDriver, clipboard, and CloudBrainClient."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

from core.safety_policy import SafetyPolicy
from core.state_machine import needs_confirmation
from core.types import ActionChunk, Click, Drag, Hotkey, Move, OpenApp, Scroll, TypeText
from executor.clipboard import paste
from executor.interrupt_guard import Op
from executor.os_driver import OSDriver, physical
from inference.cloud_client import CloudBrainClient
from inference.protocol import parse_ptc


def _chunk(*actions, status="continue", intent="测试"):
    return ActionChunk(status=status, intent=intent, actions=list(actions))


CLICK = Click(type="click", x=0, y=1000)


class ProtocolAndSafetyTests(unittest.TestCase):
    def test_parse_ptc_strict_and_resilient(self):
        plan = parse_ptc(json.dumps({
            "status": "act",
            "thought": "打开网页",
            "plan": ["打开首页", "签到"],
            "intent": "导航",
            "reply": "",
            "script": 'open_url("https://example.com")',
        }))
        self.assertEqual(plan.status, "act")
        self.assertEqual(plan.plan, ["打开首页", "签到"])

        fenced = "说明文字\n```json\n{\"status\":\"continue\",\"intent\":\"\",\"reply\":null,\"script\":\"wait(50)\"}\n```\n结束"
        plan2 = parse_ptc(fenced)
        self.assertEqual(plan2.status, "act")
        self.assertEqual(plan2.reply, "")
        self.assertEqual(plan2.intent, "执行任务")

        with self.assertRaises(ValueError):
            parse_ptc("not json at all")

    def test_local_safety_gate(self):
        self.assertFalse(needs_confirmation(_chunk(Hotkey(type="hotkey", keys=["win", "e"]))))
        self.assertFalse(needs_confirmation(_chunk(Hotkey(type="hotkey", keys=["ctrl", "s"]))))
        self.assertFalse(needs_confirmation(
            _chunk(TypeText(type="type", text="hello", enter=True)),
            window_title="Google Chrome",
            utterance="搜索显卡价格",
        ))
        self.assertTrue(needs_confirmation(_chunk(CLICK, status="need_confirm")))
        self.assertTrue(needs_confirmation(_chunk(Hotkey(type="hotkey", keys=["delete"]))))
        self.assertTrue(needs_confirmation(_chunk(Hotkey(type="hotkey", keys=["alt", "f4"]))))
        self.assertTrue(needs_confirmation(_chunk(Hotkey(type="hotkey", keys=["win", "r"]))))
        self.assertTrue(needs_confirmation(_chunk(CLICK, status="done", intent="删除所有文件")))
        self.assertTrue(needs_confirmation(
            _chunk(TypeText(type="type", text="确认发送", enter=True)),
            window_title="微信",
        ))
        self.assertTrue(needs_confirmation(
            _chunk(TypeText(type="type", text="echo hi", enter=True)),
            window_title="Windows PowerShell",
        ))
        self.assertTrue(needs_confirmation(_chunk(CLICK, status="done", intent="修改 config.yaml")))
        self.assertTrue(needs_confirmation(_chunk(CLICK, status="done", intent="删除 .env 文件")))
        # Safe OpenApp auto-approves even if model conservatively marked need_confirm.
        self.assertFalse(needs_confirmation(
            _chunk(OpenApp(type="open_app", target="QQ"), status="need_confirm", intent="打开QQ")
        ))

    def test_whitelist_overrides_blacklist(self):
        policy = SafetyPolicy(
            whitelist_hotkeys=["alt+f4"],
            whitelist_keywords=["删除临时文件", "修改测试配置"],
            whitelist_windows=["测试沙盒"],
            whitelist_apps=["qq"],
        )
        self.assertFalse(needs_confirmation(_chunk(Hotkey(type="hotkey", keys=["alt", "f4"])), policy=policy))
        self.assertFalse(needs_confirmation(_chunk(CLICK, status="done", intent="删除临时文件"), policy=policy))
        self.assertFalse(needs_confirmation(
            _chunk(TypeText(type="type", text="echo hi", enter=True)),
            window_title="测试沙盒 - PowerShell",
            policy=policy,
        ))
        self.assertTrue(needs_confirmation(_chunk(CLICK, status="done", intent="删除重要文件"), policy=policy))
        self.assertTrue(needs_confirmation(_chunk(Hotkey(type="hotkey", keys=["delete"])), policy=policy))
        self.assertTrue(needs_confirmation(_chunk(CLICK, status="need_confirm"), policy=policy))

    def test_cloud_endpoint_validation_and_update(self):
        for bad_url in (
            "http://example.com/v1/chat/completions",
            "ftp://example.com/v1",
            "https://user:pass@example.com/v1",
        ):
            with self.assertRaises(ValueError):
                CloudBrainClient({"url": bad_url, "model": "m"}, api_key="k")
        c = CloudBrainClient({"url": "https://api.deepseek.com/v1/chat/completions", "model": "m1"}, api_key="")
        self.assertFalse(c.configured)
        c.update_config({"url": "https://api.openai.com/v1/chat/completions", "model": "gpt-5"}, api_key="sk-x")
        self.assertTrue(c.configured)
        self.assertEqual(c.config["model"], "gpt-5")


class AsyncDriverProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_during_clipboard_write(self):
        entered = asyncio.Event()
        unblock = asyncio.Event()
        restored = asyncio.Event()

        async def retry(op, *args):
            if op.__name__ == "_put":
                entered.set()
                await unblock.wait()
                return ("original", b"token")
            self.assertEqual(args[-1], ("original", b"token"))
            restored.set()
            return True

        with patch("executor.clipboard._retry", retry):
            chord = AsyncMock()
            task = asyncio.create_task(paste(123, "中文", chord))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            unblock.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(restored.is_set())
            chord.assert_not_awaited()

    async def test_all_mouse_actions(self):
        for action, expected in [
            (Move(type="move", x=0, y=0), [Op.MOVE]),
            (Click(type="right_click", x=0, y=1000, button="right"), [Op.MOVE, Op.CLICK]),
            (Click(type="double_click", x=0, y=1000, clicks=2), [Op.MOVE, Op.CLICK, Op.CLICK]),
            (Scroll(type="scroll", x=0, y=1000, delta=-120), [Op.MOVE, Op.WHEEL]),
            (Drag(type="drag", x1=0, y1=0, x2=500, y2=500),
             [Op.MOVE, Op.DRAG_DOWN] + [Op.MOVE] * 12 + [Op.DRAG_UP]),
        ]:
            guard = SimpleNamespace(send=AsyncMock())
            preview = AsyncMock()
            await OSDriver(guard).perform(action, (640, 480), preview)
            preview.assert_awaited_once()
            self.assertEqual([call.args[0] for call in guard.send.await_args_list], expected)

    async def test_incomplete_sse_aborts(self):
        class Interrupted:
            async def aiter_lines(self):
                yield 'data: {"choices":[{"delta":{"content":"{}"}}]}'

        with self.assertRaises(ValueError):
            await CloudBrainClient._read_sse(Interrupted(), 0, {})

    def test_physical_bounds(self):
        self.assertEqual(physical(0, 0, (2560, 1440)), (0, 0))
        self.assertEqual(physical(1000, 1000, (2560, 1440)), (2559, 1439))


if __name__ == "__main__":
    unittest.main(verbosity=2)
