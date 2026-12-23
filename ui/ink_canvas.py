"""MiniSkydive-style interactive screen ink canvas (Alt+D toggle, click-through when viewing)."""
import ctypes as ct
from ctypes.wintypes import HWND, RECT
from dataclasses import dataclass
import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QWidget

from capture.ui_driver import register_ignored_hwnd, unregister_ignored_hwnd
from executor.os_driver import dimensions
from ui import theme
from ui.components import IconToolButton, paint_surface_card
from ui.icons import (
    icon_arrow_tool,
    icon_check,
    icon_circle_tool,
    icon_eraser,
    icon_pen,
    icon_rect_tool,
    icon_undo,
)

_user = ct.WinDLL("user32", use_last_error=True)
_user.GetWindowLongW.argtypes = [HWND, ct.c_int]
_user.SetWindowLongW.argtypes = [HWND, ct.c_int, ct.c_long]
_user.SetWindowPos.argtypes = [HWND, HWND] + [ct.c_int] * 5
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x80
_WS_EX_LAYERED = 0x80000
_WS_EX_TRANSPARENT = 0x20
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_APPWINDOW = 0x40000

INK_PALETTE = (
    ("white", "#ffffff"),
    ("silver", "#a3a3a3"),
    ("black", "#171717"),
    ("red", "#ff4d4f"),
)


