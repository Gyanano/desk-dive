"""Vercel Geist Dark Mode design tokens and font helpers for DeskDive HUD."""
from PySide6.QtGui import QColor, QFont

# Pure monochrome Skydive × Vercel Geist Dark palette
MONO_WHITE = "#ffffff"
MONO_PRIMARY = "#ededed"
MONO_SILVER = "#a3a3a3"
MONO_MUTED = "#737373"
MONO_DIM = "#525252"
MONO_TRACK = "#262626"

BG_CANVAS = "#000000"
BG_SURFACE = "#0a0a0a"
BG_ELEVATED = "#141414"
BG_HOVER = "#1f1f1f"
BG_FOOTER = "#050505"

BORDER = "#262626"
BORDER_SUBTLE = "#1a1a1a"
BORDER_HOVER = "#4a4a4a"

TEXT_PRIMARY = "#ededed"
TEXT_SECONDARY = "#8a8a8a"
TEXT_MUTED = "#666666"
TEXT_KEYCAP = "#a3a3a3"

INVERTED_BG = "#ffffff"
INVERTED_FG = "#000000"
INVERTED_HOVER = "#e5e5e5"

# Legacy semantic aliases kept for backward compatibility
ACCENT_BLUE = "#0070f3"
ACCENT_BLUE_BORDER = "#3a3a3a"
ACCENT_GREEN = "#10b981"
ACCENT_MINT = "#00e599"
ACCENT_AMBER = "#f5a623"
ACCENT_AMBER_BG = "#141414"
ACCENT_RED = "#ee0000"
ACCENT_RED_TEXT = "#ff4d4f"
ACCENT_RED_BG = "#1f1f1f"
ACCENT_RED_BORDER = "#3a3a3a"

_UI_FONT_FAMILIES = ["Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI", "Sans-Serif"]
_MONO_FONT_FAMILIES = ["Cascadia Mono", "Consolas", "Courier New", "Monospace"]


def color(hex_str, alpha=255):
    c = QColor(hex_str)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


def ui_font(px=13, weight=QFont.Weight.Medium):
    """Create a Geist-style UI font capped at DemiBold (600)."""
    capped = QFont.Weight.DemiBold if int(weight) > int(QFont.Weight.DemiBold) else weight
    font = QFont(_UI_FONT_FAMILIES[0])
    font.setFamilies(_UI_FONT_FAMILIES)
    font.setPixelSize(px)
    font.setWeight(capped)
    return font


def mono_font(px=11, weight=QFont.Weight.Medium):
    """Create a monospace badge/keycap font capped at DemiBold (600)."""
    capped = QFont.Weight.DemiBold if int(weight) > int(QFont.Weight.DemiBold) else weight
    font = QFont(_MONO_FONT_FAMILIES[0])
    font.setFamilies(_MONO_FONT_FAMILIES)
    font.setPixelSize(px)
    font.setWeight(capped)
    return font
