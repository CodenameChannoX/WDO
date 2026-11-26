"""Colours shared by the setup program (they mirror app.py's golden palette, which a test keeps in step),
plus the title-bar painter."""
import ctypes
import sys

BODY, SCREEN, LIMB = '#D9AF51', '#F4ECC5', '#F0D774'
RED, YELLOW, DARK = '#D3122F', '#FFCF33', '#2F2A30'
INK, SLOT = '#321622', '#2B1A24'
SCREEN_DARK, SCREEN_EDGE, LIMB_HI = '#EBDDA8', '#DDC79B', '#F7E59B'
MUTED_INK = '#6B4A2B'          # small text on the cream screen
CAPTION_INK = '#4A2F1A'        # small text on the gold body
TONE = {'info': MUTED_INK, 'ok': '#1E6B34', 'warn': '#9A5B00', 'err': '#B3123A'}


def style_titlebar(window, caption: str, text: str, border: str) -> None:
    """Windows 11: paint the title bar in the body colour so the whole window looks like one device.
    Older Windows ignores these settings and keeps its normal title bar."""
    if not sys.platform.startswith('win'):
        return
    try:
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())

        def colorref(color: str) -> int:
            r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            return r | (g << 8) | (b << 16)
        for attribute, color in ((35, caption), (36, text), (34, border)):    # caption, caption text, border
            value = ctypes.c_int(colorref(color))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass
