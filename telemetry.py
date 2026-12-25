"""Privacy-preserving JSONL telemetry: console stream + bounded local rotating log.

Design (open-source desktop best practices):
- Local-only by default: zero network uploads, zero hardware/account IDs.
- Severity gating: high-frequency DEBUG events (frames, mouse moves) stay off disk.
- Client-side PII scrubbing: drops sensitive keys and redacts user paths, API keys,
  emails, and non-loopback IPs before anything touches disk.
- Bounded disk usage: RotatingFileHandler (default 2 MB x 4 files = 8 MB max).
- Ephemeral session_id: 8 random hex chars generated per launch.
"""
import atexit
from collections import deque
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import platform
import queue
import re
import sys
import threading
import time
import uuid
import zipfile

from paths import app_root

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}
_LEVEL_NAMES = {v: k for k, v in LEVELS.items()}

_EVENT_LEVELS = {
    # High-frequency / low-level diagnostics (console-only at default INFO level)
    "frame": LEVELS["DEBUG"],
    "encoded": LEVELS["DEBUG"],
    "temporal_encoded": LEVELS["DEBUG"],
    "move": LEVELS["DEBUG"],
    "click": LEVELS["DEBUG"],
    "atom": LEVELS["DEBUG"],
    "preview": LEVELS["DEBUG"],
    "landing": LEVELS["DEBUG"],
    "audio_start": LEVELS["DEBUG"],
    "audio_clip": LEVELS["DEBUG"],
    "audio_discard": LEVELS["DEBUG"],
    "cloud_http_stream": LEVELS["DEBUG"],
    "ptc_start": LEVELS["DEBUG"],
    "ptc_done": LEVELS["DEBUG"],
    "ptc_plan": LEVELS["DEBUG"],
    "waiting_for_hotkey": LEVELS["DEBUG"],
    "state": LEVELS["DEBUG"],
    "input_event": LEVELS["DEBUG"],
    "prompt_focus": LEVELS["DEBUG"],
    "http_stream": LEVELS["DEBUG"],
    "action_plan": LEVELS["DEBUG"],
    "action_end": LEVELS["DEBUG"],
    "voice_preview": LEVELS["DEBUG"],
    "model_wait": LEVELS["DEBUG"],
    "asr_result": LEVELS["DEBUG"],
    # Important lifecycle, usage summaries, and safety audit events
    "startup": LEVELS["INFO"],
    "shutdown": LEVELS["INFO"],
    "command_ready": LEVELS["INFO"],
    "task_summary": LEVELS["INFO"],
    "task_result": LEVELS["INFO"],
    "step_metrics": LEVELS["INFO"],
    "takeover": LEVELS["INFO"],
    "cancel": LEVELS["INFO"],
    "live_barge_in": LEVELS["INFO"],
    "live_listening": LEVELS["INFO"],
    "capture_paused": LEVELS["INFO"],
    "capture_resumed": LEVELS["INFO"],
    "speech_gate": LEVELS["INFO"],
    "safety_whitelist_allow": LEVELS["INFO"],
    "open_app": LEVELS["INFO"],
    "window_action": LEVELS["INFO"],
    "agent_loop_turn": LEVELS["INFO"],
    "annotations_cleared": LEVELS["INFO"],
    "settings_saved": LEVELS["INFO"],
    # Recoverable anomalies & fallbacks
    "audio_fallback": LEVELS["WARNING"],
    "capture_fallback": LEVELS["WARNING"],
    "capture_retry": LEVELS["WARNING"],
    "window_focus_fallback": LEVELS["WARNING"],
    "clipboard_fallback_unicode": LEVELS["WARNING"],
    "annotation_script_error": LEVELS["WARNING"],
    "plan_rejected": LEVELS["WARNING"],
    "ptc_replan": LEVELS["WARNING"],
    "ptc_duplicate_script_blocked": LEVELS["WARNING"],
    "plan_deduplicated": LEVELS["WARNING"],
    "hooks_ready_late": LEVELS["WARNING"],
    "command_cancelled": LEVELS["WARNING"],
    "recording_cancelled": LEVELS["WARNING"],
    # Errors & crashes
    "step_error": LEVELS["ERROR"],
    "hook_error": LEVELS["ERROR"],
    "capture_failed": LEVELS["ERROR"],
    "speech_gate_error": LEVELS["ERROR"],
    "live_asr_error": LEVELS["ERROR"],
    "fatal": LEVELS["ERROR"],
    "interrupted": LEVELS["ERROR"],
}

