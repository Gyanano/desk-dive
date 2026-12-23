"""Reusable Vercel Geist Dark × QFluentWidgets UI component primitives."""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget

from ui import theme
from ui.icons import init_fluent_theme, load_qfluentwidgets

init_fluent_theme()
_qf = load_qfluentwidgets()

Action = _qf.Action
ComboBox = _qf.ComboBox
IndeterminateProgressRing = _qf.IndeterminateProgressRing
LineEdit = _qf.LineEdit
PasswordLineEdit = _qf.PasswordLineEdit
PrimaryPushButton = _qf.PrimaryPushButton
PushButton = _qf.PushButton
RoundMenu = _qf.RoundMenu
SwitchButton = _qf.SwitchButton
ToolTipFilter = _qf.ToolTipFilter
ToolTipPosition = _qf.ToolTipPosition
TransparentToolButton = _qf.TransparentToolButton

GEIST_SURFACE_QSS = (
    f"background: {theme.BG_SURFACE}; border: 1px solid {theme.BORDER}; border-radius: 14px;"
)
GEIST_MENU_QSS = (
    f"QMenu {{ background: {theme.BG_SURFACE}; color: {theme.TEXT_PRIMARY};"
    f" border: 1px solid {theme.BORDER}; border-radius: 8px; padding: 4px; }}"
    f"QMenu::item {{ padding: 6px 18px 6px 10px; border-radius: 5px; font-size: 13px; }}"
    f"QMenu::item:selected {{ background: {theme.BG_HOVER}; }}"
    f"QMenu::separator {{ height: 1px; background: {theme.BORDER_SUBTLE}; margin: 4px 8px; }}"
)


def paint_surface_card(painter: QPainter, rect: QRectF, *, radius: float,
                       bg_hex: str = theme.BG_SURFACE, bg_alpha: int = 248,
                       border_color: QColor | None = None, border_width: float = 1.0,
                       shadow: bool = True, specular_inset: float = 14.0):
    """Shared Skydive × Vercel Geist glass surface painter (halo + hairline + top specular)."""
    painter.setRenderHint(QPainter.Antialiasing)
    if shadow:
        for expand, alpha in ((4.0, 26), (2.0, 48)):
            halo = rect.adjusted(-expand, -expand * 0.5, expand, expand * 1.15)
            halo_r = min(radius + expand, halo.height() / 2)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(halo, halo_r, halo_r)
    painter.setPen(QPen(border_color or QColor(theme.BORDER), border_width))
    painter.setBrush(theme.color(bg_hex, bg_alpha))
    painter.drawRoundedRect(rect, radius, radius)
    if rect.width() > specular_inset * 2 + 6:
        painter.setPen(QPen(QColor(255, 255, 255, 22), 1.0))
        painter.drawLine(
            QPointF(rect.left() + specular_inset, rect.top() + 1.0),
            QPointF(rect.right() - specular_inset, rect.top() + 1.0),
        )


def apply_geist_fluent_style(widget: QWidget) -> None:
    """Apply consistent pure monochrome Geist tokens onto QFluentWidgets controls."""
    widget.setStyleSheet(
        f"LineEdit, PasswordLineEdit {{"
        f" background-color: {theme.BG_ELEVATED}; color: {theme.TEXT_PRIMARY};"
        f" border: 1px solid {theme.BORDER}; border-radius: 7px;"
        f" padding: 5px 10px; font-size: 13px;"
        f" selection-background-color: #333333; selection-color: #ffffff; }}"
        f"LineEdit:hover, PasswordLineEdit:hover {{ border-color: {theme.BORDER_HOVER}; }}"
        f"LineEdit:focus, PasswordLineEdit:focus {{ border-color: {theme.MONO_SILVER};"
        f" background-color: #181818; }}"
        f"ComboBox {{"
        f" background-color: {theme.BG_ELEVATED}; color: {theme.TEXT_PRIMARY};"
        f" border: 1px solid {theme.BORDER}; border-radius: 7px;"
        f" padding: 5px 10px; font-size: 13px; }}"
        f"ComboBox:hover {{ border-color: {theme.BORDER_HOVER}; background-color: {theme.BG_HOVER}; }}"
        f"PushButton {{"
        f" background-color: {theme.BG_ELEVATED}; color: {theme.TEXT_PRIMARY};"
        f" border: 1px solid {theme.BORDER}; border-radius: 7px;"
        f" padding: 6px 16px; font-size: 13px; }}"
        f"PushButton:hover {{ background-color: {theme.BG_HOVER}; border-color: {theme.BORDER_HOVER}; }}"
        f"PrimaryPushButton {{"
        f" background-color: {theme.INVERTED_BG}; color: {theme.INVERTED_FG};"
        f" border: 1px solid {theme.INVERTED_BG}; border-radius: 7px;"
        f" padding: 6px 18px; font-size: 13px; font-weight: 600; }}"
        f"PrimaryPushButton:hover {{ background-color: {theme.INVERTED_HOVER};"
        f" border-color: {theme.INVERTED_HOVER}; }}"
    )


