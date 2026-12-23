# AGENTS.md — DeskDive Setup & Runbook

DeskDive is a Windows x64 desktop AI voice & vision assistant (Skydive-style top monochrome Dynamic Island, local CPU `SenseVoiceSmall INT8` + `Silero VAD`, and any OpenAI-compatible multimodal vision model API).

## Quick Launch

1. **Check environment readiness** (PowerShell 5.1 & 7 compatible):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\install.ps1 -CheckOnly
   ```
2. **If anything prints `False`, run the idempotent installer** (creates `.venv`, builds `native/driver.dll` if missing, downloads ~230 MB CPU voice models, generates `assets/desk_dive.ico`, and creates the `DeskDive` Desktop shortcut):
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\install.ps1
   ```
3. **Configure API Key**:
   - Only if the user supplies a key, write `DEEPSEEK_API_KEY=<key>` to `.env` (never print or commit `.env`).
   - Users can also configure `API Key` / `API Base URL` / `model` via Tray or island menu → `偏好设置...`.
4. **Launch**:
   - Windowless desktop app:
     ```powershell
     powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1 -Windowless
     ```
     (Or double-click `DeskDive.bat` / the Desktop `DeskDive` shortcut.)
   - Foreground terminal with JSON logs:
     ```powershell
     powershell -NoProfile -ExecutionPolicy Bypass -File .\start.ps1
     ```

## Rules For AI Agents

- Never read, print, or commit `.env` or any API keys.
- Never log raw user audio, screenshots, transcripts, clipboard text, window titles, or URLs (`telemetry.py` strips PII and caps `logs/usage.jsonl` at 8 MB).
- Normal desktop actions proceed directly; high-risk blacklist items require `F7` unless overridden by `safety.whitelist`.
- Preserve `Overlay` click-through (`WS_EX_TRANSPARENT`), `MicDock` non-activating (`WS_EX_NOACTIVATE`), `_CaptionBar` click-through, and `InkCanvas` click-through when not drawing.

## Offline Verification Suite

```powershell
.\.venv\Scripts\python.exe tests\test_protocol.py
.\.venv\Scripts\python.exe tests\test_ptc.py
.\.venv\Scripts\python.exe tests\test_ai_loop_and_annotations.py
.\.venv\Scripts\python.exe tests\test_skydive_live.py
.\.venv\Scripts\python.exe tests\test_drivers.py
.\.venv\Scripts\python.exe tests\test_audio.py
.\.venv\Scripts\python.exe tests\test_app_packaging.py
.\.venv\Scripts\python.exe tests\test_telemetry_privacy.py
.\.venv\Scripts\python.exe tests\check_overlay.py
```
