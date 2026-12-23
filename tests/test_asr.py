"""Local SenseVoiceSmall INT8 ASR accuracy and latency check (CPU-only)."""
import asyncio
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dpi import enable_dpi

enable_dpi()

from capture.asr_driver import SenseVoiceASR
from capture.audio_driver import RATE, encode_wav
from telemetry import close_log, log

CASES = [
    ("exact_save", "把鼠标移到保存设置按钮上", ["保存设置"]),
    ("unseen_sync", "把鼠标移到同步云端按钮", ["同步云端"]),
    ("unseen_archive", "把鼠标指到归档邮件那个按钮", ["归档邮件"]),
    ("unseen_preview", "悬停在预览排版上", ["预览排版"]),
    ("purpose_pdf", "把鼠标指到可以导出PDF的地方", ["PDF"]),
    ("paraphrase_save", "帮我把光标放到存下当前配置那个按钮", ["当前配置"]),
    ("no_click_save", "移到保存设置，不要点击", ["保存设置", "不要"]),
    ("icon_close", "把鼠标移到右上角关闭窗口的按钮", ["关闭"]),
    ("icon_gear", "把鼠标移到设置按钮上", ["设置"]),
    ("disambig_top", "移到上面那个确定按钮", ["上", "确定"]),
    ("disambig_bot", "移到下面那个确定按钮", ["下", "确定"]),
    ("ambig_dup", "把鼠标移到确定按钮", ["确定"]),
    ("missing_btn", "把鼠标移到删除按钮上", ["删除"]),
    ("negate_move", "不要移动鼠标", ["不要", "移动"]),
    ("edge_right", "移动鼠标到最右边", ["最右边"]),
    ("bare_bottom", "最下面", ["下面"]),
    ("corner_tl", "移到屏幕左上角", ["左上角"]),
    ("mixed_en", "打开Chrome搜一下RTX 4060", ["Chrome", "4060"]),
]


def _synthesize_sapi(text: str) -> bytes:
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    try:
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        for tok in voice.GetVoices():
            if "Chinese" in tok.GetDescription() or "Huihui" in tok.GetDescription():
                voice.Voice = tok
                break
        fmt = win32com.client.Dispatch("SAPI.SpAudioFormat")
        fmt.Type = 18  # SAFT16kHz16BitMono
        stream = win32com.client.Dispatch("SAPI.SpMemoryStream")
        stream.Format = fmt
        voice.AudioOutputStream = stream
        voice.Speak(text)
        return bytes(stream.GetData())
    finally:
        pythoncom.CoUninitialize()


class SenseVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_accuracy_and_latency(self):
        asr = SenseVoiceASR(threads=4)
        self.assertTrue(asr.available, "Run tools/setup-asr.ps1 first")
        self.assertTrue(await asr.warmup())

        hits = 0
        elapsed_list = []
        rtfs = []
        failures = []
        for name, utt, keywords in CASES:
            pcm = await asyncio.to_thread(_synthesize_sapi, utt + "。")
            clip = encode_wav(bytes(RATE * 2 * 400 // 1000) + pcm, "ptt", time.perf_counter())
            text, ms = await asr.transcribe(clip)
            audio_s = clip.duration_ms / 1000.0
            rtf = (ms / 1000.0) / max(0.001, audio_s)
            elapsed_list.append(ms)
            rtfs.append(rtf)
            norm = text.casefold().replace(" ", "")
            ok = all(k.casefold().replace(" ", "") in norm for k in keywords)
            hits += int(ok)
            if not ok:
                failures.append({"case": name, "expected": utt, "got": text})
            log("asr_case", case=name, passed=ok, elapsed_ms=ms, rtf=round(rtf, 4), got=text)

        avg_ms = sum(elapsed_list) / len(elapsed_list)
        max_ms = max(elapsed_list)
        avg_rtf = sum(rtfs) / len(rtfs)
        log("asr_summary", passed=hits, total=len(CASES),
            avg_ms=round(avg_ms, 1), max_ms=round(max_ms, 1),
            avg_rtf=round(avg_rtf, 4), failures=failures)
        self.assertGreaterEqual(hits, 16, f"ASR accuracy too low: {hits}/{len(CASES)} failures={failures}")
        self.assertLess(avg_ms, 400.0, f"ASR avg latency too high: {avg_ms:.1f}ms")
        asr.close()


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        close_log()
