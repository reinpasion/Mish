"""Pillow-backed controls shared by desktop panels."""
from __future__ import annotations

import math
import time
import tkinter as tk
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk

from .eyes import STATE_RGB, _hex_rgb, _rgb_hex
from .ui_primitives import (
    NOTCH_BG,
    SHAPE_DIMS,
    _aa,
    _bg_rgb,
    _down,
    _flatten,
    _font,
    _lum,
    _measure,
    _mixhex,
    _parent_bg,
    _soft_shadow,
    _squircle_points,
    get_theme,
    smoothstep,
    ui_colors,
)
from .win_utils import clamp


def render_card(w: int, h: int, radius: int, fill: str, line: str):
    """Rounded rectangle with a crisp 1px hairline. The outline is drawn inside the box, so after an exact 4:1 BOX
    downsample it covers exactly one pixel row/column (LANCZOS would ring and soften it)."""
    img, d, S = _aa(w, h)
    d.rounded_rectangle((0, 0, w * S - 1, h * S - 1), radius=radius * S, fill=fill, outline=line, width=S)
    return img.resize((w, h), Image.Resampling.BOX)


def render_shell(w: int, h: int, radius: int, fill: str, line: str, key_rgb):
    """Shell art for a -transparentcolor window: opaque RGB over the key colour. Pixels that are mostly outside the
    curve (alpha < 110) become exactly the key colour, so Windows cuts them out and no off-key halo is left."""
    return _flatten(render_card(w, h, radius, fill, line), key_rgb, snap=110)


def render_pill_button(w: int, h: int, text: str, c: dict, kind: str = "secondary", state: str = "normal",
                       px: float = 9):
    img, d, S = _aa(w, h)
    if kind == "primary":
        base, fg, line = c["accent"], c["on_accent"], None
        tone = "#000000" if _lum(_hex_rgb(base)) > 140 else "#ffffff"
    elif kind == "danger":
        base, fg, line, tone = c["card"], c["rose"], c["line"], c["rose"]
    else:
        base, fg, line, tone = c["hover"], c["text"], c["line"], c["text"]
    if state == "hover":
        base = _mixhex(base, tone, 0.10)
    elif state == "press":
        base = _mixhex(base, tone, 0.20)
    elif state == "disabled":
        base, fg, line = c["card"], c["muted"], c["line"]
    d.rounded_rectangle((0, 0, w * S - 1, h * S - 1), radius=h * S / 2.0, fill=base, outline=line, width=S)
    f = _font(px)
    cx, cy = w * S / 2.0, h * S / 2.0 + (S if state == "press" else 0)
    try:
        d.text((cx, cy), text, font=f, fill=fg, anchor="mm")
    except Exception:
        d.text((cx - f.getlength(text) / 2.0, cy - px * S * 0.6), text, font=f, fill=fg)
    return _down(img, w, h)


def render_toggle(w: int, h: int, t: float, c: dict, hover: bool = False):
    """Switch track + knob. t = 0 (off) .. 1 (on); the knob colour blends white -> on_accent so it never
    disappears against a white accent."""
    img, d, S = _aa(w, h)
    off = _mixhex(c["line"], c["muted"], 0.35)
    track = _mixhex(off, c["accent"], t)
    if hover:
        track = _mixhex(track, "#000000" if c["light"] else "#ffffff", 0.08)
    box = (0, 0, w * S - 1, h * S - 1)
    d.rounded_rectangle(box, radius=h * S / 2.0, fill=track)
    clip = Image.new("L", img.size, 0)
    ImageDraw.Draw(clip).rounded_rectangle(box, radius=h * S / 2.0, fill=255)
    r = (h - 6) / 2.0
    x, cy = 3 + r + t * (w - 6 - 2 * r), h / 2.0
    img = Image.alpha_composite(img, _soft_shadow(img.size, ((x - r) * S, (cy - r + 1) * S, (x + r) * S,
                                                             (cy + r + 1) * S), 1.2 * S, 0.35, clip))
    ImageDraw.Draw(img).ellipse(((x - r) * S, (cy - r) * S, (x + r) * S, (cy + r) * S),
                                fill=_mixhex("#ffffff", c["on_accent"], t))
    return _down(img, w, h)


