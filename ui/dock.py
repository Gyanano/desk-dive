"""Pure monochrome OpenAI Skydive-style fixed-width Dynamic Island + sub-island caption bar."""
import ctypes as ct
from ctypes.wintypes import HWND
import math
import time as _t

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget

from capture.ui_driver import register_ignored_hwnd, unregister_ignored_hwnd
from executor.os_driver import dimensions
from ui import theme
from ui.components import (
    Action,
    IconToolButton,
    SpinnerBadge,
    create_context_menu,
    paint_surface_card,
)
from ui.icons import (
    icon_eraser,
    icon_mic,
    icon_pen,
    icon_power,
    icon_prompt,
    icon_settings,
    icon_stop,
)

_user = ct.WinDLL("user32", use_last_error=True)
_user.GetWindowLongW.argtypes = [HWND, ct.c_int]
_user.SetWindowLongW.argtypes = [HWND, ct.c_int, ct.c_long]
_user.SetWindowPos.argtypes = [HWND, HWND] + [ct.c_int] * 5
_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x80000
_WS_EX_TRANSPARENT = 0x20
_WS_EX_TOOLWINDOW = 0x80
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_APPWINDOW = 0x40000
_CAPTION_REQUIRED = _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE

_ACTIVE_PILL_W = 216
_DORMANT_PILL_W = 280
_PILL_H = 42


class _WaveIndicator(QWidget):
    """Compact 5-bar pure monochrome Skydive waveform; stops its timer when muted/loading (0 CPU)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 18)
        self._mode = "idle"
        self._phase = 0.0
        self._level = 0.0
        self._target_level = 0.0
        self._timer = QTimer(self, interval=50)
        self._timer.timeout.connect(self._tick)

    def set_level(self, level: float):
        self._target_level = max(0.0, min(1.0, float(level)))

    def set_mode(self, mode: str):
        if mode == self._mode:
            return
        self._mode = mode
        if mode in ("muted", "paused", "loading"):
            self._timer.stop()
            self._level = 0.0
            self._target_level = 0.0
        elif not self._timer.isActive():
            self._timer.start()
        self.update()

    def stop(self):
        self._timer.stop()

    def _tick(self):
        step = {"listening": 0.45, "thinking": 0.34, "acting": 0.42, "idle": 0.14}.get(
            self._mode, 0.18
        )
        self._phase = (self._phase + step) % (math.tau * 4)
        if self._target_level > self._level:
            self._level += (self._target_level - self._level) * 0.55
        else:
            self._level += (self._target_level - self._level) * 0.22
        self._target_level *= 0.85
        self.update()
        parent = self.parent()
        if parent is not None and self._mode in ("thinking", "listening"):
            parent.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            palette = {
                "muted": theme.MONO_DIM,
                "loading": theme.MONO_SILVER,
                "idle": theme.MONO_MUTED,
                "listening": theme.MONO_WHITE,
                "thinking": theme.MONO_PRIMARY,
                "acting": theme.MONO_WHITE,
                "paused": theme.MONO_WHITE,
            }
            p.setBrush(QColor(palette.get(self._mode, theme.MONO_SILVER)))
            bar_w = 2.6
            gap = 2.4
            start_x = (self.width() - (5 * bar_w + 4 * gap)) / 2
            mid_y = self.height() / 2
            for i in range(5):
                if self._mode in ("muted", "loading"):
                    h = 3.0
                elif self._mode == "paused":
                    h = 7.0 + (2.5 if i in (1, 3) else 0.0)
                elif self._mode == "idle":
                    amp = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(self._phase + i * 0.7))
                    h = 3.0 + amp * 3.0 + self._level * 7.5 * (1.0 - abs(i - 2) * 0.2)
                elif self._mode == "listening":
                    envelope = 1.0 - abs(i - 2) * 0.18
                    osc = 0.4 + 0.6 * (0.5 + 0.5 * math.sin(self._phase + i * 1.15))
                    drive = max(0.30 * osc, self._level * (0.75 + 0.25 * osc))
                    h = 3.6 + drive * 12.2 * envelope
                elif self._mode == "thinking":
                    amp = 0.5 + 0.5 * math.sin(self._phase - i * 0.9)
                    h = 3.8 + amp * 8.6
                else:  # acting
                    amp = 0.5 + 0.5 * math.sin(self._phase + i * 1.35)
                    h = 4.5 + amp * 8.8
                h = min(15.5, h)
                x = start_x + i * (bar_w + gap)
                p.drawRoundedRect(QRectF(x, mid_y - h / 2, bar_w, h), bar_w / 2, bar_w / 2)


class _PillFrame(QWidget):
    """Obsidian glass Dynamic Island pill with pure monochrome border & breathing highlight."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._border_hex = theme.BORDER
        self._bg_hex = theme.BG_SURFACE
        self._pulse = False
        self.setFixedSize(_ACTIVE_PILL_W, _PILL_H)

    def set_tone(self, bg_hex: str, border_hex: str, *, pulse: bool = False):
        if bg_hex != self._bg_hex or border_hex != self._border_hex or pulse != self._pulse:
            self._bg_hex = bg_hex
            self._border_hex = border_hex
            self._pulse = pulse
            self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            radius = rect.height() / 2
            border_color = QColor(self._border_hex)
            if self._pulse:
                wave = 0.5 + 0.5 * math.sin(_t.monotonic() * 4.2)
                c = round(92 + wave * 112)
                border_color = QColor(c, c, c, 235)
            paint_surface_card(
                p,
                rect,
                radius=radius,
                bg_hex=self._bg_hex,
                bg_alpha=246,
                border_color=border_color,
                border_width=1.05 if self._pulse else 1.0,
                shadow=True,
                specular_inset=14.0,
            )


