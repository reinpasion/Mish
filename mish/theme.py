"""Theme helpers and transient desktop windows."""
from __future__ import annotations

import math
import time
import tkinter as tk
from PIL import Image, ImageDraw, ImageFilter

from .eyes import _hex_rgb
from .ui_primitives import (
    THEMES,
    _EMOJI_FILES,
    _FONT_CACHE,
    _FONT_FILES,
    _SS,
    _cache_put,
    _font,
    _hover_group,
    _is_emoji,
    _lum,
    _measure,
    _mixhex,
    _parent_bg,
    _primary_rect,
    _runs,
    _wrap,
    adaptive_accent,
    ease_in_cubic,
    ease_out_back,
    get_theme,
    smoothstep,
    system_is_light,
    ui_colors,
)
from .widgets import RoundedShell
from .win_utils import _LayeredSurface, clamp, monitor_rect_for_point


class DynamicSpeechBubble(tk.Toplevel):
    """Frameless ghost strip: feathered dark gradient (true per-pixel alpha via UpdateLayeredWindow), no box."""
    WRAP, FONT_PX, LINE_H, MAX_LINES = 250, 13, 18, 6
    FEATHER, SLIDE, ALPHA = 14, 10, 1.0          # FEATHER = shadow margin around the 14px card
    IN_S, OUT_S = 0.20, 0.18

    def __init__(self, face, text, duration=6000, accent="#00e6ff", theme: dict | None = None):
        super().__init__(face.root)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#000000")
        self._face, self._closing, self._phase = face, False, "in"
        self._k, self._k0 = 0.0, 1.0
        self._step_job = self._expire_after = None
        self._x = self._y = 0
        self._above = True
        self._th = theme or get_theme("auto")
        try:
            self._accent = _hex_rgb(adaptive_accent(accent, self._th["is_light"]))
        except Exception:
            self._accent = (15, 23, 42) if self._th["is_light"] else (255, 255, 255)
        self._sf = _LayeredSurface()
        self._img = self._render(text)
        w, h = self._img.size
        self._place_near()
        self.geometry(f"{w}x{h}+{self._x}+{self._y}")
        self.update_idletasks()
        self._sf.attach(self)
        self._sf.upload(self._img)
        self.bind("<Button-1>", lambda e: self._close())
        # Present the prepared surface at zero opacity before mapping the window.
        self._present()
        self.deiconify()
        self.update_idletasks()
        self._t0 = time.perf_counter()
        self._step_job = self.after(14, self._step)
        self._expire_after = self.after(duration, self._close)

    def _render(self, text):
        """Theme-adaptive 14px card (soft drop shadow + 1px hairline) with true per-pixel alpha.
        The shadow is blurred at 1x (a 5px blur is resolution-independent); only the card edge and text are
        supersampled, reducing the work needed to prepare a bubble."""
        S, F, px, th = _SS, self.FEATHER, self.FONT_PX, self._th
        lines = _wrap(text, px, self.WRAP, self.MAX_LINES) or [""]
        head, hpx = "MISH", 8.5
        head_w = sum(_measure(ch, hpx) + 1.4 for ch in head)
        inner_w = int(math.ceil(max(head_w, max(_measure(l, px) for l in lines))))
        inner_h = 16 + len(lines) * self.LINE_H
        padx, pady = 15, 11
        w, h = inner_w + 2 * (F + padx), inner_h + 2 * (F + pady)

        sh = Image.new("L", (w, h), 0)                            # soft drop shadow, 3px down, at 1x
        ImageDraw.Draw(sh).rounded_rectangle((F, F + 3, w - F - 1, h - F + 2), radius=14, fill=255)
        sh = sh.filter(ImageFilter.GaussianBlur(5)).point(lambda v: int(v * (0.20 if th["is_light"] else 0.45)))
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 255))
        shadow.putalpha(sh)

        box = (F * S, F * S, (w - F) * S - 1, (h - F) * S - 1)
        card = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(card)
        d.rounded_rectangle(box, radius=14 * S, fill=_hex_rgb(th["bg"]) + (244,),
                            outline=_hex_rgb(th["line"]) + (255,), width=S)
        x, y = (F + padx), (F + pady)
        for ch in head:
            d.text((x * S, y * S), ch, font=_font(hpx), fill=self._accent + (235,))
            x += _measure(ch, hpx) + 1.4
        body_col = _hex_rgb(th["text_hi"]) + (255,)
        for i, line in enumerate(lines):
            x, yy = F + padx, y + 16 + i * self.LINE_H
            for emoji, run in _runs(line):
                f = _font(px, emoji) or _font(px)
                try:
                    if emoji:
                        d.text((x * S, yy * S), run, font=f, embedded_color=True)
                    else:
                        d.text((x * S, yy * S), run, font=f, fill=body_col)
                except Exception:
                    pass
                x += f.getlength(run) / S
        return Image.alpha_composite(shadow, card.resize((w, h), Image.Resampling.LANCZOS))

    def _place_near(self):
        w, h = self._img.size
        l, t, r, b = self._face._monitor_rect()
        left, top, right, bottom = self._face.visible_bounds()
        cx = (left + right) // 2
        feather = self.FEATHER
        self._above = top - h + feather - 2 >= t + 4
        y = top - h + feather - 2 if self._above else bottom - feather + 2
        x = cx - 60 - feather if cx < (l + r) // 2 else cx + 60 + feather - w
        self._x = int(clamp(x, l + 4, max(l + 4, r - w - 4)))
        self._y = int(clamp(y, t + 2, max(t + 2, b - h - 2)))

    def update_position(self):
        """Stay attached to the parent while it is dragged, without touching the fade timer."""
        try:
            if not self.winfo_exists():
                return
            self._place_near()
            self._present()
        except tk.TclError:
            pass

    def _present(self):
        off = (1.0 - self._k) * self.SLIDE * (1 if self._above else -1)
        self._sf.present(self._x, self._y + off, self.ALPHA * self._k)

    def _step(self):
        self._step_job = None
        try:
            if not self.winfo_exists() or self._phase == "hold":
                return
            d = self.IN_S if self._phase == "in" else self.OUT_S
            e = smoothstep((time.perf_counter() - self._t0) / d)
            self._k = e if self._phase == "in" else self._k0 * (1.0 - e)
            self._present()
            if e < 1.0:
                self._step_job = self.after(14, self._step)
            elif self._phase == "out":
                self.destroy()
            else:
                self._phase = "hold"
        except tk.TclError:
            pass

    def _close(self):
        try:
            if self._closing or not self.winfo_exists():
                return
        except tk.TclError:
            return
        if self._step_job is not None:
            try:
                self.after_cancel(self._step_job)
            except tk.TclError:
                pass
            self._step_job = None
        self._closing, self._phase, self._k0 = True, "out", self._k
        self._t0 = time.perf_counter()
        self._step()

    def destroy(self):
        for callback in (self._step_job, self._expire_after):
            if callback is not None:
                self.after_cancel(callback)
        self._step_job = self._expire_after = None
        try:
            self._sf.free()
        except Exception:
            pass
        super().destroy()