def render_slider(w: int, h: int, frac: float, c: dict, hover: bool = False, press: bool = False,
                  label: str = "", label_w: int = 0, pad: int = 10):
    img, d, S = _aa(w, h)
    tx0, tx1, cy, th = pad, w - label_w - pad, h / 2.0, 4
    frac = clamp(frac, 0.0, 1.0)
    kx = tx0 + frac * (tx1 - tx0)
    d.rounded_rectangle((tx0 * S, (cy - th / 2) * S, tx1 * S, (cy + th / 2) * S), radius=th * S / 2.0,
                        fill=_mixhex(c["line"], c["muted"], 0.25))
    if kx - tx0 > 0.5:
        d.rounded_rectangle((tx0 * S, (cy - th / 2) * S, kx * S, (cy + th / 2) * S), radius=th * S / 2.0,
                            fill=c["accent"])
    r = 7.0 if (hover or press) else 6.0
    if press:                                                       # soft accent halo while dragging
        g = Image.new("L", img.size, 0)
        ImageDraw.Draw(g).ellipse(((kx - r - 4) * S, (cy - r - 4) * S, (kx + r + 4) * S, (cy + r + 4) * S), fill=255)
        g = g.filter(ImageFilter.GaussianBlur(2 * S)).point(lambda v: int(v * 0.30))
        halo = Image.new("RGBA", img.size, _hex_rgb(c["accent"]) + (255,))
        halo.putalpha(g)
        img = Image.alpha_composite(img, halo)
    img = Image.alpha_composite(img, _soft_shadow(img.size, ((kx - r) * S, (cy - r + 1) * S, (kx + r) * S,
                                                             (cy + r + 1) * S), 1.2 * S, 0.40))
    dd = ImageDraw.Draw(img)
    dd.ellipse(((kx - r) * S, (cy - r) * S, (kx + r) * S, (cy + r) * S), fill="#ffffff",
               outline=c["accent"], width=int(1.5 * S))
    if label:
        f = _font(8.5)
        try:
            dd.text(((w - 2) * S, cy * S), label, font=f, fill=c["muted"], anchor="rm")
        except Exception:
            dd.text(((w - 2) * S - f.getlength(label), (cy - 6) * S), label, font=f, fill=c["muted"])
    return _down(img, w, h)


class _PilCanvas(tk.Canvas):
    """Canvas that shows one PIL image through a single reusable PhotoImage and cleans up after itself.
    The image is flattened onto the canvas background (opaque RGB), so corners are smooth on any theme."""

    def __init__(self, parent, w: int, h: int, bg: str, **kw):
        super().__init__(parent, width=w, height=h, bg=bg, highlightthickness=0, bd=0, **kw)
        self.w, self.h = int(w), int(h)
        self._photo = None
        self._item = None
        self._after = None
        self._alive = True

    def configure(self, cnf=None, **kw):
        out = super().configure(cnf, **kw)
        if (kw.keys() & {"bg", "background"}) and getattr(self, "_alive", False) \
                and getattr(self, "_photo", None) is not None:
            self._draw()                                             # the art is baked onto the old colour
        return out
    config = configure

    def _show(self, img):
        try:
            flat = _flatten(img, _bg_rgb(self))
            if self._photo is None or (self._photo.width(), self._photo.height()) != flat.size:
                self._photo = ImageTk.PhotoImage(flat, master=self)
                if self._item is None:
                    self._item = self.create_image(0, 0, image=self._photo, anchor="nw")
                else:
                    self.itemconfigure(self._item, image=self._photo)
            else:
                self._photo.paste(flat)                              # in place: no new image per frame
        except tk.TclError:
            pass

    def destroy(self):
        self._alive = False
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except Exception:
                pass
            self._after = None
        self._photo = self._item = None
        try:
            super().destroy()
        except tk.TclError:
            pass


