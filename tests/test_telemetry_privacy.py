"""Offline tests for privacy-preserving logging, severity gating, rotation, and export."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.task_classifier import TASK_CATEGORIES, classify_task_category
import telemetry


class TelemetryPrivacyTests(unittest.TestCase):
    def tearDown(self):
        telemetry.flush_log()
        telemetry.disable_file_logging()

    def _read_lines(self, log_dir: Path) -> list[dict]:
        path = log_dir / "usage.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_debug_events_excluded_and_info_error_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            telemetry.configure_logging({"logging": {"enabled": True, "level": "INFO"}}, log_dir=log_dir)
            telemetry.log("frame", capture_frame_ms=2.1)
            telemetry.log("move", target=[100, 200])
            telemetry.log("encoded", encode_1280_ms=3.2)
            telemetry.log("audio_clip", duration_ms=500)
            telemetry.log(
                "task_summary",
                brain="fast",
                task_category="open_app",
                action_types=["open_app"],
                outcome="done",
                steps=1,
                confirmed=False,
                elapsed_ms=123.4,
            )
            telemetry.log("audio_fallback", mode="text", reason="RuntimeError")
            telemetry.log("step_error", error="RuntimeError", error_code="clipboard_non_text", http_status=None)
            telemetry.flush_log()

            rows = self._read_lines(log_dir)
            names = [r["event"] for r in rows]
            self.assertEqual(names, ["task_summary", "audio_fallback", "step_error"])
            self.assertEqual([r["level"] for r in rows], ["INFO", "WARNING", "ERROR"])
            self.assertEqual(rows[2]["error_code"], "clipboard_non_text")
            self.assertTrue(all(len(r["session_id"]) == 8 for r in rows))
            telemetry.disable_file_logging()

    def test_pii_redaction_and_sensitive_key_stripping(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            telemetry.configure_logging({"logging": {"enabled": True, "level": "INFO"}}, log_dir=log_dir)
            telemetry.log(
                "step_error",
                error="RuntimeError",
                asr_text="打开我的秘密账本",
                utterance="给张三发消息",
                text="密码123456",
                reply="好的，已回复",
                window_title="私人微信聊天 - 张三",
                host="private.example.com",
                url="https://private.example.com/token",
                target="QQ",
                resolved="QQ.lnk",
                matched="删除私密文件",
                traceback=(
                    r"File 'C:\Users\Alice\secret\app.py' "
                    "key=sk-abcdef1234567890 mail=alice@example.com "
                    "link=https://private.example.com/cb?token=secret123 "
                    "ip=192.168.1.42 local=127.0.0.1"
                ),
            )
            telemetry.flush_log()

            raw_text = (log_dir / "usage.jsonl").read_text(encoding="utf-8")
            for forbidden in (
                "秘密账本", "给张三", "密码123456", "已回复", "私人微信",
                "private.example.com", "secret123", "QQ.lnk", "删除私密文件",
                "Alice", "sk-abcdef1234567890", "alice@example.com", "192.168.1.42",
                '"asr_text"', '"utterance"', '"reply"', '"window_title"', '"host"', '"target"',
            ):
                self.assertNotIn(forbidden, raw_text)
            self.assertIn("127.0.0.1", raw_text)
            self.assertIn("<USER>", raw_text)
            self.assertIn("[REDACTED]", raw_text)
            self.assertIn("[URL]", raw_text)
            self.assertIn("[EMAIL]", raw_text)
            self.assertIn("[IP]", raw_text)
            telemetry.disable_file_logging()

    def test_log_rotation_caps_disk_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            telemetry.configure_logging(
                {"logging": {"enabled": True, "level": "INFO", "backups": 2}},
                log_dir=log_dir,
                max_bytes=1200,
            )
            for i in range(60):
                telemetry.log(
                    "task_summary",
                    brain="slow",
                    task_category="multi_step_ptc",
                    action_types=["click", "open_app", "type_text"],
                    outcome="done",
                    steps=i % 4 + 1,
                    confirmed=False,
                    elapsed_ms=250.5,
                )
            telemetry.flush_log()
            telemetry.disable_file_logging()

            self.assertTrue((log_dir / "usage.jsonl").is_file())
            self.assertTrue((log_dir / "usage.jsonl.1").is_file())
            self.assertTrue((log_dir / "usage.jsonl.2").is_file())
            self.assertFalse((log_dir / "usage.jsonl.3").exists())
            total = sum(p.stat().st_size for p in log_dir.glob("usage.jsonl*"))
            self.assertLess(total, 5000)

    def test_task_category_classifier(self):
        cases = [
            ("不对，我说的是维基百科", ["open_app"], "slow", "done", "correction"),
            ("这个报错是什么意思？", [], "slow", "reply", "screen_qa"),
            ("打开浏览器搜一下RTX 4060", ["open_app", "type_text"], "slow", "done", "web_browse"),
            ("打开QQ", ["open_app"], "fast", "done", "open_app"),
            ("整理桌面并点击保存", ["click", "move"], "slow", "done", "multi_step_ptc"),
            ("输入你好", ["type_target"], "fast", "done", "text_input"),
            ("点击确定", ["click_target"], "fast", "done", "ui_click"),
            ("移到右上角", ["move"], "fast", "done", "ui_hover"),
            ("向下滚动", ["scroll"], "fast", "done", "navigation"),
            ("好的", [], "fast", "done", "other"),
        ]
        for utt, acts, brain, st, expected in cases:
            got = classify_task_category(utt, acts, brain=brain, status=st)
            self.assertEqual(got, expected, (utt, acts))
            self.assertIn(got, TASK_CATEGORIES)

    def test_export_diagnostics_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            telemetry.configure_logging({"logging": {"enabled": True, "level": "INFO"}}, log_dir=log_dir)
            telemetry.log("task_summary", brain="fast", task_category="open_app",
                          outcome="done", steps=1, confirmed=False, elapsed_ms=42.0)
            zip_path = telemetry.export_diagnostics(
                log_dir=log_dir,
                config={"input_mode": "live"},
            )
            telemetry.disable_file_logging()

            self.assertTrue(zip_path.is_file())
            self.assertTrue(zip_path.name.startswith("desk-dive-diag-"))
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("meta.json", names)
                self.assertIn("usage.jsonl", names)
                meta = json.loads(zf.read("meta.json").decode("utf-8"))
                self.assertEqual(meta["input_mode"], "live")
                self.assertNotIn("brain_mode", meta)
                self.assertNotIn("backend", meta)
                self.assertNotIn("api_key", json.dumps(meta).casefold())


if __name__ == "__main__":
    unittest.main(verbosity=2)