class GhostMenu(tk.Toplevel):
    """Theme-aware right-click menu: 14px rounded shell, 1px hairline, hover rows, right-aligned hints.
    Closes on Esc / focus loss. items = (label, hint, callback, danger) tuples; None = separator."""

    def __init__(self, parent, items, x, y, accent="#ffffff", bounds=None, theme: dict | None = None):
        super().__init__(parent)
        th = theme or get_theme("auto")
        c = ui_colors(th, accent)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.97)
        shell = RoundedShell(self, th, radius=14, inset=3)
        shell.pack(fill="both", expand=True)
        inner = tk.Frame(shell.body, bg=c["bg"])
        inner.pack(fill="both", expand=True, padx=6, pady=6)
        for it in items:
            if it is None:
                tk.Frame(inner, bg=c["line"], height=1).pack(fill="x", padx=10, pady=4)
                continue
            label, hint, cb, danger = it
            row = tk.Frame(inner, bg=c["bg"], cursor="hand2")
            row.pack(fill="x", pady=1)
            name = tk.Label(row, text=label, bg=c["bg"], fg=c["rose"] if danger else c["text"],
                            font=("Segoe UI", 10), anchor="w", padx=12, pady=5)
            name.pack(side="left", fill="x", expand=True)
            hl = tk.Label(row, text=hint, bg=c["bg"], fg=c["muted"], font=("Consolas", 8), padx=10)
            hl.pack(side="right")
            ws = (row, name, hl)

            def refresh(ws=ws):
                try:
                    under = self.winfo_containing(*self.winfo_pointerxy())
                except Exception:
                    under = None
                col = c["hover"] if under in ws else c["bg"]
                for w in ws:
                    w.configure(bg=col)
            for w in ws:
                w.bind("<Enter>", lambda e, r=refresh: self.after(1, r))
                w.bind("<Leave>", lambda e, r=refresh: self.after(1, r))
                w.bind("<Button-1>", lambda e, cbk=cb: self._pick(cbk))
        self.update_idletasks()
        pad = 2 * shell._inset + 12                # was a hard-coded 18 (inset 3)
        w = max(inner.winfo_reqwidth() + pad, 232)
        h = inner.winfo_reqheight() + pad
        l, t, r, b = bounds or monitor_rect_for_point(x, y) or _primary_rect()
        x = int(clamp(x, l + 4, max(l + 4, r - w - 4)))
        y = int(clamp(y, t + 4, max(t + 4, b - h - 4)))
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<FocusOut>", lambda e: self.destroy() if e.widget is self else None)
        self.deiconify()
        self.update_idletasks()
        self.focus_force()

    def _pick(self, cb):
        parent = self.master
        self.destroy()
        if cb:
            parent.after(30, cb)
