"""Vercel Geist Dark × QFluentWidgets command palette (F8)."""
import asyncio

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget,
)
import win32gui

from executor.os_driver import force_foreground
from telemetry import log
from ui import theme
from ui.components import KeycapBadge, LineEdit, SurfaceCardWidget
from ui.icons import icon_prompt


def _build_dialog() -> tuple[QDialog, LineEdit]:
    dialog = QDialog(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
    dialog.setAttribute(Qt.WA_TranslucentBackground)

    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(10, 8, 10, 12)

    card = SurfaceCardWidget(radius=14.0, parent=dialog)
    card.setObjectName("cmdCard")
    outer.addWidget(card)

    card_layout = QVBoxLayout(card)
    card_layout.setContentsMargins(1, 1, 1, 1)
    card_layout.setSpacing(0)

    input_row = QHBoxLayout()
    input_row.setContentsMargins(16, 13, 16, 13)
    input_row.setSpacing(10)

    prompt_icon = QLabel()
    prompt_icon.setPixmap(icon_prompt(theme.TEXT_SECONDARY, 16).pixmap(QSize(16, 16)))
    prompt_icon.setStyleSheet("background: transparent;")
    input_row.addWidget(prompt_icon)

    field = LineEdit()
    field.setMaxLength(1000)
    field.setClearButtonEnabled(True)
    field.setFont(theme.ui_font(15))
    field.setPlaceholderText("告诉 DeskDive 你想做什么...")
    field.setStyleSheet(
        f"LineEdit {{ background: transparent; border: none; color: {theme.TEXT_PRIMARY};"
        f" padding: 2px 0; selection-background-color: #333333;"
        f" selection-color: #ffffff; }}"
        f"LineEdit:focus {{ background: transparent; border: none; }}"
    )
    input_row.addWidget(field, 1)
    card_layout.addLayout(input_row)

    divider = QFrame()
    divider.setFixedHeight(1)
    divider.setStyleSheet(f"background: {theme.BORDER_SUBTLE}; border: none;")
    card_layout.addWidget(divider)

    footer = QWidget()
    footer.setObjectName("cmdFooter")
    footer.setStyleSheet(
        f"#cmdFooter {{ background: {theme.BG_FOOTER};"
        f" border-bottom-left-radius: 13px; border-bottom-right-radius: 13px; }}"
    )
    footer_layout = QHBoxLayout(footer)
    footer_layout.setContentsMargins(16, 8, 16, 8)
    footer_layout.setSpacing(8)

    hint_font = theme.ui_font(11)
    brand = QLabel("DeskDive")
    brand.setFont(hint_font)
    brand.setStyleSheet(f"color: {theme.TEXT_MUTED}; background: transparent;")
    footer_layout.addWidget(brand)
    footer_layout.addStretch(1)

    footer_layout.addWidget(KeycapBadge("Enter"))
    run_lbl = QLabel("执行")
    run_lbl.setFont(hint_font)
    run_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; background: transparent; margin-right: 6px;")
    footer_layout.addWidget(run_lbl)

    footer_layout.addWidget(KeycapBadge("Esc"))
    esc_lbl = QLabel("取消")
    esc_lbl.setFont(hint_font)
    esc_lbl.setStyleSheet(f"color: {theme.TEXT_SECONDARY}; background: transparent;")
    footer_layout.addWidget(esc_lbl)

    card_layout.addWidget(footer)

    avail = QApplication.primaryScreen().availableGeometry()
    dialog.setFixedWidth(min(580, max(340, avail.width() - 48)))
    dialog.adjustSize()
    x = avail.x() + (avail.width() - dialog.width()) // 2
    y = avail.y() + int(avail.height() * 0.20)
    dialog.move(x, y)
    return dialog, field


async def read_instruction(handler):
    previous = win32gui.GetForegroundWindow()
    dialog, field = _build_dialog()
    handler.dialog = dialog
    field.returnPressed.connect(dialog.accept)
    finished = asyncio.get_running_loop().create_future()

    def finish(code):
        if not finished.done():
            finished.set_result(code)

    dialog.finished.connect(finish)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    # F8 comes from a low-level hook, so Windows' foreground lock rejects activateWindow() above.
    log("prompt_focus", focused=force_foreground(int(dialog.winId())))
    field.setFocus()
    try:
        code = await finished
        if code == QDialog.Accepted and field.text().strip():
            if previous and win32gui.GetForegroundWindow() != previous:
                if not force_foreground(previous):
                    log("command_cancelled", reason="unable_to_restore_foreground")
                    handler.overlay.notice("原窗口无法激活，已取消任务")
                    return None
            return field.text().strip()
    finally:
        handler.dialog = None
        dialog.deleteLater()
