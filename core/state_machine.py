"""Closed-loop multimodal AI agent state machine."""
import asyncio
import json
import time

import httpx
import pywintypes
import win32gui

from capture.screen_driver import frame_diff
from core.memory import ConversationMemory
from core.ptc import NeedReplanError, PTCContext, PTCExecutor, PTCValidationError, script_has_os_actions
from core.safety_policy import DEFAULT_POLICY, SafetyPolicy
from core.task_classifier import classify_task_category
from core.types import ActionChunk, AudioClip
from executor.clipboard import NonTextClipboardError
from executor.interrupt_guard import Op
from executor.os_driver import AppNotFoundError, dimensions, list_visible_windows
from inference.protocol import (
    PTC_SYSTEM, build_feedback_observation, build_initial_observation, compact_loop_images,
)
from telemetry import elapsed_ms, log


def needs_confirmation(chunk, *, window_title="", utterance="", policy=None):
    return (policy or DEFAULT_POLICY).check_chunk(
        chunk,
        window_title=window_title,
        utterance=utterance,
    )


def _classify_error(exc: Exception) -> tuple[str, str]:
    """Map an exception to a strictly bounded PII-free (error_code, user_notice) pair."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "connect_error", "连接不上模型服务，请检查网络或 API Base URL"
    if status == 503:
        return "http_503", "模型暂不可用（503），本轮指令已丢弃"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout", "本轮等待超时，请重试"
    if response is not None:
        return "http_error", f"模型服务返回 HTTP {status}，请检查 API Key 或日志"
    if isinstance(exc, AppNotFoundError):
        return "app_not_found", str(exc)
    if isinstance(exc, NonTextClipboardError):
        return "clipboard_non_text", "剪贴板包含图片或文件，已自动改用直输方式"
    if isinstance(exc, ValueError):
        return "validation_error", "动作校验未通过，请换种说法"
    if isinstance(exc, pywintypes.error):
        return "win32_error", "窗口激活或剪贴板访问受限，请重试"

    msg = str(exc)
    if isinstance(exc, OSError) and "Native driver rejected" in msg:
        for op_name, code in (
            ("CLICK", "driver_rejected_click"),
            ("MOVE", "driver_rejected_move"),
            ("CHORD", "driver_rejected_chord"),
            ("CHARACTER", "driver_rejected_character"),
            ("ARM", "driver_rejected_arm"),
        ):
            if op_name in msg:
                return code, "目标窗口需要管理员权限或鼠标已移动，未能执行"
        return "driver_rejected", "目标窗口需要管理员权限或鼠标已移动，未能执行"
    if isinstance(exc, RuntimeError):
        if "Missing foreground window" in msg:
            return "missing_foreground", "当前没有可输入的前台窗口，请先点击输入框"
        if "Preview target mismatch" in msg:
            return "preview_mismatch", "屏幕布局刚刚变化，请重试"
        if "Overlay intercepted input" in msg:
            return "overlay_intercepted", "悬浮层拦截了点击位置，请重试"
        if "Stale or mismatched frame" in msg:
            return "frame_stale", "画面帧已过期或分辨率变化，请重试"
        return "runtime_error", "本轮任务中止，请查看 step_error 日志"
    return "unknown", "本轮任务中止，请查看 step_error 日志"


class StateMachine:
    def __init__(self, handler, cloud, *, asr=None, memory=None):
        self.h = handler
        self.cloud = cloud
        self.asr = asr
        self.memory = memory or ConversationMemory()
        self.safety = SafetyPolicy.from_config(handler.config)
        self.steps = []
        self.outcome = None
        self.last_reply = ""
        self._active_utterance = ""
        self._active_window = ""
        self._voice_stopped = None
        self._task_actions = []
        self._task_confirmed = False
        self._loop_turns = 0
        self.cancel_test_pass = None
        self.voice_ms = None

    def _emit_task_summary(self, task_start: float):
        category = classify_task_category(
            self._active_utterance,
            self._task_actions,
            brain="slow",
            status=self.outcome or "",
        )
        log(
            "task_summary",
            brain="slow",
            task_category=category,
            action_types=sorted(set(self._task_actions)),
            outcome=self.outcome,
            steps=max(len(self.steps), self._loop_turns),
            confirmed=self._task_confirmed,
            elapsed_ms=elapsed_ms(task_start),
        )

    async def run(self, instruction, *, after=0.0, voice_stopped=None):
        h = self.h
        voice = isinstance(instruction, AudioClip)
        if (h.action or h.state not in (("IDLE", "LISTENING") if (voice or voice_stopped is not None) else ("IDLE",))
                or (not voice and not instruction.strip())):
            raise RuntimeError("Expected an available agent and a nonempty instruction")
        task_start = time.perf_counter()
        self.voice_ms = None
        self.last_reply = ""
        self._active_utterance = "" if voice else instruction
        self._active_window = ""
        self._voice_stopped = voice_stopped
        self._task_actions = []
        self._task_confirmed = False
        self._loop_turns = 0
        self.steps.clear()
        if self.cloud:
            self.cloud.cancelled = False
        self.outcome = "error"
        self.error_notice = "本轮任务中止，请查看 step_error 日志"
        self.cancel_test_pass = None
        try:
            takeover = await h.execute(lambda: self._execute_task(instruction, after), demo=False)
        except Exception as exc:
            response = getattr(exc, "response", None)
            self.outcome = "error"
            error_code, notice = _classify_error(exc)
            self.error_notice = notice
            if self._active_utterance:
                self.memory.record(self._active_utterance, self._active_window, "error", self.error_notice)
            log("step_error", error=type(exc).__name__, error_code=error_code,
                http_status=getattr(response, "status_code", None),
                cause=exc.args[0] if type(exc) in (ValueError, RuntimeError, AssertionError) and exc.args else None)
            self._emit_task_summary(task_start)
            log("task_result", outcome=self.outcome, steps=len(self.steps))
            return self.outcome
        if h.interrupt:
            self.outcome = "cancelled"
            if self._active_utterance:
                self.memory.record(self._active_utterance, self._active_window, "cancelled",
                                   f"被中断({h.interrupt[0]})")
            if self.cloud and self.cloud.cancelled:
                self.cancel_test_pass = bool(
                    self.cloud.closed.is_set() and not self.cloud.task and not h.action
                    and not h.guard.lease and h.state == "IDLE"
                    and takeover and 0 <= takeover[1] < 30
                )
                log("cancel", cancel_test_pass=self.cancel_test_pass,
                    interrupt_latency_ms=takeover[1] if takeover else None,
                    source=h.interrupt[0], state=h.state)
        self._emit_task_summary(task_start)
        log("task_result", outcome=self.outcome, steps=len(self.steps))
        return self.outcome

    async def _confirm_gate(self, label, metrics):
        h = self.h
        self._task_confirmed = True
        pause = time.perf_counter()
        h.confirmation.clear()
        h.transition("PAUSED", f"{label}    {h.keys['confirm']} 允许    Esc 放弃")
        await h.overlay.wait_status()
        await h.guard.send(Op.PAUSE)
        try:
            await h.confirmation.wait()
        finally:
            metrics["T_confirm"] = (metrics.get("T_confirm") or 0) + elapsed_ms(pause)
        h.transition("ACTING", "Acting    ·    已确认继续")

    def _make_preview(self, clip, size, metrics):
        h = self.h

        async def preview(point):
            drawn = await h.overlay.preview(point, h.delay)
            stopped = clip.stopped if isinstance(clip, AudioClip) else self._voice_stopped
            if stopped is not None and self.voice_ms is None:
                self.voice_ms = round((h.overlay.first_paint - stopped) * 1000, 3)
                metrics["T_voice_to_action"] = self.voice_ms
                trig = clip.trigger if isinstance(clip, AudioClip) else "live"
                log("voice_preview", T_voice_to_action=self.voice_ms, trigger=trig,
                    target_met=0 <= self.voice_ms < 1200)
            if drawn != point or size != dimensions():
                raise RuntimeError("Preview target mismatch")

        return preview

    async def _wait_post_action_settle(self, pre_frame, *, has_open_app: bool = False, has_url_nav: bool = False):
        """Wait briefly for real UI paint & settle before capturing the AI verification frame."""
        h = self.h
        if has_url_nav:
            min_wait, max_extra, need_stable, change_deadline_s = 0.70, 2.30, 3, 1.20
        elif has_open_app:
            min_wait, max_extra, need_stable, change_deadline_s = 0.35, 1.05, 2, 0.50
        else:
            min_wait, max_extra, need_stable, change_deadline_s = 0.16, 0.34, 2, 0.0
        await asyncio.sleep(min_wait)
        started_extra = time.perf_counter()
        deadline = started_extra + max_extra
        try:
            prev = h.screen.latest()
        except Exception:
            return
        saw_change = (change_deadline_s <= 0.0)
        if not saw_change and pre_frame is not None and getattr(pre_frame, "pixels", None) is not None:
            try:
                saw_change = frame_diff(pre_frame.pixels, prev.pixels) >= 2.5
            except Exception:
                saw_change = True
        stable = 0
        while time.perf_counter() < deadline:
            await asyncio.sleep(0.06)
            try:
                cur = h.screen.latest()
            except Exception:
                break
            if not saw_change:
                if (time.perf_counter() - started_extra) >= change_deadline_s:
                    saw_change = True
                elif pre_frame is not None and getattr(pre_frame, "pixels", None) is not None:
                    try:
                        if frame_diff(pre_frame.pixels, cur.pixels) >= 2.5:
                            saw_change = True
                    except Exception:
                        saw_change = True
            if cur is prev:
                stable = (stable + 1) if saw_change else 0
            else:
                try:
                    d = frame_diff(prev.pixels, cur.pixels)
                except Exception:
                    d = 0.0
                prev = cur
                stable = (stable + 1) if (saw_change and d < 1.5) else 0
            if saw_change and stable >= need_stable:
                break

    def _encoded_image_size(self, frame) -> tuple[int, int]:
        screen = self.h.screen
        if callable(getattr(type(screen), "encoded_size", None)) and frame is not None and getattr(frame, "width", 0) > 0:
            try:
                return tuple(int(v) for v in screen.encoded_size(frame))
            except Exception:
                pass
        return (1000, 1000)

    async def _capture_current_frame(self):
        h = self.h
        frame = h.screen.latest()
        if callable(getattr(type(h.screen), "encode_frame", None)) and getattr(frame, "pixels", None) is not None:
            img_b64, _ = await asyncio.to_thread(h.screen.encode_frame, frame)
            return frame, img_b64
        img_b64, _ = await asyncio.to_thread(h.screen.encode_latest)
        return frame, img_b64

    async def _execute_task(self, instruction, since=0.0):
        h = self.h
        metrics = dict(
            step=1, T_capture_encode=None, T_asr=None,
            T_ttft=None, T_gen=None, tokens=None, tokens_per_sec=None,
            T_exec=0, T_confirm=0,
        )
        start = time.perf_counter()
        try:
            h.transition("THINKING", "Thinking    ·    Esc 接管")
            wait = time.perf_counter()
            await h.screen.after(max(since, wait - 0.1))
            metrics["T_frame_wait"] = elapsed_ms(wait)
            size = dimensions()
            fg = win32gui.GetForegroundWindow()
            window_title = win32gui.GetWindowText(fg) if fg else ""
            frame = h.screen.latest()
            if (frame.width, frame.height) != size or elapsed_ms(frame.timestamp) > 500:
                raise RuntimeError("Stale or mismatched frame")

            clip = instruction if isinstance(instruction, AudioClip) else None
            run_asr = bool(clip is not None and self.asr is not None and self.asr.available)
            can_pin = (callable(getattr(type(h.screen), "encode_frame", None))
                       and getattr(frame, "pixels", None) is not None)
            if can_pin:
                tasks = [asyncio.to_thread(h.screen.encode_frame, frame)]
                if run_asr:
                    tasks.append(self.asr.transcribe(clip))
                results = await asyncio.gather(*tasks)
                image, metrics["T_capture_encode"] = results[0]
                utterance = results[1][0] if run_asr else instruction
                if run_asr:
                    metrics["T_asr"] = results[1][1]
            else:
                image, metrics["T_capture_encode"] = await asyncio.to_thread(h.screen.encode_latest)
                if run_asr:
                    utterance, metrics["T_asr"] = await self.asr.transcribe(clip)
                else:
                    utterance = instruction

            if run_asr and (not isinstance(utterance, str) or not utterance.strip()):
                self.outcome = "ask_user"
                h.overlay.notice("没听清，请再说一次")
                metrics["status"] = "ask_user"
                return
            self._active_utterance = utterance
            self._active_window = window_title

            if not self.cloud or not self.cloud.configured:
                self.outcome = "ask_user"
                msg = "请先在「偏好设置」中填写视觉模型 API Key"
                h.overlay.notice(msg)
                metrics["status"] = "ask_user"
                return

            chunk = await self._run_agent_loop(utterance, clip, frame, image, size, window_title, metrics)
            metrics["status"] = chunk.status
            if chunk.status == "reply":
                self.outcome = "done"
                self.last_reply = chunk.reply or chunk.intent
                if getattr(h, "dock", None) is not None and hasattr(h.dock, "clear_caption"):
                    h.dock.clear_caption()
                if hasattr(h.overlay, "reply"):
                    h.overlay.reply(self.last_reply)
                else:
                    h.overlay.notice(self.last_reply[:40])
            elif chunk.status == "ask_user":
                self.outcome = "ask_user"
                h.overlay.notice(chunk.reply or chunk.intent)
            else:
                self.outcome = "done"
        except asyncio.CancelledError:
            metrics["status"] = "cancelled"
            raise
        finally:
            metrics.setdefault("status", "error")
            metrics["T_e2e_step"] = elapsed_ms(start)
            self.steps.append(metrics)
            log("step_metrics", **metrics)

    async def _run_agent_loop(self, utterance, clip, initial_frame, image, size, window_title, metrics):
        """True AI-driven Observe -> Act -> Observe -> Verify -> Done closed loop."""
        h = self.h
        slow_cfg = self.cloud.config
        max_replans = int(slow_cfg.get("max_replans", 16))
        temporal_cfg = h.config.get("temporal") or {}

        history_messages = self.memory.as_messages()
        memory_text = self.memory.format_context()
        preview = self._make_preview(clip, size, metrics)
        executor = PTCExecutor()
        current_image = image
        opened_targets = set()
        executed_log = []
        last_script_sig = ""
        last_diff = None
        replan_note = ""
        parse_retries = 0
        stagnant_turns = 0
        consecutive_waits = 0
        use_agent_thread = hasattr(self.cloud, "infer_agent_turn")

        coord_space = self._encoded_image_size(initial_frame)
        if hasattr(h.screen, "temporal_keyframes") and hasattr(h.screen, "encode_temporal"):
            keyframes = h.screen.temporal_keyframes(
                max_frames=temporal_cfg.get("max_frames", 5),
                window_s=temporal_cfg.get("window_s", 2.0),
                diff_threshold=temporal_cfg.get("diff_threshold", 1.2),
            )
            if keyframes:
                coord_space = self._encoded_image_size(keyframes[-1][1])
                temporal_images, _ = await asyncio.to_thread(
                    h.screen.encode_temporal,
                    keyframes,
                    context_edge=temporal_cfg.get("context_edge", 768),
                    context_quality=temporal_cfg.get("context_quality", 65),
                )
            else:
                temporal_images = [(0.0, current_image)]
        else:
            temporal_images = [(0.0, current_image)]

        open_windows = await asyncio.to_thread(list_visible_windows, 15)
        loop_messages = [{"role": "system", "content": PTC_SYSTEM}]
        if history_messages:
            loop_messages.extend(history_messages)
        loop_messages.append(build_initial_observation(
            utterance, temporal_images,
            image_size=coord_space,
            window_title=window_title, memory_text=memory_text,
            history_messages=history_messages,
            executed_log=tuple(executed_log), open_windows=open_windows,
        ))
        self._loop_turns = 0

        for attempt in range(max_replans + 1):
            self._loop_turns = attempt + 1
            metrics["brain"] = "slow"
            metrics["temporal_frames"] = len(temporal_images) if attempt == 0 else 1

            try:
                if use_agent_thread:
                    req_messages = compact_loop_images(loop_messages, keep_recent_user_images=3)
                    plan = await self.cloud.infer_agent_turn(req_messages, metrics)
                else:
                    open_windows = await asyncio.to_thread(list_visible_windows, 15)
                    plan = await self.cloud.infer_ptc(
                        utterance,
                        temporal_images if attempt == 0 else [(0.0, current_image)],
                        metrics,
                        image_size=coord_space,
                        window_title=window_title, memory_text=memory_text,
                        history_messages=history_messages,
                        replan_note=replan_note, executed_log=tuple(executed_log),
                        open_windows=open_windows,
                    )
            except (ValueError, json.JSONDecodeError) as exc:
                if parse_retries < 2 and attempt < max_replans:
                    parse_retries += 1
                    log("ptc_parse_retry", attempt=attempt + 1, error=type(exc).__name__)
                    repair_msg = (
                        "上一条输出未能解析为有效 JSON 对象，请严格只返回一个合法 JSON 对象"
                        "（字段：status, thought, plan, intent, reply, script），字符串内换行须用 \\n 转义，不要输出多余说明文字。"
                    )
                    if use_agent_thread:
                        loop_messages.append({"role": "user", "content": repair_msg})
                    else:
                        replan_note = repair_msg
                    continue
                raise
            parse_retries = 0

            log("ptc_plan", status=plan.status, attempt=attempt + 1,
                script_chars=len(plan.script), has_reply=bool(plan.reply))

            script_text = (plan.script or "").strip()
            has_os_ops = script_has_os_actions(script_text)

            # Terminal statuses (reply / ask_user / done): still run pure visual annotations if present!
            if plan.status in ("reply", "ask_user", "done") and not has_os_ops:
                reply_text = plan.reply or ""
                if script_text:
                    ctx = PTCContext(
                        h, preview, size,
                        confirm_fn=lambda lbl: self._confirm_gate(f"确认「{lbl[:18]}」", metrics),
                        utterance=utterance,
                        opened_targets=opened_targets,
                        action_log=executed_log,
                        policy=self.safety,
                        coord_space=coord_space,
                    )
                    try:
                        res = await executor.run(script_text, ctx)
                        if not reply_text and res.get("reply"):
                            reply_text = res["reply"]
                        metrics["T_exec"] = (metrics.get("T_exec") or 0) + res["elapsed_ms"]
                    except Exception as exc:
                        log("annotation_script_error", error=type(exc).__name__)
                final_text = reply_text or plan.intent
                if plan.status == "reply":
                    self.memory.record(utterance, window_title, "reply", final_text, actions=executed_log)
                    return ActionChunk(status="reply", intent=plan.intent[:40], actions=[], reply=final_text[:300])
                if plan.status == "ask_user":
                    self.memory.record(utterance, window_title, "ask_user", final_text, actions=executed_log)
                    return ActionChunk(status="ask_user", intent=plan.intent[:40], actions=[], reply=final_text[:300])
                if executed_log or reply_text:
                    self.memory.record(utterance, window_title, "done", final_text, actions=executed_log)
                if reply_text:
                    return ActionChunk(status="reply", intent=plan.intent[:40], actions=[], reply=reply_text[:300])
                return ActionChunk(status="done", intent=plan.intent[:40], actions=[])

            if not script_text:
                return ActionChunk(status="done", intent=plan.intent[:40], actions=[])

            # Record assistant turn verbatim before execution so KV cache stays intact.
            loop_messages.append({
                "role": "assistant",
                "content": json.dumps(plan.model_dump(), ensure_ascii=False, separators=(",", ":")),
            })

            pre_frame = None
            try:
                pre_frame = h.screen.latest()
            except Exception:
                pre_frame = None
            pre_window = window_title
            before_log_len = len(executed_log)
            script_sig = " ".join(script_text.split())
            repeated_same = (script_sig == last_script_sig)
            last_script_sig = script_sig

            h.transition("ACTING", f"执行 · {plan.intent[:24]}")
            ctx = PTCContext(
                h, preview, size,
                confirm_fn=lambda lbl: self._confirm_gate(f"确认「{lbl[:18]}」", metrics),
                utterance=utterance,
                opened_targets=opened_targets,
                action_log=executed_log,
                policy=self.safety,
                coord_space=coord_space,
            )
            start = time.perf_counter()
            feedback_note = ""
            replan_forced = False
            annotation_verify_turn = False
            try:
                res = await executor.run(script_text, ctx)
                self._task_actions.extend(
                    entry.split("(", 1)[0].strip() for entry in executed_log[before_log_len:] if "(" in entry
                )
                metrics["T_exec"] = (metrics.get("T_exec") or 0) + res["elapsed_ms"]
                if res["reply"]:
                    self.last_reply = res["reply"]
                if (ctx.os_actions_executed == 0 and ctx.visual_annotations_drawn > 0
                        and plan.status in ("act", "ptc") and attempt < min(max_replans, 2)):
                    annotation_verify_turn = True
                elif ctx.os_actions_executed == 0 and ctx.wait_actions_executed == 0:
                    log("agent_loop_turn", turn=attempt + 1, status=plan.status,
                        os_actions=0, wait_actions=0, annotations=ctx.annotations_executed,
                        screen_diff=0.0, window_changed=False)
                    self.memory.record(utterance, window_title, "done", res["reply"] or plan.intent,
                                       actions=executed_log)
                    if res["reply"]:
                        return ActionChunk(status="reply", intent=plan.intent[:40], actions=[],
                                           reply=res["reply"][:300])
                    return ActionChunk(status="done", intent=plan.intent[:40], actions=[])
            except PTCValidationError as exc:
                metrics["T_exec"] = (metrics.get("T_exec") or 0) + elapsed_ms(start)
                replan_forced = True
                feedback_note = f"脚本语法或安全校验未通过：{exc}。禁止 import/def/class 及未定义函数，请仅使用允许的原语重写本步脚本。"
                log("ptc_replan", attempt=attempt + 1, kind="validation")
            except NeedReplanError as exc:
                metrics["T_exec"] = (metrics.get("T_exec") or 0) + elapsed_ms(start)
                replan_forced = True
                feedback_note = exc.reason
                log("ptc_replan", attempt=attempt + 1, kind="need_replan")

            if attempt >= max_replans:
                summary = plan.reply or feedback_note or "已达最大观察验证轮次，请确认是否继续"
                self.memory.record(utterance, window_title, "ask_user", summary, actions=executed_log)
                return ActionChunk(status="ask_user", intent="已达最大验证轮次",
                                   actions=[], reply=summary[:300])

            has_open_app = any("open_app(" in e for e in executed_log[before_log_len:])
            has_url_nav = bool(ctx.navigated_url)
            if annotation_verify_turn:
                await asyncio.sleep(0.12)
            elif ctx.os_actions_executed > 0 and not replan_forced:
                await self._wait_post_action_settle(pre_frame, has_open_app=has_open_app, has_url_nav=has_url_nav)

            fg = win32gui.GetForegroundWindow()
            window_title = win32gui.GetWindowText(fg) if fg else ""
            post_frame, current_image = await self._capture_current_frame()
            coord_space = self._encoded_image_size(post_frame)
            diff_val = 0.0
            if (pre_frame is not None and post_frame is not None
                    and getattr(pre_frame, "pixels", None) is not None
                    and getattr(post_frame, "pixels", None) is not None):
                try:
                    diff_val = frame_diff(pre_frame.pixels, post_frame.pixels)
                except Exception:
                    diff_val = 0.0

            if annotation_verify_turn:
                if repeated_same and not feedback_note:
                    feedback_note = "你刚刚输出的标注与上一轮完全相同；若已对齐目标，请直接返回 status=\"done\" 结束。"
            elif not replan_forced:
                if ctx.os_actions_executed == 0 and ctx.wait_actions_executed > 0:
                    consecutive_waits = (consecutive_waits + 1) if diff_val < 1.0 else 0
                    if consecutive_waits >= 2 and not feedback_note:
                        feedback_note = "连续等待后画面无明显变化，页面可能已加载完成或需要点击/滚动/刷新。"
                elif ctx.os_actions_executed > 0:
                    consecutive_waits = 0
                    stagnant_turns = (stagnant_turns + 1) if (diff_val < 1.0 and pre_window == window_title) else 0
                    if stagnant_turns >= 2 and not feedback_note:
                        feedback_note = "连续多轮操作后画面几乎无变化，请检查是否点偏、窗口未聚焦、需要滚动或换一种入口方式。"
                    elif repeated_same and diff_val < 1.0 and not feedback_note:
                        feedback_note = (
                            f"上次操作与上一轮相同且画面几乎未变化 (diff={diff_val:.2f})，"
                            "请尝试调整坐标、先聚焦窗口，或换一种操作方式。"
                        )
                    elif last_diff is not None and diff_val < 1.0 and not feedback_note:
                        feedback_note = f"动作已发送但画面几乎无变化 (diff={diff_val:.2f})，请确认是否点偏或需等待。"
            last_diff = diff_val
            replan_note = feedback_note or (
                "请检查刚刚画出的标注是否精准对齐目标"
                if annotation_verify_turn
                else "请检查最新画面并确认任务是否已完成"
            )

            log("agent_loop_turn", turn=attempt + 1, status=plan.status,
                os_actions=ctx.os_actions_executed, wait_actions=ctx.wait_actions_executed,
                annotations=ctx.annotations_executed,
                annotation_verify=annotation_verify_turn,
                screen_diff=round(diff_val, 2), window_changed=(pre_window != window_title))

            h.transition(
                "THINKING",
                "检查标注对齐..." if annotation_verify_turn else f"思考 · 第{attempt + 1}步：{plan.intent[:20]}",
            )
            open_windows = await asyncio.to_thread(list_visible_windows, 15)
            loop_messages.append(build_feedback_observation(
                current_image,
                turn=attempt + 1,
                executed_log=tuple(executed_log),
                pre_window=pre_window,
                post_window=window_title,
                screen_diff=diff_val,
                open_windows=open_windows,
                feedback_note=feedback_note,
                image_size=coord_space,
                annotation_verify=annotation_verify_turn,
                max_turns=max_replans + 1,
            ))

        return ActionChunk(status="ask_user", intent="任务未能完成，请重试", actions=[])
