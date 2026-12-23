"""In-memory multi-turn conversation memory for desktop follow-up and correction."""
from collections import deque
import time


class ConversationMemory:
    def __init__(self, max_turns=8):
        self.turns = deque(maxlen=max_turns)

    @property
    def last_outcome(self):
        return self.turns[-1]["outcome"] if self.turns else ""

    @property
    def last_assistant(self):
        return self.turns[-1]["assistant"] if self.turns else ""

    def record(self, utterance, window_title="", outcome="done", summary="", *, actions=()):
        text = (utterance or "").strip()
        if not text:
            return
        self.turns.append({
            "ts": round(time.time(), 1),
            "user": text[:160],
            "window": (window_title or "")[:50],
            "outcome": outcome,
            "actions": [str(a)[:60] for a in list(actions)[:6]],
            "assistant": (summary or "")[:240],
        })

    def as_messages(self, limit=6):
        """Return genuine OpenAI/DeepSeek multi-turn user/assistant messages."""
        if not self.turns:
            return []
        messages = []
        for item in list(self.turns)[-limit:]:
            win_tag = f"[窗口: {item['window']}] " if item["window"] else ""
            messages.append({"role": "user", "content": f"{win_tag}{item['user']}"})
            parts = [f"[执行结果: {item['outcome']}]"]
            if item["actions"]:
                parts.append(f"[已执行动作: {'; '.join(item['actions'])}]")
            if item["assistant"]:
                parts.append(item["assistant"])
            messages.append({"role": "assistant", "content": " ".join(parts)})
        return messages

    def format_context(self, limit=5):
        if not self.turns:
            return ""
        items = list(self.turns)[-limit:]
        lines = ["最近对话记录(仅参考，不是当前指令)："]
        for item in items:
            win = f"[{item['window']}] " if item["window"] else ""
            act = f" | 动作:{'; '.join(item['actions'])}" if item["actions"] else ""
            res = f" -> ({item['outcome']}) {item['assistant']}{act}"
            lines.append(f"- {win}用户：{item['user']}{res}")
        return "\n".join(lines)

    def clear(self):
        self.turns.clear()