class PillButton(_PilCanvas):
    """Anti-aliased pill button. kind: 'secondary' | 'primary' | 'danger'. Hover and press states."""

    def __init__(self, parent, text: str, command=None, theme: dict | None = None, accent: str = "#ffffff",
                 kind: str = "secondary", height: int = 26, padx: int = 14, width: int | None = None,
                 px: float = 9, bg: str | None = None):
        self._theme = theme or get_theme("auto")
        self._accent, self._kind, self._px, self._padx = accent, kind, px, padx
        self._text, self._command = text, command
        self._enabled, self._hover, self._press, self._fixed_w = True, False, False, width
        self._c = ui_colors(self._theme, accent)
        w = width or int(math.ceil(_measure(text, px))) + 2 * padx
        super().__init__(parent, w, height, bg or _parent_bg(parent, self._c["bg"]), cursor="hand2")
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False, press=False))
        self.bind("<ButtonPress-1>", lambda e: self._set(press=True))
        self.bind("<ButtonRelease-1>", self._release)
        self._draw()

    def _state(self) -> str:
        if not self._enabled:
            return "disabled"
        return "press" if self._press else "hover" if self._hover else "normal"

    def _draw(self):
        if self._alive:
            self._show(render_pill_button(self.w, self.h, self._text, self._c, self._kind, self._state(), self._px))

    def _set(self, **kw):
        if "hover" in kw:
            self._hover = kw["hover"]
        if "press" in kw:
            self._press = kw["press"] and self._enabled
        self._draw()

    def _release(self, e):
        was = self._press
        self._set(press=False)
        if was and self._enabled and 0 <= e.x < self.w and 0 <= e.y < self.h and self._command:
            self._command()

    def set_text(self, text: str):
        self._text = text
        if not self._fixed_w:
            self.w = int(math.ceil(_measure(text, self._px))) + 2 * self._padx
            self.configure(width=self.w)
        self._draw()

    def set_kind(self, kind: str):
        self._kind = kind
        self._draw()

    def retheme(self, theme: dict, accent: str | None = None, bg: str | None = None):
        self._theme, self._accent = theme, accent or self._accent
        self._c = ui_colors(theme, self._accent)
        self.configure(bg=bg or _parent_bg(self.master, self._c["bg"]))
        self._draw()


class ToggleSwitch(_PilCanvas):
    """40x22 switch with an eased 160 ms knob slide. command(value) fires immediately on click."""
    W, H = 40, 22

    def __init__(self, parent, value: bool = False, command=None, theme: dict | None = None,
                 accent: str = "#ffffff", bg: str | None = None):
        self._theme = theme or get_theme("auto")
        self._accent, self._command, self._value = accent, command, bool(value)
        self._c = ui_colors(self._theme, accent)
        self._t = 1.0 if self._value else 0.0
        self._from = self._goal = self._t
        self._t0, self._hover = 0.0, False
        super().__init__(parent, self.W, self.H, bg or _parent_bg(parent, self._c["bg"]), cursor="hand2")
        self.bind("<Enter>", lambda e: self._hov(True))
        self.bind("<Leave>", lambda e: self._hov(False))
        self.bind("<Button-1>", lambda e: self.toggle())
        self._draw()

    def _hov(self, on: bool):
        self._hover = on
        self._draw()

    def _draw(self):
        if self._alive:
            self._show(render_toggle(self.W, self.H, self._t, self._c, self._hover))

    def get(self) -> bool:
        return self._value

    def set(self, value: bool, animate: bool = False):
        self._value = bool(value)
        goal = 1.0 if self._value else 0.0
        if animate:
            self._from, self._goal, self._t0 = self._t, goal, time.perf_counter()
            if self._after is None:
                self._step()
        else:
            self._t = self._from = self._goal = goal
            self._draw()

    def toggle(self):
        self.set(not self._value, animate=True)
        if self._command:
            self._command(self._value)

    def _step(self):
        self._after = None
        if not self._alive:
            return
        u = min(1.0, (time.perf_counter() - self._t0) / 0.16)
        self._t = self._from + (self._goal - self._from) * smoothstep(u)
        self._draw()
        if u < 1.0:
            try:
                self._after = self.after(14, self._step)
            except tk.TclError:
                self._after = None

    def retheme(self, theme: dict, accent: str | None = None, bg: str | None = None):
        self._theme, self._accent = theme, accent or self._accent
        self._c = ui_colors(theme, self._accent)
        self.configure(bg=bg or _parent_bg(self.master, self._c["bg"]))
        self._draw()


