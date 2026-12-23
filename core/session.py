import asyncio
from contextlib import AsyncExitStack
import subprocess
import time

from PySide6.QtWidgets import QWidget

from capture.asr_driver import SenseVoiceASR
from core.memory import ConversationMemory
from core.safety_policy import SafetyPolicy
from core.state_machine import StateMachine
from core.voice import VoiceInput
from inference.cloud_client import CloudBrainClient
from inference.speech_gate import SpeechGate
from telemetry import configure_logging, export_diagnostics, log
from ui.dock import MicDock
from ui.ink_canvas import InkCanvas
from ui.prompt import read_instruction
from ui.settings import SettingsDialog
from ui.tray import TrayController


async def _handle_live_clip(handler, clip, *, asr, gate, machine, voice, memory, task_holder):
    """Run SenseVoice -> SpeechGate -> barge-in / ignore / cancel / confirm / mute."""
    if handler.quit or handler.dialog:
        return
    if asr.available:
        try:
            transcript, _ = await asr.transcribe(clip)
        except Exception as exc:
            log("live_asr_error", error=type(exc).__name__)
            return
    else:
        transcript = ""

    if not transcript.strip():
        return
    dock = getattr(handler, "dock", None)
    if dock and hasattr(dock, "set_transcript"):
        dock.set_transcript(transcript)
    decision = await gate.classify(
        transcript,
        state=handler.state,
        context=memory.format_context(limit=2),
        last_outcome=memory.last_outcome,
    )
    if decision == "ignore":
        if dock and not handler.action:
            dock.set_agent_state(handler.state)
        log("live_speech_ignored", chars=len(transcript), state=handler.state)
        return
    if decision == "mute":
        prev = task_holder.get("run")
        if prev and not prev.done():
            handler.on_event("esc", time.perf_counter(), origin="voice_exit")
            await asyncio.gather(prev, return_exceptions=True)
        voice.set_listening(False)
        handler.overlay.notice("已退出语音监听，画面监控已暂停（点输入框或按 F8 输入）")
        return
    if decision == "cancel":
        if handler.action and not handler.action.done():
            handler.on_event("esc", time.perf_counter(), origin="voice_cancel")
            handler.overlay.notice("已停止当前操作，继续监听中")
        return
    if decision == "confirm":
        if handler.state == "PAUSED":
            handler.confirmation.set()
        return

    # decision == "direct": interrupt any running task (barge-in!) and execute.
    prev_task = task_holder.get("run")
    if prev_task and not prev_task.done():
        log("live_barge_in", state=handler.state)
        handler.on_event("esc", time.perf_counter(), origin="barge_in")
        await asyncio.gather(prev_task, return_exceptions=True)

    async def execute_turn():
        outcome = await machine.run(transcript, voice_stopped=clip.stopped)
        if outcome == "error" and not handler.quit:
            handler.overlay.notice(machine.error_notice)

    task_holder["run"] = asyncio.create_task(execute_turn(), name="live-turn")