class _CaptionCard(QWidget):
    """Pure monochrome obsidian card background for the sub-island transcript bar."""

    def paintEvent(self, event):
        with QPainter(self) as p:
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            paint_surface_card(
                p,
                rect,
                radius=12.0,
                bg_hex=theme.BG_SURFACE,
                bg_alpha=242,
                border_color=QColor(theme.BORDER),
                border_width=1.0,
                shadow=True,
                specular_inset=12.0,
            )


class _CaptionBar(QWidget):
    """Click-through monochrome transcript/detail container anchored directly below MicDock."""

    def __init__(self):
        super().__init__(
            None,
            Qt.Tool
            | Qt.WindowStaysOnTopHint
            | Qt.FramelessWindowHint
            | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._hide_timer = QTimer(self, singleShot=True)
        self._hide_timer.timeout.connect(self.clear_caption)
        self._on_change = None

        outer = QHBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 6)
        self._card = _CaptionCard(self)
        outer.addWidget(self._card)

        row = QHBoxLayout(self._card)
        row.setContentsMargins(12, 7, 12, 7)
        row.setSpacing(8)

        self._dot = QLabel()
        self._dot.setFixedSize(6, 6)
        self._dot.setStyleSheet(f"background: {theme.MONO_WHITE}; border-radius: 3px;")
        row.addWidget(self._dot, 0, Qt.AlignVCenter)

        self.label = QLabel("")
        self.label.setFont(theme.ui_font(12))
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(380)
        self.label.setMinimumWidth(110)
        self.label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.label.setStyleSheet(f"color: {theme.MONO_PRIMARY}; background: transparent;")
        row.addWidget(self.label, 1)

    def _apply_native_styles(self):
        hwnd = int(self.winId())
        style = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        new_style = (style | _CAPTION_REQUIRED) & ~_WS_EX_APPWINDOW
        _user.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_style)
        register_ignored_hwnd(hwnd)

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_native_styles()

    def closeEvent(self, event):
        self._hide_timer.stop()
        unregister_ignored_hwnd(int(self.winId()))
        super().closeEvent(event)

    def show_text(self, text: str, *, partial: bool = False, auto_hide_ms: int = 0):
        cleaned = (text or "").strip()
        if not cleaned:
            self.clear_caption()
            return
        self._hide_timer.stop()
        if partial:
            self._dot.setStyleSheet(f"background: {theme.MONO_SILVER}; border-radius: 3px;")
            self.label.setStyleSheet(f"color: {theme.MONO_SILVER}; background: transparent;")
            stem = cleaned.rstrip(".… ")
            display = f"{stem}…" if stem else cleaned
        else:
            self._dot.setStyleSheet(f"background: {theme.MONO_WHITE}; border-radius: 3px;")
            self.label.setStyleSheet(f"color: {theme.MONO_WHITE}; background: transparent;")
            display = cleaned
        self.label.setText(display)
        fm = self.label.fontMetrics()
        natural_w = min(400, max(120, fm.horizontalAdvance(display) + 8))
        self.label.setFixedWidth(natural_w)
        self.adjustSize()
        self.show()
        self.update()
        if self._on_change:
            self._on_change(self.height())
        if auto_hide_ms > 0:
            self._hide_timer.start(auto_hide_ms)

    def clear_caption(self):
        self._hide_timer.stop()
        was_visible = self.isVisible() or bool(self.label.text())
        self.label.setText("")
        self.hide()
        if was_visible and self._on_change:
            self._on_change(0)


