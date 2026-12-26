# AGENTS.md — DeskDive Setup & Runbook

DeskDive is a native Windows x64 multimodal AI voice & vision desktop assistant built with **Go (`CGO_ENABLED=0`) + TypeScript/WebView2 + C++20 (`desk_native.dll`)**.

## Repository Layout

- `cmd/desk-dive/` — application entry point, icon resource script, and PerMonitorV2 manifest.
- `internal/` — pure-Go core packages (`agent`, `autostart`, `brain`, `config`, `executor`, `grounding`, `native`, `paths`, `runtime`, `safety`, `server`, `telemetry`, `utterance`).
- `native/` — C++20 `desk_native.dll` (low-level hooks, DXGI capture + HDR LUT + WIC JPEG, UIA + WinRT OCR, WASAPI mic, `sherpa-onnx` C API, Direct2D overlay/ink, WebView2 host & tray).
- `web/` — Vite + TypeScript monochrome UI compiled into `internal/server/webdist/` (embedded via `//go:embed`).
- `tools/` — `build-release.ps1` and `download-models.ps1`.
- `installer/DeskDive.iss` — per-user Inno Setup 6 script (`PrivilegesRequired=lowest`).

## Build & Verify

```powershell
# Full portable release build (compiles native DLL, UI, Go exe, stages models & ZIP)
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\build-release.ps1 -Zip

# Run full Go test suite (requires bin\desk_native.dll built by native\build.ps1)
$env:CGO_ENABLED = '0'
go test -v ./...

# Hardware & model self-check
.\dist\DeskDive\DeskDive.exe --self-check
```

## Rules For AI Agents

- Never read, print, commit, or package `.env` or any API keys.
- Never bundle `logs/` or `.env` into `dist\DeskDive\`.
- Never log raw audio, screenshots, transcripts, clipboard contents, window titles, or URLs (`internal/telemetry` strips PII and caps `logs/usage.jsonl` at 8 MB).
- Never touch the real `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` registry key during automated tests.
- Keep `desk_native.dll` compiling with zero warnings under MSVC `/std:c++20 /W4 /WX`.
- Preserve `DeskDiveD2DOverlay` click-through (`WS_EX_TRANSPARENT`) when not drawing ink, and allow `WS_EX_NOACTIVATE` removal in muted text-input mode so Chinese IME works natively.
