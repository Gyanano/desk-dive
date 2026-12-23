"""An asynchronous, cancellation-safe transaction for Unicode paste."""
import asyncio
import secrets
from contextlib import contextmanager

import pywintypes
import win32clipboard as clip
import win32con

from telemetry import log


class NonTextClipboardError(RuntimeError):
    """Raised when the clipboard contains non-text data (images, files, etc.)."""


@contextmanager
def _opened(hwnd):
    clip.OpenClipboard(hwnd)
    try:
        yield
    finally:
        clip.CloseClipboard()


def _replace(text, marker=None):
    clip.EmptyClipboard()
    if text is not None:
        clip.SetClipboardData(clip.RegisterClipboardFormat("ExcludeClipboardContentFromMonitorProcessing"),
                              b"\x01\x00\x00\x00")
        clip.SetClipboardText(text, win32con.CF_UNICODETEXT)
        if marker:
            clip.SetClipboardData(clip.RegisterClipboardFormat("DeskDive.PasteOwner"), marker)


def _put(hwnd, text):
    with _opened(hwnd):
        old = None
        if clip.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            old = clip.GetClipboardData(win32con.CF_UNICODETEXT)
        elif clip.CountClipboardFormats():
            raise NonTextClipboardError("Non-text clipboard cannot be restored as text")
        marker = secrets.token_bytes(16)
        try:
            _replace(text, marker)
        except Exception:
            _replace(old)
            raise
        return old, marker


def _restore(hwnd, backup):
    old, marker = backup
    with _opened(hwnd):
        owner = clip.RegisterClipboardFormat("DeskDive.PasteOwner")
        if not clip.IsClipboardFormatAvailable(owner) or clip.GetClipboardData(owner)[:16] != marker:
            return False  # someone else copied new data during the paste
        _replace(old)
        return True


async def _retry(operation, *args):
    for attempt in range(10):
        try:
            return await asyncio.to_thread(operation, *args)
        except pywintypes.error as exc:
            if exc.winerror != 5 or attempt == 9:
                raise
            await asyncio.sleep(0.01)


async def paste(hwnd, text, ctrl_v):
    # A thread that has begun modifying the clipboard cannot be cancelled.
    # Keep its result and restore even if the task is stopped during OpenClipboard.
    write = asyncio.create_task(_retry(_put, hwnd, text))
    try:
        await asyncio.shield(write)
        await ctrl_v()
        await asyncio.sleep(0.120)
    finally:
        async def cleanup():
            backup = await write
            restored = await _retry(_restore, hwnd, backup)
            log("clipboard", restored=restored, newer_copy=not restored)

        restore = asyncio.create_task(cleanup())
        try:
            await asyncio.shield(restore)
        except asyncio.CancelledError:
            await restore
            raise
