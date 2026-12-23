"""Only stdlib imports allowed here. Call before importing Qt or capture code."""
import ctypes as ct
import sys


def enable_dpi() -> dict:
    if sys.platform != "win32":
        raise OSError("Windows desktop required")
    user = ct.windll.user32
    try:
        hr = ct.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        hr = None
    if hr != 0:
        user.SetProcessDPIAware()

    # The process API above selects per-monitor v1. Upgrade the GUI thread
    # to v2 where supported, including when a host already set process DPI.
    v2 = False
    try:
        set_context = user.SetThreadDpiAwarenessContext
        set_context.argtypes = [ct.c_void_p]
        set_context.restype = ct.c_void_p
        v2 = bool(set_context(-4))
    except AttributeError:
        pass
    if not user.IsProcessDPIAware():
        raise RuntimeError("DPI awareness unavailable")
    return {"process_hresult": hr, "thread_v2": v2}