def _clean_detail(state: str, detail: str | None) -> str:
    if not detail:
        return ""
    text = detail.strip()
    if "·" in text:
        parts = [part.strip() for part in text.split("·") if part.strip()]
        if len(parts) >= 2:
            head, tail = parts[0], parts[1]
            if state == "ACTING" and not any(k in tail for k in ("Esc", "接管")):
                return tail[:36]
            if state == "THINKING" and not any(k in tail for k in ("Esc", "接管")):
                return tail[:36]
            if state == "LOADING":
                return head[:28]
    if state == "PAUSED":
        return text.split("    ")[0][:40]
    if state == "LOADING":
        return text.split("    ")[0][:28]
    return ""


class MicDock(QWidget):
    """Fixed-width pure monochrome Skydive Dynamic Island with dedicated sub-island caption bar."""

    def __init__(self, *, on_toggle_mic=None, on_cancel=None, on_open_prompt=None,
                 on_confirm=None, on_open_settings=None, on_quit=None,
                 on_toggle_draw=None, on_clear_annotations=None,
                 on_caption_change=None, initial_state: str = "IDLE"):
        super().__init__(
            None,
            Qt.Tool | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._on_toggle_mic = on_toggle_mic
        self._on_cancel = on_cancel
        self._on_open_prompt = on_open_prompt
        self._on_confirm = on_confirm
        self._on_open_settings = on_open_settings
        self._on_quit = on_quit
        self._on_toggle_draw = on_toggle_draw
        self._on_clear_annotations = on_clear_annotations
        self._on_caption_change = on_caption_change
        self._drag_origin = None
        self._user_moved = False
        self._listening = True
        self._busy = False
        self._drawing = False
        self._has_ink = False
        self._state = initial_state or "IDLE"
        self._input_hovered = False
        self._anchor_center_x = None

        self.caption_bar = _CaptionBar()
        self.caption_label = self.caption_bar.label
        self.caption_bar._on_change = self._handle_caption_height_change

        self._container = _PillFrame(self)
        self._container.setObjectName("dockPill")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.addWidget(self._container)

        inner = QHBoxLayout(self._container)
        inner.setContentsMargins(6, 5, 8, 5)
        inner.setSpacing(6)

        self.mic_btn = QPushButton()
        self.mic_btn.setFixedSize(30, 30)
        self.mic_btn.setIconSize(QSize(17, 17))
        self.mic_btn.setCursor(Qt.PointingHandCursor)
        self.mic_btn.setFocusPolicy(Qt.NoFocus)
        self.mic_btn.clicked.connect(self._handle_toggle)
        inner.addWidget(self.mic_btn)

        # Fixed visualizer slot so Spinner <-> Waveform never shifts surrounding items.
        self._viz_slot = QWidget(self._container)
        self._viz_slot.setFixedSize(26, 18)
        viz_lay = QHBoxLayout(self._viz_slot)
        viz_lay.setContentsMargins(0, 0, 0, 0)
        viz_lay.setSpacing(0)

        self._spinner = SpinnerBadge(17, self._viz_slot)
        self._spinner.hide()
        viz_lay.addWidget(self._spinner, 0, Qt.AlignCenter)

        self._wave = _WaveIndicator(self._viz_slot)
        viz_lay.addWidget(self._wave, 0, Qt.AlignCenter)
        inner.addWidget(self._viz_slot)

        self.status_label = QLabel("就绪")
        self.status_label.setFont(theme.ui_font(12))
        self.status_label.setStyleSheet(f"color: {theme.MONO_PRIMARY}; background: transparent;")
        self.status_label.setFixedWidth(48)
        self.status_label.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        inner.addWidget(self.status_label)

        self.input_bar = QPushButton("输入指令...")
        self.input_bar.setFont(theme.ui_font(13))
        self.input_bar.setFixedHeight(30)
        self.input_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.input_bar.setCursor(Qt.IBeamCursor)
        self.input_bar.setFocusPolicy(Qt.NoFocus)
        self.input_bar.setToolTip("输入文本指令 (F8)")
        self.input_bar.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {theme.MONO_MUTED};"
            f" border: none; padding: 0 4px; text-align: left; }}"
            f"QPushButton:hover {{ background: transparent; color: {theme.MONO_PRIMARY}; }}"
            f"QPushButton:pressed {{ background: transparent; color: {theme.MONO_WHITE}; }}"
        )
        self.input_bar.installEventFilter(self)
        self.input_bar.clicked.connect(self._handle_open_prompt)
        self.input_bar.hide()
        inner.addWidget(self.input_bar, 1)

        self._spacer = QWidget(self._container)
        self._spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self._spacer.setMinimumWidth(0)
        self._spacer.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._spacer.setStyleSheet("background: transparent;")
        inner.addWidget(self._spacer, 1)

        self._dormant_sep = QFrame(self._container)
        self._dormant_sep.setFixedSize(1, 14)
        self._dormant_sep.setStyleSheet("background: #242424; border: none;")
        self._dormant_sep.hide()
        inner.addWidget(self._dormant_sep, 0, Qt.AlignVCenter)

        self.draw_btn = IconToolButton(
            icon_pen(theme.MONO_SILVER, 15),
            tooltip="屏幕标注 (Alt+D)",
            size=26,
            icon_size=15,
            radius=13,
            no_focus=True,
            parent=self._container,
        )
        self.draw_btn.clicked.connect(self._handle_toggle_draw)
        inner.addWidget(self.draw_btn)

        self.settings_btn = IconToolButton(
            icon_settings(theme.MONO_SILVER, 15),
            tooltip="偏好设置",
            size=26,
            icon_size=15,
            radius=13,
            no_focus=True,
            parent=self._container,
        )
        self.settings_btn.clicked.connect(self._handle_open_settings)
        inner.addWidget(self.settings_btn)

        self.confirm_btn = QPushButton("确认")
        self.confirm_btn.setFont(theme.ui_font(11))
        self.confirm_btn.setFixedHeight(26)
        self.confirm_btn.setCursor(Qt.PointingHandCursor)
        self.confirm_btn.setFocusPolicy(Qt.NoFocus)
        self.confirm_btn.setToolTip("允许执行 (F7)")
        self.confirm_btn.setStyleSheet(
            f"QPushButton {{ background: {theme.INVERTED_BG}; color: {theme.INVERTED_FG};"
            f" border: none; border-radius: 13px; padding: 0 10px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {theme.INVERTED_HOVER}; }}"
        )
        self.confirm_btn.clicked.connect(self._handle_confirm)
        self.confirm_btn.hide()
        inner.addWidget(self.confirm_btn)

        # Authentic Skydive circular monochrome stop button (no text)
        self.stop_btn = QPushButton()
        self.stop_btn.setFixedSize(28, 28)
        self.stop_btn.setIconSize(QSize(13, 13))
        self.stop_btn.setCursor(Qt.PointingHandCursor)
        self.stop_btn.setFocusPolicy(Qt.NoFocus)
        self.stop_btn.setToolTip("停止 (Esc)")
        self.stop_btn.clicked.connect(self._handle_cancel)
        self.stop_btn.hide()
        inner.addWidget(self.stop_btn)

        self._apply_mic_style()
        self._apply_stop_style()
        self.set_agent_state(self._state)
        self._place_top_center()

    @property
    def caption_visible(self) -> bool:
        return self.caption_bar.isVisible()

    def bind_callbacks(self, *, on_toggle_mic=None, on_cancel=None, on_open_prompt=None,
                       on_confirm=None, on_open_settings=None, on_quit=None,
                       on_toggle_draw=None, on_clear_annotations=None,
                       on_caption_change=None):
        if on_toggle_mic is not None:
            self._on_toggle_mic = on_toggle_mic
        if on_cancel is not None:
            self._on_cancel = on_cancel
        if on_open_prompt is not None:
            self._on_open_prompt = on_open_prompt
        if on_confirm is not None:
            self._on_confirm = on_confirm
        if on_open_settings is not None:
            self._on_open_settings = on_open_settings
        if on_quit is not None:
            self._on_quit = on_quit
        if on_toggle_draw is not None:
            self._on_toggle_draw = on_toggle_draw
        if on_clear_annotations is not None:
            self._on_clear_annotations = on_clear_annotations
        if on_caption_change is not None:
            self._on_caption_change = on_caption_change
        self._apply_mic_style()
        self._apply_draw_style()
        self._sync_layout_mode()
        self._recenter_if_unmoved()

    def _place_top_center(self):
        w, _ = dimensions()
        scale = self.devicePixelRatioF() or 1.0
        lw = int(w / scale)
        self._anchor_center_x = lw // 2
        self._user_moved = False
        x = max(12, (lw - self.width()) // 2)
        self.move(x, 10)
        self._position_caption()

    def _place_bottom_center(self):
        self._place_top_center()

    def _recenter_if_unmoved(self):
        self.adjustSize()
        if not self._user_moved and self._anchor_center_x is not None:
            w, _ = dimensions()
            scale = self.devicePixelRatioF() or 1.0
            lw = int(w / scale)
            x = max(12, min(lw - self.width() - 12, self._anchor_center_x - self.width() // 2))
            self.move(x, self.y())
        self._position_caption()

    def _position_caption(self):
        if not hasattr(self, "caption_bar"):
            return
        center_x = self.x() + self.width() // 2
        cap_w = self.caption_bar.width()
        w, _ = dimensions()
        scale = self.devicePixelRatioF() or 1.0
        lw = int(w / scale)
        cx = max(12, min(lw - cap_w - 12, center_x - cap_w // 2))
        cy = self.y() + self.height() + 2
        self.caption_bar.move(cx, cy)

    def _handle_caption_height_change(self, height: int):
        self._position_caption()
        if self._on_caption_change:
            self._on_caption_change(height)

    def _apply_native_styles(self):
        hwnd = int(self.winId())
        style = _user.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        new_style = (style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW) & ~_WS_EX_APPWINDOW
        _user.SetWindowLongW(hwnd, _GWL_EXSTYLE, new_style)
        register_ignored_hwnd(hwnd)

    def moveEvent(self, event):
        super().moveEvent(event)
        self._position_caption()

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_native_styles()
        self._sync_visuals()
        self._position_caption()

    def closeEvent(self, event):
        self._wave.stop()
        self._spinner.stop()
        self.caption_bar.close()
        unregister_ignored_hwnd(int(self.winId()))
        super().closeEvent(event)

    def eventFilter(self, obj, event):
        if obj is self.input_bar:
            etype = event.type()
            if etype == QEvent.Enter:
                self._input_hovered = True
                self._sync_visuals()
            elif etype in (QEvent.Leave, QEvent.Hide):
                self._input_hovered = False
                self._sync_visuals()
        return super().eventFilter(obj, event)

    def _apply_mic_style(self):
        loading = self._state == "LOADING"
        active = self._listening and not loading
        mic_color = theme.INVERTED_FG if active else theme.MONO_SILVER
        self.mic_btn.setIcon(icon_mic(active, 17, dot=False, color=mic_color))
        self.mic_btn.setEnabled(not loading)
        if loading:
            self.mic_btn.setToolTip("正在初始化...")
            self.mic_btn.setStyleSheet(
                "QPushButton { background: #181818; border: none; border-radius: 15px; }"
            )
        elif self._listening:
            self.mic_btn.setToolTip("点击静音并进入输入框模式")
            self.mic_btn.setStyleSheet(
                f"QPushButton {{ background: {theme.INVERTED_BG}; border: none; border-radius: 15px; }}"
                f"QPushButton:hover {{ background: {theme.INVERTED_HOVER}; }}"
            )
        else:
            self.mic_btn.setToolTip("已暂停画面监控 · 点击恢复持续语音")
            self.mic_btn.setStyleSheet(
                "QPushButton { background: #1a1a1a; border: none; border-radius: 15px; }"
                "QPushButton:hover { background: #262626; }"
            )

    def _apply_stop_style(self):
        if self._state == "PAUSED":
            self.stop_btn.setFixedSize(26, 26)
            self.stop_btn.setIcon(icon_stop(theme.MONO_PRIMARY, 12))
            self.stop_btn.setStyleSheet(
                f"QPushButton {{ background: {theme.BG_HOVER}; border: 1px solid {theme.BORDER_HOVER};"
                f" border-radius: 13px; padding: 0; }}"
                f"QPushButton:hover {{ background: #2e2e2e; }}"
            )
        else:
            self.stop_btn.setFixedSize(28, 28)
            self.stop_btn.setIcon(icon_stop(theme.INVERTED_FG, 13))
            self.stop_btn.setStyleSheet(
                f"QPushButton {{ background: {theme.INVERTED_BG}; border: none;"
                f" border-radius: 14px; padding: 0; }}"
                f"QPushButton:hover {{ background: {theme.INVERTED_HOVER}; }}"
            )

    def _apply_draw_style(self):
        if self._drawing:
            self.draw_btn.setIcon(icon_pen(theme.INVERTED_FG, 15))
            self.draw_btn.setStyleSheet(
                f"TransparentToolButton {{ background: {theme.INVERTED_BG}; border: none;"
                f" border-radius: 13px; padding: 0; }}"
                f"TransparentToolButton:hover {{ background: {theme.INVERTED_HOVER}; }}"
            )
        elif self._has_ink:
            self.draw_btn.setIcon(icon_pen(theme.MONO_WHITE, 15))
            self.draw_btn.setStyleSheet(
                f"TransparentToolButton {{ background: {theme.BG_HOVER}; border: 1px solid {theme.MONO_DIM};"
                f" border-radius: 13px; padding: 0; }}"
                f"TransparentToolButton:hover {{ background: #2a2a2a; }}"
            )
        else:
            self.draw_btn.setIcon(icon_pen(theme.MONO_SILVER, 15))
            self.draw_btn.setStyleSheet(
                f"TransparentToolButton {{ background: transparent; border: 1px solid transparent;"
                f" border-radius: 13px; padding: 0; }}"
                f"TransparentToolButton:hover {{ background: {theme.BG_HOVER};"
                f" border-color: {theme.BORDER}; }}"
            )

    def _sync_layout_mode(self):
        loading = self._state == "LOADING"
        dormant = (not self._listening) and (not self._busy) and (not loading)
        target_w = _DORMANT_PILL_W if dormant else _ACTIVE_PILL_W
        self._container.setFixedSize(target_w, _PILL_H)

        self._viz_slot.setVisible(not dormant)
        self._spinner.setVisible(loading)
        if loading:
            self._spinner.start()
        else:
            self._spinner.stop()
        self._wave.setVisible((not dormant) and (not loading))
        self.status_label.setVisible(not dormant)
        self.input_bar.setVisible(dormant)
        self._spacer.setVisible(not dormant)
        if not dormant and self._input_hovered:
            self._input_hovered = False
        draw_vis = bool(self._on_toggle_draw) and not loading and not self._busy
        settings_vis = bool(self._on_open_settings) and not self._busy
        self._dormant_sep.setVisible(dormant and (draw_vis or settings_vis))
        self.draw_btn.setVisible(draw_vis)
        self.settings_btn.setVisible(settings_vis)
        self.confirm_btn.setVisible(self._state == "PAUSED")
        self.stop_btn.setVisible(self._busy)

    def _sync_visuals(self):
        if self._state == "LOADING":
            self._wave.set_mode("loading")
            self._container.set_tone(theme.BG_SURFACE, theme.MONO_DIM, pulse=True)
        elif self._state == "PAUSED":
            self._wave.set_mode("paused")
            self._container.set_tone(theme.BG_SURFACE, theme.MONO_WHITE, pulse=False)
        elif self._state == "THINKING":
            self._wave.set_mode("thinking")
            self._container.set_tone(theme.BG_SURFACE, theme.MONO_DIM, pulse=True)
        elif self._state == "ACTING":
            self._wave.set_mode("acting")
            self._container.set_tone(theme.BG_SURFACE, theme.BORDER_HOVER, pulse=False)
        elif self._state == "LISTENING":
            self._wave.set_mode("listening")
            self._container.set_tone(theme.BG_SURFACE, theme.MONO_DIM, pulse=True)
        elif self._listening:
            self._wave.set_mode("idle")
            self._container.set_tone(theme.BG_SURFACE, theme.BORDER, pulse=False)
        else:
            self._wave.set_mode("muted")
            border = "#404040" if self._input_hovered else theme.BORDER
            self._container.set_tone(theme.BG_SURFACE, border, pulse=False)

    def set_draw_state(self, drawing: bool, has_ink: bool):
        self._drawing = bool(drawing)
        self._has_ink = bool(has_ink)
        self._apply_draw_style()

    def _handle_toggle(self):
        if self._on_toggle_mic and self._state != "LOADING":
            self._on_toggle_mic()

    def _handle_cancel(self):
        if self._on_cancel:
            self._on_cancel()

    def _handle_open_prompt(self):
        if self._on_open_prompt:
            self._on_open_prompt()

    def _handle_confirm(self):
        if self._on_confirm:
            self._on_confirm()

    def _handle_open_settings(self):
        if self._on_open_settings:
            self._on_open_settings()

    def _handle_toggle_draw(self):
        if self._on_toggle_draw:
            self._on_toggle_draw()

    def set_audio_level(self, level: float):
        self._wave.set_level(level)

    def clear_caption(self):
        self.caption_bar.clear_caption()

    def set_transcript(self, text: str, *, partial: bool = False):
        """Show live streaming or finalized speech in the dedicated sub-island container."""
        cleaned = (text or "").strip()
        if not cleaned or not self._listening:
            return
        self.caption_bar.show_text(
            cleaned,
            partial=partial,
            auto_hide_ms=0 if partial else 3500,
        )
        self._position_caption()

    def set_mic(self, listening):
        self._listening = bool(listening)
        self._apply_mic_style()
        if not self._listening:
            self.clear_caption()
        if not self._busy and self._state != "LOADING":
            self.status_label.setText("就绪" if self._listening else "已静音")
        self._sync_layout_mode()
        self._sync_visuals()
        self._recenter_if_unmoved()

    def set_agent_state(self, state, detail=None):
        self._state = state or "IDLE"
        self._busy = self._state in ("THINKING", "ACTING", "PAUSED")
        labels = {
            "IDLE": "就绪" if self._listening else "已静音",
            "LISTENING": "聆听",
            "THINKING": "思考",
            "ACTING": "执行",
            "PAUSED": "待确认",
            "LOADING": "启动中",
        }
        self.status_label.setText(labels.get(self._state, self._state[:4]))
        concise = _clean_detail(self._state, detail)
        if concise and self._state in ("LOADING", "THINKING", "ACTING", "PAUSED"):
            self.caption_bar.show_text(concise, partial=(self._state == "LOADING"))
        elif self._state == "IDLE":
            if self.caption_bar.isVisible():
                self.caption_bar._hide_timer.start(1800)
        self._apply_mic_style()
        self._apply_stop_style()
        self._sync_layout_mode()
        self._sync_visuals()
        self._recenter_if_unmoved()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._place_top_center()
            event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None and (event.buttons() & Qt.LeftButton):
            self._user_moved = True
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            self._position_caption()
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_origin = None
        event.accept()

    def contextMenuEvent(self, event):
        if not (self._on_open_settings or self._on_quit or self._on_toggle_mic or self._on_open_prompt):
            return
        menu = create_context_menu(self)
        if self._on_toggle_mic and self._state != "LOADING":
            label = "切换为静默输入框" if self._listening else "恢复持续语音"
            act_mic = Action(icon_mic(not self._listening, 15, dot=False, color=theme.TEXT_PRIMARY), label)
            act_mic.triggered.connect(self._on_toggle_mic)
            menu.addAction(act_mic)
        if self._on_open_prompt and self._state != "LOADING":
            act_prompt = Action(icon_prompt(theme.TEXT_PRIMARY, 15), "文本指令 (F8)")
            act_prompt.triggered.connect(self._on_open_prompt)
            menu.addAction(act_prompt)
        if self._on_toggle_draw and self._state != "LOADING":
            label = "结束屏幕标注 (Alt+D)" if self._drawing else "屏幕标注画笔 (Alt+D)"
            act_draw = Action(icon_pen(theme.TEXT_PRIMARY, 15), label)
            act_draw.triggered.connect(self._on_toggle_draw)
            menu.addAction(act_draw)
        if self._on_clear_annotations and self._state != "LOADING":
            act_clr = Action(icon_eraser(theme.TEXT_PRIMARY, 15), "清除屏幕标注")
            act_clr.triggered.connect(self._on_clear_annotations)
            menu.addAction(act_clr)
        if self._on_open_settings:
            menu.addSeparator()
            act_cfg = Action(icon_settings(theme.TEXT_PRIMARY, 15), "偏好设置...")
            act_cfg.triggered.connect(self._on_open_settings)
            menu.addAction(act_cfg)
        if self._on_quit:
            act_quit = Action(icon_power(theme.MONO_SILVER, 15), "退出 DeskDive (F9)")
            act_quit.triggered.connect(self._on_quit)
            menu.addAction(act_quit)
        menu.exec(event.globalPos())
