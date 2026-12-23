"""Validated plans. No OS resources or model clients live here."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class AudioClip(Strict):
    wav_b64: str = Field(repr=False, min_length=1)
    trigger: Literal["ptt", "vad"]
    stopped: float
    duration_ms: float
    encode_ms: float


Coord = Annotated[int, Field(ge=0, le=1000)]

ANCHOR_POINTS: dict[str, tuple[int, int]] = {
    "左上角": (0, 0),
    "右上角": (1000, 0),
    "左下角": (0, 1000),
    "右下角": (1000, 1000),
    "最左边": (0, 500),
    "最右边": (1000, 500),
    "最上边": (500, 0),
    "最下边": (500, 1000),
    "屏幕中心": (500, 500),
}
AnchorName = Literal[
    "左上角", "右上角", "左下角", "右下角",
    "最左边", "最右边", "最上边", "最下边", "屏幕中心",
]


class Point(Strict):
    x: Coord
    y: Coord


class Move(Point):
    type: Literal["move"]


class MoveTarget(Strict):
    type: Literal["move_target"]
    target_id: int = Field(ge=1, le=200)


class MoveAnchor(Strict):
    type: Literal["move_anchor"]
    anchor: AnchorName


class Click(Point):
    type: Literal["click", "double_click", "right_click"]
    button: Literal["left", "right"] = "left"
    clicks: int = Field(default=1, ge=1, le=2)


class ClickTarget(Strict):
    type: Literal["click_target", "double_click_target", "right_click_target"]
    target_id: int = Field(ge=1, le=200)


class TypeTarget(Strict):
    type: Literal["type_target"]
    target_id: int = Field(ge=1, le=200)
    text: str = Field(min_length=1, max_length=512)
    enter: bool = False
    clear: bool = False

    @field_validator("text")
    @classmethod
    def printable(cls, text):
        if any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in text):
            raise ValueError("Unexpected control character")
        return text


class OpenApp(Strict):
    type: Literal["open_app"]
    target: str = Field(min_length=1, max_length=256)

    @field_validator("target")
    @classmethod
    def printable(cls, text):
        if not text.strip() or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in text):
            raise ValueError("Unexpected control character")
        return text.strip()


class Drag(Strict):
    type: Literal["drag"]
    x1: Coord
    y1: Coord
    x2: Coord
    y2: Coord


class Scroll(Point):
    type: Literal["scroll"]
    delta: int = Field(ge=-1200, le=1200)


class TypeText(Strict):
    type: Literal["type"]
    text: str = Field(min_length=1, max_length=512)
    enter: bool = False

    @field_validator("text")
    @classmethod
    def printable(cls, text):
        if any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in text):
            raise ValueError("Unexpected control character")
        return text


KEYS = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "space": 0x20,
    "enter": 0x0D, "tab": 0x09, "backspace": 0x08, "delete": 0x2E,
    "home": 0x24, "end": 0x23, "left": 0x25, "up": 0x26, "right": 0x27,
    "down": 0x28, "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D,
    **{k: ord(k.upper()) for k in "abcdefghijklmnopqrstuvwxyz0123456789"},
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}


class Hotkey(Strict):
    type: Literal["hotkey"]
    keys: list[str] = Field(min_length=1, max_length=4)

    @field_validator("keys")
    @classmethod
    def valid_chord(cls, keys):
        keys = [key.lower() for key in keys]
        if (len(set(keys)) != len(keys) or not set(keys) <= KEYS.keys()
                or not set(keys[:-1]) <= {"ctrl", "shift", "alt", "win"}):
            raise ValueError("Unsupported chord")
        return keys


class Wait(Strict):
    type: Literal["wait"]
    ms: int = Field(ge=1, le=5000)


Action = (
    Move | MoveTarget | MoveAnchor | Click | ClickTarget | TypeTarget
    | OpenApp | Drag | Scroll | TypeText | Hotkey | Wait
)


class ActionChunk(Strict):
    status: Literal["continue", "done", "need_confirm", "ask_user", "reply", "escalate"]
    intent: str = Field(min_length=1, max_length=40)
    actions: list[Action] = Field(max_length=3)
    reply: str = Field(default="", max_length=300)

    @field_validator("intent")
    @classmethod
    def visible(cls, text):
        if not text.strip() or not text.isprintable():
            raise ValueError("Intent must be visible")
        return text


class PTCPlan(Strict):
    status: Literal["ptc", "act", "reply", "ask_user", "done"]
    thought: str = Field(default="", max_length=360)
    plan: list[str] = Field(default_factory=list, max_length=10)
    intent: str = Field(min_length=1, max_length=120)
    reply: str = Field(default="", max_length=500)
    script: str = Field(default="", max_length=4000)

    @field_validator("intent")
    @classmethod
    def visible_intent(cls, text):
        if not text.strip() or not text.isprintable():
            raise ValueError("Intent must be visible")
        return text