class RoundSlider(_PilCanvas):
    """Rounded slider. command(value) while dragging, on_release(value) once on mouse-up (save there)."""
    PAD, LABEL_W = 10, 40

    def __init__(self, parent, from_: float, to: float, value: float, command=None, on_release=None,
                 width: int = 280, height: int = 24, step: float | None = None, fmt=None,
                 theme: dict | None = None, accent: str = "#ffffff", bg: str | None = None):
        self._theme = theme or get_theme("auto")
        self._accent, self._command, self._on_release = accent, command, on_release
        self._lo, self._hi, self._step_v, self._fmt = float(from_), float(to), step, fmt
        self._val = clamp(float(value), self._lo, self._hi)
        self._c = ui_colors(self._theme, accent)
        self._hover = self._press = False
        super().__init__(parent, width, height, bg or _parent_bg(parent, self._c["bg"]), cursor="hand2")
        self.bind("<Enter>", lambda e: self._flag(hover=True))
        self.bind("<Leave>", lambda e: self._flag(hover=False))
        self.bind("<ButtonPress-1>", self._down_ev)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._up)
        self._draw()

    @property
    def value(self) -> float:
        return self._val

    def _label_w(self) -> int:
        return self.LABEL_W if self._fmt else 0

    def _draw(self):
        if not self._alive:
            return
        span = (self._hi - self._lo) or 1.0
        self._show(render_slider(self.w, self.h, (self._val - self._lo) / span, self._c, self._hover, self._press,
                                 self._fmt(self._val) if self._fmt else "", self._label_w(), self.PAD))

    def _flag(self, **kw):
        self._hover = kw.get("hover", self._hover)
        self._press = kw.get("press", self._press)
        self._draw()

    def _from_x(self, x: float) -> float:
        tx0, tx1 = self.PAD, self.w - self._label_w() - self.PAD
        v = self._lo + clamp((x - tx0) / max(1.0, tx1 - tx0), 0.0, 1.0) * (self._hi - self._lo)
        return round(v / self._step_v) * self._step_v if self._step_v else v

    def _down_ev(self, e):
        self._press = True
        self._move(e)

    def _move(self, e):
        if not self._press:
            return
        v = clamp(self._from_x(e.x), self._lo, self._hi)
        if v != self._val:
            self._val = v
            if self._command:
                self._command(v)
        self._draw()

    def _up(self, _e):
        self._press = False
        self._draw()
        if self._on_release:
            self._on_release(self._val)

    def set(self, value: float):
        self._val = clamp(float(value), self._lo, self._hi)
        self._draw()

    def retheme(self, theme: dict, accent: str | None = None, bg: str | None = None):
        self._theme, self._accent = theme, accent or self._accent
        self._c = ui_colors(theme, self._accent)
        self.configure(bg=bg or _parent_bg(self.master, self._c["bg"]))
        self._draw()


class RoundedCard(tk.Canvas):
    """10px inner card: put widgets in `.body`. Height follows the content (see sync()); width follows the parent.
    The card art is flattened onto the canvas background, so corners blend cleanly in Dark and Light."""

    def __init__(self, parent, theme: dict | None = None, radius: int = 10, pad: int = 10, bg: str | None = None,
                 fill: str | None = None, line: str | None = None):
        self._theme = theme or get_theme("auto")
        self._fill, self._line = fill, line                           # optional overrides (input wells)
        self._r, self._size = radius, (0, 0)
        self._pad = max(int(pad), int(math.ceil(radius - (radius - 1) / math.sqrt(2))))   # body corners stay inside the curve
        self._photo = self._bg_item = None
        super().__init__(parent, bg=bg or _parent_bg(parent, self._theme["bg"]), highlightthickness=0, bd=0,
                         height=2 * self._pad + 8)
        self.body = tk.Frame(self, bg=self._fill or self._theme["card"])
        self._wid = self.create_window(self._pad, self._pad, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._fit)
        self.bind("<Configure>", self._resize)

    def configure(self, cnf=None, **kw):
        out = super().configure(cnf, **kw)
        if (kw.keys() & {"bg", "background"}) and self._photo is not None:
            self._rerender()                                          # art was flattened onto the old bg
        return out
    config = configure

    def sync(self):
        """Set the canvas height to fit the card contents."""
        try:
            want = self.body.winfo_reqheight() + 2 * self._pad
            if int(self.cget("height")) != want:
                self.configure(height=want)
        except tk.TclError:
            pass

    def _fit(self, _e=None):
        self.sync()

    def _rerender(self):
        self._size = (0, 0)
        self._resize(type("E", (), {"width": self.winfo_width(), "height": self.winfo_height()})())

    def _resize(self, e):
        w, h = e.width, e.height
        if w < 8 or h < 8:
            return
        try:
            self.itemconfigure(self._wid, width=max(1, w - 2 * self._pad))
            if (w, h) != self._size:
                self._size = (w, h)
                art = render_card(w, h, self._r, self._fill or self._theme["card"], self._line or self._theme["line"])
                self._photo = ImageTk.PhotoImage(_flatten(art, _bg_rgb(self)), master=self)
                if self._bg_item is None:
                    self._bg_item = self.create_image(0, 0, image=self._photo, anchor="nw")
                else:
                    self.itemconfigure(self._bg_item, image=self._photo)
                self.tag_lower(self._bg_item)
        except tk.TclError:
            pass

    def retheme(self, theme: dict, bg: str | None = None):
        self._theme = theme
        self.configure(bg=bg or _parent_bg(self.master, theme["bg"]))
        self.body.configure(bg=self._fill or theme["card"])
        self._rerender()

    def set_line(self, color: str | None):
        """Recolour the hairline (e.g. accent while an input inside has focus). None = theme line."""
        self._line = color
        self._rerender()

    def destroy(self):
        self._photo = self._bg_item = None
        try:
            super().destroy()
        except tk.TclError:
            pass


