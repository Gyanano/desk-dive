"""Physical coordinates on the current primary display."""
import asyncio
import ctypes as ct
from ctypes.wintypes import POINT
import difflib
import os
from pathlib import Path
import re
import shutil
import time
from urllib.parse import quote, urlsplit, urlunsplit
import psutil
import pywintypes
import win32con
import win32gui
import win32process

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None

from capture.ui_driver import _IGNORED_HWNDS
from core.safety_policy import DEFAULT_POLICY
from executor.interrupt_guard import Op
from executor.clipboard import NonTextClipboardError, paste
from core.types import KEYS, Click, Drag, Hotkey, Move, OpenApp, Scroll, TypeText, Wait
from telemetry import log, elapsed_ms
import time

_SAFE_APPS = {
    "notepad": "notepad.exe",
    "记事本": "notepad.exe",
    "calc": "calc.exe",
    "计算器": "calc.exe",
    "explorer": "explorer.exe",
    "文件管理器": "explorer.exe",
    "资源管理器": "explorer.exe",
    "我的电脑": "explorer.exe",
    "此电脑": "explorer.exe",
    "文件资源管理器": "explorer.exe",
    "file explorer": "explorer.exe",
    "this pc": "explorer.exe",
    "wt": "wt.exe",
    "终端": "wt.exe",
    "terminal": "wt.exe",
    "chrome": "chrome.exe",
    "浏览器": "chrome.exe",
    "msedge": "msedge.exe",
    "edge": "msedge.exe",
    "code": "code.exe",
    "vscode": "code.exe",
    "mspaint": "mspaint.exe",
    "画图": "mspaint.exe",
    "taskmgr": "taskmgr.exe",
    "任务管理器": "taskmgr.exe",
    "settings": "ms-settings:",
    "设置": "ms-settings:",
    "控制面板": "control.exe",
    "control": "control.exe",
    "control panel": "control.exe",
}
_APP_ALIASES = {
    "腾讯qq": "qq",
    "wechat": "微信",
    "weixin": "微信",
    "网易云": "网易云音乐",
    "剪映": "剪映专业版",
    "steam": "steam",
    "钉钉": "钉钉",
    "dingtalk": "钉钉",
    "飞书": "飞书",
    "feishu": "飞书",
    "腾讯会议": "腾讯会议",
}
_SHELL_META = re.compile(r"[;&|><`$]")
_UNSAFE_APP_CHARS = re.compile(r'[;&|><`$\\/:*?"\']')
_UNSAFE_URL_CHARS = re.compile(r'["\'`<>\|\;\$\\]')
_WEB_TLDS = (
    "com|cn|org|net|io|dev|ai|do|me|tv|cc|co|app|xyz|top|vip|site|info|gov|edu|"
    "jp|uk|de|fr|hk|tw|gg|im|to|sh|so|la|moe|wiki|club|tech|online|store|cloud|pro|live|fun"
)
_BARE_DOMAIN_RE = re.compile(
    rf"^(?:[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?\.)+(?:{_WEB_TLDS})(?::\d{{1,5}})?(?:[/?#]\S*)?$",
    re.I,
)
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$", re.I)
_URL_SCHEME_PREFIX_RE = re.compile(r"^(?:http|https|javascript|file|data):", re.I)
_SCRIPT_EXTS = (".bat", ".cmd", ".ps1", ".vbs", ".js")
_UNINSTALL_RE = re.compile(r"卸载|uninstall|remove|repair|setup|安装向导", re.I)


def _normalize_safe_url(raw: str) -> str | None:
    """Validate and safely normalize http(s) URLs and bare web domains; reject unsafe schemes."""
    s = (raw or "").strip()
    if not s:
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        return None
    if _UNSAFE_URL_CHARS.search(s):
        return None
    low = s.lower()
    if low.startswith(("http://", "https://")):
        parsed = urlsplit(s)
        if parsed.scheme not in ("http", "https"):
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        host = parsed.hostname
        if not host:
            return None
        is_ipv6 = ":" in host
        if not is_ipv6 and not _HOSTNAME_RE.fullmatch(host):
            return None
        try:
            port = parsed.port
        except ValueError:
            return None
        netloc = f"[{host}]" if is_ipv6 else host
        if port is not None:
            netloc = f"{netloc}:{port}"
        path = quote(parsed.path, safe="/:%@!$'()*+,;=-._~")
        query = quote(parsed.query, safe="=&?:;/%+@!$'()*,.-_~")
        fragment = quote(parsed.fragment, safe="=&?:;/%+@!$'()*,.-_~")
        return urlunsplit((parsed.scheme, netloc, path, query, fragment))
    if any(ch.isspace() for ch in s):
        return None
    if _BARE_DOMAIN_RE.fullmatch(s):
        return _normalize_safe_url("https://" + s)
    return None

