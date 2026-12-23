"""Offline tests for true AI-driven closed-loop execution, annotations, InkCanvas, and model-agnostic protocol."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import numpy as np
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

from capture.screen_driver import Frame, ScreenDriver
from core.config_defaults import load_merged_config, read_env_value
from core.ptc import PTCContext, PTCExecutor, script_has_os_actions
from core.state_machine import StateMachine
from core.types import PTCPlan
from executor.os_driver import AppNotFoundError
from inference.protocol import (
    build_agent_step_request,
    build_feedback_observation,
    build_initial_observation,
    compact_loop_images,
    parse_ptc,
)
from ui.annotations import AnnotationManager
from ui.dock import MicDock
from ui.ink_canvas import InkCanvas, InkStroke, _GWL_EXSTYLE, _WS_EX_TRANSPARENT, _user
from ui.overlay import Overlay, REQUIRED
from ui.settings import SettingsDialog

_APP = QApplication.instance() or QApplication(sys.argv[:1])


def _make_frame(val: int) -> Frame:
    arr = np.full((360, 640, 4), val, np.uint8)
    return Frame(time.perf_counter(), 640, 360, arr, "dxcam", 1.0)


def _fake_screen(frames):
    driver = ScreenDriver("mss", 12, 1280, 80)
    driver.frames.extend(frames)
    driver.after = AsyncMock()
    return driver


class ModelAgnosticProtocolTests(unittest.TestCase):
    def test_provider_specific_thinking_flag(self):
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
        ds_req = build_agent_step_request(
            {"url": "https://api.deepseek.com/v1/chat/completions", "model": "deepseek-flash", "thinking": "disabled"},
            msgs,
        )
        self.assertEqual(ds_req["thinking"], {"type": "disabled"})

        openai_req = build_agent_step_request(
            {"url": "https://api.openai.com/v1/chat/completions", "model": "gpt-5", "thinking": "disabled"},
            msgs,
        )
        self.assertNotIn("thinking", openai_req)

        gemini_req = build_agent_step_request(
            {"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "model": "gemini-2.5-flash"},
            msgs,
        )
        self.assertNotIn("thinking", gemini_req)

    def test_compact_loop_images_keeps_recent(self):
        msgs = [{"role": "system", "content": "s"}]
        for i in range(5):
            msgs.append(build_feedback_observation(f"IMG{i}", turn=i + 1, pre_window="A", post_window="A", screen_diff=1.0))
            msgs.append({"role": "assistant", "content": "{}"})
        compacted = compact_loop_images(msgs, keep_recent_user_images=3)
        img_count = sum(
            1 for m in compacted
            if isinstance(m.get("content"), list)
            and any(p.get("type") == "image_url" for p in m["content"])
        )
        self.assertEqual(img_count, 3)
        # Ensure earlier messages in original list were NOT mutated (safe for cache).
        orig_img_count = sum(
            1 for m in msgs
            if isinstance(m.get("content"), list)
            and any(p.get("type") == "image_url" for p in m["content"])
        )
        self.assertEqual(orig_img_count, 5)

    def test_parse_ptc_resilience(self):
        # Prose-wrapped JSON with raw newline in script, null reply, extra key, and status="continue"
        raw = (
            "好的，我先执行下一步：\n"
            "```json\n"
            '{"status":"continue","thought":"打开站点","plan":["打开V2EX","签到"],'
            '"intent":"","reply":null,"extra_field":123,'
            '"script":"open_url(\\"https://www.v2ex.com\\")\nwait(100)"}\n'
            "```\n完成。"
        )
        plan = parse_ptc(raw)
        self.assertEqual(plan.status, "act")
        self.assertEqual(plan.thought, "打开站点")
        self.assertEqual(plan.plan, ["打开V2EX", "签到"])
        self.assertEqual(plan.intent, "打开站点")
        self.assertEqual(plan.reply, "")
        self.assertIn("open_url", plan.script)
        self.assertIn("wait(100)", plan.script)

        # Bare prose around JSON without code fence
        raw2 = '分析如下：{"status":"done","intent":"核验完毕","plan":"步骤1\\n步骤2","reply":"已完成签到"} 完毕'
        plan2 = parse_ptc(raw2)
        self.assertEqual(plan2.status, "done")
        self.assertEqual(plan2.plan, ["步骤1", "步骤2"])
        self.assertEqual(plan2.reply, "已完成签到")


class ClosedLoopAITests(unittest.IsolatedAsyncioTestCase):
    async def test_multi_turn_observe_act_verify_loop(self):
        frames = [_make_frame(20), _make_frame(110), _make_frame(210)]
        screen = _fake_screen([frames[0]])
        captured_threads = []
        os_calls = []

        plans = [
            PTCPlan(status="act", intent="点击打开设置", script='click((200, 300))'),
            PTCPlan(status="act", intent="点击保存按钮", script='click((500, 600))'),
            PTCPlan(status="done", intent="已确认保存成功", reply="设置已保存完成"),
        ]

        async def fake_agent_turn(loop_messages, metrics):
            # Snapshot message structure at each turn
            captured_threads.append(json.loads(json.dumps(loop_messages)))
            return plans[len(captured_threads) - 1]

        async def fake_perform(action, sz, preview):
            os_calls.append(action.type)
            # Simulate real desktop frame changing after each OS action
            screen.frames.append(frames[len(os_calls)])

        h = SimpleNamespace(
            config={"inference": {"max_steps": 2}, "brain": {"max_replans": 5}, "temporal": {"max_frames": 1}},
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            confirmation=asyncio.Event(),
            guard=SimpleNamespace(send=AsyncMock(), arm=AsyncMock(), end=AsyncMock(), lease=None),
            overlay=SimpleNamespace(notice=Mock(), reply=Mock(), wait_status=AsyncMock(),
                                    preview=AsyncMock(return_value=(100, 100)), first_paint=0.0),
            transition=Mock(),
            os=SimpleNamespace(perform=fake_perform),
            screen=screen, action=None, state="IDLE", interrupt=None, delay=120,
            ink_canvas=None,
        )

        async def run_exec(op, demo=False):
            await op()
            return None

        h.execute = run_exec
        cloud = SimpleNamespace(
            configured=True,
            config={"max_replans": 5},
            infer_agent_turn=fake_agent_turn,
            cancelled=False,
        )
        machine = StateMachine(h, cloud)

        with patch("core.state_machine.dimensions", return_value=(640, 360)), \
                patch("core.ptc.dimensions", return_value=(640, 360)), \
                patch.object(machine, "_wait_post_action_settle", AsyncMock()):
            outcome = await machine.run("打开设置并点击保存")

        self.assertEqual(outcome, "done")
        self.assertEqual(machine.last_reply, "设置已保存完成")
        self.assertEqual(len(captured_threads), 3)
        self.assertEqual(os_calls, ["click", "click"])
        # Turn 2 must contain Turn 0 user + Turn 0 assistant + Turn 1 feedback user with screen_diff!
        t2_text = json.dumps(captured_threads[2], ensure_ascii=False)
        self.assertIn("screen_diff=", t2_text)
        self.assertIn("点击打开设置", t2_text)
        self.assertIn("点击保存按钮", t2_text)
        self.assertEqual(machine._loop_turns, 3)

    async def test_pure_annotation_reply_runs_in_single_turn(self):
        screen = _fake_screen([_make_frame(30)])
        calls = {"n": 0}

        async def fake_agent_turn(loop_messages, metrics):
            calls["n"] += 1
            return PTCPlan(
                status="reply",
                intent="标出报错与按钮",
                reply="我已在屏幕上圈出报错位置和修复按钮",
                script=(
                    'annotate_spotlight(100, 100, 400, 300, label="报错区域", color="red")\n'
                    'annotate_box(120, 120, 380, 260, label="错误提示", color="red")\n'
                    'annotate_circle(700, 500, radius=40, label="这里", color="blue")\n'
                    'annotate_arrow(380, 200, 680, 490, label="点击此处修复", color="green")\n'
                    'annotate_label(700, 430, "第二步", color="amber", step=2)\n'
                ),
            )

        ov = SimpleNamespace(
            notice=Mock(), reply=Mock(), wait_status=AsyncMock(),
            annotate_spotlight=Mock(), annotate_box=Mock(),
            annotate_circle=Mock(), annotate_arrow=Mock(), annotate_label=Mock(),
            clear_annotations=Mock(),
            preview=AsyncMock(return_value=(100, 100)), first_paint=0.0,
        )
        h = SimpleNamespace(
            config={"inference": {"max_steps": 2}, "brain": {"max_replans": 5}, "temporal": {"max_frames": 1}},
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            confirmation=asyncio.Event(),
            guard=SimpleNamespace(send=AsyncMock(), arm=AsyncMock(), end=AsyncMock(), lease=None),
            overlay=ov, transition=Mock(),
            os=SimpleNamespace(perform=AsyncMock()),
            screen=screen, action=None, state="IDLE", interrupt=None, delay=120,
        )
        h.execute = lambda op, demo=False: op()
        cloud = SimpleNamespace(configured=True, config={"max_replans": 5}, infer_agent_turn=fake_agent_turn, cancelled=False)
        machine = StateMachine(h, cloud)

        self.assertFalse(script_has_os_actions('annotate_box(1,2,3,4,label="x")'))
        self.assertTrue(script_has_os_actions('click((100, 200))'))

        with patch("core.state_machine.dimensions", return_value=(640, 360)), \
                patch("core.ptc.dimensions", return_value=(640, 360)):
            outcome = await machine.run("圈出报错并指出修复按钮")

        self.assertEqual(outcome, "done")
        self.assertEqual(calls["n"], 1)  # Single fast turn — no wasted verify round-trip!
        h.os.perform.assert_not_awaited()
        ov.annotate_spotlight.assert_called_once()
        ov.annotate_box.assert_called_once()
        ov.annotate_circle.assert_called_once()
        ov.annotate_arrow.assert_called_once()
        ov.annotate_label.assert_called_once()

    async def test_soft_error_feedback_lets_ai_recover(self):
        screen = _fake_screen([_make_frame(40)])
        seen = []
        plans = [
            PTCPlan(status="act", intent="尝试打开", script='open_app("NoSuchAppXYZ")'),
            PTCPlan(status="done", intent="说明未安装", reply="系统未安装该应用"),
        ]

        async def fake_agent_turn(loop_messages, metrics):
            seen.append(json.dumps(loop_messages, ensure_ascii=False))
            return plans[len(seen) - 1]

        h = SimpleNamespace(
            config={"inference": {"max_steps": 2}, "brain": {"max_replans": 4}, "temporal": {"max_frames": 1}},
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            confirmation=asyncio.Event(),
            guard=SimpleNamespace(send=AsyncMock(), arm=AsyncMock(), end=AsyncMock(), lease=None),
            overlay=SimpleNamespace(notice=Mock(), reply=Mock(), wait_status=AsyncMock(),
                                    preview=AsyncMock(return_value=(100, 100)), first_paint=0.0),
            transition=Mock(),
            os=SimpleNamespace(perform=AsyncMock(side_effect=AppNotFoundError("未找到已安装的应用：NoSuchAppXYZ"))),
            screen=screen, action=None, state="IDLE", interrupt=None, delay=120,
        )
        h.execute = lambda op, demo=False: op()
        cloud = SimpleNamespace(configured=True, config={"max_replans": 4}, infer_agent_turn=fake_agent_turn, cancelled=False)
        machine = StateMachine(h, cloud)

        with patch("core.state_machine.dimensions", return_value=(640, 360)), \
                patch("core.ptc.dimensions", return_value=(640, 360)):
            outcome = await machine.run("打开NoSuchAppXYZ")

        self.assertEqual(outcome, "done")
        self.assertEqual(len(seen), 2)
        self.assertIn("NoSuchAppXYZ", seen[1])

    async def test_native_pixel_coord_space_scaling(self):
        # 1920x1080 image pixel space -> exact 0..1000 normalized overlay/OS space
        driver = ScreenDriver("mss", 12, 1920, 88)
        f2k = Frame(time.perf_counter(), 2560, 1440, np.zeros((1440, 2560, 4), np.uint8), "dxcam", 1.0)
        self.assertEqual(driver.encoded_size(f2k), (1920, 1080))

        clicks = []
        ov = SimpleNamespace(
            annotate_circle=Mock(), annotate_box=Mock(), annotate_arrow=Mock(),
            annotate_label=Mock(), annotate_spotlight=Mock(), clear_annotations=Mock(),
        )
        h = SimpleNamespace(
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            screen=SimpleNamespace(check=Mock()),
            os=SimpleNamespace(perform=AsyncMock(side_effect=lambda a, *_: clicks.append(a))),
            overlay=ov,
        )
        ctx = PTCContext(h, AsyncMock(), (2560, 1440), coord_space=(1920, 1080))
        with patch("core.ptc.dimensions", return_value=(2560, 1440)):
            await PTCExecutor().run(
                'click((960, 540))\n'
                'annotate_circle(120, 340, radius=36, label="QQ")\n'
                'annotate_box(192, 108, 384, 216, label="Box")\n'
                'annotate_arrow(192, 108, 960, 540, label="Arrow")\n',
                ctx,
            )
        self.assertEqual((clicks[0].x, clicks[0].y), (500, 500))
        c_args, c_kw = ov.annotate_circle.call_args
        self.assertEqual(c_args, (62, 315))
        self.assertAlmostEqual(c_kw["radius"], 33.33, places=1)
        self.assertEqual(ov.annotate_box.call_args[0], (100, 100, 200, 200))
        self.assertEqual(ov.annotate_arrow.call_args[0], (100, 100, 500, 500))

    async def test_annotation_act_triggers_visual_self_verification(self):
        screen = _fake_screen([_make_frame(50)])
        seen_threads = []
        plans = [
            PTCPlan(status="act", intent="初画圈", script='annotate_circle(180, 120, radius=36, label="QQ")'),
            PTCPlan(status="act", intent="修正位置", script='clear_annotations()\nannotate_circle(120, 340, radius=36, label="QQ")'),
            PTCPlan(status="done", intent="确认对齐", reply="已精准圈出 QQ"),
        ]

        async def fake_turn(loop_messages, metrics):
            seen_threads.append(json.dumps(loop_messages, ensure_ascii=False))
            return plans[len(seen_threads) - 1]

        ov = SimpleNamespace(
            notice=Mock(), reply=Mock(), wait_status=AsyncMock(),
            annotate_circle=Mock(), clear_annotations=Mock(),
            preview=AsyncMock(return_value=(100, 100)), first_paint=0.0,
        )
        h = SimpleNamespace(
            config={"inference": {"max_steps": 2}, "brain": {"max_replans": 5}, "temporal": {"max_frames": 1}},
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            confirmation=asyncio.Event(),
            guard=SimpleNamespace(send=AsyncMock(), arm=AsyncMock(), end=AsyncMock(), lease=None),
            overlay=ov, transition=Mock(),
            os=SimpleNamespace(perform=AsyncMock()),
            screen=screen, action=None, state="IDLE", interrupt=None, delay=120,
        )
        h.execute = lambda op, demo=False: op()
        cloud = SimpleNamespace(configured=True, config={"max_replans": 5}, infer_agent_turn=fake_turn, cancelled=False)
        machine = StateMachine(h, cloud)

        with patch("core.state_machine.dimensions", return_value=(640, 360)), \
                patch("core.ptc.dimensions", return_value=(640, 360)), \
                patch("core.state_machine.asyncio.sleep", AsyncMock()):
            outcome = await machine.run("精准圈出桌面上的 QQ")

        self.assertEqual(outcome, "done")
        self.assertEqual(len(seen_threads), 3)
        self.assertIn("对齐自检", seen_threads[1])
        self.assertIn("clear_annotations", seen_threads[2])
        ov.clear_annotations.assert_called_once()
        self.assertEqual(ov.annotate_circle.call_count, 2)

    async def test_long_horizon_wait_does_not_exit_early(self):
        frames = [_make_frame(10), _make_frame(60), _make_frame(120), _make_frame(180), _make_frame(240)]
        screen = _fake_screen([frames[0]])
        seen = []
        os_calls = []

        plans = [
            PTCPlan(
                status="act",
                thought="目标不在当前桌面，先打开 V2EX",
                plan=["打开V2EX", "等待加载", "进入签到页", "点击领取", "核验已领取"],
                intent="打开 V2EX 首页",
                script='open_url("v2ex.com")',
            ),
            PTCPlan(
                status="act",
                thought="页面正在加载，先等待",
                intent="等待页面加载完成",
                script="wait(5)",
            ),
            PTCPlan(
                status="act",
                thought="点击领取今日登录奖励入口",
                intent="进入每日奖励页",
                script="click((400, 200))",
            ),
            PTCPlan(
                status="act",
                thought="点击领取 X 铜币按钮",
                intent="点击领取按钮",
                script="click((200, 150))",
            ),
            PTCPlan(
                status="done",
                thought="画面显示每日登录奖励已领取",
                intent="核验签到成功",
                reply="已在 V2EX 完成今日签到，画面确认每日登录奖励已领取。",
            ),
        ]

        async def fake_turn(loop_messages, metrics):
            seen.append(json.dumps(loop_messages, ensure_ascii=False))
            return plans[len(seen) - 1]

        async def fake_perform(action, sz, preview):
            os_calls.append(action.type)
            screen.frames.append(frames[min(len(frames) - 1, len(os_calls))])

        h = SimpleNamespace(
            config={"inference": {"max_steps": 2}, "brain": {"max_replans": 16}, "temporal": {"max_frames": 1}},
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            confirmation=asyncio.Event(),
            guard=SimpleNamespace(send=AsyncMock(), arm=AsyncMock(), end=AsyncMock(), lease=None),
            overlay=SimpleNamespace(notice=Mock(), reply=Mock(), wait_status=AsyncMock(),
                                    preview=AsyncMock(return_value=(100, 100)), first_paint=0.0),
            transition=Mock(),
            os=SimpleNamespace(perform=fake_perform),
            screen=screen, action=None, state="IDLE", interrupt=None, delay=120,
        )
        h.execute = lambda op, demo=False: op()
        cloud = SimpleNamespace(configured=True, config={"max_replans": 16}, infer_agent_turn=fake_turn, cancelled=False)
        machine = StateMachine(h, cloud)

        with patch("core.state_machine.dimensions", return_value=(640, 360)), \
                patch("core.ptc.dimensions", return_value=(640, 360)), \
                patch.object(machine, "_wait_post_action_settle", AsyncMock()):
            outcome = await machine.run("帮我去 V2EX 签到")

        self.assertEqual(outcome, "done")
        self.assertEqual(len(seen), 5)
        self.assertEqual(os_calls, ["open_app", "click", "click"])
        self.assertIn("wait(5)", seen[2])
        self.assertIn("第 2/17 轮反馈", seen[2])
        self.assertIn("每日登录奖励已领取", machine.last_reply)

    async def test_self_heal_on_json_error_and_ptc_validation_error(self):
        screen = _fake_screen([_make_frame(30)])
        seen = []
        seq = [
            json.JSONDecodeError("bad json", "{bad", 1),
            PTCPlan(status="act", intent="误写import", script="import os\nopen_url('v2ex.com')"),
            PTCPlan(status="done", intent="修复完成", reply="已恢复并完成"),
        ]

        async def fake_turn(loop_messages, metrics):
            seen.append(json.dumps(loop_messages, ensure_ascii=False))
            item = seq[len(seen) - 1]
            if isinstance(item, Exception):
                raise item
            return item

        h = SimpleNamespace(
            config={"inference": {"max_steps": 2}, "brain": {"max_replans": 6}, "temporal": {"max_frames": 1}},
            keys={"confirm": "F7", "run": "F8", "quit": "F9"},
            confirmation=asyncio.Event(),
            guard=SimpleNamespace(send=AsyncMock(), arm=AsyncMock(), end=AsyncMock(), lease=None),
            overlay=SimpleNamespace(notice=Mock(), reply=Mock(), wait_status=AsyncMock(),
                                    preview=AsyncMock(return_value=(100, 100)), first_paint=0.0),
            transition=Mock(),
            os=SimpleNamespace(perform=AsyncMock()),
            screen=screen, action=None, state="IDLE", interrupt=None, delay=120,
        )
        h.execute = lambda op, demo=False: op()
        cloud = SimpleNamespace(configured=True, config={"max_replans": 6}, infer_agent_turn=fake_turn, cancelled=False)
        machine = StateMachine(h, cloud)

        with patch("core.state_machine.dimensions", return_value=(640, 360)), \
                patch("core.ptc.dimensions", return_value=(640, 360)):
            outcome = await machine.run("测试自愈")

        self.assertEqual(outcome, "done")
        self.assertEqual(len(seen), 3)
        self.assertIn("未能解析为有效 JSON", seen[1])
        self.assertIn("脚本语法或安全校验未通过", seen[2])
        self.assertEqual(machine.last_reply, "已恢复并完成")


class AnnotationUIAndSettingsTests(unittest.TestCase):
    def test_overlay_annotations_preserve_click_through(self):
        ov = Overlay()
        try:
            ov.annotate_spotlight(100, 100, 400, 300, label="焦点")
            ov.annotate_box(120, 120, 380, 260, label="按钮", color="green")
            ov.annotate_circle(500, 500, radius=36, label="这里", color="blue")
            ov.annotate_arrow(200, 200, 500, 500, label="点这里", color="amber")
            ov.annotate_label(600, 300, "第一步", color="red", step=1)
            _APP.processEvents()
            self.assertTrue(ov.has_annotations())
            self.assertEqual(ov.annotations.count(), 5)
            # Exercise actual QPainter rendering for every primitive so QPen signatures are verified.
            from PySide6.QtGui import QImage, QPainter
            img = QImage(640, 360, QImage.Format_ARGB32_Premultiplied)
            with QPainter(img) as painter:
                self.assertTrue(ov.annotations.paint(painter, 640, 360))
            hwnd = int(ov.winId())
            style = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            self.assertEqual(style & REQUIRED, REQUIRED)
            ov.clear_annotations()
            self.assertFalse(ov.has_annotations())
        finally:
            ov.close()
            ov.deleteLater()
            _APP.processEvents()

    def test_ink_canvas_toggle_and_click_through_with_visible_ink(self):
        events = []
        canvas = InkCanvas(on_state_change=lambda d, h: events.append((d, h)))
        try:
            self.assertFalse(canvas.is_drawing)
            self.assertTrue(canvas.toggle_drawing())
            _APP.processEvents()
            hwnd = int(canvas.winId())
            style_draw = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            self.assertEqual(style_draw & _WS_EX_TRANSPARENT, 0)

            canvas._strokes.append(InkStroke("pen", "#0070f3", [QPointF(100, 100), QPointF(240, 180)]))
            canvas._strokes.append(InkStroke("rect", "#10b981", [QPointF(50, 50), QPointF(150, 120)]))
            canvas._strokes.append(InkStroke("circle", "#f5a623", [QPointF(200, 50), QPointF(280, 120)]))
            canvas._strokes.append(InkStroke("arrow", "#ff4d4f", [QPointF(80, 200), QPointF(220, 240)]))
            from PySide6.QtGui import QImage, QPainter
            img = QImage(400, 300, QImage.Format_ARGB32_Premultiplied)
            with QPainter(img) as painter:
                for st in canvas._strokes:
                    st.draw(painter)
            self.assertTrue(canvas.has_ink())
            canvas.set_drawing(False)
            _APP.processEvents()
            style_view = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            self.assertEqual(style_view & _WS_EX_TRANSPARENT, _WS_EX_TRANSPARENT)
            self.assertTrue(canvas.isVisible())

            canvas.clear()
            _APP.processEvents()
            self.assertFalse(canvas.has_ink())
            self.assertFalse(canvas.isVisible())
        finally:
            canvas.shutdown()
            _APP.processEvents()

    def test_dock_pen_button_and_model_settings_save(self):
        toggled = []
        dock = MicDock(on_toggle_draw=lambda: toggled.append(True))
        try:
            dock.show()
            _APP.processEvents()
            self.assertFalse(dock.draw_btn.isHidden())
            dock.draw_btn.click()
            self.assertEqual(toggled, [True])
            dock.set_draw_state(True, True)
            dock.set_draw_state(False, False)
        finally:
            dock.close()
            _APP.processEvents()

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            env_path = Path(tmp) / ".env"
            saved = []
            dlg = SettingsDialog(
                load_merged_config(cfg_path),
                config_path=cfg_path,
                env_path=env_path,
                on_saved=saved.append,
            )
            try:
                dlg.api_url_edit.setText("https://api.openai.com/v1/chat/completions")
                dlg.model_edit.setText("gpt-5")
                dlg.thinking_combo.setCurrentIndex(dlg.thinking_combo.findData("low"))
                dlg.save_and_accept()
            finally:
                dlg.deleteLater()
            self.assertEqual(saved[0]["brain"]["url"], "https://api.openai.com/v1/chat/completions")
            self.assertEqual(saved[0]["brain"]["model"], "gpt-5")
            self.assertEqual(saved[0]["brain"]["thinking"], "low")


if __name__ == "__main__":
    unittest.main(verbosity=2)