# Sensitive or high-cardinality user-content keys dropped unconditionally from disk logs.
_DROPPED_DISK_KEYS = frozenset({
    "asr_text", "utterance", "text", "reply", "window_title", "host", "url",
    "target", "resolved", "matched", "cause", "detail", "missing", "raw",
    "exec_pts", "pts", "notices", "failures",
})

_WIN_USER_BS_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\/\s'\"]+", re.I)
_WIN_USER_FS_RE = re.compile(r"[A-Za-z]:/Users/[^\\/\s'\"]+", re.I)
_UNIX_HOME_RE = re.compile(r"/(?:home|Users)/[^/\s'\"]+")
_API_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-]+", re.I)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_URL_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9+.\-]*://\S+")

_SESSION_ID = uuid.uuid4().hex[:8]
_file_lock = threading.Lock()
_file_handler: RotatingFileHandler | None = None
_file_level = LEVELS["INFO"]
_file_log_dir: Path | None = None
_file_cfg = {"enabled": False, "level": "INFO", "max_mb": 2, "backups": 3}


def _scrub_string(value: str, *, max_len: int = 160) -> str:
    s = _WIN_USER_BS_RE.sub(r"C:\\Users\\<USER>", value)
    s = _WIN_USER_FS_RE.sub("C:/Users/<USER>", s)
    s = _UNIX_HOME_RE.sub("/home/<USER>", s)
    s = _BEARER_RE.sub("Bearer [REDACTED]", s)
    s = _API_KEY_RE.sub("[REDACTED]", s)
    s = _URL_RE.sub("[URL]", s)
    s = _EMAIL_RE.sub("[EMAIL]", s)

    def _mask_ip(match: re.Match) -> str:
        ip = match.group(0)
        return ip if ip == "127.0.0.1" else "[IP]"

    s = _IPV4_RE.sub(_mask_ip, s)
    if len(s) > max_len:
        s = s[:max_len] + "...[truncated]"
    return s


def _sanitize_value(value, *, max_len: int = 160):
    if isinstance(value, str):
        return _scrub_string(value, max_len=max_len)
    if isinstance(value, list):
        return [_sanitize_value(v, max_len=max_len) for v in value[:32]]
    if isinstance(value, tuple):
        return [_sanitize_value(v, max_len=max_len) for v in value[:32]]
    if isinstance(value, dict):
        return {
            str(k): _sanitize_value(v, max_len=max_len)
            for k, v in value.items()
            if str(k) not in _DROPPED_DISK_KEYS
        }
    return value


def event_level(event: str, explicit_level: str | int | None = None) -> int:
    if isinstance(explicit_level, int):
        return explicit_level
    if isinstance(explicit_level, str) and explicit_level.upper() in LEVELS:
        return LEVELS[explicit_level.upper()]
    return _EVENT_LEVELS.get(event, LEVELS["INFO"])


def sanitize_for_disk(item: dict) -> dict:
    """Strip sensitive keys and redact PII before writing a record to usage.jsonl."""
    clean = {}
    for k, v in item.items():
        if k in _DROPPED_DISK_KEYS:
            continue
        limit = 2000 if k == "traceback" else 160
        clean[k] = _sanitize_value(v, max_len=limit)
    lvl = event_level(str(item.get("event", "")), item.get("level"))
    clean["level"] = _LEVEL_NAMES.get(lvl, "INFO")
    clean["session_id"] = _SESSION_ID
    return clean


def default_log_dir() -> Path:
    return app_root() / "logs"


