"""Unified blacklist + whitelist safety policy for DeskDive.

Model:
- Default allow: normal desktop actions proceed without confirmation.
- Danger list (blacklist): destructive, config-modifying, payment, send, or
  dangerous shell operations require F7 confirmation.
- Auto-approve list (whitelist): when an operation is flagged dangerous (either
  by the blacklist or by the model returning status="need_confirm"), a match
  against whitelist overrides the confirmation gate and logs the decision.
"""
from collections.abc import Iterable

from core.types import Hotkey, OpenApp, TypeText
from telemetry import log

DEFAULT_BLACKLIST_HOTKEYS = ("delete", "alt+f4", "win+r")
DEFAULT_BLACKLIST_KEYWORDS = (
    "删除", "永久删除", "清空", "格式化",
    "修改配置", "改配置", "编辑配置", "覆盖配置", "重置配置",
    "卸载", "关机", "重启", "注册表", "环境变量",
    "付款", "支付", "转账", "购买", "下单", "提交订单",
    "发送邮件", "发消息", "发微信", "覆盖", "执行命令",
    ".env", "config.yaml", "settings.json", "hosts",
    "delete", "format", "uninstall", "shutdown",
    "pay", "purchase", "transfer",
    "send mail", "send email", "send message", "submit order",
    "modify config", "edit config",
)
DEFAULT_BLACKLIST_ENTER_CONTEXTS = (
    "cmd", "powershell", "终端", "terminal", "bash", "wt.exe",
    "微信", "wechat", "飞书", "feishu", "钉钉", "dingtalk",
    "slack", "teams", "discord", "telegram",
    "邮件", "mail", "outlook", "gmail",
    "配置", "config", ".env", "hosts",
    "删除", "支付", "付款", "转账", "下单", "购买", "提交", "发送",
    "delete", "pay", "send", "submit",
)
DEFAULT_BLOCKED_APPS = (
    "cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
    "wscript", "wscript.exe", "cscript", "cscript.exe", "mshta", "mshta.exe",
    "regedit", "regedit.exe", "format", "diskpart", "shutdown", "shutdown.exe",
)


def _norm_chord(keys) -> tuple[str, ...]:
    if isinstance(keys, str):
        parts = [p.strip().casefold() for p in keys.split("+") if p.strip()]
    else:
        parts = [str(k).strip().casefold() for k in keys if str(k).strip()]
    return tuple(parts)


def _clean_terms(items, default: tuple[str, ...]) -> tuple[str, ...]:
    if items is None:
        return tuple(t.strip().casefold() for t in default if t and t.strip())
    if not isinstance(items, Iterable) or isinstance(items, (str, bytes)):
        return tuple(t.strip().casefold() for t in default if t and t.strip())
    return tuple(str(t).strip().casefold() for t in items if str(t).strip())


