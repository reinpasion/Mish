"""Ephemeral RAM-only floating scratchpad styled like Mish's frameless pop-out chrome."""
from __future__ import annotations

import tkinter as tk

from .ui_primitives import ui_colors
from .widgets import PillButton, RoundedShell
from .win_utils import clamp, cursor_pos


class ScratchpadWindow(tk.Toplevel):
    """Compact frameless session scratchpad; hiding preserves RAM text until Mish exits."""

    W, H = 340, 236
    MIN_W, MIN_H = 260, 180
    MAX_W, MAX_H = 960, 760

    def __init__(self, face):
        super().__init__(face.root)
        self.face = face
        self._pinned = True
        self._drag = None
        self._resizing = None
        saved_size = getattr(face, "_scratchpad_size", None)
        self._win_w, self._win_h = saved_size if saved_size else (self.W, self.H)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.96)
        self.bind("<Escape>", lambda _e: self.hide())
        self._build()
        self._place_initial()
        self.sync_from_mish()
        self.show()

    def _build(self):
        c = self.c = ui_colors(self.face.theme, self.face.eye_col)
        th, acc = self.face.theme, self.face.eye_col

        self.shell = RoundedShell(self, th, radius=14, inset=3)
        self.shell.pack(fill="both", expand=True)
        body = self.shell.body

        head = tk.Frame(body, bg=c["bg"], cursor="fleur")
        head.pack(fill="x", padx=12, pady=(8, 4))
        title = tk.Label(head, text="SCRATCHPAD", bg=c["bg"], fg=c["accent"],
                         font=("Consolas", 8, "bold"), cursor="fleur")
        title.pack(side="left")
        hint = tk.Label(head, text="clears on exit", bg=c["bg"], fg=c["muted"],
                        font=("Segoe UI", 8), cursor="fleur")
        hint.pack(side="left", padx=(6, 0))
        close_btn = tk.Label(head, text="\u00d7", bg=c["bg"], fg=c["muted"],
                             font=("Segoe UI", 12), cursor="hand2", padx=4)
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", lambda _e: self.hide())
        close_btn.bind("<Enter>", lambda _e: close_btn.configure(fg=c["text_hi"]))
        close_btn.bind("<Leave>", lambda _e: close_btn.configure(fg=c["muted"]))

        for handle in (head, title, hint):
            handle.bind("<ButtonPress-1>", self._drag_start)
            handle.bind("<B1-Motion>", self._drag_move)
            handle.bind("<ButtonRelease-1>", self._drag_end)

        foot = tk.Frame(body, bg=c["bg"])
        foot.pack(side="bottom", fill="x", padx=(12, 6), pady=(0, 6))
        self.pin_btn = PillButton(foot, "Pinned", self._toggle_pin, th, acc, kind="primary",
                                  height=24, px=8, bg=c["bg"])
        self.pin_btn.pack(side="left")
        self.copy_btn = PillButton(foot, "Copy", self._copy, th, acc, height=24, px=8, bg=c["bg"])
        self.copy_btn.pack(side="left", padx=(6, 0))
        grip = tk.Label(foot, text="\u25e2", bg=c["bg"], fg=c["muted"],
                        font=("Segoe UI", 10), cursor="size_nw_se", padx=4)
        grip.pack(side="right", anchor="s", padx=(4, 0))
        grip.bind("<ButtonPress-1>", self._resize_start)
        grip.bind("<B1-Motion>", self._resize_move)
        grip.bind("<ButtonRelease-1>", self._resize_end)
        grip.bind("<Enter>", lambda _e: grip.configure(fg=c["accent"]))
        grip.bind("<Leave>", lambda _e: grip.configure(fg=c["muted"]))
        PillButton(foot, "Clear", self._clear, th, acc, kind="danger", height=24, px=8, bg=c["bg"]).pack(side="right")

        mid = tk.Frame(body, bg=c["bg"])
        mid.pack(fill="both", expand=True, padx=12, pady=(2, 6))
        self.editor = tk.Text(
            mid, width=1, height=1, bg=c["card"], fg=c["text_hi"], insertbackground=c["accent"],
            font=("Segoe UI", 10), relief="flat", bd=0, wrap="word",
            padx=8, pady=6, highlightthickness=1, highlightbackground=c["line"],
            highlightcolor=c["accent"],
        )
        self.editor.pack(fill="both", expand=True)
        self.editor.bind("<KeyRelease>", self._on_edit)
        self.editor.bind("<FocusIn>", lambda _e: self.shell.set_line(c["accent"]))
        self.editor.bind("<FocusOut>", lambda _e: self.shell.set_line(None))

    def _drag_start(self, e):
        px, py = cursor_pos() or (e.x_root, e.y_root)
        self._drag = (px - self.winfo_x(), py - self.winfo_y())

    def _drag_move(self, e):
        if not self._drag:
            return
        px, py = cursor_pos() or (e.x_root, e.y_root)
        x, y = px - self._drag[0], py - self._drag[1]
        self.geometry(f"{self._win_w}x{self._win_h}+{x}+{y}")

    def _drag_end(self, _e):
        self._drag = None
        self.face._scratchpad_pos = (self.winfo_x(), self.winfo_y())

    def _resize_start(self, e):
        px, py = cursor_pos() or (e.x_root, e.y_root)
        self._resizing = (px, py, self._win_w, self._win_h, self.winfo_x(), self.winfo_y())

    def _resize_move(self, e):
        if not self._resizing:
            return
        px, py = cursor_pos() or (e.x_root, e.y_root)
        sx, sy, sw, sh, wx, wy = self._resizing
        nw = int(clamp(sw + (px - sx), self.MIN_W, self.MAX_W))
        nh = int(clamp(sh + (py - sy), self.MIN_H, self.MAX_H))
        if (nw, nh) != (self._win_w, self._win_h):
            self._win_w, self._win_h = nw, nh
            self.geometry(f"{nw}x{nh}+{wx}+{wy}")

    def _resize_end(self, _e):
        self._resizing = None
        self.face._scratchpad_size = (self._win_w, self._win_h)

    def _place_initial(self):
        pos = getattr(self.face, "_scratchpad_pos", None)
        if pos is not None:
            self.geometry(f"{self._win_w}x{self._win_h}+{pos[0]}+{pos[1]}")
            return
        l, t, r, b = self.face._monitor_rect()
        left, top, right, bottom = self.face.visible_bounds()
        cx = (left + right) // 2
        x = int(clamp(cx - self._win_w // 2, l + 10, max(l + 10, r - self._win_w - 10)))
        y = bottom + 8 if bottom + 8 + self._win_h <= b - 10 else top - self._win_h - 8
        y = int(clamp(y, t + 10, max(t + 10, b - self._win_h - 10)))
        self.geometry(f"{self._win_w}x{self._win_h}+{x}+{y}")

    def _on_edit(self, _e=None):
        self.face.mish.set_scratchpad(self.editor.get("1.0", "end-1c"))

    def sync_from_mish(self):
        text = self.face.mish.get_scratchpad()
        if self.editor.get("1.0", "end-1c") != text:
            self.editor.delete("1.0", "end")
            self.editor.insert("1.0", text)
            self.editor.see("end")

    def _toggle_pin(self):
        self._pinned = not self._pinned
        self.attributes("-topmost", self._pinned)
        self.pin_btn.set_text("Pinned" if self._pinned else "Pin")
        self.pin_btn.set_kind("primary" if self._pinned else "secondary")

    def _copy(self):
        text = self.editor.get("1.0", "end-1c")
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)
        self.copy_btn.set_text("Copied")
        self.after(900, lambda: self.copy_btn.set_text("Copy") if self.winfo_exists() else None)

    def _clear(self):
        self.editor.delete("1.0", "end")
        self.face.mish.set_scratchpad("")

    def rebuild(self):
        text = self.editor.get("1.0", "end-1c")
        self.face.mish.set_scratchpad(text)
        for child in self.winfo_children():
            child.destroy()
        self._build()
        if not self._pinned:
            self.pin_btn.set_text("Pin")
            self.pin_btn.set_kind("secondary")
        self.sync_from_mish()

    def show(self):
        self.sync_from_mish()
        self.deiconify()
        self.update_idletasks()
        self.lift()
        self.editor.focus_force()

    def hide(self):
        self._on_edit()
        try:
            self.face._scratchpad_pos = (self.winfo_x(), self.winfo_y())
            self.face._scratchpad_size = (self._win_w, self._win_h)
            self.withdraw()
        except tk.TclError:
            pass
