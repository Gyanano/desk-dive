"""Pure monochrome DeskDive Preferences dialog."""
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from core.config_defaults import read_env_value, save_minimal_config, write_env_value
from paths import app_root
from ui import theme
from ui.components import (
    ComboBox,
    IconToolButton,
    LineEdit,
    PasswordLineEdit,
    PushButton,
    SectionCard,
    SurfaceCardWidget,
    apply_geist_fluent_style,
)
from ui.icons import icon_close


class _MonoSwitch(QPushButton):
    """Pure monochrome pill toggle switch (white track / black knob when ON)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(40, 22)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            checked = self.isChecked()
            track = QColor("#ffffff" if checked else "#1f1f1f")
            border = QColor("#ffffff" if checked else "#454545")
            p.setBrush(track)
            p.setPen(border)
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 10, 10)
            knob_x = self.width() - 19 if checked else 3
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#000000" if checked else "#8a8a8a"))
            p.drawEllipse(knob_x, 3, 16, 16)


def _parse_csv(text: str) -> list[str]:
    raw = (text or "").replace("，", ",")
    return [part.strip() for part in raw.split(",") if part.strip()]


def _join_csv(items) -> str:
    if not items:
        return ""
    return ", ".join(str(x) for x in items if str(x).strip())


class SettingsDialog(QDialog):
    """Minimal preferences panel backed by config.yaml and .env."""

    def __init__(
        self,
        config: dict,
        *,
        config_path: Path | None = None,
        env_path: Path | None = None,
        on_saved=None,
        parent=None,
    ):
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._config = config or {}
        self._config_path = Path(config_path) if config_path is not None else (app_root() / "config.yaml")
        self._env_path = Path(env_path) if env_path is not None else (app_root() / ".env")
        self._on_saved = on_saved
        self._drag_origin = None
        self._api_key_env = (self._config.get("brain") or {}).get("api_key_env", "DEEPSEEK_API_KEY")
        self._has_existing_key = bool(
            os.environ.get(self._api_key_env, "").strip()
            or read_env_value(self._env_path, self._api_key_env)
        )
        self._build_ui()

    def _label(self, text: str, *, px: int = 12, color: str = theme.TEXT_SECONDARY) -> QLabel:
        lbl = QLabel(text)
        lbl.setFont(theme.ui_font(px))
        lbl.setStyleSheet(f"color: {color}; background: transparent;")
        return lbl

    def _build_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 12)

        card = SurfaceCardWidget(radius=14.0, parent=self)
        card.setObjectName("settingsCard")
        apply_geist_fluent_style(card)
        outer.addWidget(card)

        root = QVBoxLayout(card)
        root.setContentsMargins(1, 1, 1, 1)
        root.setSpacing(0)

        # Header
        header = QHBoxLayout()
        header.setContentsMargins(20, 15, 14, 13)
        title = QLabel("偏好设置")
        title.setFont(theme.ui_font(15))
        title.setStyleSheet(f"color: {theme.TEXT_PRIMARY}; background: transparent;")
        header.addWidget(title)
        subtitle = QLabel("DeskDive")
        subtitle.setFont(theme.mono_font(11))
        subtitle.setStyleSheet(f"color: {theme.TEXT_MUTED}; background: transparent; margin-left: 6px;")
        header.addWidget(subtitle)
        header.addStretch(1)

        close_btn = IconToolButton(
            icon_close(theme.TEXT_SECONDARY, 15),
            tooltip="关闭",
            size=28,
            icon_size=15,
            radius=7,
            parent=card,
        )
        close_btn.clicked.connect(self.reject)
        header.addWidget(close_btn)
        root.addLayout(header)

        div_top = QFrame()
        div_top.setFixedHeight(1)
        div_top.setStyleSheet(f"background: {theme.BORDER_SUBTLE}; border: none;")
        root.addWidget(div_top)

        # Body
        body = QVBoxLayout()
        body.setContentsMargins(18, 14, 18, 14)
        body.setSpacing(12)

        # Section 1: Model & Connection (model-agnostic OpenAI-compatible endpoint)
        brain_cfg = self._config.get("brain") or {}
        sec_model = SectionCard("模型与连接（兼容任意 OpenAI 格式多模态视觉接口）", card)
        sec_model.body.addWidget(self._label("API Key"))
        self.api_key_edit = PasswordLineEdit()
        self.api_key_edit.setFont(theme.mono_font(12))
        self.api_key_edit.setPlaceholderText(
            "已配置（留空保持原值）" if self._has_existing_key else "sk-..."
        )
        sec_model.body.addWidget(self.api_key_edit)

        sec_model.body.addWidget(self._label("API Base URL"))
        self.api_url_edit = LineEdit()
        self.api_url_edit.setFont(theme.mono_font(11))
        self.api_url_edit.setText(str(brain_cfg.get("url") or "https://api.deepseek.com/v1/chat/completions"))
        self.api_url_edit.setPlaceholderText("https://api.deepseek.com/v1/chat/completions")
        sec_model.body.addWidget(self.api_url_edit)

        model_row = QHBoxLayout()
        model_row.setSpacing(10)
        col_m = QVBoxLayout()
        col_m.setSpacing(5)
        col_m.addWidget(self._label("视觉模型名称"))
        self.model_edit = LineEdit()
        self.model_edit.setFont(theme.mono_font(11))
        self.model_edit.setText(str(brain_cfg.get("model") or "deepseek-flash"))
        self.model_edit.setPlaceholderText("deepseek-flash / gpt-5 / gemini-2.5-flash")
        col_m.addWidget(self.model_edit)
        model_row.addLayout(col_m, 2)

        col_think = QVBoxLayout()
        col_think.setSpacing(5)
        col_think.addWidget(self._label("思考强度"))
        self.thinking_combo = ComboBox()
        for label, value in (
            ("关闭 (极速)", "disabled"),
            ("低思考", "low"),
            ("开启/默认", "enabled"),
        ):
            self.thinking_combo.addItem(label, userData=value)
        cur_think = str(brain_cfg.get("thinking") or "disabled")
        self.thinking_combo.setCurrentIndex(max(0, self.thinking_combo.findData(cur_think)))
        col_think.addWidget(self.thinking_combo)
        model_row.addLayout(col_think, 1)
        sec_model.body.addLayout(model_row)

        col_input = QVBoxLayout()
        col_input.setSpacing(5)
        col_input.addWidget(self._label("默认输入模式"))
        self.input_combo = ComboBox()
        for label, value in (
            ("持续语音 (Live)", "live"),
            ("按键说话 (PTT)", "ptt"),
            ("纯文本", "text"),
        ):
            self.input_combo.addItem(label, userData=value)
        cur_input = self._config.get("input_mode", "live")
        self.input_combo.setCurrentIndex(max(0, self.input_combo.findData(cur_input)))
        col_input.addWidget(self.input_combo)
        sec_model.body.addLayout(col_input)
        body.addWidget(sec_model)

        # Section 2: Safety Whitelist
        wl = ((self._config.get("safety") or {}).get("whitelist")) or {}
        sec_wl = SectionCard("安全白名单（逗号分隔；命中后跳过 F7 审核）", card)

        self.wl_keywords_edit = LineEdit()
        self.wl_keywords_edit.setText(_join_csv(wl.get("keywords")))
        self.wl_keywords_edit.setPlaceholderText("关键词，如：删除临时文件, 修改测试配置")
        sec_wl.body.addWidget(self.wl_keywords_edit)

        wl_row = QHBoxLayout()
        wl_row.setSpacing(10)
        self.wl_hotkeys_edit = LineEdit()
        self.wl_hotkeys_edit.setText(_join_csv(wl.get("hotkeys")))
        self.wl_hotkeys_edit.setPlaceholderText("快捷键，如：alt+f4")
        wl_row.addWidget(self.wl_hotkeys_edit, 1)

        self.wl_apps_edit = LineEdit()
        self.wl_apps_edit.setText(_join_csv(wl.get("apps")))
        self.wl_apps_edit.setPlaceholderText("应用，如：powershell")
        wl_row.addWidget(self.wl_apps_edit, 1)
        sec_wl.body.addLayout(wl_row)

        self.wl_windows_edit = LineEdit()
        self.wl_windows_edit.setText(_join_csv(wl.get("windows")))
        self.wl_windows_edit.setPlaceholderText("窗口标题关键词，如：测试沙盒")
        sec_wl.body.addWidget(self.wl_windows_edit)
        body.addWidget(sec_wl)

        # Section 3: Privacy & Logging
        log_cfg = self._config.get("logging") or {}
        sec_log = SectionCard("隐私与日志", card)
        log_row = QHBoxLayout()
        log_row.setSpacing(10)
        log_text = self._label(
            "记录本地脱敏使用日志（仅重要事件，上限 8MB，绝不联网上传）",
            px=12,
            color=theme.TEXT_PRIMARY,
        )
        log_row.addWidget(log_text, 1)
        self.log_enabled_chk = _MonoSwitch(sec_log)
        self.log_enabled_chk.setChecked(bool(log_cfg.get("enabled", True)))
        log_row.addWidget(self.log_enabled_chk)
        sec_log.body.addLayout(log_row)
        body.addWidget(sec_log)

        note = self._label("修改 API 配置、白名单与日志开关立即生效；切换输入模式需重启生效。", px=11, color=theme.TEXT_MUTED)
        body.addWidget(note)
        root.addLayout(body)

        # Footer
        footer = QWidget()
        footer.setObjectName("settingsFooter")
        footer.setStyleSheet(
            f"#settingsFooter {{ background: {theme.BG_FOOTER};"
            f" border-top: 1px solid {theme.BORDER_SUBTLE};"
            f" border-bottom-left-radius: 13px; border-bottom-right-radius: 13px; }}"
        )
        foot_row = QHBoxLayout(footer)
        foot_row.setContentsMargins(18, 11, 18, 11)
        foot_row.setSpacing(10)
        foot_row.addStretch(1)

        cancel_btn = PushButton("取消")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        foot_row.addWidget(cancel_btn)

        self.save_btn = QPushButton("保存设置")
        self.save_btn.setFont(theme.ui_font(13))
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.setStyleSheet(
            f"QPushButton {{ background: {theme.INVERTED_BG}; color: {theme.INVERTED_FG};"
            f" border: none; border-radius: 7px; padding: 7px 20px; font-weight: 600; }}"
            f"QPushButton:hover {{ background: {theme.INVERTED_HOVER}; }}"
        )
        self.save_btn.clicked.connect(self.save_and_accept)
        foot_row.addWidget(self.save_btn)

        root.addWidget(footer)
        self.setFixedWidth(548)
        self.adjustSize()

    def save_and_accept(self):
        new_key = self.api_key_edit.text().strip()
        if new_key:
            write_env_value(self._env_path, self._api_key_env, new_key)
        updates = {
            "input_mode": self.input_combo.currentData(),
            "brain": {
                "url": self.api_url_edit.text().strip() or "https://api.deepseek.com/v1/chat/completions",
                "model": self.model_edit.text().strip() or "deepseek-flash",
                "thinking": self.thinking_combo.currentData() or "disabled",
            },
            "logging": {
                "enabled": self.log_enabled_chk.isChecked(),
            },
            "safety": {
                "whitelist": {
                    "auto_approve_safe_open_app": True,
                    "keywords": _parse_csv(self.wl_keywords_edit.text()),
                    "hotkeys": _parse_csv(self.wl_hotkeys_edit.text()),
                    "apps": _parse_csv(self.wl_apps_edit.text()),
                    "windows": _parse_csv(self.wl_windows_edit.text()),
                }
            },
        }
        updated = save_minimal_config(self._config_path, updates)
        if self._on_saved:
            self._on_saved(updated)
        self.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_origin = None
        event.accept()