class RoundedShell(tk.Canvas):
    """14px outer chrome for a frameless Toplevel: pack it, then build the panel inside `.body`.

    Corners are made see-through with -transparentcolor on a key colour one step away from the panel colour.
    Windows has no per-pixel alpha for Tk widgets, so the four corners are 1-bit; the edge is snapped to the key
    and the hairline hides most of the stepping. The body is inset far enough that its square corners stay inside
    the curve (min_inset), otherwise they poke through the outline."""

    @staticmethod
    def min_inset(radius: int) -> int:
        return int(math.ceil(radius - (radius - 1) / math.sqrt(2)))

    def __init__(self, win, theme: dict, radius: int = 14, inset: int = 3):
        self._win, self._theme, self._r = win, theme, radius
        self._inset = max(int(inset), self.min_inset(radius))          # radius 14 -> 5
        self._size, self._photo, self._item = (0, 0), None, None
        self._line = None
        key = self._key(theme)
        super().__init__(win, bg=key, highlightthickness=0, bd=0)
        self._apply_key(key)
        self.body = tk.Frame(self, bg=theme["bg"])
        self._wid = self.create_window(self._inset, self._inset, window=self.body, anchor="nw")
        self.bind("<Configure>", self._resize)

    @staticmethod
    def _key(theme: dict) -> str:
        r, g, b = _hex_rgb(theme["bg"])
        return _rgb_hex((r, g, b + 1 if b < 255 else b - 1))

    def _apply_key(self, key: str):
        try:
            self._win.configure(bg=key)
            self._win.wm_attributes("-transparentcolor", key)
        except tk.TclError:
            pass

    def _resize(self, e):
        w, h = e.width, e.height
        if w < 8 or h < 8:
            return
        try:
            i = self._inset
            self.itemconfigure(self._wid, width=max(1, w - 2 * i), height=max(1, h - 2 * i))
            if (w, h) != self._size:
                self._size = (w, h)
                art = render_shell(w, h, self._r, self._theme["bg"], self._line or self._theme["line"],
                                   _hex_rgb(self._key(self._theme)))
                self._photo = ImageTk.PhotoImage(art, master=self)
                if self._item is None:
                    self._item = self.create_image(0, 0, image=self._photo, anchor="nw")
                else:
                    self.itemconfigure(self._item, image=self._photo)
                self.tag_lower(self._item)
        except tk.TclError:
            pass

    def _rerender(self):
        self._size = (0, 0)
        self._resize(type("E", (), {"width": self.winfo_width(), "height": self.winfo_height()})())

    def retheme(self, theme: dict):
        self._theme = theme
        key = self._key(theme)
        self.configure(bg=key)
        self._apply_key(key)
        self.body.configure(bg=theme["bg"])
        self._rerender()

    def set_line(self, color: str | None):
        """Recolour the 1px hairline (the command bar lights it up in the accent while you type)."""
        self._line = color
        self._rerender()

    def destroy(self):
        self._photo = self._item = None
        try:
            super().destroy()
        except tk.TclError:
            pass


