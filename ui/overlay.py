import asyncio
import ctypes as ct
from ctypes.wintypes import HWND, POINT, RECT
import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from executor.os_driver import dimensions
from telemetry import elapsed_ms, log
from ui import theme
from ui.annotations import AnnotationManager
from ui.components import paint_surface_card

user = ct.WinDLL("user32", use_last_error=True)
user.GetWindowLongW.argtypes = [HWND, ct.c_int]
user.SetWindowLongW.argtypes = [HWND, ct.c_int, ct.c_long]
user.GetWindowRect.argtypes = [HWND, ct.POINTER(RECT)]
user.SetWindowPos.argtypes = [HWND, HWND] + [ct.c_int] * 5
user.WindowFromPoint.argtypes = [POINT]
user.WindowFromPoint.restype = HWND
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80
WS_EX_LAYERED = 0x80000
WS_EX_TRANSPARENT = 0x20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_APPWINDOW = 0x40000
REQUIRED = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE


class Overlay(QWidget):
    def __init__(self):
        flags = Qt.WindowType
        super().__init__(None, flags.Tool | flags.WindowStaysOnTopHint |
                         flags.FramelessWindowHint | flags.WindowTransparentForInput |
                         flags.WindowDoesNotAcceptFocus)
        for attr in (Qt.WA_TranslucentBackground, Qt.WA_TransparentForMouseEvents,
                     Qt.WA_ShowWithoutActivating):
            self.setAttribute(attr)
        self.label = "Idle"
        self.dock_active = False
        self.caption_offset = 0
        self._notice = None
        self._reply = None
        self.target = None
        self._target_label = ""
        self.annotations = AnnotationManager()
        self._ui_font = theme.ui_font(13, QFont.Weight.Medium)
        self._reply_font = theme.ui_font(13, QFont.Weight.Normal)
        self._header_font = theme.ui_font(11, QFont.Weight.Medium)
        self._hint_font = theme.ui_font(10, QFont.Weight.Normal)
        self._painted = asyncio.Event()
        self._status_painted = asyncio.Event()
        self._reply_timer = QTimer(self, singleShot=True)
        self._reply_timer.timeout.connect(self._dismiss_reply)
        self._timer = QTimer(self, interval=16)
        self._timer.timeout.connect(self.update)
        self._anim_timer = QTimer(self, interval=16)
        self._anim_timer.timeout.connect(self._tick_annotations)
        self.bounds = dimensions()
        self.setGeometry(self.screen().geometry())
        self.show()
        self.fit()

    def fit(self):
        hwnd = int(self.winId())
        style = user.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ct.set_last_error(0)
        if not user.SetWindowLongW(hwnd, GWL_EXSTYLE, (style | REQUIRED) & ~WS_EX_APPWINDOW):
            if ct.get_last_error():
                raise ct.WinError(ct.get_last_error())
        self.bounds = dimensions()
        w, h = self.bounds
        scale = self.devicePixelRatioF()
        self.resize(math.ceil(w / scale), math.ceil(h / scale))
        if not user.SetWindowPos(hwnd, -1, 0, 0, w, h, 0x10 | 0x20):  # NOACTIVATE | FRAMECHANGED
            raise ct.WinError(ct.get_last_error())
        style = user.GetWindowLongW(hwnd, GWL_EXSTYLE)
        rect = RECT()
        if not user.GetWindowRect(hwnd, ct.byref(rect)):
            raise ct.WinError(ct.get_last_error())
        if (style & REQUIRED != REQUIRED or style & WS_EX_APPWINDOW or
                rect.left or rect.top or not (w <= rect.right <= w + math.ceil(scale)
                                              and h <= rect.bottom <= h + math.ceil(scale))):
            raise RuntimeError(f"Invalid overlay: {style:#x}, "
                               f"{rect.left, rect.top, rect.right, rect.bottom} vs {w,h}")
        log("overlay", physical_size=self.bounds, window_size=(rect.right, rect.bottom), dpr=scale,
            extended_style=hex(style & 0xffffffff), native_styles_pass=True)

    def status(self, label):
        self._status_painted.clear()
        self.label = label
        if not label.startswith("Idle"):
            self._notice = None
            if label.startswith(("Listening", "Thinking", "Acting", "确认")):
                self._reply = None
                self._reply_timer.stop()
        self.target = None
        self._timer.stop()
        self.update()

    async def wait_status(self):
        await asyncio.wait_for(self._status_painted.wait(), timeout=1)

    def notice(self, text):
        self._notice = text
        self.update()
        QTimer.singleShot(5000, self, self._dismiss)

    def _dismiss(self):
        self._notice = None
        self.update()

    def reply(self, text, duration_ms=10000):
        cleaned = (text or "").strip()
        if not cleaned:
            return
        self._reply = cleaned[:500]
        self._reply_timer.start(max(2000, duration_ms))
        self.update()

    def _dismiss_reply(self):
        self._reply = None
        self.update()

    def _tick_annotations(self):
        if not self.annotations.has_active():
            self._anim_timer.stop()
        self.update()

    def _ensure_anim(self):
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.update()

    def annotate_box(self, x1, y1, x2, y2, *, label="", color="blue", ttl_ms=10000):
        item = self.annotations.add_box(x1, y1, x2, y2, label=label, color=color, ttl_ms=ttl_ms)
        self._ensure_anim()
        return item

    def annotate_circle(self, x, y, *, radius=32, label="", color="blue", ttl_ms=10000):
        item = self.annotations.add_circle(x, y, radius=radius, label=label, color=color, ttl_ms=ttl_ms)
        self._ensure_anim()
        return item

    def annotate_arrow(self, x1, y1, x2, y2, *, label="", color="blue", ttl_ms=10000):
        item = self.annotations.add_arrow(x1, y1, x2, y2, label=label, color=color, ttl_ms=ttl_ms)
        self._ensure_anim()
        return item

    def annotate_label(self, x, y, text, *, color="blue", step=None, ttl_ms=10000):
        item = self.annotations.add_label(x, y, text, color=color, step=step, ttl_ms=ttl_ms)
        self._ensure_anim()
        return item

    def annotate_spotlight(self, x1, y1, x2, y2, *, label="", color="blue", ttl_ms=10000):
        item = self.annotations.add_spotlight(x1, y1, x2, y2, label=label, color=color, ttl_ms=ttl_ms)
        self._ensure_anim()
        return item

    def clear_annotations(self) -> int:
        cleared = self.annotations.clear()
        self._anim_timer.stop()
        self.update()
        return cleared

    def has_annotations(self) -> bool:
        return self.annotations.has_active()

    @property
    def first_paint(self):
        return self._first_paint

    async def preview(self, point, duration_ms, *, label=""):
        if dimensions() != self.bounds:
            self.fit()
        self.target = point
        self._target_label = (label or "")[:20]
        self._began = time.perf_counter()
        self._painted.clear()
        self._timer.start()
        self.update()
        await asyncio.wait_for(self._painted.wait(), 1)
        deadline = self._first_paint + duration_ms / 1000
        while (remaining := deadline - time.perf_counter()) > 0:
            await asyncio.sleep(max(0.001, remaining))
        through = user.WindowFromPoint(POINT(*point)) != int(self.winId())
        log("preview", target=point, drawn_px=self.drawn, hit_test_pass=through,
            preview_ms=elapsed_ms(self._first_paint))
        if not through or dimensions() != self.bounds:
            raise RuntimeError("Overlay intercepted input or display changed")
        return self.drawn

    def _status_dot_color(self, label: str, paused: bool) -> QColor:
        if paused:
            return QColor(theme.MONO_WHITE)
        if any(k in label for k in ("Thinking", "Acting", "PTC", "思考", "执行", "加载", "启动", "Listening", "正在听")):
            return QColor(theme.MONO_WHITE)
        return QColor(theme.MONO_SILVER)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            scale = self.devicePixelRatioF()
            w, h = self.bounds
            logical_w, logical_h = w / scale, h / scale
            painter.setClipRect(QRectF(0, 0, logical_w, logical_h))
            painter.setRenderHint(QPainter.Antialiasing)

            # Render live AI screen annotations (spotlights, boxes, circles, arrows, labels)
            # beneath the top status capsule and reply card so UI chrome stays legible.
            if self.annotations.paint(painter, logical_w, logical_h):
                if not self._anim_timer.isActive():
                    self._anim_timer.start()
            elif self._anim_timer.isActive():
                self._anim_timer.stop()

            paused = self.label.startswith("确认")
            show_capsule = (not self.dock_active) or bool(self._notice) or paused
            label = self._notice or self.label

            if show_capsule:
                painter.setFont(self._ui_font)
                text_w = painter.fontMetrics().horizontalAdvance(label)
                width = min(logical_w - 24, max(210, text_w + 54))
                cap_y = (64.0 + self.caption_offset) if self.dock_active else 16.0
                capsule = QRectF((logical_w - width) / 2, cap_y, width, 36)
                bg_hex = theme.BG_SURFACE
                border = QColor(theme.MONO_WHITE if paused else theme.BORDER)
                paint_surface_card(
                    painter,
                    capsule,
                    radius=18.0,
                    bg_hex=bg_hex,
                    bg_alpha=246,
                    border_color=border,
                    border_width=1.0,
                    shadow=True,
                    specular_inset=16.0,
                )

                dot_center = QPointF(capsule.left() + 18, capsule.center().y())
                painter.setPen(Qt.NoPen)
                painter.setBrush(self._status_dot_color(label, paused))
                painter.drawEllipse(dot_center, 3.6, 3.6)

                painter.setPen(QColor(theme.TEXT_PRIMARY))
                painter.drawText(
                    capsule.adjusted(30, 0, -16, 0),
                    Qt.AlignVCenter | Qt.AlignLeft,
                    label,
                )

            if self._reply:
                max_w = min(logical_w - 48, 560)
                painter.setFont(self._reply_font)
                text_rect = painter.fontMetrics().boundingRect(
                    0, 0, int(max_w - 36), 240, Qt.TextWordWrap, self._reply
                )
                header_h = 28
                card_w = min(max_w, max(300, text_rect.width() + 40))
                card_h = min(280, max(header_h + 44, header_h + text_rect.height() + 26))
                if self.dock_active:
                    card_y = (110.0 + self.caption_offset) if show_capsule else (64.0 + self.caption_offset)
                else:
                    card_y = 62.0
                card = QRectF((logical_w - card_w) / 2, card_y, card_w, card_h)

                paint_surface_card(
                    painter,
                    card,
                    radius=14.0,
                    bg_hex=theme.BG_SURFACE,
                    bg_alpha=246,
                    border_color=QColor(theme.BORDER),
                    border_width=1.0,
                    shadow=True,
                    specular_inset=14.0,
                )

                divider_y = card.top() + header_h
                painter.setPen(QPen(QColor(theme.BORDER_SUBTLE), 1.0))
                painter.drawLine(QPointF(card.left() + 1, divider_y), QPointF(card.right() - 1, divider_y))

                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(theme.MONO_WHITE))
                painter.drawEllipse(QPointF(card.left() + 18, card.top() + header_h / 2), 3.0, 3.0)

                painter.setFont(self._header_font)
                painter.setPen(QColor(theme.TEXT_SECONDARY))
                painter.drawText(
                    QRectF(card.left() + 28, card.top(), card_w - 110, header_h),
                    Qt.AlignVCenter | Qt.AlignLeft,
                    "DeskDive",
                )
                painter.setFont(self._hint_font)
                painter.setPen(QColor(theme.TEXT_MUTED))
                painter.drawText(
                    QRectF(card.right() - 80, card.top(), 66, header_h),
                    Qt.AlignVCenter | Qt.AlignRight,
                    "自动收起",
                )

                painter.setFont(self._reply_font)
                painter.setPen(QColor(theme.TEXT_PRIMARY))
                painter.drawText(
                    card.adjusted(18, header_h + 12, -18, -12),
                    Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap,
                    self._reply,
                )

            self._status_painted.set()
            if self.target is None:
                return
            center = QPointF(*((v + 0.5) / scale for v in self.target))
            t = min(1.0, (time.perf_counter() - self._began) / 0.24)
            outer_r = 10.0 + t * 18.0
            painter.setPen(QPen(theme.color(theme.MONO_WHITE, round(185 * (1 - t))), 1.6))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(center, outer_r, outer_r)
            tick_pen = QPen(theme.color(theme.MONO_WHITE, 210), 1.0, Qt.SolidLine, Qt.RoundCap)
            painter.setPen(tick_pen)
            cx, cy = center.x(), center.y()
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                painter.drawLine(
                    QPointF(cx + dx * 8.5, cy + dy * 8.5),
                    QPointF(cx + dx * 12.5, cy + dy * 12.5),
                )
            painter.setPen(QPen(theme.color(theme.MONO_WHITE, 235), 1.25))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(center, 6.5, 6.5)
            painter.setPen(Qt.NoPen)
            painter.setBrush(theme.color(theme.MONO_WHITE, 240))
            painter.drawEllipse(center, 3.0, 3.0)
            if self._target_label:
                painter.setFont(self._hint_font)
                tw = painter.fontMetrics().horizontalAdvance(self._target_label)
                tx = min(logical_w - tw - 24, max(8.0, cx + 16.0))
                ty = max(12.0, min(logical_h - 28.0, cy - 11.0))
                tag = QRectF(tx, ty, tw + 14.0, 20.0)
                painter.setPen(QPen(QColor(theme.BORDER), 1.0))
                painter.setBrush(theme.color(theme.BG_SURFACE, 236))
                painter.drawRoundedRect(tag, 10.0, 10.0)
                painter.setPen(QColor(theme.TEXT_PRIMARY))
                painter.drawText(tag, Qt.AlignCenter, self._target_label)
            if t >= 1:
                self._timer.stop()
            if not self._painted.is_set():
                device = painter.deviceTransform().map(center)
                self.drawn = int(device.x()), int(device.y())
                self._first_paint = time.perf_counter()
                self._painted.set()
