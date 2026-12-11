"""Desktop console for inspecting and exercising companion behavior."""
from __future__ import annotations

import threading
import tkinter as tk

from .win_utils import clamp


class DevConsole(tk.Toplevel):
    """Plain-Tk developer console: live telemetry, quick triggers and a command line.
    No RoundedShell / PIL. Commands run on a worker thread; results return through the UI queue."""
    W, H = 480, 470
    BG, FIELD, FG, DIM, ACC, HOVER = "#111318", "#1A1D24", "#E2E8F0", "#64748b", "#34d399", "#262b36"
    FONT = ("Consolas", 9)

    def __init__(self, face):
        super().__init__(face.root)
        self.face, self.mish = face, face.mish
        self._tick_id = None
        self.title("Mish Dev Console")
        self.configure(bg=self.BG)
        self.attributes("-topmost", True)
        self.minsize(380, 320)
        self._build()
        self._dock()
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.log("Dev console ready. Type help() for commands.")
        self._tick()
        self.cmd.focus_set()

    # ---- widgets ----
    def _button(self, parent, text, command):
        return tk.Button(parent, text=text, command=command, bg=self.FIELD, fg=self.FG, activebackground=self.HOVER,
                         activeforeground=self.FG, relief="flat", bd=0, font=("Consolas", 8), padx=8, pady=3,
                         cursor="hand2")

    def _entry(self, parent, width=None):
        e = tk.Entry(parent, bg=self.FIELD, fg=self.FG, insertbackground=self.FG, relief="flat", bd=0,
                     highlightthickness=1, highlightbackground=self.HOVER, highlightcolor=self.ACC, font=self.FONT)
        if width:
            e.configure(width=width)
        return e

    def _build(self):
        self.status = tk.Label(self, text="", bg=self.BG, fg=self.ACC, font=self.FONT, justify="left", anchor="w")
        self.status.pack(fill="x", padx=10, pady=(8, 6))

        act = tk.Frame(self, bg=self.BG)
        act.pack(fill="x", padx=10)
        self.param = self._entry(act, 22)
        self.param.insert(0, "fedup(85)")
        self.param.pack(side="left", ipady=3)
        self.param.bind("<Return>", lambda e: self._run(self.param.get()))
        self._button(act, "Run", lambda: self._run(self.param.get())).pack(side="left", padx=(6, 0))

        quick = tk.Frame(self, bg=self.BG)
        quick.pack(fill="x", padx=10, pady=(6, 6))
        for label, cmd in (("Fire Gaming", "fire(gaming)"), ("Fire Nag", "fire(nag)"),
                           ("Last Prompt", "prompt()"), ("Toggle Timers", "toggle_timers()")):
            self._button(quick, label, lambda c=cmd: self._run(c)).pack(side="left", padx=(0, 6))

        mid = tk.Frame(self, bg=self.BG)
        mid.pack(fill="both", expand=True, padx=10)
        sb = tk.Scrollbar(mid, orient="vertical")
        self.out = tk.Text(mid, bg=self.FIELD, fg=self.FG, font=self.FONT, relief="flat", bd=0, wrap="word",
                           state="disabled", highlightthickness=0, yscrollcommand=sb.set, height=10)
        sb.configure(command=self.out.yview)
        sb.pack(side="right", fill="y")
        self.out.pack(side="left", fill="both", expand=True)

        bar = tk.Frame(self, bg=self.BG)
        bar.pack(fill="x", padx=10, pady=(6, 10))
        tk.Label(bar, text=">", bg=self.BG, fg=self.ACC, font=("Consolas", 10, "bold")).pack(side="left")
        self.cmd = self._entry(bar)
        self.cmd.pack(side="left", fill="x", expand=True, padx=(6, 0), ipady=3)
        self.cmd.bind("<Return>", self._submit)

    def _dock(self):
        """Sit beside the visible mascot or pill, clamped to its monitor."""
        l, t, r, b = self.face._monitor_rect()
        left, top, right, _ = self.face.visible_bounds()
        x = right + 12
        if x + self.W > r - 10:
            x = left - self.W - 12
        x = int(clamp(x, l + 10, max(l + 10, r - self.W - 10)))
        y = int(clamp(top, t + 10, max(t + 10, b - self.H - 60)))
        self.geometry(f"{self.W}x{self.H}+{x}+{y}")

    # ---- output / commands ----
    def log(self, text: str):
        try:
            self.out.configure(state="normal")
            self.out.insert("end", str(text) + "\n")
            if int(self.out.index("end-1c").split(".")[0]) > 500:       # keep the pane small
                self.out.delete("1.0", "100.0")
            self.out.see("end")
            self.out.configure(state="disabled")
        except tk.TclError:
            pass

    def _submit(self, _e=None):
        txt = self.cmd.get().strip()
        self.cmd.delete(0, "end")
        self._run(txt)

    def _run(self, cmd: str):
        cmd = cmd.strip()
        if not cmd:
            return
        self.log(f"> {cmd}")
        threading.Thread(target=self._exec, args=(cmd,), daemon=True).start()

    def _exec(self, cmd: str):
        """Worker thread: nothing here touches Tk; the result goes back through the UI queue."""
        m = self.mish
        try:
            if m.is_dev_cmd(cmd):
                out = m.run_dev_cmd(cmd)
            elif cmd.startswith("!"):
                out = m.handle_bang(cmd)
                if out:
                    m.say(out)                                  # same bubble he would show from the chat box
            else:
                m.handle_user_input(cmd)
                out = "(sent to Mish as chat)"
        except Exception as e:
            out = f"error: {e!r}"
        self.face.ui.put(("dev_out", out or "(no output)"))

    # ---- live telemetry ----
    def _tick(self):
        try:
            if not self.winfo_exists():
                return
            self.status.configure(text=self.mish.dev_status_text())
            self._tick_id = self.after(1000, self._tick)
        except tk.TclError:
            pass

    def destroy(self):
        if self._tick_id is not None:
            try:
                self.after_cancel(self._tick_id)
            except Exception:
                pass
            self._tick_id = None
        try:
            super().destroy()
        except tk.TclError:
            pass
