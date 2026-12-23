"""Check real Qt device transforms and click-through without moving the pointer."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

from PySide6.QtWidgets import QApplication
import qasync

from executor.os_driver import physical
from telemetry import close_log, log
from ui.overlay import Overlay


async def check() -> int:
    ov = Overlay()
    try:
        for xy in [(0, 0), (0, 1000), (1000, 0), (1000, 1000), (500, 500)]:
            target = physical(*xy)
            drawn = await ov.preview(target, 120)
            if drawn != target:
                raise RuntimeError(f"Expected {target}, got {drawn}")
        log("overlay_check", scale=ov.devicePixelRatioF(), points=5, passed=True)
        return 0
    finally:
        ov.close()
        ov.deleteLater()


if __name__ == "__main__":
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    try:
        sys.exit(qasync.run(check()))
    finally:
        close_log()
