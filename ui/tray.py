"""Monochrome DeskDive geometric app icon, Windows .ico generator, and system tray controller."""
from pathlib import Path
import struct

from PySide6.QtCore import QBuffer, QIODevice, QObject, QRectF, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSystemTrayIcon

from ui import theme
from ui.components import create_tray_qmenu
from ui.icons import icon_eraser, icon_export, icon_mic, icon_pen, icon_power, icon_prompt, icon_settings


def render_app_pixmap(size: int = 64) -> QPixmap:
    """Render the DeskDive pure monochrome geometric 'D' emblem."""
    px = QPixmap(size, size)
    px.fill(Qt.transparent)
    s = float(size)
    with QPainter(px) as p:
        p.setRenderHint(QPainter.Antialiasing)
        pad = s * 0.06
        rect = QRectF(pad, pad, s - 2 * pad, s - 2 * pad)
        radius = s * 0.24
        p.setPen(QPen(QColor(theme.BORDER), max(1.0, s * 0.03)))
        p.setBrush(QColor(theme.BG_SURFACE))
        p.drawRoundedRect(rect, radius, radius)

        # Outer monochrome 'D' silhouette
        outer = QPainterPath()
        outer.moveTo(s * 0.30, s * 0.24)
        outer.lineTo(s * 0.50, s * 0.24)
        outer.cubicTo(s * 0.72, s * 0.24, s * 0.74, s * 0.76, s * 0.50, s * 0.76)
        outer.lineTo(s * 0.30, s * 0.76)
        outer.closeSubpath()

        # Inner cutout
        inner = QPainterPath()
        inner.moveTo(s * 0.42, s * 0.36)
        inner.lineTo(s * 0.49, s * 0.36)
        inner.cubicTo(s * 0.61, s * 0.36, s * 0.61, s * 0.64, s * 0.49, s * 0.64)
        inner.lineTo(s * 0.42, s * 0.64)
        inner.closeSubpath()

        mark = outer.subtracted(inner)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.INVERTED_BG))
        p.drawPath(mark)
    return px


def app_icon() -> QIcon:
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64, 128):
        icon.addPixmap(render_app_pixmap(sz))
    return icon


def _png_bytes(pixmap: QPixmap) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    pixmap.toImage().save(buf, "PNG")
    data = bytes(buf.data())
    buf.close()
    return data


def save_app_icon(path: Path, sizes: tuple[int, ...] = (16, 32, 48, 64, 128)) -> Path:
    """Write a multi-resolution PNG-in-ICO file usable by Windows shortcuts and PyInstaller."""
    frames = [(sz, _png_bytes(render_app_pixmap(sz))) for sz in sizes]
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    payload = bytearray()
    for sz, png in frames:
        dim = 0 if sz >= 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        offset += len(png)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(header + bytes(entries) + bytes(payload))
    return out


class TrayController(QObject):
    """System tray icon & menu for windowless desktop operation."""

    def __init__(
        self,
        *,
        on_toggle_mic=None,
        on_open_prompt=None,
        on_toggle_draw=None,
        on_clear_annotations=None,
        on_open_settings=None,
        on_export_logs=None,
        on_quit=None,
        parent=None,
    ):
        super().__init__(parent)
        self._tray = None
        self._toggle_action = None
        self._on_open_prompt = on_open_prompt
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        tray = QSystemTrayIcon(app_icon(), self)
        tray.setToolTip("DeskDive · 持续语音监听中")
        menu = create_tray_qmenu()

        if on_toggle_mic:
            self._toggle_action = QAction(
                icon_mic(False, 15, dot=False, color=theme.TEXT_PRIMARY),
                "切换为静默输入框模式",
                menu,
            )
            self._toggle_action.triggered.connect(on_toggle_mic)
            menu.addAction(self._toggle_action)
        if on_open_prompt:
            prompt_act = QAction(icon_prompt(theme.TEXT_PRIMARY, 15), "打开文本指令 (F8)", menu)
            prompt_act.triggered.connect(on_open_prompt)
            menu.addAction(prompt_act)
        if on_toggle_draw:
            draw_act = QAction(icon_pen(theme.TEXT_PRIMARY, 15), "屏幕标注画笔 (Alt+D)", menu)
            draw_act.triggered.connect(on_toggle_draw)
            menu.addAction(draw_act)
        if on_clear_annotations:
            clr_act = QAction(icon_eraser(theme.TEXT_PRIMARY, 15), "清除屏幕标注", menu)
            clr_act.triggered.connect(on_clear_annotations)
            menu.addAction(clr_act)
        if on_open_settings:
            menu.addSeparator()
            cfg_act = QAction(icon_settings(theme.TEXT_PRIMARY, 15), "偏好设置...", menu)
            cfg_act.triggered.connect(on_open_settings)
            menu.addAction(cfg_act)
        if on_export_logs:
            exp_act = QAction(icon_export(theme.TEXT_PRIMARY, 15), "导出脱敏日志...", menu)
            exp_act.triggered.connect(on_export_logs)
            menu.addAction(exp_act)
        if on_quit:
            menu.addSeparator()
            quit_act = QAction(icon_power(theme.MONO_SILVER, 15), "退出 DeskDive (F9)", menu)
            quit_act.triggered.connect(on_quit)
            menu.addAction(quit_act)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_activated)
        tray.show()
        self._menu = menu
        self._tray = tray

    def _on_activated(self, reason):
        if reason == QSystemTrayIcon.DoubleClick and self._on_open_prompt:
            self._on_open_prompt()

    def set_listening(self, active: bool):
        if not self._tray:
            return
        if active:
            self._tray.setToolTip("DeskDive · 持续语音监听中")
            if self._toggle_action:
                self._toggle_action.setIcon(icon_mic(False, 15, dot=False, color=theme.TEXT_PRIMARY))
                self._toggle_action.setText("切换为静默输入框模式")
        else:
            self._tray.setToolTip("DeskDive · 静默模式（画面已暂停）")
            if self._toggle_action:
                self._toggle_action.setIcon(icon_mic(True, 15, dot=False, color=theme.MONO_WHITE))
                self._toggle_action.setText("恢复持续语音监听")

    def close(self):
        if self._tray:
            self._tray.hide()
            self._tray.deleteLater()
            self._tray = None
