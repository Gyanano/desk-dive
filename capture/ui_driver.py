"""Ignored top-level HUD window registry (excluded from window enumeration and close targets)."""

_IGNORED_HWNDS: set[int] = set()


def register_ignored_hwnd(hwnd: int) -> None:
    if hwnd:
        _IGNORED_HWNDS.add(int(hwnd))


def unregister_ignored_hwnd(hwnd: int) -> None:
    _IGNORED_HWNDS.discard(int(hwnd))