def render_check(size: int, c: dict, hover: bool = False, press: bool = False):
    """Task completion circle: hollow ring -> accent ring + faint check on hover -> filled check on press."""
    img, d, S = _aa(size, size)
    m = 1.5
    box = (m * S, m * S, (size - m) * S - 1, (size - m) * S - 1)
    if press:
        d.ellipse(box, fill=c["accent"])
    elif hover:
        d.ellipse(box, fill=_mixhex(c["card"], c["accent"], 0.22), outline=c["accent"], width=int(1.5 * S))
    else:
        d.ellipse(box, outline=_mixhex(c["muted"], c["card"], 0.15), width=int(1.5 * S))
    if hover or press:
        pts = [(0.30 * size * S, 0.52 * size * S), (0.44 * size * S, 0.66 * size * S), (0.72 * size * S, 0.36 * size * S)]
        d.line(pts, fill=c["on_accent"] if press else c["accent"], width=int(1.8 * S), joint="curve")
    return _down(img, size, size)


def render_swatch(size: int, color: str, selected: bool, hover: bool, c: dict):
    img, d, S = _aa(size, size)
    cx = size / 2.0
    g = Image.new("L", img.size, 0)
    ImageDraw.Draw(g).ellipse(((cx - 9) * S, (cx - 9) * S, (cx + 9) * S, (cx + 9) * S), fill=255)
    g = g.filter(ImageFilter.GaussianBlur(3 * S)).point(lambda v: int(v * (0.25 if c["light"] else 0.45)))
    glow = Image.new("RGBA", img.size, _hex_rgb(color) + (255,))
    glow.putalpha(g)
    img = Image.alpha_composite(img, glow)
    d = ImageDraw.Draw(img)
    r = 8.0 if hover else 7.0
    d.ellipse(((cx - r) * S, (cx - r) * S, (cx + r) * S, (cx + r) * S), fill=color, outline=c["line"], width=S)
    if selected:
        r2 = size / 2.0 - 1.5
        d.ellipse(((cx - r2) * S, (cx - r2) * S, (cx + r2) * S, (cx + r2) * S), outline=c["text"], width=int(1.6 * S))
    return _down(img, size, size)


def render_segmented(w: int, h: int, labels, sel: int, c: dict, hover: int = -1, px: float = 9):
    img, d, S = _aa(w, h)
    d.rounded_rectangle((0, 0, w * S - 1, h * S - 1), radius=h * S / 2.0, fill=c["bg"], outline=c["line"], width=S)
    n = max(1, len(labels))
    seg = (w - 6) / n
    f = _font(px)
    for i, lab in enumerate(labels):
        x0 = 3 + i * seg
        box = (x0 * S, 3 * S, (x0 + seg) * S - 1, (h - 3) * S - 1)
        rad = (h - 6) * S / 2.0
        if i == sel:
            d.rounded_rectangle(box, radius=rad, fill=c["accent"])
            fg = c["on_accent"]
        else:
            if i == hover:
                d.rounded_rectangle(box, radius=rad, fill=_mixhex(c["bg"], c["text"], 0.10))
            fg = c["text"]
        cx, cy = (x0 + seg / 2.0) * S, h * S / 2.0
        try:
            d.text((cx, cy), lab, font=f, fill=fg, anchor="mm")
        except Exception:
            d.text((cx - f.getlength(lab) / 2.0, cy - px * S * 0.6), lab, font=f, fill=fg)
    return _down(img, w, h)


