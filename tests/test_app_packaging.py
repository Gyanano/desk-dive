"""Offline tests for open-source packaging, minimal config, .env helpers, tray/icon, and settings."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest

from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config_defaults import (
    DEFAULT_CONFIG, load_merged_config, read_env_value, save_minimal_config, write_env_value,
)
from paths import app_root, resource_root
import telemetry
from ui.settings import SettingsDialog
from ui.tray import TrayController, save_app_icon

_APP = QApplication.instance() or QApplication(sys.argv[:1])


class AppPackagingTests(unittest.TestCase):
    def test_paths_resolve_repo_root(self):
        self.assertTrue((app_root() / "main.py").is_file())
        self.assertTrue((resource_root() / "native").is_dir())

    def test_load_merged_config_handles_missing_and_minimal(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.yaml"
            cfg = load_merged_config(missing)
            self.assertEqual(cfg["input_mode"], DEFAULT_CONFIG["input_mode"])
            self.assertEqual(cfg["hotkeys"]["confirm"], "F7")

            minimal = Path(tmp) / "config.yaml"
            minimal.write_text("input_mode: ptt\nbrain:\n  model: gpt-5\n", encoding="utf-8")
            merged = load_merged_config(minimal)
            self.assertEqual(merged["input_mode"], "ptt")
            self.assertEqual(merged["brain"]["model"], "gpt-5")
            self.assertEqual(merged["brain"]["thinking"], "disabled")
            self.assertEqual(merged["hotkeys"]["quit"], "F9")

    def test_save_minimal_config_and_env_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            cfg_path.write_text("input_mode: live\n", encoding="utf-8")
            updated = save_minimal_config(cfg_path, {
                "brain": {"model": "gemini-2.5-flash"},
                "safety": {"whitelist": {"keywords": ["删除临时文件"]}},
            })
            self.assertEqual(updated["brain"]["model"], "gemini-2.5-flash")
            text = cfg_path.read_text(encoding="utf-8")
            self.assertIn("删除临时文件", text)
            # Must stay minimal (not dump hidden inference/audio defaults).
            self.assertNotIn("pre_roll_ms", text)

            env_path = Path(tmp) / ".env"
            env_path.write_text("# comment\nOTHER_KEY=keep\n", encoding="utf-8")
            write_env_value(env_path, "DEEPSEEK_API_KEY", "sk-test-123")
            self.assertEqual(read_env_value(env_path, "DEEPSEEK_API_KEY"), "sk-test-123")
            self.assertEqual(read_env_value(env_path, "OTHER_KEY"), "keep")
            write_env_value(env_path, "DEEPSEEK_API_KEY", "sk-test-456")
            self.assertEqual(read_env_value(env_path, "DEEPSEEK_API_KEY"), "sk-test-456")
            self.assertIn("# comment", env_path.read_text(encoding="utf-8"))

    def test_windowless_telemetry_stdout_none(self):
        orig = sys.stdout
        try:
            sys.stdout = None
            telemetry.log("windowless_test_event", ok=True)
        finally:
            sys.stdout = orig

    def test_icon_generation_and_settings_dialog_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            ico = save_app_icon(Path(tmp) / "desk_dive.ico")
            data = ico.read_bytes()
            reserved, img_type, count = struct.unpack("<HHH", data[:6])
            self.assertEqual((reserved, img_type), (0, 1))
            self.assertGreaterEqual(count, 4)

            cfg_path = Path(tmp) / "config.yaml"
            env_path = Path(tmp) / ".env"
            saved_payloads = []
            dlg = SettingsDialog(
                load_merged_config(cfg_path),
                config_path=cfg_path,
                env_path=env_path,
                on_saved=saved_payloads.append,
            )
            try:
                dlg.api_key_edit.setText("sk-demo-key")
                dlg.api_url_edit.setText("https://api.openai.com/v1/chat/completions")
                dlg.model_edit.setText("gpt-5")
                dlg.thinking_combo.setCurrentIndex(dlg.thinking_combo.findData("low"))
                dlg.input_combo.setCurrentIndex(dlg.input_combo.findData("ptt"))
                dlg.wl_keywords_edit.setText("删除临时文件, 修改测试配置")
                dlg.wl_hotkeys_edit.setText("alt+f4")
                dlg.wl_apps_edit.setText("powershell")
                dlg.wl_windows_edit.setText("测试沙盒")
                dlg.save_and_accept()
            finally:
                dlg.deleteLater()

            self.assertEqual(len(saved_payloads), 1)
            self.assertEqual(saved_payloads[0]["input_mode"], "ptt")
            self.assertEqual(saved_payloads[0]["brain"]["url"], "https://api.openai.com/v1/chat/completions")
            self.assertEqual(saved_payloads[0]["brain"]["model"], "gpt-5")
            self.assertEqual(saved_payloads[0]["brain"]["thinking"], "low")
            self.assertEqual(
                saved_payloads[0]["safety"]["whitelist"]["keywords"],
                ["删除临时文件", "修改测试配置"],
            )
            self.assertEqual(read_env_value(env_path, "DEEPSEEK_API_KEY"), "sk-demo-key")

            tray = TrayController(on_open_prompt=lambda: None)
            tray.set_listening(False)
            tray.set_listening(True)
            tray.close()
            _APP.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
