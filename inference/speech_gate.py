"""Fast addressed-to-agent speech gate for continuous live microphone mode."""
import asyncio
import json
import re
import time

import httpx

from inference.protocol import _apply_provider_options
from telemetry import elapsed_ms, log

_GATE_SYSTEM = """你是桌面语音助手的听觉路由器。麦克风一直开着，会录到用户对助手说话，也会录到用户跟别人聊天、打电话或自言自语。
判断最新一句语音的类别，只返回 JSON {"decision": "..."}：
- direct：用户在对助手下达桌面操作指令、提问、追问、补充说明，或纠正助手刚才的操作/听错的内容（如“不是那个，我说的是维基百科”“打开浏览器”“不对，点右边那个”“这个报错什么意思”“再往下翻一点”）。
- cancel：用户在让助手立刻停止/取消当前动作（如“停”“算了”“别动”“取消”）。
- confirm：仅当助手当前处于等待确认(PAUSED)状态，且用户说“确认/好/允许/执行”时选 confirm。
- mute：用户明确让助手退出语音监听模式、关闭麦克风或进入静默输入框模式（如“退出”“退出吧”“退出语音”“退出监听”“退出模式”“关闭麦克风”“停止监听”“别听了”“切回输入框”“进入静默”“退下”）。注意：针对具体应用或窗口的指令（如“退出浏览器”“退出全屏”“退出当前程序”）属于 direct，不是 mute。
- ignore：用户在跟旁人说话、打电话、自言自语、感叹、咳嗽语气词或与桌面任务无关的闲聊（如“嗯”“哈哈”“你一会儿吃什么”“等一下我马上过去”“哎呀好累”“今天天气真好”“这破网怎么这么卡”）。"""

_PURE_FILLER = re.compile(r"^[嗯啊哦呃唉哈哎唔呵哼呢吧呀吗。，、！？.,!?\s]+$")
_FAST_MUTE = re.compile(
    r"^(?:退出|退出吧|退出语音|退出语音模式|退出监听|退出监听模式|退出持续监听|"
    r"关闭麦克风|关掉麦克风|关闭语音|停止监听|别听了|不要听了|"
    r"切回输入框|切换成输入框|进入静默|静默模式|退下|退下吧)[。，、！？.,!?\s]*$"
)
_FAST_DIRECT = re.compile(
    r"^(?:现在|那|好|再|去|用|在|请|麻烦|先|可以|能不能|我想|我要)?(?:帮我|给我|帮|给|把|将)?"
    r"(?:打开|关闭|关掉|关了|启动|点击|点一下|点开|点这个|点那个|点|双击|右键|"
    r"搜索|搜一下|查一下|找一下|输入|写一下|打字|发送|最小化|最大化|收起|"
    r"切换|切到|返回|刷新|截屏|截图|复制|粘贴|保存|新建|移到|移动|拖到|把鼠标|"
    r"往下|往上|向下|向上|滚|翻页|"
    r"不对|不是|错了|听错|改成|换成|换一个|上面那个|下面那个|左边那个|右边那个|第一个|第二个|"
    r"什么意思|怎么修|怎么办|为什么|解释一下|总结一下|翻译一下|帮我看看|看下屏幕|这是什么)"
)
_FAST_MID_BA = re.compile(
    r"把.{1,18}?(?:打开|关闭|关掉|关了|最小化|最大化|切到|切换|移到|拖到|点开|点击|点一下|删掉|删除|收起)"
)
_FAST_MID_VERB = re.compile(
    r"(?:点击|点一下|点开|双击|右键|打开|关掉|关闭|最小化|最大化|切到|切换|"
    r"搜索|搜一下|查一下|输入|打字|粘贴|复制|刷新|翻页|"
    r"往下滚|往上滚|向下滚|向上滚|截屏|截图|搜索框|输入框)"
)
_VALID = {"direct", "ignore", "cancel", "confirm", "mute"}


class SpeechGate:
    def __init__(self, cloud_client=None):
        self.cloud_client = cloud_client
        self._http = None

    async def _ensure_http(self):
        if self._http is None:
            self._http = await asyncio.to_thread(
                httpx.AsyncClient, trust_env=False, follow_redirects=False,
                timeout=httpx.Timeout(3.5, connect=1.0),
            )
        return self._http

    async def close(self):
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    @staticmethod
    def _prefilter(text, *, state="IDLE", last_outcome=""):
        cleaned = (text or "").strip()
        if not cleaned:
            return "ignore"
        if state != "PAUSED" and last_outcome != "ask_user" and _PURE_FILLER.fullmatch(cleaned):
            return "ignore"
        if _FAST_MUTE.fullmatch(cleaned):
            return "mute"
        if state != "PAUSED" and (
            _FAST_DIRECT.match(cleaned)
            or _FAST_MID_BA.search(cleaned)
            or (len(cleaned) <= 32 and _FAST_MID_VERB.search(cleaned))
            or (len(cleaned) >= 4 and cleaned.endswith(("?", "？")))
        ):
            return "direct"
        return None

    async def classify(self, text, *, state="IDLE", context="", last_outcome=""):
        start = time.perf_counter()
        quick = self._prefilter(text, state=state, last_outcome=last_outcome)
        if quick is not None:
            log("speech_gate", decision=quick, source="prefilter",
                state=state, elapsed_ms=elapsed_ms(start))
            return quick

        user = f"助手当前状态：{state}\n"
        if context:
            user += f"最近上下文：{context}\n"
        user += f"麦克风录到的最新语音：{text.strip()}"

        decision = None
        source = "fallback"

        if self.cloud_client is not None and self.cloud_client.configured:
            http = await self._ensure_http()
            try:
                cfg = self.cloud_client.config
                payload = _apply_provider_options({
                    "model": cfg.get("model", "deepseek-flash"),
                    "temperature": 0,
                    "max_tokens": 24,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": _GATE_SYSTEM},
                        {"role": "user", "content": user},
                    ],
                }, cfg)
                resp = await http.post(
                    cfg["url"],
                    json=payload,
                    headers={"Authorization": f"Bearer {self.cloud_client.api_key}"},
                )
                resp.raise_for_status()
                raw = resp.json()["choices"][0]["message"]["content"]
                parsed = json.loads(raw).get("decision")
                if parsed in _VALID:
                    decision, source = parsed, "cloud"
            except Exception as exc:
                log("speech_gate_error", source="cloud", error=type(exc).__name__)

        if decision is None:
            decision = "direct"
        if decision == "cancel" and state not in ("THINKING", "ACTING", "PAUSED"):
            # Nothing is running — phrases like "关掉 Clash" are direct commands, not cancel.
            decision = "direct"
        if decision == "confirm" and state != "PAUSED":
            decision = "direct" if last_outcome == "ask_user" else "ignore"
        log("speech_gate", decision=decision, source=source,
            state=state, elapsed_ms=elapsed_ms(start))
        return decision
