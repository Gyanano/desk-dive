"""Unified monochrome vector icon library (qtawesome MDI6 + QPainter fallback)."""
from contextlib import redirect_stdout
import io

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

from ui import theme

try:
    import qtawesome as qta
except ImportError:  # pragma: no cover
    qta = None

_FLUENT_INITIALIZED = False
_ICON_CACHE: dict[tuple, QIcon] = {}
_QF_MODULE = None


def load_qfluentwidgets():
    """Import qfluentwidgets quietly so its banner does not pollute JSONL stdout."""
    global _QF_MODULE
    if _QF_MODULE is not None:
        return _QF_MODULE
    with redirect_stdout(io.StringIO()):
        import qfluentwidgets as qf
    _QF_MODULE = qf
    return qf


def init_fluent_theme() -> bool:
    """Initialize QFluentWidgets in Vercel Geist Dark Mode once per QApplication."""
    global _FLUENT_INITIALIZED
    if _FLUENT_INITIALIZED:
        return True
    try:
        qf = load_qfluentwidgets()
        qf.setTheme(qf.Theme.DARK)
        qf.setThemeColor(theme.MONO_PRIMARY)
        _FLUENT_INITIALIZED = True
        return True
    except Exception:
        return False


def _qta_icon(glyph: str, color: str, size: int) -> QIcon | None:
    if qta is None:
        return None
    try:
        base = qta.icon(glyph, color=color)
        if base.isNull():
            return None
        # Pre-render crisp 2x pixmap so icons stay sharp across 1.0x / 1.5x / 2.0x DPI.
        scale = 2
        px = base.pixmap(QSize(size * scale, size * scale))
        if px.isNull():
            return base
        px.setDevicePixelRatio(scale)
        return QIcon(px)
    except Exception:
        return None


def _cached(key: tuple, factory) -> QIcon:
    icon = _ICON_CACHE.get(key)
    if icon is None:
        icon = factory()
        _ICON_CACHE[key] = icon
    return icon


def _fallback_mic(active: bool, size: int) -> QIcon:
    scale = 2
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.transparent)
    with QPainter(px) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(scale, scale)
        fg = QColor(theme.INVERTED_FG if active else theme.TEXT_SECONDARY)
        p.setPen(QPen(fg, 1.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(size * 0.36, size * 0.12, size * 0.28, size * 0.45), 2.5, 2.5)
        cradle = QPainterPath()
        cradle.moveTo(size * 0.23, size * 0.47)
        cradle.arcTo(QRectF(size * 0.23, size * 0.20, size * 0.54, size * 0.51), 180, 180)
        p.drawPath(cradle)
        p.drawLine(QPointF(size * 0.50, size * 0.71), QPointF(size * 0.50, size * 0.87))
        p.drawLine(QPointF(size * 0.34, size * 0.87), QPointF(size * 0.66, size * 0.87))
        if not active:
            p.drawLine(QPointF(size * 0.18, size * 0.18), QPointF(size * 0.82, size * 0.82))
    px.setDevicePixelRatio(scale)
    return QIcon(px)


def _fallback_gear(color: str, size: int) -> QIcon:
    scale = 2
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.transparent)
    with QPainter(px) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(scale, scale)
        c = size / 2
        p.setPen(QPen(QColor(color), 1.5, Qt.SolidLine, Qt.RoundCap))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(c, c), size * 0.24, size * 0.24)
        p.drawEllipse(QPointF(c, c), size * 0.10, size * 0.10)
    px.setDevicePixelRatio(scale)
    return QIcon(px)