_SHORTCUT_CACHE_TTL_S = 30.0
_shortcut_cache = (0.0, [])


class AppNotFoundError(LookupError):
    """Raised when an app name is safe but not installed on this machine."""


def _norm_app_name(name: str) -> str:
    s = (name or "").strip().casefold()
    for suffix in (".lnk", ".exe"):
        if s.endswith(suffix):
            s = s[:-len(suffix)]
    return re.sub(r"[\s\-_]+", "", s)


def _shortcut_roots() -> list[tuple[int, Path]]:
    roots = []
    for priority, env_pair in (
        (0, ("APPDATA", r"Microsoft\Windows\Start Menu\Programs")),
        (0, ("ProgramData", r"Microsoft\Windows\Start Menu\Programs")),
        (1, ("USERPROFILE", "Desktop")),
        (1, ("PUBLIC", "Desktop")),
    ):
        base = os.environ.get(env_pair[0])
        if base:
            path = Path(base) / env_pair[1]
            if path.is_dir():
                roots.append((priority, path))
    return roots


def _scan_shortcuts() -> list[tuple[int, str, str, Path]]:
    global _shortcut_cache
    now = time.monotonic()
    cached_at, entries = _shortcut_cache
    if entries and (now - cached_at) < _SHORTCUT_CACHE_TTL_S:
        return entries
    found = []
    for priority, root in _shortcut_roots():
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem
                if _UNINSTALL_RE.search(stem):
                    continue
                found.append((priority, _norm_app_name(stem), stem, lnk))
        except OSError:
            continue
    _shortcut_cache = (now, found)
    return found