def render_mini_preview(w: int, h: int, color: str, shape: str, mood_on: bool, c: dict):
    """Live preview for the Customize panel: Mish's always-dark squircle + eyes, and the mood-tint legend."""
    img, d, S = _aa(w, h)
    bw, bh, pad = 144, 76, 3
    cx, cy = 94.0, h / 2.0
    lw, lh = (bw + 2 * pad) * S, (bh + 2 * pad) * S
    mask = Image.new("L", (lw, lh), 0)
    ImageDraw.Draw(mask).polygon(_squircle_points(lw / 2.0, lh / 2.0, bw / 2.0 * S, bh / 2.0 * S), fill=255)
    inner = mask.filter(ImageFilter.MinFilter(2 * S + 1))
    body = Image.new("RGBA", (lw, lh), NOTCH_BG + (255,))
    body.putalpha(mask)
    rim = Image.new("RGBA", (lw, lh), (255, 255, 255, 255))
    rim.putalpha(ImageChops.subtract(mask, inner).point(lambda v: int(v * 0.18)))
    grad = ImageChops.invert(Image.linear_gradient("L")).resize((lw, 18 * S), Image.Resampling.BILINEAR)
    spec = Image.new("L", (lw, lh), 0)
    spec.paste(grad, (0, pad * S))
    spec = ImageChops.multiply(ImageChops.multiply(spec, inner).filter(ImageFilter.GaussianBlur(S)), mask)
    hl = Image.new("RGBA", (lw, lh), (255, 255, 255, 255))
    hl.putalpha(spec.point(lambda v: int(v * 0.16)))
    sq = Image.alpha_composite(Image.alpha_composite(body, rim), hl)

    ew, eh, rad = SHAPE_DIMS.get(shape, SHAPE_DIMS["pill"])
    rgb = _hex_rgb(color)
    em = Image.new("L", (lw, lh), 0)
    ed = ImageDraw.Draw(em)
    for sgn in (-1, 1):
        ex, ey = lw / 2.0 + sgn * (10 + ew / 2.0) * S, lh / 2.0 - 6 * S
        ed.rounded_rectangle((ex - ew * S / 2.0, ey - eh * S / 2.0, ex + ew * S / 2.0 - 1, ey + eh * S / 2.0 - 1),
                             radius=min(rad * S, ew * S / 2.0, eh * S / 2.0), fill=255)
    glow = Image.new("RGBA", (lw, lh), rgb + (255,))
    glow.putalpha(em.filter(ImageFilter.GaussianBlur(3.5 * S)).point(lambda v: int(v * 0.55)))
    eyes = Image.new("RGBA", (lw, lh), rgb + (255,))
    eyes.putalpha(em)
    sq = Image.alpha_composite(sq, glow)
    sq = Image.alpha_composite(sq, eyes)
    sd = ImageDraw.Draw(sq)
    f = _font(9)
    try:
        sd.ellipse((lw / 2.0 - 26 * S, lh / 2.0 + 21 * S, lw / 2.0 - 20 * S, lh / 2.0 + 27 * S), fill=(255, 255, 255, 255))
        sd.text((lw / 2.0 - 14 * S, lh / 2.0 + 24 * S), "idle", font=f, fill=(226, 232, 240, 255), anchor="lm")
    except Exception:
        pass
    img.alpha_composite(sq, (int((cx - bw / 2.0 - pad) * S), int((cy - bh / 2.0 - pad) * S)))

    d = ImageDraw.Draw(img)                                           # mood legend (dimmed when tints are off)
    items = (("happy", STATE_RGB["happy"]), ("curious", STATE_RGB["curious"]),
             ("alert", STATE_RGB["scared"]), ("sleepy", STATE_RGB["sleepy"]))
    off = _hex_rgb(_mixhex(c["muted"], c["card"], 0.45))
    for i, (name, col) in enumerate(items):
        y = h / 2.0 - 25.5 + i * 17
        colr = col if mood_on else off
        d.ellipse((190 * S, (y - 4) * S, 198 * S, (y + 4) * S), fill=colr)
        try:
            d.text((206 * S, y * S), name, font=f, fill=c["text"] if mood_on else c["muted"], anchor="lm")
        except Exception:
            d.text((206 * S, (y - 6) * S), name, font=f, fill=c["text"] if mood_on else c["muted"])
    return _down(img, w, h)