class IconToolButton(TransparentToolButton):
    """Crisp monochrome Fluent icon button with Geist hover pill and dark tooltip."""

    def __init__(
        self,
        icon: QIcon,
        *,
        tooltip: str = "",
        size: int = 28,
        icon_size: int = 16,
        radius: int = 7,
        no_focus: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.setIcon(icon)
        self.setFixedSize(size, size)
        self.setIconSize(QSize(icon_size, icon_size))
        self.setCursor(Qt.PointingHandCursor)
        if no_focus:
            self.setFocusPolicy(Qt.NoFocus)
        self.setStyleSheet(
            f"TransparentToolButton {{ background: transparent; border: 1px solid transparent;"
            f" border-radius: {radius}px; padding: 0; }}"
            f"TransparentToolButton:hover {{ background: {theme.BG_HOVER};"
            f" border-color: {theme.BORDER}; }}"
            f"TransparentToolButton:pressed {{ background: #222222; }}"
        )
        if tooltip:
            self.setToolTip(tooltip)
            self.installEventFilter(ToolTipFilter(self, showDelay=250, position=ToolTipPosition.BOTTOM))


class SpinnerBadge(IndeterminateProgressRing):
    """Compact pure-monochrome indeterminate spinner for unified LOADING pill."""

    def __init__(self, size: int = 18, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self.setStrokeWidth(2.2)
        self.setCustomBarColor(QColor(theme.MONO_PRIMARY), QColor(theme.MONO_PRIMARY))
        self.setCustomBackgroundColor(QColor(255, 255, 255, 36), QColor(255, 255, 255, 36))
        self.stop()

    def stop(self):
        try:
            super().stop()
        except Exception:
            pass

    def start(self):
        try:
            super().start()
        except Exception:
            pass


class KeycapBadge(QLabel):
    """Monospace keyboard shortcut cap (`F8`, `Enter`, `Esc`)."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setFont(theme.mono_font(10))
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet(
            f"background: {theme.BG_ELEVATED}; color: {theme.TEXT_KEYCAP};"
            f" border: 1px solid {theme.BORDER}; border-radius: 5px; padding: 2px 6px;"
        )


class SectionCard(QFrame):
    """Dark bordered grouping container used in SettingsDialog."""

    def __init__(self, title: str | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("geistSection")
        self.setStyleSheet(
            f"#geistSection {{ background: #0e0e0e; border: 1px solid #222222;"
            f" border-radius: 10px; }}"
        )
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(14, 12, 14, 12)
        self.body.setSpacing(10)
        if title:
            hdr = QLabel(title)
            hdr.setFont(theme.ui_font(11))
            hdr.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; background: transparent;")
            self.body.addWidget(hdr)


class SurfaceCardWidget(QWidget):
    """Frameless rounded Geist surface with multi-layer drop shadow and specular top edge."""

    def __init__(self, *, radius: float = 14.0, parent=None):
        super().__init__(parent)
        self._radius = radius

    def paintEvent(self, event):
        with QPainter(self) as p:
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            paint_surface_card(
                p, rect, radius=self._radius, bg_hex=theme.BG_SURFACE, bg_alpha=250,
                border_color=QColor(theme.BORDER), border_width=1.0, shadow=True,
            )


def create_context_menu(parent=None):
    """Create a dark Fluent RoundMenu styled in Vercel Geist tokens."""
    menu = RoundMenu(parent=parent)
    menu.setItemHeight(32)
    return menu


def create_tray_qmenu() -> QMenu:
    """Create a native QMenu styled in Vercel Geist tokens for QSystemTrayIcon."""
    menu = QMenu()
    menu.setStyleSheet(GEIST_MENU_QSS)
    return menu


def make_label_row(left_widget: QWidget, right_widget: QWidget, spacing: int = 8) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(spacing)
    row.addWidget(left_widget)
    row.addWidget(right_widget)
    return row
