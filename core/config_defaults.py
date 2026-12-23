"""Minimal user configuration defaults, deep-merge loading, and safe .env helpers."""
import copy
from pathlib import Path

import yaml

DEFAULT_CONFIG = {
    "input_mode": "live",
    "audio": {
        "device": None,
        "pre_roll_ms": 400,
        "silence_ms": 360,
        "threshold": 0.5,
        "max_seconds": 15,
    },
    "capture": {
        "backend": "auto",
        "fps": 12,
        "max_edge": 1920,
        "jpeg_quality": 88,
    },
    "safety": {
        "takeover_px": 35,
        "preview_ms": 120,
        "whitelist": {
            "auto_approve_safe_open_app": True,
            "hotkeys": [],
            "keywords": [],
            "apps": [],
            "windows": [],
        },
    },
    "hotkeys": {
        "run": "F8",
        "quit": "F9",
        "confirm": "F7",
    },
    "asr": {
        "enabled": True,
        "model_dir": ".runtime/sensevoice",
        "threads": 4,
        "language": "auto",
    },
    "temporal": {
        "max_frames": 5,
        "window_s": 2.0,
        "diff_threshold": 1.2,
        "context_edge": 768,
        "context_quality": 65,
    },
    "brain": {
        "url": "https://api.deepseek.com/v1/chat/completions",
        "model": "deepseek-flash",
        "api_key_env": "DEEPSEEK_API_KEY",
        "thinking": "disabled",
        "timeout_s": 30,
        "max_tokens": 1024,
        "max_replans": 16,
    },
    "logging": {
        "enabled": True,
        "level": "INFO",
        "max_mb": 2,
        "backups": 3,
    },
}


def deep_merge(base: dict, override: dict | None) -> dict:
    """Recursively merge override onto a deep copy of base."""
    merged = copy.deepcopy(base)
    if not isinstance(override, dict):
        return merged
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def load_merged_config(path: Path) -> dict:
    """Load user config.yaml (optional/minimal) merged over DEFAULT_CONFIG."""
    p = Path(path)
    if not p.is_file():
        return copy.deepcopy(DEFAULT_CONFIG)
    with p.open(encoding="utf-8") as stream:
        raw = yaml.safe_load(stream)
    return deep_merge(DEFAULT_CONFIG, raw if isinstance(raw, dict) else {})


def save_minimal_config(config_path: Path, updates: dict) -> dict:
    """Merge updates into existing minimal YAML without dumping hidden defaults."""
    p = Path(config_path)
    existing = {}
    if p.is_file():
        with p.open(encoding="utf-8") as stream:
            raw = yaml.safe_load(stream)
            if isinstance(raw, dict):
                existing = raw
    merged_raw = deep_merge(existing, updates)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as stream:
        yaml.safe_dump(
            merged_raw,
            stream,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        )
    return deep_merge(DEFAULT_CONFIG, merged_raw)


def read_env_value(env_path: Path, key: str) -> str:
    """Read a single KEY value from a .env file without modifying anything."""
    p = Path(env_path)
    if not p.is_file():
        return ""
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def write_env_value(env_path: Path, key: str, value: str) -> None:
    """Update or append KEY=value in .env while preserving comments and other keys."""
    p = Path(env_path)
    lines = []
    if p.is_file():
        lines = p.read_text(encoding="utf-8").splitlines()
    new_line = f"{key}={value.strip()}"
    replaced = False
    out = []
    for line in lines:
        stripped = line.strip()
        if not replaced and stripped and not stripped.startswith("#") and "=" in stripped:
            k, _ = stripped.split("=", 1)
            if k.strip() == key:
                out.append(new_line)
                replaced = True
                continue
        out.append(line)
    if not replaced:
        out.append(new_line)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
