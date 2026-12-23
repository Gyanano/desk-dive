"""Bounded, privacy-safe task category classifier for usage summaries.

Maps an utterance and executed action primitive types into a small fixed enum
so usage logs never need to store raw user speech, typed text, URLs, or titles.
"""
import re

_CORRECTION_RE = re.compile(
    r"不对|不是|错了|听错|搞错|改一下|改成|换成|换一个|重新|我说的是|我是说|不要那个",
    re.I,
)
_QA_RE = re.compile(
    r"什么意思|怎么修|怎么办|为什么|解释|翻译|总结|概括|分析|告诉我|写一段|帮我看看|看下|是什么|\?|？",
    re.I,
)
_WEB_RE = re.compile(
    r"https?://|网页|浏览器|维基|百度|谷歌|必应|搜索|搜一下|查一下|知乎|b站|bilibili|youtube|github",
    re.I,
)
_OPEN_APP_RE = re.compile(r"打开|启动|开启|拉起", re.I)

TASK_CATEGORIES = (
    "correction",
    "screen_qa",
    "web_browse",
    "open_app",
    "multi_step_ptc",
    "text_input",
    "ui_click",
    "ui_hover",
    "navigation",
    "other",
)


def classify_task_category(
    utterance: str,
    action_types,
    *,
    brain: str = "fast",
    status: str = "",
    is_correction: bool = False,
) -> str:
    """Return one of TASK_CATEGORIES without storing or returning raw user text."""
    text = (utterance or "").strip()
    actions = [str(a).strip().casefold() for a in (action_types or ()) if str(a).strip()]
    action_set = set(actions)

    if is_correction or (text and _CORRECTION_RE.search(text)):
        return "correction"
    if (status == "reply" and not action_set) or (text and _QA_RE.search(text) and not action_set):
        return "screen_qa"
    if text and _WEB_RE.search(text):
        return "web_browse"
    if "open_app" in action_set and len(action_set) == 1:
        return "open_app"
    if text and _OPEN_APP_RE.search(text) and not (brain == "slow" and len(actions) >= 2):
        return "open_app"
    if brain == "slow" and len(actions) >= 2:
        return "multi_step_ptc"
    if action_set & {"type", "type_text", "type_into", "type_target"}:
        return "text_input"
    if action_set & {"click", "double_click", "right_click", "click_target", "double_click_target", "right_click_target"}:
        return "ui_click"
    if action_set & {"move", "move_target", "move_anchor"}:
        return "ui_hover"
    if action_set & {"scroll", "hotkey", "drag"}:
        return "navigation"
    return "other"
