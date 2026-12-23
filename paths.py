"""Centralized path resolution for source mode and PyInstaller frozen builds."""
from pathlib import Path
import sys


def app_root() -> Path:
    """Directory holding user-editable config.yaml, .env, and .runtime/."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_root() -> Path:
    """Directory holding bundled read-only assets and native DLLs."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass).resolve()
    return app_root()
