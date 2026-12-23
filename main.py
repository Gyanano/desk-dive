from dpi import enable_dpi

DPI = enable_dpi()  # must precede PySide6, qasync, cv2 and capture drivers

import argparse
import asyncio
from pathlib import Path
import signal
import sys
import traceback

import cv2
from PySide6.QtWidgets import QApplication
import qasync

from capture.screen_driver import ScreenDriver
from core.config_defaults import load_merged_config
from executor.os_driver import dimensions
from handler import Handler
from paths import app_root
from telemetry import close_log, configure_logging, log


def load_config(path):
    return load_merged_config(path)


async def run(args):
    log("startup", **DPI, primary=dimensions())
    config = await asyncio.to_thread(load_config, args.config)
    configure_logging(config)
    if args.mss:
        config["capture"]["backend"] = "mss"
    cv2.setNumThreads(6)
    screen = ScreenDriver(**config["capture"])
    early_live_dock = (
        not getattr(args, "task", None)
        and (args.input_mode or config.get("input_mode", "live")) == "live"
    )
    handler = Handler(config, screen, dock_mode=early_live_dock)
    if early_live_dock:
        from ui.dock import MicDock
        dock = MicDock(initial_state="LOADING")
        handler.dock = dock
        handler.overlay.dock_active = True
        dock.set_agent_state("LOADING", "正在启动...")
        dock.show()
    previous = signal.signal(signal.SIGINT, lambda *_: handler.on_event("quit", None, origin="sigint"))
    try:
        await handler.guard.start(handler.on_event)
        await screen.start()
        frame = screen.latest()
        if (frame.width, frame.height) != dimensions():
            raise RuntimeError("Capture and primary display resolutions differ")
        del frame
        from core.session import session
        return await session(handler, args)
    finally:
        signal.signal(signal.SIGINT, previous)
        if getattr(handler, "ink_canvas", None) is not None:
            ink = handler.ink_canvas
            handler.ink_canvas = None
            ink.shutdown()
        if handler.dock is not None:
            early_dock = handler.dock
            handler.dock = None
            handler.overlay.dock_active = False
            early_dock.close()
            early_dock.deleteLater()
        handler.overlay.status("")
        handler.overlay.close()
        try:
            await handler.guard.close()
        finally:
            await screen.close()
        log("shutdown", reason=handler.exit_reason or ("exception" if sys.exc_info()[0] else "completed"))


def main():
    parser = argparse.ArgumentParser(description="DeskDive desktop AI voice & vision assistant")
    parser.add_argument("--config", type=Path, default=app_root() / "config.yaml")
    parser.add_argument("--mss", action="store_true", help="Force the fallback mss capture backend")
    parser.add_argument("--input-mode", choices=["live", "text", "ptt", "vad"])
    parser.add_argument("--task", help="Run a single text instruction and exit")
    args = parser.parse_args()

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    from ui.icons import init_fluent_theme
    init_fluent_theme()
    try:
        return qasync.run(run(args))
    except KeyboardInterrupt:
        log("interrupted", source="sigint")
        return 130
    except Exception:
        log("fatal", traceback=traceback.format_exc())
        return 1
    finally:
        close_log()


if __name__ == "__main__":
    sys.exit(main())