def icon_mic(active: bool, size: int = 18, *, dot: bool = False, color: str | None = None) -> QIcon:
    fg = color or (theme.INVERTED_FG if active else theme.MONO_SILVER)
    key = ("mic", bool(active), size, bool(dot), fg)

    def build():
        glyph = "mdi6.microphone" if active else "mdi6.microphone-off"
        base = _qta_icon(glyph, fg, size)
        if base is None:
            base = _fallback_mic(active, size)
        if not (active and dot):
            return base
        scale = 2
        px = QPixmap(size * scale, size * scale)
        px.fill(Qt.transparent)
        with QPainter(px) as p:
            p.setRenderHint(QPainter.Antialiasing)
            p.drawPixmap(0, 0, base.pixmap(QSize(size * scale, size * scale)))
            p.scale(scale, scale)
            p.setPen(QPen(QColor(theme.INVERTED_BG), 1.25))
            p.setBrush(QColor(theme.INVERTED_FG))
            p.drawEllipse(QPointF(size - 3.6, size - 4.0), 2.3, 2.3)
        px.setDevicePixelRatio(scale)
        return QIcon(px)

    return _cached(key, build)


def icon_settings(color: str = theme.TEXT_SECONDARY, size: int = 16) -> QIcon:
    return _cached(
        ("settings", color, size),
        lambda: _qta_icon("mdi6.cog-outline", color, size) or _fallback_gear(color, size),
    )


def icon_stop(color: str = theme.INVERTED_FG, size: int = 13) -> QIcon:
    return _cached(
        ("stop", color, size),
        lambda: _qta_icon("mdi6.stop", color, size) or QIcon(),
    )


def icon_check(color: str = theme.INVERTED_FG, size: int = 14) -> QIcon:
    return _cached(
        ("check", color, size),
        lambda: _qta_icon("mdi6.check-bold", color, size) or QIcon(),
    )


def icon_prompt(color: str = theme.TEXT_SECONDARY, size: int = 15) -> QIcon:
    return _cached(
        ("prompt", color, size),
        lambda: _qta_icon("mdi6.console-line", color, size) or QIcon(),
    )


def icon_close(color: str = theme.TEXT_SECONDARY, size: int = 15) -> QIcon:
    return _cached(
        ("close", color, size),
        lambda: _qta_icon("mdi6.close", color, size) or QIcon(),
    )


def icon_export(color: str = theme.TEXT_PRIMARY, size: int = 15) -> QIcon:
    return _cached(
        ("export", color, size),
        lambda: _qta_icon("mdi6.export-variant", color, size) or QIcon(),
    )


def icon_power(color: str = theme.MONO_SILVER, size: int = 15) -> QIcon:
    return _cached(
        ("power", color, size),
        lambda: _qta_icon("mdi6.power", color, size) or QIcon(),
    )


def icon_eye_off(color: str = theme.TEXT_MUTED, size: int = 13) -> QIcon:
    return _cached(
        ("eye_off", color, size),
        lambda: _qta_icon("mdi6.eye-off-outline", color, size) or QIcon(),
    )


def icon_pen(color: str = theme.TEXT_SECONDARY, size: int = 16) -> QIcon:
    return _cached(
        ("pen", color, size),
        lambda: _qta_icon("mdi6.pencil-outline", color, size) or QIcon(),
    )


def icon_eraser(color: str = theme.TEXT_SECONDARY, size: int = 15) -> QIcon:
    return _cached(
        ("eraser", color, size),
        lambda: _qta_icon("mdi6.eraser", color, size) or QIcon(),
    )


def icon_undo(color: str = theme.TEXT_SECONDARY, size: int = 15) -> QIcon:
    return _cached(
        ("undo", color, size),
        lambda: _qta_icon("mdi6.undo-variant", color, size) or QIcon(),
    )


def icon_arrow_tool(color: str = theme.TEXT_SECONDARY, size: int = 15) -> QIcon:
    return _cached(
        ("arrow_tool", color, size),
        lambda: _qta_icon("mdi6.arrow-top-right", color, size) or QIcon(),
    )


def icon_rect_tool(color: str = theme.TEXT_SECONDARY, size: int = 15) -> QIcon:
    return _cached(
        ("rect_tool", color, size),
        lambda: _qta_icon("mdi6.square-outline", color, size) or QIcon(),
    )


def icon_circle_tool(color: str = theme.TEXT_SECONDARY, size: int = 15) -> QIcon:
    return _cached(
        ("circle_tool", color, size),
        lambda: _qta_icon("mdi6.circle-outline", color, size) or QIcon(),
    )