async def session(handler, args):
    asr_cfg = handler.config.get("asr") or {}
    brain_cfg = dict(handler.config.get("brain") or {})

    asr = SenseVoiceASR(
        asr_cfg.get("model_dir"),
        threads=asr_cfg.get("threads", 4),
        language=asr_cfg.get("language", "auto"),
        enabled=asr_cfg.get("enabled", True),
    )
    memory = ConversationMemory()

    async with AsyncExitStack() as stack:
        cloud = await stack.enter_async_context(CloudBrainClient(brain_cfg))
        if cloud.configured:
            log("cloud_brain_ready", model=brain_cfg.get("model"),
                thinking=brain_cfg.get("thinking", "disabled"))
        else:
            log("cloud_brain_unconfigured", env=brain_cfg.get("api_key_env", "DEEPSEEK_API_KEY"))

        gate = SpeechGate(cloud_client=cloud)
        machine = StateMachine(handler, cloud, asr=asr, memory=memory)

        if args.task:
            if asr.available:
                await asr.warmup()
            return 0 if await machine.run(args.task) == "done" else 1

        mode = args.input_mode or handler.config.get("input_mode", "live")
        use_asr = mode != "text" and asr.available
        if use_asr:
            handler.transition("LOADING", f"加载语音模型...  ·  {handler.keys['quit']} 退出")
            await asr.warmup()
        if not handler.quit and handler.state == "LOADING":
            handler.idle()
        if mode != "text" and not use_asr:
            log("audio_fallback", mode="text", reason="asr_unavailable")
            handler.overlay.notice("未找到本地 SenseVoice 语音模型，已切换文字输入")
            mode = "text"

        live_queue = asyncio.Queue(maxsize=4)
        task_holder = {"run": None}

        def enqueue_live(clip):
            try:
                live_queue.put_nowait(clip)
            except asyncio.QueueFull:
                try:
                    live_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                live_queue.put_nowait(clip)

        dock = None
        tray = None
        ink_canvas = None
        settings_holder = {"dlg": None}

        def sync_draw_ui(drawing: bool, has_ink: bool):
            if dock is not None and hasattr(dock, "set_draw_state"):
                dock.set_draw_state(drawing, has_ink)

        def toggle_draw():
            if ink_canvas is not None:
                ink_canvas.toggle_drawing()

        def clear_all_annotations():
            if ink_canvas is not None:
                ink_canvas.clear()
                ink_canvas.set_drawing(False)
            if hasattr(handler.overlay, "clear_annotations"):
                handler.overlay.clear_annotations()

        if isinstance(getattr(handler, "overlay", None), QWidget):
            ink_canvas = InkCanvas(on_state_change=sync_draw_ui)
            handler.ink_canvas = ink_canvas

        def apply_settings(updated_cfg):
            handler.config = updated_cfg
            new_policy = SafetyPolicy.from_config(updated_cfg)
            handler.safety = new_policy
            handler.os.policy = new_policy
            machine.safety = new_policy
            cloud.update_config(updated_cfg.get("brain") or {})
            configure_logging(updated_cfg)
            log("settings_saved", input_mode=updated_cfg.get("input_mode"),
                cloud_configured=cloud.configured,
                logging_enabled=bool((updated_cfg.get("logging") or {}).get("enabled", True)))
            handler.overlay.notice("设置已保存并生效")

        def export_logs():
            try:
                zip_path = export_diagnostics(config=handler.config)
                handler.overlay.notice("已导出脱敏日志，可用于反馈 Issue")
                subprocess.Popen(["explorer.exe", f"/select,{zip_path}"])
            except Exception as exc:
                log("step_error", error=type(exc).__name__)
                handler.overlay.notice("日志导出失败，请检查目录权限")

        def open_settings():
            if settings_holder["dlg"] is not None:
                settings_holder["dlg"].raise_()
                settings_holder["dlg"].activateWindow()
                return
            dlg = SettingsDialog(
                handler.config,
                config_path=getattr(args, "config", None),
                on_saved=apply_settings,
            )
            settings_holder["dlg"] = dlg
            dlg.finished.connect(lambda *_: settings_holder.__setitem__("dlg", None))
            dlg.show()
            dlg.raise_()
            dlg.activateWindow()

        def on_live_state_change(active):
            if dock:
                dock.set_mic(active)
            if tray:
                tray.set_listening(active)
            if mode == "live":
                if not active and not handler.action:
                    handler.screen.pause()
                elif active:
                    handler.screen.resume_nowait()

        partial_state = {"busy": False}

        def on_partial_pcm(pcm_bytes):
            if partial_state["busy"] or not asr.available or not dock or handler.quit:
                return
            partial_state["busy"] = True

            async def _run_partial():
                try:
                    text = await asr.transcribe_pcm_bytes(pcm_bytes)
                    if text and dock and handler.state == "LISTENING" and not handler.action:
                        dock.set_transcript(text, partial=True)
                except Exception:
                    pass
                finally:
                    partial_state["busy"] = False

            asyncio.create_task(_run_partial(), name="partial-asr")

        voice = VoiceInput(
            handler, mode,
            on_live_clip=enqueue_live if mode == "live" else None,
            on_state_change=on_live_state_change,
            on_level=(lambda lvl: dock.set_audio_level(lvl) if dock else None),
            on_partial_pcm=on_partial_pcm if mode == "live" else None,
        )
        if mode == "live":
            dock_callbacks = dict(
                on_toggle_mic=voice.toggle_listening,
                on_cancel=lambda: handler.on_event("esc", time.perf_counter(), origin="dock_stop"),
                on_open_prompt=lambda: handler.on_event("run", time.perf_counter(), origin="dock_prompt"),
                on_confirm=lambda: handler.on_event("confirm", time.perf_counter(), origin="dock_confirm"),
                on_toggle_draw=toggle_draw if ink_canvas is not None else None,
                on_clear_annotations=clear_all_annotations if ink_canvas is not None else None,
                on_caption_change=lambda h: setattr(handler.overlay, "caption_offset", max(0, int(h))),
                on_open_settings=open_settings,
                on_quit=lambda: handler.on_event("quit", None, origin="dock_quit"),
            )
            if handler.dock is not None:
                dock = handler.dock
                dock.bind_callbacks(**dock_callbacks)
            else:
                dock = MicDock(**dock_callbacks)
                handler.dock = dock
                dock.show()
            handler.overlay.dock_active = True
            dock.set_agent_state(handler.state)
        if isinstance(getattr(handler, "overlay", None), QWidget):
            tray = TrayController(
                on_toggle_mic=voice.toggle_listening if mode == "live" else None,
                on_open_prompt=lambda: handler.on_event("run", time.perf_counter(), origin="tray_prompt"),
                on_toggle_draw=toggle_draw if ink_canvas is not None else None,
                on_clear_annotations=clear_all_annotations if ink_canvas is not None else None,
                on_open_settings=open_settings,
                on_export_logs=export_logs,
                on_quit=lambda: handler.on_event("quit", None, origin="tray_quit"),
            )
        if not cloud.configured:
            handler.overlay.notice("未配置 API Key，右键灵动岛或托盘 → 偏好设置填写")

        async def live_consumer():
            while not handler.quit:
                clip = await live_queue.get()
                if clip is None:
                    break
                await _handle_live_clip(
                    handler, clip, asr=asr, gate=gate, machine=machine,
                    voice=voice, memory=memory, task_holder=task_holder,
                )

        consumer_task = None
        try:
            await voice.open()
            if handler.quit:
                return int(handler.fault)
            if mode == "live":
                consumer_task = asyncio.create_task(live_consumer(), name="live-consumer")
            log("command_ready", run=handler.keys["run"], quit=handler.keys["quit"],
                mode=mode, asr=use_asr, cloud=cloud.configured)
            while await handler.wait_run():
                clip = voice.take()
                try:
                    if mode == "live" and not clip:
                        voice.suspend(force=True)
                    task = clip or await read_instruction(handler)
                    if task and not handler.quit:
                        prev = task_holder.get("run")
                        if prev and not prev.done():
                            handler.on_event("esc", time.perf_counter(), origin="text_barge_in")
                            await asyncio.gather(prev, return_exceptions=True)
                        if getattr(handler.screen, "paused", False) is True:
                            await handler.screen.resume()
                        outcome = await machine.run(task, after=0.0 if clip else time.perf_counter())
                        if outcome == "error":
                            handler.overlay.notice(machine.error_notice)
                finally:
                    task = clip = None
                    if mode == "live" and not voice.live_active and not handler.quit:
                        handler.screen.pause()
                    voice.resume()
        finally:
            if consumer_task:
                consumer_task.cancel()
                await asyncio.gather(consumer_task, return_exceptions=True)
            prev = task_holder.get("run")
            if prev and not prev.done():
                prev.cancel()
                await asyncio.gather(prev, return_exceptions=True)
            if settings_holder["dlg"] is not None:
                settings_holder["dlg"].close()
                settings_holder["dlg"].deleteLater()
                settings_holder["dlg"] = None
            if tray:
                tray.close()
            if ink_canvas is not None:
                handler.ink_canvas = None
                ink_canvas.shutdown()
                ink_canvas = None
            if dock:
                handler.dock = None
                handler.overlay.dock_active = False
                dock.close()
                dock.deleteLater()
            await gate.close()
            await voice.close()
            asr.close()
    return 1 if handler.fault else 0
