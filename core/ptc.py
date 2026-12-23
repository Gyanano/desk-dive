"""Safe, interruptible AST-sandboxed Programmatic Tool Calling (PTC) executor."""
import ast
import asyncio
import operator
import time

import pywintypes
import win32clipboard
import win32con
import win32gui

from capture.screen_driver import frame_diff
from core.safety_policy import SafetyPolicy
from core.types import ANCHOR_POINTS, Click, Drag, Hotkey, Move, OpenApp, Scroll, TypeText
from executor.os_driver import (
    AppNotFoundError, _normalize_safe_url, close_window_safe, dimensions,
    focus_window_safe, minimize_window_safe,
)
from telemetry import elapsed_ms, log

_ALLOWED_METHODS = {
    "strip", "lstrip", "rstrip", "lower", "upper", "replace",
    "split", "startswith", "endswith", "find", "count", "join",
    "get", "keys", "values", "items",
    "append", "extend",
}
_SAFE_BUILTINS = {
    "len": len,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
    "range": range,
    "enumerate": enumerate,
}
_ALLOWED_NODES = (
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign,
    ast.If, ast.For, ast.While, ast.Break, ast.Continue, ast.Pass,
    ast.Call, ast.Name, ast.Constant, ast.List, ast.Tuple, ast.Dict,
    ast.Subscript, ast.Slice, ast.UnaryOp, ast.BinOp, ast.BoolOp,
    ast.Compare, ast.IfExp, ast.JoinedStr, ast.FormattedValue,
    ast.Attribute, ast.keyword, ast.Load, ast.Store,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
    ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
    ast.Is, ast.IsNot,
)
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_UNARY_OPS = {
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
    ast.Not: operator.not_,
}
_CMP_OPS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}

_PRIMITIVE_NAMES = {
    "click", "double_click", "right_click", "move", "move_anchor", "drag",
    "type_text", "type_into", "hotkey", "scroll", "open_app", "open_url",
    "close_window", "focus_window", "minimize_window",
    "wait", "wait_window", "wait_screen_change", "wait_stable",
    "get_clipboard", "set_clipboard",
    "annotate_box", "annotate_circle", "annotate_arrow",
    "annotate_label", "annotate_spotlight", "clear_annotations",
    "reply", "need_screen",
}
_OS_ACTION_NAMES = frozenset({
    "click", "double_click", "right_click", "move", "move_anchor", "drag",
    "type_text", "type_into", "hotkey", "scroll", "open_app", "open_url",
    "close_window", "focus_window", "minimize_window", "set_clipboard",
})


def script_has_os_actions(script: str) -> bool:
    """Return True if a validated PTC script invokes any OS/desktop mutation primitive."""
    if not script or not script.strip():
        return False
    try:
        tree = ast.parse(script, mode="exec")
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _OS_ACTION_NAMES:
                return True
    return False


class PTCValidationError(ValueError):
    """Raised when a generated PTC script fails AST safety validation."""


class NeedReplanError(Exception):
    """Raised when a PTC script requests a fresh screen observation from the model."""

    def __init__(self, reason=""):
        super().__init__(reason)
        self.reason = reason or "脚本请求刷新画面"


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


def validate_script(script: str):
    """Parse and strictly validate a PTC script AST before executing any statement."""
    if not script or not script.strip():
        raise PTCValidationError("Empty PTC script")
    if len(script) > 4000:
        raise PTCValidationError("PTC script too long")
    try:
        tree = ast.parse(script, mode="exec")
    except SyntaxError as exc:
        raise PTCValidationError(f"Syntax error: {exc.msg}") from exc

    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise PTCValidationError(f"Forbidden syntax: {type(node).__name__}")
        if isinstance(node, ast.Name) and node.id.startswith("_"):
            raise PTCValidationError(f"Forbidden identifier: {node.id}")
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr not in _ALLOWED_METHODS:
                raise PTCValidationError(f"Forbidden attribute: {node.attr}")
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id not in _PRIMITIVE_NAMES and node.func.id not in _SAFE_BUILTINS:
                    raise PTCValidationError(f"Unknown or forbidden call: {node.func.id}")
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr not in _ALLOWED_METHODS:
                    raise PTCValidationError(f"Forbidden method call: {node.func.attr}")
            else:
                raise PTCValidationError("Dynamic call target forbidden")
    return tree