@dataclass
class InkStroke:
    tool: str  # "pen" | "arrow" | "rect" | "circle"
    color: str
    points: list[QPointF]
    width: float = 3.5

    def draw(self, painter: QPainter):
        if not self.points:
            return
        accent = QColor(self.color)
        p0 = self.points[0]
        p1 = self.points[-1]

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if self.tool == "pen":
            if len(self.points) == 1:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(0, 0, 0, 150))
                painter.drawEllipse(p0, self.width * 0.9, self.width * 0.9)
                painter.setBrush(accent)
                painter.drawEllipse(p0, self.width * 0.6, self.width * 0.6)
            else:
                path = QPainterPath(p0)
                for i in range(1, len(self.points) - 1):
                    mid = (self.points[i] + self.points[i + 1]) / 2.0
                    path.quadTo(self.points[i], mid)
                path.lineTo(p1)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(QColor(0, 0, 0, 155), self.width + 3.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.drawPath(path)
                painter.setPen(QPen(accent, self.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.drawPath(path)
        elif self.tool == "rect":
            rect = QRectF(p0, p1).normalized()
            fill = QColor(accent)
            fill.setAlpha(24)
            painter.setPen(QPen(QColor(0, 0, 0, 150), self.width + 2.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect, 8.0, 8.0)
            painter.setPen(QPen(accent, self.width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 8.0, 8.0)
        elif self.tool == "circle":
            rect = QRectF(p0, p1).normalized()
            fill = QColor(accent)
            fill.setAlpha(24)
            painter.setPen(QPen(QColor(0, 0, 0, 150), self.width + 2.8))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(rect)
            painter.setPen(QPen(accent, self.width))
            painter.setBrush(fill)
            painter.drawEllipse(rect)
        elif self.tool == "arrow":
            dx, dy = p1.x() - p0.x(), p1.y() - p0.y()
            dist = math.hypot(dx, dy)
            if dist >= 3.0:
                angle = math.atan2(dy, dx)
                painter.setPen(QPen(QColor(0, 0, 0, 155), self.width + 3.0, Qt.SolidLine, Qt.RoundCap))
                painter.drawLine(p0, p1)
                painter.setPen(QPen(accent, self.width, Qt.SolidLine, Qt.RoundCap))
                painter.drawLine(p0, p1)
                head_len = max(12.0, self.width * 4.0)
                head_a = 0.48
                hl = QPointF(p1.x() - head_len * math.cos(angle - head_a),
                             p1.y() - head_len * math.sin(angle - head_a))
                hr = QPointF(p1.x() - head_len * math.cos(angle + head_a),
                             p1.y() - head_len * math.sin(angle + head_a))
                head = QPainterPath(p1)
                head.lineTo(hl)
                head.lineTo(hr)
                head.closeSubpath()
                painter.setPen(QPen(QColor(0, 0, 0, 140), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(accent)
                painter.drawPath(head)
        painter.restore()


class _InkToolbar(QWidget):
    """Compact floating Skydive toolbar displayed below MicDock while drawing."""

    def __init__(self, canvas: "InkCanvas"):
        super().__init__(
            None,
            Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._canvas = canvas
        self._tool_btns: dict[str, IconToolButton] = {}
        self._color_btns: dict[str, QPushButton] = {}

        outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 6, 8, 8)
        self._card = _ToolbarPill(self)
        outer.addWidget(self._card)

        row = QHBoxLayout(self._card)
        row.setContentsMargins(8, 5, 8, 5)
        row.setSpacing(4)

        for key, factory, tip in (
            ("pen", icon_pen, "自由画笔"),
            ("arrow", icon_arrow_tool, "箭头标注"),
            ("rect", icon_rect_tool, "框选矩形"),
            ("circle", icon_circle_tool, "圆圈标注"),
        ):
            btn = IconToolButton(
                factory(theme.TEXT_SECONDARY, 15),
                tooltip=tip, size=26, icon_size=15, radius=6, no_focus=True, parent=self._card,
            )
            btn.clicked.connect(lambda _=False, k=key: self._canvas.set_tool(k))
            self._tool_btns[key] = btn
            row.addWidget(btn)

        sep1 = QFrame(self._card)
        sep1.setFixedSize(1, 16)
        sep1.setStyleSheet(f"background: {theme.BORDER_SUBTLE}; border: none;")
        row.addWidget(sep1)

        for name, hex_color in INK_PALETTE:
            dot = QPushButton(self._card)
            dot.setFixedSize(18, 18)
            dot.setCursor(Qt.PointingHandCursor)
            dot.setFocusPolicy(Qt.NoFocus)
            dot.clicked.connect(lambda _=False, c=hex_color: self._canvas.set_color(c))
            self._color_btns[hex_color] = dot
            row.addWidget(dot)

        sep2 = QFrame(self._card)
        sep2.setFixedSize(1, 16)
        sep2.setStyleSheet(f"background: {theme.BORDER_SUBTLE}; border: none;")
        row.addWidget(sep2)

        undo_btn = IconToolButton(
            icon_undo(theme.TEXT_SECONDARY, 15),
            tooltip="撤销上一笔", size=26, icon_size=15, radius=6, no_focus=True, parent=self._card,
        )
        undo_btn.clicked.connect(self._canvas.undo)
        row.addWidget(undo_btn)

        clear_btn = IconToolButton(
            icon_eraser(theme.TEXT_SECONDARY, 15),
            tooltip="清空标注", size=26, icon_size=15, radius=6, no_focus=True, parent=self._card,
        )
        clear_btn.clicked.connect(self._canvas.clear)
        row.addWidget(clear_btn)

        done_btn = QPushButton("完成")
        done_btn.setIcon(icon_check(theme.INVERTED_FG, 12))
        done_btn.setIconSize(QSize(12, 12))
        done_btn.setFont(theme.ui_font(11))
        done_btn.setFixedHeight(24)
        done_btn.setCursor(Qt.PointingHandCursor)
        done_btn.setFocusPolicy(Qt.NoFocus)
        done_btn.setStyleSheet(
            f"QPushButton {{ background: {theme.INVERTED_BG}; color: {theme.INVERTED_FG};"
            f" border: none; border-radius: 12px; padding: 0 10px; }}"
            f"QPushButton:hover {{ background: {theme.INVERTED_HOVER}; }}"
        )
        done_btn.clicked.connect(lambda: self._canvas.set_drawing(False))
        row.addWidget(done_btn)

        self.sync_selection("pen", "#ffffff")
        self.adjustSize()
        self._place()

    def _place(self):
        w, _ = dimensions()
        scale = self.devicePixelRatioF() or 1.0
        lw = int(w / scale)
        x = max(12, (lw - self.width()) // 2)
        self.move(x, 66)

    def sync_selection(self, tool: str, color_hex: str):
        for key, btn in self._tool_btns.items():
            active = key == tool
            bg = theme.INVERTED_BG if active else "transparent"
            bd = theme.INVERTED_BG if active else "transparent"
            btn.setStyleSheet(
                f"TransparentToolButton {{ background: {bg}; border: 1px solid {bd}; border-radius: 6px; padding: 0; }}"
                f"TransparentToolButton:hover {{ background: {theme.INVERTED_HOVER if active else theme.BG_HOVER};"
                f" border-color: {theme.INVERTED_HOVER if active else theme.BORDER}; }}"
            )
            fg = theme.INVERTED_FG if active else theme.MONO_SILVER
            icon_map = {
                "pen": icon_pen(fg, 15),
                "arrow": icon_arrow_tool(fg, 15),
                "rect": icon_rect_tool(fg, 15),
                "circle": icon_circle_tool(fg, 15),
            }
            btn.setIcon(icon_map[key])

        for hex_color, dot in self._color_btns.items():
            active = hex_color.lower() == color_hex.lower()
            ring = "#ffffff" if active else "#3a3a3a"
            dot.setStyleSheet(
                f"QPushButton {{ background: {hex_color}; border: 2px solid {ring}; border-radius: 9px; }}"
            )

    def showEvent(self, event):
        super().showEvent(event)
        hwnd = int(self.winId())
        style = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        _user.SetWindowLongW(hwnd, _GWL_EXSTYLE, (style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW) & ~_WS_EX_APPWINDOW)
        register_ignored_hwnd(hwnd)
        self._place()

    def closeEvent(self, event):
        unregister_ignored_hwnd(int(self.winId()))
        super().closeEvent(event)


class _ToolbarPill(QWidget):
    def paintEvent(self, event):
        with QPainter(self) as p:
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            paint_surface_card(
                p, rect, radius=rect.height() / 2, bg_hex=theme.BG_SURFACE,
                bg_alpha=246, border_color=QColor(theme.BORDER), shadow=True, specular_inset=12.0,
            )


class InkCanvas(QWidget):
    """Full-screen user ink overlay: interactive when drawing, click-through when displaying."""

    def __init__(self, *, on_state_change=None):
        super().__init__(
            None,
            Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._on_state_change = on_state_change
        self._drawing = False
        self._tool = "pen"
        self._color = "#ffffff"
        self._strokes: list[InkStroke] = []
        self._current: InkStroke | None = None
        self._toolbar = _InkToolbar(self)
        self._bounds = dimensions()
        self._sync_geometry()

    @property
    def is_drawing(self) -> bool:
        return self._drawing

    def has_ink(self) -> bool:
        return bool(self._strokes or self._current)

    def _sync_geometry(self):
        self._bounds = dimensions()
        w, h = self._bounds
        scale = self.devicePixelRatioF() or 1.0
        self.setGeometry(0, 0, math.ceil(w / scale), math.ceil(h / scale))

    def _apply_click_through(self, click_through: bool):
        hwnd = int(self.winId())
        style = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        base = (style | _WS_EX_LAYERED | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE) & ~_WS_EX_APPWINDOW
        new_style = (base | _WS_EX_TRANSPARENT) if click_through else (base & ~_WS_EX_TRANSPARENT)
        _user.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_style)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, click_through)
        w, h = self._bounds
        _user.SetWindowPos(hwnd, -1, 0, 0, w, h, 0x10 | 0x20)  # NOACTIVATE | FRAMECHANGED

    def _notify(self):
        if self._on_state_change:
            self._on_state_change(self._drawing, self.has_ink())

    def set_tool(self, tool: str):
        if tool in ("pen", "arrow", "rect", "circle"):
            self._tool = tool
            self._toolbar.sync_selection(self._tool, self._color)

    def set_color(self, color_hex: str):
        self._color = color_hex
        self._toolbar.sync_selection(self._tool, self._color)

    def set_drawing(self, enabled: bool):
        target = bool(enabled)
        if target == self._drawing:
            return
        self._drawing = target
        self._current = None
        if target:
            self._sync_geometry()
            self.setCursor(Qt.CrossCursor)
            self.show()
            self._apply_click_through(False)
            self._toolbar.show()
            self._toolbar.raise_()
        else:
            self.unsetCursor()
            self._toolbar.hide()
            if self.has_ink():
                self._apply_click_through(True)
                self.show()
            else:
                self._apply_click_through(True)
                self.hide()
        self.update()
        self._notify()

    def toggle_drawing(self) -> bool:
        self.set_drawing(not self._drawing)
        return self._drawing

    def undo(self):
        if self._strokes:
            self._strokes.pop()
            self.update()
            self._notify()

    def clear(self):
        had = self.has_ink()
        self._strokes.clear()
        self._current = None
        if not self._drawing:
            self._apply_click_through(True)
            self.hide()
        self.update()
        if had or self._drawing:
            self._notify()

    def mousePressEvent(self, event):
        if self._drawing and event.button() == Qt.LeftButton:
            pt = event.position()
            self._current = InkStroke(self._tool, self._color, [pt])
            self.update()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drawing and self._current is not None and (event.buttons() & Qt.LeftButton):
            pt = event.position()
            if self._current.tool == "pen":
                self._current.points.append(pt)
            else:
                if len(self._current.points) == 1:
                    self._current.points.append(pt)
                else:
                    self._current.points[-1] = pt
            self.update()
            event.accept()

    def mouseReleaseEvent(self, event):
        if self._drawing and self._current is not None and event.button() == Qt.LeftButton:
            stroke = self._current
            self._current = None
            if len(stroke.points) >= 1:
                self._strokes.append(stroke)
            self.update()
            self._notify()
            event.accept()

    def paintEvent(self, event):
        with QPainter(self) as p:
            if self._drawing:
                # Neutral subtle translucent hit-capture film so clicks route to InkCanvas.
                p.fillRect(self.rect(), QColor(255, 255, 255, 6))
            for stroke in self._strokes:
                stroke.draw(p)
            if self._current is not None:
                self._current.draw(p)

    def showEvent(self, event):
        super().showEvent(event)
        register_ignored_hwnd(int(self.winId()))

    def closeEvent(self, event):
        self._toolbar.close()
        unregister_ignored_hwnd(int(self.winId()))
        super().closeEvent(event)

    def shutdown(self):
        self._drawing = False
        self._toolbar.close()
        self._toolbar.deleteLater()
        self.close()
        self.deleteLater()