def _find_installed_shortcut(query: str) -> Path | None:
    q_raw = _APP_ALIASES.get(query.strip().casefold(), query)
    q_norm = _norm_app_name(q_raw)
    if not q_norm:
        return None
    entries = _scan_shortcuts()
    # 1. Exact normalized match (guarantees "qq" -> QQ.lnk, never QQ音乐.lnk)
    exact = [e for e in entries if e[1] == q_norm]
    if exact:
        exact.sort(key=lambda e: (e[0], len(e[2])))
        return exact[0][3]
    # 2. Whole-word / token match (e.g. "chrome" -> "Google Chrome.lnk")
    token_re = re.compile(rf"(?<![a-z0-9]){re.escape(q_raw.strip())}(?![a-z0-9])", re.I)
    tokens = [e for e in entries if token_re.search(e[2])]
    if tokens:
        tokens.sort(key=lambda e: (e[0], len(e[2])))
        return tokens[0][3]
    # 3. Shortest substring fallback (for length >= 2)
    if len(q_norm) >= 2:
        subs = [e for e in entries if q_norm in e[1]]
        if subs:
            subs.sort(key=lambda e: (e[0], len(e[2])))
            return subs[0][3]
    # 4. Safe fuzzy fallback for slight ASR typos (e.g. "cash" -> "Clash Verge.lnk")
    if len(q_norm) >= 3:
        best = None
        for entry in entries:
            priority, stem_norm, stem_raw, lnk = entry
            candidates = {stem_norm}
            for tok in re.findall(r"[a-z0-9]+", stem_raw.casefold()):
                if len(tok) >= 3:
                    candidates.add(tok)
            for cand in candidates:
                if abs(len(cand) - len(q_norm)) > max(2, len(q_norm) // 2):
                    continue
                ratio = difflib.SequenceMatcher(None, q_norm, cand).ratio()
                if ratio >= 0.75:
                    score = (ratio, -priority, -len(stem_raw))
                    if best is None or score > best[0]:
                        best = (score, lnk)
        if best is not None:
            return best[1]
    return None


def list_visible_windows(limit: int = 15) -> list[dict]:
    """Enumerate visible top-level desktop windows (excluding DeskDive's own HUD)."""
    results = []

    def cb(hwnd, _):
        if hwnd in _IGNORED_HWNDS or not win32gui.IsWindowVisible(hwnd):
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return True
        try:
            ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if (ex_style & win32con.WS_EX_TOOLWINDOW) and not (ex_style & win32con.WS_EX_APPWINDOW):
                return True
        except Exception:
            pass
        proc_name = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid:
                proc_name = psutil.Process(pid).name()
        except Exception:
            proc_name = ""
        results.append({"hwnd": int(hwnd), "title": title[:60], "process": proc_name})
        return True

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        return []
    return results[:limit]


def find_matching_window(query: str) -> dict | None:
    """Match a spoken/typed app name (with fuzzy ASR typo fallback) to an open window."""
    raw = (query or "").strip()
    if not raw:
        return None
    alias = _APP_ALIASES.get(raw.casefold(), raw)
    q_norm = _norm_app_name(alias)
    if not q_norm:
        return None
    windows = list_visible_windows(limit=40)
    # 1. Exact or substring match against title / process stem
    for win in windows:
        t_norm = _norm_app_name(win["title"])
        p_norm = _norm_app_name(win["process"])
        if q_norm == t_norm or q_norm == p_norm:
            return win
    subs = [
        win for win in windows
        if (len(q_norm) >= 2 and (q_norm in _norm_app_name(win["title"]) or q_norm in _norm_app_name(win["process"])))
    ]
    if subs:
        subs.sort(key=lambda w: len(w["title"]))
        return subs[0]
    # 2. Fuzzy token fallback (e.g. "cash" -> "clash-verge.exe" / "Clash Verge")
    if len(q_norm) >= 3:
        best = None
        for win in windows:
            tokens = set(re.findall(r"[a-z0-9]+", f"{win['title']} {win['process']}".casefold()))
            tokens.add(_norm_app_name(win["title"]))
            tokens.add(_norm_app_name(win["process"]))
            for tok in tokens:
                if len(tok) < 3 or abs(len(tok) - len(q_norm)) > max(2, len(q_norm) // 2):
                    continue
                ratio = difflib.SequenceMatcher(None, q_norm, tok).ratio()
                if ratio >= 0.75:
                    if best is None or ratio > best[0]:
                        best = (ratio, win)
        if best is not None:
            return best[1]
    return None


def close_window_safe(target: str = "") -> str:
    """Politely post WM_CLOSE to a matching visible window (or foreground window)."""
    raw = (target or "").strip()
    if raw:
        win = find_matching_window(raw)
        if not win:
            raise AppNotFoundError(f"未找到正在运行的窗口：{raw}")
        hwnd, title = win["hwnd"], win["title"]
    else:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or hwnd in _IGNORED_HWNDS:
            raise AppNotFoundError("未找到可关闭的前台窗口")
        title = (win32gui.GetWindowText(hwnd) or "").strip()
    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
    log("window_action", action="close", hwnd=int(hwnd))
    return title


def force_foreground(hwnd: int) -> bool:
    """Bring hwnd to the foreground; returns False if only the z-order fallback ran."""
    user = ct.windll.user32
    kernel = ct.windll.kernel32
    try:
        win32gui.SetForegroundWindow(hwnd)
        return True
    except pywintypes.error:
        pass

    cur_tid = kernel.GetCurrentThreadId()
    fg_hwnd = win32gui.GetForegroundWindow()
    fg_tid = user.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    target_tid = user.GetWindowThreadProcessId(hwnd, None)
    attached = []
    try:
        for tid in (fg_tid, target_tid):
            if tid and tid != cur_tid and tid not in attached:
                if user.AttachThreadInput(cur_tid, tid, True):
                    attached.append(tid)
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
            return True
        except pywintypes.error:
            pass
    finally:
        for tid in reversed(attached):
            user.AttachThreadInput(cur_tid, tid, False)

    # Benign VK_MENU tap unlocks Windows foreground lock in many non-elevated cases.
    try:
        user.keybd_event(0x12, 0, 0, 0)
        user.keybd_event(0x12, 0, 2, 0)
        win32gui.SetForegroundWindow(hwnd)
        return True
    except pywintypes.error:
        pass

    # Final graceful fallback: raise window to top without crashing the step.
    try:
        flags = win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW
        topmost = bool(win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST)
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, flags)
        if not topmost:
            win32gui.SetWindowPos(hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
    except pywintypes.error:
        pass
    log("window_focus_fallback", hwnd=int(hwnd))
    return False


def focus_window_safe(target: str) -> str:
    """Restore and focus a matching visible window."""
    win = find_matching_window(target)
    if not win:
        raise AppNotFoundError(f"未找到正在运行的窗口：{target}")
    hwnd, title = win["hwnd"], win["title"]
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    else:
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
    focused = force_foreground(hwnd)
    log("window_action", action="focus", hwnd=int(hwnd), focused=focused)
    return title


def minimize_window_safe(target: str = "") -> str:
    """Minimize a matching visible window (or foreground window)."""
    raw = (target or "").strip()
    if raw:
        win = find_matching_window(raw)
        if not win:
            raise AppNotFoundError(f"未找到正在运行的窗口：{raw}")
        hwnd, title = win["hwnd"], win["title"]
    else:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or hwnd in _IGNORED_HWNDS:
            raise AppNotFoundError("未找到可最小化的前台窗口")
        title = (win32gui.GetWindowText(hwnd) or "").strip()
    win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    log("window_action", action="minimize", hwnd=int(hwnd))
    return title


def _find_app_path_registry(query: str, *, policy=None) -> str | None:
    if winreg is None:
        return None
    pol = policy or DEFAULT_POLICY
    base = _APP_ALIASES.get(query.strip().casefold(), query).strip()
    if not base or _UNSAFE_APP_CHARS.search(base):
        return None
    exe_name = base if base.casefold().endswith(".exe") else f"{base}.exe"
    if pol.is_app_blocked(exe_name):
        return None
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as k:
                value, _ = winreg.QueryValueEx(k, None)
        except OSError:
            continue
        candidate = str(value or "").strip().strip('"')
        if candidate and Path(candidate).is_file():
            if not pol.is_app_blocked(Path(candidate).name):
                return candidate
    return None


def _find_path_exe(query: str, *, policy=None) -> str | None:
    pol = policy or DEFAULT_POLICY
    base = _APP_ALIASES.get(query.strip().casefold(), query).strip()
    if not base or _UNSAFE_APP_CHARS.search(base):
        return None
    if base.casefold().endswith(_SCRIPT_EXTS):
        return None
    found = shutil.which(base)
    if not found:
        return None
    p = Path(found)
    if p.suffix.casefold() != ".exe" or pol.is_app_blocked(p.name):
        return None
    return str(p)


def resolve_app_target(target: str, *, policy=None) -> tuple[str, str]:
    """Safely resolve alias, clean URL, installed shortcut, App Paths, or PATH .exe."""
    pol = policy or DEFAULT_POLICY
    raw = (target or "").strip()
    if not raw:
        raise ValueError("Unsafe open_app target")
    key_name = raw.casefold()
    if key_name in _SAFE_APPS:
        return "alias", _SAFE_APPS[key_name]
    normalized_url = _normalize_safe_url(raw)
    if normalized_url is not None:
        return "url", normalized_url
    if _URL_SCHEME_PREFIX_RE.match(raw):
        raise ValueError("Unsafe open_app target")
    if _SHELL_META.search(raw):
        raise ValueError("Unsafe open_app target")
    if _UNSAFE_APP_CHARS.search(raw) or key_name.endswith(_SCRIPT_EXTS):
        raise ValueError("Unsafe open_app target")
    if pol.is_app_blocked(raw):
        raise ValueError("Unsafe open_app target")
    shortcut = _find_installed_shortcut(raw)
    if shortcut is not None:
        return "shortcut", str(shortcut)
    reg_exe = _find_app_path_registry(raw, policy=pol)
    if reg_exe is not None:
        return "registry", reg_exe
    path_exe = _find_path_exe(raw, policy=pol)
    if path_exe is not None:
        return "path", path_exe
    raise AppNotFoundError(f"未找到已安装的应用：{raw}")


def open_app_safe(target, *, policy=None):
    """Launch a curated alias, clean http/https URL, or safely discovered installed Windows app."""
    raw = (target or "").strip()
    kind, resolved = resolve_app_target(raw, policy=policy)
    os.startfile(resolved)
    if kind == "url":
        log("open_app", kind="url", host=urlsplit(resolved).hostname)
    else:
        log(
            "open_app",
            kind=kind,
            target=raw.casefold(),
            resolved=Path(resolved).name if kind in ("shortcut", "registry", "path") else resolved,
        )
    return True


def dimensions():
    user = ct.windll.user32
    size = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
    if min(size) <= 0:
        raise OSError("Primary display not available")
    return size


def cursor():
    point = POINT()
    if not ct.windll.user32.GetCursorPos(ct.byref(point)):
        raise ct.WinError()
    return point.x, point.y


def physical(x, y, size=None):
    if not all(type(v) is int and 0 <= v <= 1000 for v in (x, y)):
        raise ValueError("Coordinates must be integers in [0,1000]")
    return tuple(min(n - 1, round(v / 1000 * n)) for v, n in zip((x, y), size or dimensions()))


class OSDriver:
    def __init__(self, guard, *, policy=None):
        self.guard = guard
        self.policy = policy

    async def move(self, point):
        start = time.perf_counter()
        await self.guard.send(Op.MOVE, *point)
        # Allow async SendInput(MOUSEEVENTF_MOVE) to settle before a chained click.
        for _ in range(3):
            try:
                cur_x, cur_y = cursor()
            except OSError:
                break
            if abs(cur_x - point[0]) <= 4 and abs(cur_y - point[1]) <= 4:
                break
            await asyncio.sleep(0.004)
        log("move", target=point, exec_ms=elapsed_ms(start))

    async def click(self, right=False):
        start = time.perf_counter()
        await self.guard.send(Op.CLICK, int(right))
        log("click", right=right, exec_ms=elapsed_ms(start))

    async def chord(self, keys):
        packed = sum(KEYS[key] << (8*i) for i, key in enumerate(keys))
        await self.guard.send(Op.CHORD, packed)

    async def _type_unicode_direct(self, text: str):
        """Send arbitrary Unicode (CJK, emoji/surrogates, ASCII) via KEYEVENTF_UNICODE."""
        for char in text:
            if char == "\r":
                continue
            if char == "\n":
                await self.chord(["enter"])
            elif char == "\t":
                await self.chord(["tab"])
            else:
                raw = char.encode("utf-16-le")
                for offset in range(0, len(raw), 2):
                    unit = int.from_bytes(raw[offset:offset + 2], "little")
                    await self.guard.send(Op.CHARACTER, unit)

    async def type_text(self, action):
        if action.text.isascii() or len(action.text) <= 80:
            await self._type_unicode_direct(action.text)
        else:
            try:
                await paste(self.guard.hwnd, action.text, lambda: self.chord(["ctrl", "v"]))
            except (NonTextClipboardError, RuntimeError, pywintypes.error) as exc:
                log("clipboard_fallback_unicode", error=type(exc).__name__)
                await self._type_unicode_direct(action.text)
        if action.enter:
            await self.chord(["enter"])

    async def perform(self, action, size, preview):
        start = time.perf_counter()
        if isinstance(action, Wait):
            await asyncio.sleep(action.ms / 1000)
        elif isinstance(action, OpenApp):
            await asyncio.to_thread(open_app_safe, action.target, policy=self.policy)
        elif isinstance(action, (Hotkey, TypeText)):
            # Keep a single paste / sequence of key presses bound to the
            # foreground window present at the start of this atom when one exists.
            previous = self.guard.focus
            if previous:
                self.guard.focus = previous
            else:
                fg = win32gui.GetForegroundWindow()
                if not fg:
                    await asyncio.sleep(0.03)
                    fg = win32gui.GetForegroundWindow()
                self.guard.focus = fg or None
            try:
                if isinstance(action, Hotkey):
                    await self.chord(action.keys)
                else:
                    await self.type_text(action)
            finally:
                self.guard.focus = previous
        elif isinstance(action, Drag):
            origin = physical(action.x1, action.y1, size)
            target = physical(action.x2, action.y2, size)
            await preview(origin)
            await self.move(origin)
            await self.guard.send(Op.DRAG_DOWN)
            # End/revocation in the native driver also releases a held button.
            for i in range(1, 13):
                await asyncio.sleep(0.010)
                await self.move(tuple(round(a + (b-a)*i/12) for a, b in zip(origin, target)))
            await self.guard.send(Op.DRAG_UP)
        elif isinstance(action, (Move, Click, Scroll)):
            point = physical(action.x, action.y, size)
            await preview(point)
            await self.move(point)
            if isinstance(action, Scroll):
                await self.guard.send(Op.WHEEL, action.delta)
            elif isinstance(action, Click):
                right = action.type == "right_click" or action.button == "right"
                await self.click(right)
                if action.type == "double_click" or action.clicks == 2:
                    await asyncio.sleep(0.045)
                    await self.click(right)
        else:
            raise ValueError("Unsupported action")
        log("atom", kind=action.type, exec_ms=elapsed_ms(start))