class CheckCircle(_PilCanvas):
    """20px completion circle for task rows. command() fires on a click released inside the circle."""

    def __init__(self, parent, command=None, theme: dict | None = None, accent: str = "#ffffff",
                 size: int = 20, bg: str | None = None):
        self._theme = theme or get_theme("auto")
        self._accent, self._command, self._hover, self._press = accent, command, False, False
        self._c = ui_colors(self._theme, accent)
        super().__init__(parent, size, size, bg or _parent_bg(parent, self._c["card"]), cursor="hand2")
        self.bind("<Enter>", lambda e: self._flag(hover=True))
        self.bind("<Leave>", lambda e: self._flag(hover=False, press=False))
        self.bind("<ButtonPress-1>", lambda e: self._flag(press=True))
        self.bind("<ButtonRelease-1>", self._release)
        self._draw()

    def _draw(self):
        if self._alive:
            self._show(render_check(self.w, self._c, self._hover, self._press))

    def _flag(self, **kw):
        self._hover = kw.get("hover", self._hover)
        self._press = kw.get("press", self._press)
        self._draw()

    def _release(self, e):
        was = self._press
        self._flag(press=False)
        if was and 0 <= e.x < self.w and 0 <= e.y < self.h and self._command:
            self._command()                                           # last: the row may be destroyed by it


class Swatch(_PilCanvas):
    """28px glow-colour swatch. command(hex) on click."""

    def __init__(self, parent, color: str, selected: bool = False, command=None, theme: dict | None = None,
                 accent: str = "#ffffff", size: int = 28, bg: str | None = None):
        self._theme = theme or get_theme("auto")
        self.color, self._sel, self._command, self._hover = color, bool(selected), command, False
        self._c = ui_colors(self._theme, accent)
        super().__init__(parent, size, size, bg or _parent_bg(parent, self._c["card"]), cursor="hand2")
        self.bind("<Enter>", lambda e: self._hov(True))
        self.bind("<Leave>", lambda e: self._hov(False))
        self.bind("<Button-1>", lambda e: self._command(self.color) if self._command else None)
        self._draw()

    def _hov(self, on: bool):
        self._hover = on
        self._draw()

    def _draw(self):
        if self._alive:
            self._show(render_swatch(self.w, self.color, self._sel, self._hover, self._c))

    def select(self, on: bool):
        if bool(on) != self._sel:
            self._sel = bool(on)
            self._draw()


class SegmentedControl(_PilCanvas):
    """Pill segmented control. options = ((label, key), ...). command(key) on click."""

    def __init__(self, parent, options, value, command=None, theme: dict | None = None, accent: str = "#ffffff",
                 width: int = 280, height: int = 28, px: float = 9, bg: str | None = None):
        self._theme = theme or get_theme("auto")
        self._opts, self._command, self._px = list(options), command, px
        self._c = ui_colors(self._theme, accent)
        self._idx = self._index(value)
        self._hover = -1
        super().__init__(parent, width, height, bg or _parent_bg(parent, self._c["card"]), cursor="hand2")
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda e: self._set_hover(-1))
        self.bind("<Button-1>", self._click)
        self._draw()

    def _index(self, key) -> int:
        for i, (_l, k) in enumerate(self._opts):
            if k == key:
                return i
        return -1

    def _at(self, x: float) -> int:
        seg = (self.w - 6) / max(1, len(self._opts))
        i = int((x - 3) // seg)
        return i if 0 <= i < len(self._opts) else -1

    def _draw(self):
        if self._alive:
            self._show(render_segmented(self.w, self.h, [l for l, _k in self._opts], self._idx, self._c,
                                        self._hover, self._px))

    def _set_hover(self, i: int):
        if i != self._hover:
            self._hover = i
            self._draw()

    def _motion(self, e):
        self._set_hover(self._at(e.x))

    def _click(self, e):
        i = self._at(e.x)
        if i < 0:
            return
        self._idx = i
        self._draw()
        if self._command:
            self._command(self._opts[i][1])

    def set_value(self, key):
        i = self._index(key)
        if i != self._idx:
            self._idx = i
            self._draw()


class MiniPreview(_PilCanvas):
    """Live Mish preview (dark squircle + eyes + mood legend). update() re-renders in place."""

    def __init__(self, parent, width: int, height: int, theme: dict, accent: str, color: str, shape: str,
                 mood_on: bool, bg: str | None = None):
        self._c = ui_colors(theme, accent)
        self._color, self._shape, self._mood = color, shape, bool(mood_on)
        super().__init__(parent, width, height, bg or _parent_bg(parent, self._c["card"]))
        self._draw()

    def _draw(self):
        if self._alive:
            self._show(render_mini_preview(self.w, self.h, self._color, self._shape, self._mood, self._c))

    def update_preview(self, color: str, shape: str, mood_on: bool):
        self._color, self._shape, self._mood = color, shape, bool(mood_on)
        self._draw()
