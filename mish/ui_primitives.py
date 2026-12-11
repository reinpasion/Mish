"""Shared desktop palette, text metrics, easing, and small render helpers."""
from __future__ import annotations

import math
import winreg
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
from collections import OrderedDict

from .eyes import _hex_rgb, _mix, _rgb_hex
from .win_utils import _U32, clamp


def ease_in_cubic(t: float) -> float:
    return t * t * t


def ease_out_back(t: float, s: float = 0.9) -> float:
    """Eases out with a small overshoot, like a spring settling."""
    t -= 1.0
    return 1.0 + (s + 1.0) * t ** 3 + s * t ** 2


def smoothstep(t: float) -> float:
    t = clamp(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _primary_rect() -> tuple[int, int, int, int]:
    return 0, 0, _U32.GetSystemMetrics(0), _U32.GetSystemMetrics(1)


THEMES = {
    "dark": dict(
        name="dark",
        bg="#070a11", card="#0d121d", line="#1e293b", text="#e2e8f0",
        text_hi="#f8fafc", muted="#64748b", hover="#131a2a",
        shell_rgb=(5, 7, 11), shell_outline=(255, 255, 255, 46),
        bubble_rgb=(6, 9, 16), bubble_text=(248, 250, 252, 255),
        shadow_rgb=(0, 0, 0, 255), is_light=False,
    ),
    "light": dict(
        name="light",
        bg="#f8fafc", card="#ffffff", line="#cbd5e1", text="#0f172a",
        text_hi="#020617", muted="#64748b", hover="#e2e8f0",
        shell_rgb=(248, 250, 252), shell_outline=(15, 23, 42, 46),
        bubble_rgb=(248, 250, 252), bubble_text=(15, 23, 42, 255),
        shadow_rgb=(255, 255, 255, 255), is_light=True,
    ),
}


def system_is_light() -> bool:
    """Read Windows Personalize\\AppsUseLightTheme (1 = Light, 0 = Dark)."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as k:
            val, _ = winreg.QueryValueEx(k, "AppsUseLightTheme")
            return bool(val)
    except Exception:
        return False


def get_theme(mode: str = "auto") -> dict:
    if mode == "light" or (mode == "auto" and system_is_light()):
        return THEMES["light"]
    return THEMES["dark"]


def adaptive_accent(hex_col: str, is_light: bool) -> str:
    """Darken bright pastel/cyan glow colors on light backgrounds so text & icons stay readable."""
    if not is_light:
        return hex_col
    r, g, b = _hex_rgb(hex_col)
    if (0.299 * r + 0.587 * g + 0.114 * b) > 155:
        return _rgb_hex((r * 0.58, g * 0.58, b * 0.58))
    return hex_col


def _hover_group(win, widgets, on, off):
    """Run on()/off() as the pointer enters/leaves any widget of a group (no flicker between children)."""
    def check():
        try:
            under = win.winfo_containing(*win.winfo_pointerxy())
        except Exception:
            under = None
        (on if under in widgets else off)()
    for w in widgets:
        w.bind("<Enter>", lambda e: win.after(1, check), add="+")
        w.bind("<Leave>", lambda e: win.after(1, check), add="+")


def _lum(rgb) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


def _mixhex(a: str, b: str, t: float) -> str:
    return _rgb_hex(_mix(_hex_rgb(a), _hex_rgb(b), t))


def _parent_bg(parent, fallback: str) -> str:
    try:
        v = str(parent.cget("bg"))
        return v if v.startswith("#") and len(v) == 7 else fallback
    except Exception:
        return fallback


def ui_colors(theme: dict, accent: str) -> dict:
    """The palette every PIL widget draws from. `theme` is face.theme, `accent` is face.eye_col."""
    light = bool(theme["is_light"])
    acc = adaptive_accent(accent, light)
    return dict(
        bg=theme["bg"], card=theme["card"], line=theme["line"], text=theme["text"], text_hi=theme["text_hi"],
        muted=theme["muted"], hover=theme["hover"], accent=acc, light=light,
        rose="#e11d48" if light else "#fb7185",
        on_accent="#ffffff" if _lum(_hex_rgb(acc)) < 150 else "#05070b",
    )


def _aa(w: int, h: int):
    S = _SS
    img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img), S


def _down(img, w: int, h: int):
    return img.resize((w, h), Image.Resampling.LANCZOS)


def _bg_rgb(widget):
    """Widget background as an (r, g, b) tuple, whatever form Tk reports it in."""
    try:
        v = str(widget.cget("bg"))
        if len(v) == 7 and v.startswith("#"):
            return _hex_rgb(v)
        r, g, b = widget.winfo_rgb(v)
        return (r >> 8, g >> 8, b >> 8)
    except Exception:
        return (0, 0, 0)


def _flatten(img, rgb, snap: int = 0):
    """Composite an RGBA image onto a solid colour -> opaque RGB. Edges blend with the real background, so there is
    no fringe. snap > 0 forces pixels with alpha below it to exactly `rgb` (used for -transparentcolor keys)."""
    a = img.getchannel("A")
    if snap:
        a = a.point(lambda v: 0 if v < snap else v)
    base = Image.new("RGB", img.size, rgb)
    base.paste(img.convert("RGB"), mask=a)
    return base


def _soft_shadow(size, box, blur, alpha, clip=None):
    """Black blurred ellipse -> RGBA layer (optionally clipped by an L mask)."""
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).ellipse(box, fill=255)
    m = m.filter(ImageFilter.GaussianBlur(blur)).point(lambda v: int(v * alpha))
    if clip is not None:
        m = ImageChops.multiply(m, clip)
    lay = Image.new("RGBA", size, (0, 0, 0, 255))
    lay.putalpha(m)
    return lay


_SS = 4                                         # supersampling factor


_FONT_CACHE = OrderedDict()


_FONT_FILES = ("segoeui.ttf", "seguisb.ttf", "arial.ttf", "DejaVuSans.ttf")


_EMOJI_FILES = ("seguiemj.ttf",)


def _cache_put(cache: OrderedDict, key, value, limit: int):
    cache[key] = value
    cache.move_to_end(key)
    if len(cache) > limit:
        cache.popitem(last=False)


def _font(px: float, emoji: bool = False):
    key = (round(px * _SS), emoji)
    f = _FONT_CACHE.get(key)
    if f is not None:
        _FONT_CACHE.move_to_end(key)
    else:
        for name in (_EMOJI_FILES if emoji else _FONT_FILES):
            try:
                f = ImageFont.truetype(name, key[0])
                break
            except Exception:
                continue
        if f is None and not emoji:
            try:
                f = ImageFont.load_default(key[0])
            except Exception:
                f = ImageFont.load_default()
        _cache_put(_FONT_CACHE, key, f, 64)
    return f


def _is_emoji(ch: str) -> bool:
    o = ord(ch)
    return 0x2300 <= o <= 0x23FF or o >= 0x2600


def _runs(text: str):
    out: list = []
    for ch in text.replace("\ufe0f", ""):
        e = _is_emoji(ch)
        if out and out[-1][0] == e:
            out[-1][1] += ch
        else:
            out.append([e, ch])
    return out


def _measure(text: str, px: float) -> float:
    total = 0.0
    for e, run in _runs(text):
        f = _font(px, e) or _font(px)
        total += f.getlength(run)
    return total / _SS


def _wrap(text: str, px: float, width: float, max_lines: int) -> list:
    lines: list = []
    for para in text.split("\n"):
        cur = ""
        for word in para.split(" "):
            trial = (cur + " " + word).strip() if cur else word
            if _measure(trial, px) <= width:
                cur = trial
                continue
            if cur:
                lines.append(cur)
            cur = ""
            while _measure(word, px) > width and len(word) > 1:      # break an over-long word
                n = len(word)
                while n > 1 and _measure(word[:n], px) > width:
                    n -= 1
                lines.append(word[:n])
                word = word[n:]
            cur = word
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        while last and _measure(last + "...", px) > width:
            last = last[:-1]
        lines[-1] = last.rstrip() + "..."
    return lines


EYE_PAD, EYE_CY, EYE_GAP, NOTCH_BG = 10, 44, 20, (11, 13, 18)     # NOTCH_BG = #0B0D12, always dark


SHAPE_DIMS = {                       # shape -> (width, height, corner radius) in px
    "pill": (16, 28, 8), "round": (24, 24, 12), "slim": (10, 30, 5),
    "visor": (26, 14, 7), "square": (18, 22, 4),
}


def _squircle_points(cx, cy, a, b, n=4.5, steps=200):
    """Superellipse outline (|x/a|^n + |y/b|^n = 1): a true squircle rather than a rounded rectangle."""
    pts = []
    for i in range(steps):
        t = 2 * math.pi * i / steps
        c, s = math.cos(t), math.sin(t)
        pts.append((cx + a * math.copysign(abs(c) ** (2.0 / n), c),
                    cy + b * math.copysign(abs(s) ** (2.0 / n), s)))
    return pts


def create_icon_image():
    S, N = 4, 64
    img = Image.new("RGBA", (N * S, N * S), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((2 * S, 2 * S, (N - 2) * S, (N - 2) * S), fill=(7, 10, 17, 255),
                                outline=(30, 41, 59, 255), width=2 * S)
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for cx in (23, 41):
        gd.rounded_rectangle(((cx - 4.5) * S, 21 * S, (cx + 4.5) * S, 43 * S), radius=4.5 * S, fill=(255, 255, 255, 255))
    glow = glow.filter(ImageFilter.GaussianBlur(3 * S))
    glow.putalpha(glow.getchannel("A").point(lambda v: int(v * 0.7)))
    img = Image.alpha_composite(img, glow)
    d = ImageDraw.Draw(img)
    for cx in (23, 41):
        d.rounded_rectangle(((cx - 4.5) * S, 21 * S, (cx + 4.5) * S, 43 * S), radius=4.5 * S, fill=(255, 255, 255, 255))
    return img.resize((N, N), Image.Resampling.LANCZOS)