def _clipboard_get_text() -> str:
    for attempt in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                if not win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    return ""
                return str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or "")
            finally:
                win32clipboard.CloseClipboard()
        except pywintypes.error as exc:
            if exc.winerror != 5 or attempt == 4:
                raise
            time.sleep(0.01)
    return ""


def _clipboard_set_text(text) -> bool:
    for attempt in range(5):
        try:
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, str(text))
                return True
            finally:
                win32clipboard.CloseClipboard()
        except pywintypes.error as exc:
            if exc.winerror != 5 or attempt == 4:
                raise
            time.sleep(0.01)
    return False


def _list_window_titles() -> list[str]:
    titles = []

    def cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            if title and title.strip():
                titles.append(title)
        return True

    win32gui.EnumWindows(cb, None)
    return titles


class PTCContext:
    def __init__(self, handler, preview, size, *,
                 confirm_fn=None, reserved_keys=None, utterance="",
                 opened_targets=None, action_log=None, policy=None,
                 coord_space: tuple[int, int] = (1000, 1000)):
        self.h = handler
        self.preview = preview
        self.size = size
        cw, ch = coord_space if (coord_space and len(coord_space) == 2 and min(coord_space) > 0) else (1000, 1000)
        self.coord_space = (int(cw), int(ch))
        self.confirm_fn = confirm_fn
        self.reserved_keys = {k.lower() for k in (reserved_keys or handler.keys.values())} | {"esc"}
        self.utterance = utterance or ""
        self.opened_targets = opened_targets if opened_targets is not None else set()
        self.action_log = action_log if action_log is not None else []
        self.policy = policy or SafetyPolicy.from_config(getattr(handler, "config", None))
        self.reply_text = ""
        self.actions_executed = 0
        self.os_actions_executed = 0
        self.wait_actions_executed = 0
        self.navigated_url = False
        self.annotations_executed = 0
        self.visual_annotations_drawn = 0

    def _to_norm_xy(self, x, y) -> tuple[int, int]:
        cw, ch = self.coord_space
        nx = int(round(float(x) / cw * 1000.0))
        ny = int(round(float(y) / ch * 1000.0))
        return min(1000, max(0, nx)), min(1000, max(0, ny))

    def _to_norm_radius(self, radius) -> float:
        cw, ch = self.coord_space
        base = float(min(cw, ch))
        return max(10.0, min(250.0, float(radius) / base * 1000.0))

    def _release_ink_capture(self):
        """Ensure AI desktop actions pass straight through any active user ink layer."""
        ink = getattr(self.h, "ink_canvas", None)
        if ink is not None and getattr(ink, "is_drawing", False):
            ink.set_drawing(False)

    def _guard_step(self):
        if self.h.screen:
            self.h.screen.check()
        if dimensions() != self.size:
            raise RuntimeError("Display changed during PTC execution")

    def _foreground_title(self) -> str:
        try:
            fg = win32gui.GetForegroundWindow()
            return win32gui.GetWindowText(fg) if fg else ""
        except Exception:
            return ""

    async def _maybe_confirm(self, label, *, force=False):
        if not force and not self.policy.check_label(
            label, window_title=self._foreground_title(), context=self.utterance
        ):
            return
        if self.confirm_fn is not None:
            await self.confirm_fn(label)
            return
        raise RuntimeError(f"Confirmation required: {label}")

    async def _resolve_point(self, target):
        if isinstance(target, (tuple, list)) and len(target) == 2:
            nx, ny = self._to_norm_xy(target[0], target[1])
            return nx, ny, ""
        raise NeedReplanError("请使用像素坐标 (x, y)")

    async def click(self, target, button="left", clicks=1):
        self._guard_step()
        self._release_ink_capture()
        nx, ny, label = await self._resolve_point(target)
        await self._maybe_confirm(label)
        if button == "right":
            kind = "right_click"
        elif clicks == 2:
            kind = "double_click"
        else:
            kind = "click"
        action = Click(type=kind, x=nx, y=ny, button="right" if button == "right" else "left",
                       clicks=2 if clicks == 2 else 1)
        await self.h.os.perform(action, self.size, self.preview)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"{kind}(({nx},{ny}))")
        return True

    async def double_click(self, target):
        return await self.click(target, button="left", clicks=2)

    async def right_click(self, target):
        return await self.click(target, button="right", clicks=1)

    async def move(self, target):
        self._guard_step()
        self._release_ink_capture()
        nx, ny, _ = await self._resolve_point(target)
        await self.h.os.perform(Move(type="move", x=nx, y=ny), self.size, self.preview)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"move(({nx},{ny}))")
        return True

    async def drag(self, x1, y1, x2, y2):
        self._guard_step()
        self._release_ink_capture()
        p1 = self._to_norm_xy(x1, y1)
        p2 = self._to_norm_xy(x2, y2)
        await self.h.os.perform(Drag(type="drag", x1=p1[0], y1=p1[1], x2=p2[0], y2=p2[1]),
                                self.size, self.preview)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"drag({p1[0]},{p1[1]}->{p2[0]},{p2[1]})")
        return True

    async def move_anchor(self, anchor):
        self._guard_step()
        self._release_ink_capture()
        if anchor not in ANCHOR_POINTS:
            raise ValueError(f"Unknown anchor: {anchor}")
        ax, ay = ANCHOR_POINTS[anchor]
        await self.h.os.perform(Move(type="move", x=ax, y=ay), self.size, self.preview)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"move_anchor({anchor!r})")
        return True

    async def type_text(self, text, enter=False):
        self._guard_step()
        self._release_ink_capture()
        s = str(text)
        if enter and self.policy.check_type_enter(
            s, window_title=self._foreground_title(), context=self.utterance
        ):
            await self._maybe_confirm(f"输入并回车：{s[:18]}", force=True)
        action = TypeText(type="type", text=s, enter=bool(enter))
        await self.h.os.perform(action, self.size, self.preview)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"type_text({s[:20]!r}, enter={bool(enter)})")
        return True

    async def type_into(self, target, text, enter=False, clear=False):
        await self.click(target)
        # Allow Electron / WebView2 DOM inputs to finish acquiring keyboard focus.
        await asyncio.sleep(0.08)
        if clear:
            await self.hotkey("ctrl", "a")
            await asyncio.sleep(0.03)
        return await self.type_text(text, enter=enter)

    async def hotkey(self, *keys):
        self._guard_step()
        self._release_ink_capture()
        norm = [str(k).lower() for k in keys]
        if set(norm) & self.reserved_keys:
            raise ValueError("Reserved hotkey")
        if self.policy.check_hotkey(
            norm, window_title=self._foreground_title(), context=self.utterance
        ):
            await self._maybe_confirm(f"快捷键 {'+'.join(norm)}", force=True)
        action = Hotkey(type="hotkey", keys=norm)
        await self.h.os.perform(action, self.size, self.preview)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"hotkey({', '.join(repr(k) for k in norm)})")
        return True

    async def scroll(self, delta, target=None):
        self._guard_step()
        self._release_ink_capture()
        if target is None:
            nx, ny = 500, 500
        else:
            nx, ny, _ = await self._resolve_point(target)
        val = max(-1200, min(1200, int(delta)))
        action = Scroll(type="scroll", x=nx, y=ny, delta=val)
        await self.h.os.perform(action, self.size, self.preview)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"scroll({val})")
        return True

    async def open_url(self, url):
        normalized = _normalize_safe_url(str(url or ""))
        if normalized is None:
            raise NeedReplanError("无效或不安全的网址，请使用合法的 http/https 地址")
        self.navigated_url = True
        return await self.open_app(normalized)

    async def open_app(self, name_or_url):
        self._guard_step()
        target = str(name_or_url)
        normalized_url = _normalize_safe_url(target)
        if normalized_url is not None:
            self.navigated_url = True
            target = normalized_url
        norm = target.strip().casefold()
        if norm in self.opened_targets:
            log("ptc_skip_duplicate_open", kind="url" if normalized_url is not None else "app")
            self.action_log.append("open_url/app [skipped: already opened]")
            return False
        action = OpenApp(type="open_app", target=target)
        try:
            await self.h.os.perform(action, self.size, self.preview)
        except AppNotFoundError as exc:
            raise NeedReplanError(f"{exc}，可尝试点击桌面或任务栏图标") from exc
        self.opened_targets.add(norm)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"open_app({target!r})")
        return True

    async def close_window(self, target=""):
        self._guard_step()
        name = str(target or "")
        try:
            title = await asyncio.to_thread(close_window_safe, name)
        except AppNotFoundError as exc:
            raise NeedReplanError(f"{exc}，可检查当前已打开窗口列表或屏幕托盘") from exc
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"close_window({name or title!r})")
        return title

    async def focus_window(self, target):
        self._guard_step()
        name = str(target or "")
        try:
            title = await asyncio.to_thread(focus_window_safe, name)
        except AppNotFoundError as exc:
            raise NeedReplanError(f"{exc}，可尝试 open_app 重新打开") from exc
        await asyncio.sleep(0.12)
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"focus_window({name or title!r})")
        return title

    async def minimize_window(self, target=""):
        self._guard_step()
        name = str(target or "")
        try:
            title = await asyncio.to_thread(minimize_window_safe, name)
        except AppNotFoundError as exc:
            raise NeedReplanError(f"{exc}") from exc
        self.actions_executed += 1
        self.os_actions_executed += 1
        self.action_log.append(f"minimize_window({name or title!r})")
        return title

    async def wait(self, ms):
        clamped = max(1, min(5000, int(ms)))
        await asyncio.sleep(clamped / 1000.0)
        self.wait_actions_executed += 1
        self.action_log.append(f"wait({clamped})")
        return True

    async def wait_window(self, title_substr, timeout_s=5.0):
        self.wait_actions_executed += 1
        needle = str(title_substr).casefold()
        deadline = time.perf_counter() + min(15.0, max(0.2, float(timeout_s)))
        while time.perf_counter() < deadline:
            titles = await asyncio.to_thread(_list_window_titles)
            if any(needle in t.casefold() for t in titles):
                self.action_log.append(f"wait_window({str(title_substr)!r}) -> True")
                return True
            await asyncio.sleep(0.08)
        self.action_log.append(f"wait_window({str(title_substr)!r}) -> False")
        return False

    async def wait_screen_change(self, timeout_s=4.0, threshold=3.0):
        self.wait_actions_executed += 1
        base = self.h.screen.latest()
        deadline = time.perf_counter() + min(15.0, max(0.2, float(timeout_s)))
        while time.perf_counter() < deadline:
            await asyncio.sleep(0.08)
            cur = self.h.screen.latest()
            if cur is not base and frame_diff(base.pixels, cur.pixels) >= threshold:
                return True
        return False

    async def wait_stable(self, stable_ms=400, timeout_s=4.0, threshold=1.5):
        self.wait_actions_executed += 1
        deadline = time.perf_counter() + min(15.0, max(0.2, float(timeout_s)))
        prev = self.h.screen.latest()
        stable_since = time.perf_counter()
        while time.perf_counter() < deadline:
            await asyncio.sleep(0.08)
            cur = self.h.screen.latest()
            if frame_diff(prev.pixels, cur.pixels) >= threshold:
                prev = cur
                stable_since = time.perf_counter()
            elif (time.perf_counter() - stable_since) * 1000 >= stable_ms:
                return True
        return False

    async def get_clipboard(self):
        self.wait_actions_executed += 1
        return await asyncio.to_thread(_clipboard_get_text)

    async def set_clipboard(self, text):
        self.os_actions_executed += 1
        return await asyncio.to_thread(_clipboard_set_text, str(text))

    async def annotate_box(self, x1, y1, x2, y2, label="", color="white", ttl_ms=10000):
        nx1, ny1 = self._to_norm_xy(x1, y1)
        nx2, ny2 = self._to_norm_xy(x2, y2)
        ov = self.h.overlay
        if hasattr(ov, "annotate_box"):
            ov.annotate_box(nx1, ny1, nx2, ny2, label=str(label), color=str(color), ttl_ms=ttl_ms)
        self.annotations_executed += 1
        self.visual_annotations_drawn += 1
        self.action_log.append(f"annotate_box({label[:16]!r}, ({x1},{y1},{x2},{y2}))")
        return True

    async def annotate_circle(self, x, y, radius=36, label="", color="white", ttl_ms=10000):
        nx, ny = self._to_norm_xy(x, y)
        nr = self._to_norm_radius(radius)
        ov = self.h.overlay
        if hasattr(ov, "annotate_circle"):
            ov.annotate_circle(nx, ny, radius=nr, label=str(label), color=str(color), ttl_ms=ttl_ms)
        self.annotations_executed += 1
        self.visual_annotations_drawn += 1
        self.action_log.append(f"annotate_circle({label[:16]!r}, ({x},{y}), r={radius})")
        return True

    async def annotate_arrow(self, x1, y1, x2, y2, label="", color="white", ttl_ms=10000):
        nx1, ny1 = self._to_norm_xy(x1, y1)
        nx2, ny2 = self._to_norm_xy(x2, y2)
        ov = self.h.overlay
        if hasattr(ov, "annotate_arrow"):
            ov.annotate_arrow(nx1, ny1, nx2, ny2, label=str(label), color=str(color), ttl_ms=ttl_ms)
        self.annotations_executed += 1
        self.visual_annotations_drawn += 1
        self.action_log.append(f"annotate_arrow({label[:16]!r}, ({x1},{y1}->{x2},{y2}))")
        return True

    async def annotate_label(self, x, y, text, color="white", step=None, ttl_ms=10000):
        nx, ny = self._to_norm_xy(x, y)
        ov = self.h.overlay
        if hasattr(ov, "annotate_label"):
            ov.annotate_label(nx, ny, str(text), color=str(color), step=step, ttl_ms=ttl_ms)
        self.annotations_executed += 1
        self.visual_annotations_drawn += 1
        self.action_log.append(f"annotate_label({str(text)[:16]!r}, ({x},{y}))")
        return True

    async def annotate_spotlight(self, x1, y1, x2, y2, label="", color="white", ttl_ms=10000):
        nx1, ny1 = self._to_norm_xy(x1, y1)
        nx2, ny2 = self._to_norm_xy(x2, y2)
        ov = self.h.overlay
        if hasattr(ov, "annotate_spotlight"):
            ov.annotate_spotlight(nx1, ny1, nx2, ny2, label=str(label), color=str(color), ttl_ms=ttl_ms)
        self.annotations_executed += 1
        self.visual_annotations_drawn += 1
        self.action_log.append(f"annotate_spotlight({label[:16]!r}, ({x1},{y1},{x2},{y2}))")
        return True

    async def clear_annotations(self):
        ov = self.h.overlay
        if hasattr(ov, "clear_annotations"):
            ov.clear_annotations()
        self.annotations_executed += 1
        self.action_log.append("clear_annotations()")
        return True

    async def reply(self, message):
        self.reply_text = str(message)[:500]
        if hasattr(self.h.overlay, "reply"):
            self.h.overlay.reply(self.reply_text)
        self.action_log.append(f"reply({self.reply_text[:20]!r})")
        return self.reply_text

    async def need_screen(self, reason=""):
        raise NeedReplanError(str(reason))

    def primitives(self):
        return {name: getattr(self, name) for name in _PRIMITIVE_NAMES}


class PTCExecutor:
    def __init__(self, *, max_ops=100, max_loop_iters=20, max_duration_s=25.0):
        self.max_ops = max_ops
        self.max_loop_iters = max_loop_iters
        self.max_duration_s = max_duration_s

    async def run(self, script, ctx):
        tree = validate_script(script)
        env = {}
        primitives = ctx.primitives()
        ops = 0
        start = time.perf_counter()

        def tick():
            nonlocal ops
            ops += 1
            if ops > self.max_ops:
                raise RuntimeError("PTC operation limit exceeded")
            if time.perf_counter() - start > self.max_duration_s:
                raise RuntimeError("PTC duration limit exceeded")

        async def eval_expr(node):
            tick()
            if isinstance(node, ast.Constant):
                return node.value
            if isinstance(node, ast.Name):
                if node.id in env:
                    return env[node.id]
                if node.id in _SAFE_BUILTINS:
                    return _SAFE_BUILTINS[node.id]
                raise PTCValidationError(f"Undefined name: {node.id}")
            if isinstance(node, ast.List):
                return [await eval_expr(e) for e in node.elts]
            if isinstance(node, ast.Tuple):
                return tuple([await eval_expr(e) for e in node.elts])
            if isinstance(node, ast.Dict):
                return {await eval_expr(k): await eval_expr(v) for k, v in zip(node.keys, node.values)}
            if isinstance(node, ast.Subscript):
                obj = await eval_expr(node.value)
                if isinstance(node.slice, ast.Slice):
                    lo = await eval_expr(node.slice.lower) if node.slice.lower else None
                    hi = await eval_expr(node.slice.upper) if node.slice.upper else None
                    step = await eval_expr(node.slice.step) if node.slice.step else None
                    return obj[lo:hi:step]
                return obj[await eval_expr(node.slice)]
            if isinstance(node, ast.JoinedStr):
                parts = []
                for v in node.values:
                    parts.append(str(await eval_expr(v)))
                return "".join(parts)
            if isinstance(node, ast.FormattedValue):
                return await eval_expr(node.value)
            if isinstance(node, ast.UnaryOp):
                return _UNARY_OPS[type(node.op)](await eval_expr(node.operand))
            if isinstance(node, ast.BinOp):
                return _BIN_OPS[type(node.op)](await eval_expr(node.left), await eval_expr(node.right))
            if isinstance(node, ast.BoolOp):
                if isinstance(node.op, ast.And):
                    val = True
                    for v in node.values:
                        val = await eval_expr(v)
                        if not val:
                            return val
                    return val
                val = False
                for v in node.values:
                    val = await eval_expr(v)
                    if val:
                        return val
                return val
            if isinstance(node, ast.Compare):
                left = await eval_expr(node.left)
                for op, comp in zip(node.ops, node.comparators):
                    right = await eval_expr(comp)
                    if not _CMP_OPS[type(op)](left, right):
                        return False
                    left = right
                return True
            if isinstance(node, ast.IfExp):
                return await eval_expr(node.body if await eval_expr(node.test) else node.orelse)
            if isinstance(node, ast.Call):
                args = [await eval_expr(a) for a in node.args]
                kwargs = {kw.arg: await eval_expr(kw.value) for kw in node.keywords}
                if isinstance(node.func, ast.Name):
                    fn_name = node.func.id
                    if fn_name in primitives:
                        return await primitives[fn_name](*args, **kwargs)
                    if fn_name in _SAFE_BUILTINS:
                        return _SAFE_BUILTINS[fn_name](*args, **kwargs)
                    raise PTCValidationError(f"Forbidden call: {fn_name}")
                if isinstance(node.func, ast.Attribute):
                    obj = await eval_expr(node.func.value)
                    method = getattr(obj, node.func.attr)
                    return method(*args, **kwargs)
                raise PTCValidationError("Unsupported call target")
            raise PTCValidationError(f"Unsupported expression: {type(node).__name__}")

        def assign_target(target, value):
            if isinstance(target, ast.Name):
                env[target.id] = value
            elif isinstance(target, (ast.Tuple, ast.List)):
                items = list(value)
                if len(items) != len(target.elts):
                    raise ValueError("Unpack length mismatch")
                for sub, item in zip(target.elts, items):
                    assign_target(sub, item)
            elif isinstance(target, ast.Subscript):
                raise PTCValidationError("Subscript assignment not supported")
            else:
                raise PTCValidationError(f"Unsupported target: {type(target).__name__}")

        async def exec_stmt(stmt):
            tick()
            if isinstance(stmt, ast.Expr):
                await eval_expr(stmt.value)
            elif isinstance(stmt, ast.Assign):
                value = await eval_expr(stmt.value)
                for t in stmt.targets:
                    assign_target(t, value)
            elif isinstance(stmt, ast.AugAssign):
                cur = await eval_expr(stmt.target)
                rhs = await eval_expr(stmt.value)
                assign_target(stmt.target, _BIN_OPS[type(stmt.op)](cur, rhs))
            elif isinstance(stmt, ast.If):
                branch = stmt.body if await eval_expr(stmt.test) else stmt.orelse
                for child in branch:
                    await exec_stmt(child)
            elif isinstance(stmt, ast.For):
                iterable = await eval_expr(stmt.iter)
                iters = 0
                for item in iterable:
                    iters += 1
                    if iters > self.max_loop_iters:
                        raise RuntimeError("PTC loop limit exceeded")
                    assign_target(stmt.target, item)
                    try:
                        for child in stmt.body:
                            await exec_stmt(child)
                    except _Continue:
                        continue
                    except _Break:
                        break
            elif isinstance(stmt, ast.While):
                iters = 0
                while await eval_expr(stmt.test):
                    iters += 1
                    if iters > self.max_loop_iters:
                        raise RuntimeError("PTC loop limit exceeded")
                    try:
                        for child in stmt.body:
                            await exec_stmt(child)
                    except _Continue:
                        continue
                    except _Break:
                        break
            elif isinstance(stmt, ast.Break):
                raise _Break()
            elif isinstance(stmt, ast.Continue):
                raise _Continue()
            elif isinstance(stmt, ast.Pass):
                pass
            else:
                raise PTCValidationError(f"Unsupported statement: {type(stmt).__name__}")

        log("ptc_start", script_chars=len(script))
        for stmt in tree.body:
            await exec_stmt(stmt)
        ms = elapsed_ms(start)
        log("ptc_done", ops=ops, actions=ctx.actions_executed,
            os_actions=ctx.os_actions_executed, annotations=ctx.annotations_executed,
            elapsed_ms=ms)
        return {
            "ops": ops,
            "actions": ctx.actions_executed,
            "os_actions": ctx.os_actions_executed,
            "annotations": ctx.annotations_executed,
            "reply": ctx.reply_text,
            "elapsed_ms": ms,
        }