def _clean_chords(items, default: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    raw = default if items is None else items
    if not isinstance(raw, Iterable) or isinstance(raw, (str, bytes)):
        raw = default
    out = []
    for item in raw:
        chord = _norm_chord(item)
        if chord:
            out.append(chord)
    return tuple(out)


def _matches_any(text: str, terms: tuple[str, ...]) -> str | None:
    if not text or not terms:
        return None
    hay = text.casefold()
    for term in terms:
        if term in hay:
            return term
    return None


class SafetyPolicy:
    """Coexisting blacklist (danger) and whitelist (auto-approve) policy."""

    def __init__(
        self,
        *,
        blacklist_hotkeys=None,
        blacklist_keywords=None,
        blacklist_enter_contexts=None,
        blocked_apps=None,
        whitelist_hotkeys=(),
        whitelist_keywords=(),
        whitelist_apps=(),
        whitelist_windows=(),
        auto_approve_safe_open_app=True,
    ):
        self.blacklist_hotkeys = _clean_chords(blacklist_hotkeys, DEFAULT_BLACKLIST_HOTKEYS)
        self.blacklist_keywords = _clean_terms(blacklist_keywords, DEFAULT_BLACKLIST_KEYWORDS)
        self.blacklist_enter_contexts = _clean_terms(
            blacklist_enter_contexts, DEFAULT_BLACKLIST_ENTER_CONTEXTS
        )
        self.blocked_apps = set(_clean_terms(blocked_apps, DEFAULT_BLOCKED_APPS))

        self.whitelist_hotkeys = _clean_chords(whitelist_hotkeys, ())
        self.whitelist_keywords = _clean_terms(whitelist_keywords, ())
        self.whitelist_apps = set(_clean_terms(whitelist_apps, ()))
        self.whitelist_windows = _clean_terms(whitelist_windows, ())
        self.auto_approve_safe_open_app = bool(auto_approve_safe_open_app)

        # Single-key blacklist entries (e.g. ("delete",)) match any chord containing that key.
        self._single_black_keys = {c[0] for c in self.blacklist_hotkeys if len(c) == 1}
        self._chord_black_keys = set(self.blacklist_hotkeys)
        self._single_white_keys = {c[0] for c in self.whitelist_hotkeys if len(c) == 1}
        self._chord_white_keys = set(self.whitelist_hotkeys)

    @classmethod
    def from_config(cls, config) -> "SafetyPolicy":
        if isinstance(config, cls):
            return config
        if not isinstance(config, dict):
            return cls()
        safety = config.get("safety") if isinstance(config.get("safety"), dict) else config
        bl = safety.get("blacklist") if isinstance(safety.get("blacklist"), dict) else {}
        wl = safety.get("whitelist") if isinstance(safety.get("whitelist"), dict) else {}
        return cls(
            blacklist_hotkeys=bl.get("hotkeys"),
            blacklist_keywords=bl.get("keywords"),
            blacklist_enter_contexts=bl.get("enter_contexts"),
            blocked_apps=bl.get("blocked_apps"),
            whitelist_hotkeys=wl.get("hotkeys", ()),
            whitelist_keywords=wl.get("keywords", ()),
            whitelist_apps=wl.get("apps", ()),
            whitelist_windows=wl.get("windows", ()),
            auto_approve_safe_open_app=wl.get("auto_approve_safe_open_app", True),
        )

    def _app_variants(self, app_name: str) -> set[str]:
        raw = (app_name or "").strip().casefold()
        if not raw:
            return set()
        variants = {raw}
        if raw.endswith(".exe"):
            variants.add(raw[:-4])
        else:
            variants.add(f"{raw}.exe")
        return variants

    def is_window_whitelisted(self, window_title: str) -> str | None:
        return _matches_any(window_title, self.whitelist_windows)

    def is_keyword_whitelisted(self, text: str) -> str | None:
        return _matches_any(text, self.whitelist_keywords)

    def is_hotkey_whitelisted(self, keys) -> str | None:
        chord = _norm_chord(keys)
        if not chord:
            return None
        if chord in self._chord_white_keys:
            return "+".join(chord)
        for k in chord:
            if k in self._single_white_keys:
                return k
        return None

    def is_app_whitelisted(self, app_name: str) -> str | None:
        for variant in self._app_variants(app_name):
            if variant in self.whitelist_apps:
                return variant
        return None

    def is_app_blocked(self, app_name: str) -> bool:
        variants = self._app_variants(app_name)
        if not variants:
            return True
        if not (variants & self.blocked_apps):
            return False
        if variants & self.whitelist_apps:
            log("safety_whitelist_allow", kind="app", target=(app_name or "").strip().casefold())
            return False
        return True

    def _is_hotkey_dangerous(self, keys) -> str | None:
        chord = _norm_chord(keys)
        if not chord:
            return None
        if chord in self._chord_black_keys:
            return "+".join(chord)
        for k in chord:
            if k in self._single_black_keys:
                return k
        return None

    def check_hotkey(self, keys, *, window_title="", context="") -> bool:
        danger = self._is_hotkey_dangerous(keys)
        if not danger:
            return False
        matched = (
            self.is_hotkey_whitelisted(keys)
            or self.is_window_whitelisted(window_title)
            or self.is_keyword_whitelisted(context)
        )
        if matched:
            log("safety_whitelist_allow", kind="hotkey", danger=danger, matched=matched)
            return False
        return True

    def check_label(self, label: str, *, window_title="", context="") -> bool:
        danger = _matches_any(label, self.blacklist_keywords)
        if not danger:
            return False
        matched = (
            self.is_keyword_whitelisted(f"{label} {context}")
            or self.is_window_whitelisted(window_title)
        )
        if matched:
            log("safety_whitelist_allow", kind="label", danger=danger, matched=matched)
            return False
        return True

    def check_type_enter(self, text: str, *, window_title="", context="") -> bool:
        danger = _matches_any(f"{context} {window_title} {text}", self.blacklist_enter_contexts)
        if not danger:
            return False
        matched = (
            self.is_window_whitelisted(window_title)
            or self.is_keyword_whitelisted(f"{context} {text}")
        )
        if matched:
            log("safety_whitelist_allow", kind="enter", danger=danger, matched=matched)
            return False
        return True

    def check_chunk(self, chunk, *, window_title="", utterance="") -> bool:
        combined_text = f"{chunk.intent} {utterance}".strip()
        danger = None

        if chunk.status == "need_confirm":
            # Auto-approve safe OpenApp-only chunks even if the model conservatively set need_confirm.
            all_open_app = bool(chunk.actions) and all(isinstance(a, OpenApp) for a in chunk.actions)
            if (
                self.auto_approve_safe_open_app
                and all_open_app
                and not _matches_any(combined_text, self.blacklist_keywords)
                and not any(self.is_app_blocked(a.target) for a in chunk.actions)
            ):
                log("safety_whitelist_allow", kind="safe_open_app",
                    targets=[a.target for a in chunk.actions])
                return False
            danger = "model_need_confirm"

        if not danger:
            kw_hit = _matches_any(combined_text, self.blacklist_keywords)
            if kw_hit:
                danger = f"keyword:{kw_hit}"

        if not danger:
            for action in chunk.actions:
                if isinstance(action, TypeText) and action.enter:
                    if self.check_type_enter(action.text, window_title=window_title, context=combined_text):
                        danger = "risky_enter"
                        break
                if isinstance(action, Hotkey):
                    if self.check_hotkey(action.keys, window_title=window_title, context=combined_text):
                        danger = f"hotkey:{'+'.join(_norm_chord(action.keys))}"
                        break

        if not danger:
            return False

        # Dangerous operation detected -> check whitelist overrides before pausing for F7.
        matched = (
            self.is_window_whitelisted(window_title)
            or self.is_keyword_whitelisted(combined_text)
        )
        if not matched and chunk.actions and all(isinstance(a, Hotkey) for a in chunk.actions):
            hits = [self.is_hotkey_whitelisted(a.keys) for a in chunk.actions]
            if all(hits):
                matched = hits[0]
        if not matched and chunk.actions and all(isinstance(a, OpenApp) for a in chunk.actions):
            hits = [self.is_app_whitelisted(a.target) for a in chunk.actions]
            if all(hits):
                matched = hits[0]

        if matched:
            log("safety_whitelist_allow", kind="chunk", danger=danger, matched=matched)
            return False
        return True


DEFAULT_POLICY = SafetyPolicy.from_config(None)
