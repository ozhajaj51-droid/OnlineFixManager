import tkinter.font as tkfont

BG = "#0b0f13"
SURFACE = "#121a21"
SURFACE_ALT = "#182330"
BORDER = "#22313f"
TEXT = "#e8f1f8"
MUTED = "#7d93a6"
ACCENT = "#43a51f"
ACCENT_HOVER = "#55c733"
ACCENT_DARK = "#2f7a15"
DANGER = "#e05252"
WARNING = "#e0a852"
INFO = "#4aa8e0"

FONT_FAMILY = "Segoe UI"


def font(size=10, weight="normal"):
    return (FONT_FAMILY, size, weight)


def init_fonts(root):
    families = set(tkfont.families(root))
    family = FONT_FAMILY if FONT_FAMILY in families else "Tahoma"
    globals()["FONT_FAMILY"] = family
    return family