def configure_logging(config: dict | None = None, *, log_dir: Path | None = None,
                      max_bytes: int | None = None) -> Path | None:
    """Enable or reconfigure bounded local rotating JSONL logging."""
    global _file_handler, _file_level, _file_log_dir, _file_cfg
    log_cfg = (config.get("logging") if isinstance(config, dict) and isinstance(config.get("logging"), dict) else config) or {}
    enabled = bool(log_cfg.get("enabled", True))
    level_name = str(log_cfg.get("level", "INFO")).upper()
    if level_name not in LEVELS:
        level_name = "INFO"
    max_mb = max(0.5, min(50.0, float(log_cfg.get("max_mb", 2))))
    backups = max(1, min(10, int(log_cfg.get("backups", 3))))
    target_dir = Path(log_dir) if log_dir is not None else default_log_dir()
    byte_cap = int(max_bytes) if max_bytes is not None else int(max_mb * 1024 * 1024)

    with _file_lock:
        if _file_handler is not None:
            try:
                _file_handler.flush()
                _file_handler.close()
            except OSError:
                pass
            _file_handler = None
        _file_level = LEVELS[level_name]
        _file_cfg = {"enabled": enabled, "level": level_name, "max_mb": max_mb, "backups": backups}
        _file_log_dir = target_dir
        if not enabled:
            return None
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            log_path = target_dir / "usage.jsonl"
            handler = RotatingFileHandler(
                log_path,
                maxBytes=max(256, byte_cap),
                backupCount=backups,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            _file_handler = handler
            return log_path
        except OSError:
            _file_handler = None
            return None


def disable_file_logging() -> None:
    """Flush and close the rotating file handler without stopping the stdout writer thread."""
    global _file_handler
    with _file_lock:
        if _file_handler is not None:
            try:
                _file_handler.flush()
                _file_handler.close()
            except OSError:
                pass
            _file_handler = None


def _write_disk_line(item: dict) -> None:
    with _file_lock:
        handler = _file_handler
        threshold = _file_level
        if handler is None:
            return
        lvl = event_level(str(item.get("event", "")), item.get("level"))
        if lvl < threshold:
            return
        try:
            clean = sanitize_for_disk(item)
            line = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
            record = logging.LogRecord("desk_dive", lvl, "", 0, line, (), None)
            handler.emit(record)
        except (OSError, ValueError):
            pass


def _write():
    recent = deque(maxlen=8)
    events = {"audio_start", "audio_clip", "audio_discard", "audio_fallback",
              "recording_cancelled", "step_error", "task_result", "takeover",
              "plan_rejected", "action_plan", "input_event", "hook_error"}
    fields = ("ts", "event", "trigger", "duration_ms", "reason", "error", "error_code", "http_status",
              "outcome", "source", "state", "origin", "actions", "status")
    while (item := _messages.get()) is not None:
        if item.get("event") == "__flush__":
            ev = item.get("ack")
            if ev is not None:
                ev.set()
            continue
        if item["event"] in events:
            recent.append({k: item[k] for k in fields if item.get(k) is not None})
        if item["event"] == "shutdown":
            item["recent"] = list(recent)
        _write_disk_line(item)
        out = sys.stdout
        if out is None:
            continue
        try:
            out.write(json.dumps(item, ensure_ascii=True, separators=(",", ":")) + "\n")
            out.flush()
        except (OSError, ValueError):
            pass


_messages = queue.SimpleQueue()
_writer = threading.Thread(target=_write, name="json-stdout", daemon=True)
_writer.start()


def log(event, **fields):
    _messages.put({"ts": time.time(), "event": event, **fields})


def flush_log(timeout: float = 2.0) -> None:
    """Block briefly until all queued log entries have been written to stdout/disk."""
    if not _writer.is_alive():
        return
    ack = threading.Event()
    _messages.put({"event": "__flush__", "ack": ack})
    ack.wait(timeout=timeout)
    with _file_lock:
        if _file_handler is not None:
            try:
                _file_handler.flush()
            except OSError:
                pass


def export_diagnostics(log_dir: Path | None = None, *, config: dict | None = None) -> Path:
    """Bundle rotated anonymized usage logs + non-identifying metadata into a zip archive."""
    flush_log()
    target_dir = Path(log_dir) if log_dir is not None else (_file_log_dir or default_log_dir())
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    zip_path = target_dir / f"desk-dive-diag-{stamp}.zip"

    cfg = config if isinstance(config, dict) else {}
    meta = {
        "session_id": _SESSION_ID,
        "exported_at_utc": datetime.now(timezone.utc).isoformat(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "input_mode": cfg.get("input_mode"),
        "log_level": _file_cfg.get("level", "INFO"),
        "max_mb": _file_cfg.get("max_mb", 2),
        "backups": _file_cfg.get("backups", 3),
    }

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        for p in sorted(target_dir.glob("usage.jsonl*")):
            if p.is_file():
                zf.write(p, arcname=p.name)
    return zip_path


def close_log():
    if _writer.is_alive():
        _messages.put(None)
        _writer.join(timeout=2)
    disable_file_logging()


atexit.register(close_log)


def elapsed_ms(start):
    return round((time.perf_counter() - start) * 1000, 3)
