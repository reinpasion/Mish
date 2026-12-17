"""Tasks, connections, settings, and the unified Mish panel."""
from __future__ import annotations

import os
import threading
import tkinter as tk
import webbrowser
from PIL import Image, ImageTk

from .config import __version__, user_data_dir
from .llm import MISH_MODEL_URL, install_model
from .settings import EYE_PRESETS
from .store import task_due
from .ui_primitives import _hover_group, _mixhex, create_icon_image, ui_colors
from .widgets import (
    CheckCircle,
    MiniPreview,
    PillButton,
    RoundSlider,
    RoundedCard,
    RoundedShell,
    SegmentedControl,
    Swatch,
    ToggleSwitch,
)
from .win_utils import clamp, cursor_pos, fmt_due, get_autostart, log, parse_when, set_autostart


class _HudPanel(tk.Frame):
    """Shared frame for the Tasks, Connections, and appearance controls."""
    WIDTH = 340
    BOTTOM_PAD = 12

    def __init__(self, parent, face):
        self.face = face
        self._tick_id = None
        self.c = self._palette()
        super().__init__(parent, bg=self.c["bg"])
        self._build(self)

    def _palette(self) -> dict:
        c = ui_colors(self.face.theme, self.face.eye_col)
        light = c["light"]
        c["green"] = "#059669" if light else "#34d399"
        c["amber"] = "#d97706" if light else "#fbbf24"
        return c

    def rebuild(self):
        """Re-skin the embedded controls and preserve any unsubmitted input."""
        snap = self._snapshot()
        for child in self.winfo_children():
            child.destroy()
        self.c = self._palette()
        self.configure(bg=self.c["bg"])
        self._build(self)
        self._restore(snap)

    def _snapshot(self) -> dict:
        return {}

    def _restore(self, snap: dict):
        pass

    def _build(self, body):
        raise NotImplementedError

    # ---- shared building blocks ----
    def _header(self, parent, title: str):
        c = self.c
        head = tk.Frame(parent, bg=c["bg"])
        head.pack(fill="x", padx=14, pady=(12, 8))
        lbl = tk.Label(head, text=title, bg=c["bg"], fg=c["accent"], font=("Consolas", 9, "bold"), anchor="w")
        lbl.pack(side="left")
        return lbl

    def _card(self, parent, caption: str = "", pady=(0, 8)):
        """10px inner card; returns it (put widgets in .body). `caption` adds a small-caps heading row."""
        c = self.c
        card = RoundedCard(parent, self.face.theme, radius=10, pad=10, bg=c["bg"])
        card.pack(fill="x", padx=14, pady=pady)
        if caption:
            tk.Label(card.body, text=caption, bg=c["card"], fg=c["muted"], font=("Consolas", 8, "bold"),
                     anchor="w").pack(fill="x")
        return card

    def _input_well(self, parent, font, show=None):
        """Rounded text input (8px). Hairline turns accent while focused. Returns (well, entry)."""
        c = self.c
        well = RoundedCard(parent, self.face.theme, radius=8, pad=5, fill=c["bg"], line=c["line"], bg=c["card"])
        entry = tk.Entry(well.body, bg=c["bg"], fg=c["text_hi"], insertbackground=c["accent"], relief="flat", bd=0,
                         highlightthickness=0, font=font, show=show or "")
        entry.pack(fill="x", ipady=3)
        entry.bind("<FocusIn>", lambda e: well.set_line(c["accent"]), add="+")
        entry.bind("<FocusOut>", lambda e: well.set_line(c["line"]), add="+")
        return well, entry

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


class TaskPanel(_HudPanel):
    """Active tasks (local only). Reads/writes the same memory.json as Mish and polls it every second."""
    LIST_H = 250
    HINT = ""

    def __init__(self, parent, face):
        self.store, self._sig = face.mish.store, None
        super().__init__(parent, face)
        self._tick()

    def _snapshot(self) -> dict:
        try:
            return {"entry": self.entry.get()}
        except Exception:
            return {}

    def _restore(self, snap: dict):
        if snap.get("entry"):
            self.entry.insert(0, snap["entry"])

    def _build(self, body):
        c, th, acc = self.c, self.face.theme, self.face.eye_col
        self._sig = None
        self.header = self._header(body, "Tasks (0)")
        bar = tk.Frame(body, bg=c["bg"])
        bar.pack(fill="x", padx=14)
        PillButton(bar, "Add", self.add, th, acc, kind="primary", height=30, px=9, bg=c["bg"]).pack(side="right", padx=(8, 0))
        well, self.entry = self._input_well(bar, ("Segoe UI", 10))
        well.configure(bg=c["bg"])
        well.pack(side="left", fill="x", expand=True)
        self.status = tk.Label(body, text=self.HINT, bg=c["bg"], fg=c["muted"], font=("Segoe UI", 8), anchor="w")
        self.status.pack(fill="x", padx=16, pady=(2, 4))
        self.entry.bind("<Return>", self.add)

        card = self._card(body, pady=(0, self.BOTTOM_PAD))
        self.canvas = tk.Canvas(card.body, bg=c["card"], height=self.LIST_H, width=10, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.rows = tk.Frame(self.canvas, bg=c["card"])
        self._rid = self.canvas.create_window((0, 0), window=self.rows, anchor="nw")
        self.rows.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._rid, width=e.width))
        self._wheel(self.canvas)
        self._wheel(self.rows)
        self.refresh()

    def _wheel(self, w):
        w.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(int(-e.delta / 120), "units"), add="+")

    # ---- actions ----
    def add(self, _event=None):
        raw = self.entry.get().strip()
        if not raw:
            return
        what, due = parse_when(raw)
        task = self.store.add_task(what or raw, due)
        if task:
            self.entry.delete(0, "end")
            self._say("Added" + (f" - due {fmt_due(task['due'])}" if task["due"] else ""))
        else:
            self._say("Already on the list.", warn=True)
        self.refresh()

    def remove(self, task):
        self.store.delete(task)
        self._say(f"Removed: {task['text'][:40]}")
        self.refresh()

    def finish(self, task):
        self.store.complete(task)
        self._say(f"Done: {task['text'][:40]}")
        self.refresh()

    def _say(self, text, warn=False):
        self.status.configure(text=text, fg=self.c["rose"] if warn else self.c["accent"])

    # ---- list ----
    def refresh(self):
        tasks = self.store.pending()
        rows = [(task, fmt_due(due.isoformat()) if (due := task_due(task)) else "") for task in tasks]
        sig = [(task["id"], task["text"], deadline) for task, deadline in rows]
        if sig == self._sig:
            return
        self._sig = sig
        for w in self.rows.winfo_children():
            w.destroy()
        self.header.configure(text=f"Tasks ({len(tasks)})")
        if not tasks:
            lbl = tk.Label(self.rows, text="Nothing to do. Suspicious.", bg=self.c["card"], fg=self.c["muted"],
                           font=("Segoe UI", 10))
            lbl.pack(anchor="w", padx=8, pady=10)
            self._wheel(lbl)
        for task, deadline in rows:
            self._row(task, deadline)

    def _row(self, task, deadline):
        c = self.c
        row = tk.Frame(self.rows, bg=c["card"])
        row.pack(fill="x", pady=1)
        chk = CheckCircle(row, lambda t=task: self.finish(t), self.face.theme, self.face.eye_col, size=20, bg=c["card"])
        chk.pack(side="left", padx=(6, 6), pady=8)
        rm = tk.Label(row, text="\u2715", bg=c["card"], fg=c["card"], cursor="hand2", font=("Segoe UI", 10), padx=8)
        rm.pack(side="right")
        info = tk.Frame(row, bg=c["card"])
        info.pack(side="left", fill="x", expand=True, pady=5)
        txt = tk.Label(info, text=task["text"], bg=c["card"], fg=c["text"], font=("Segoe UI", 10),
                       anchor="w", justify="left", wraplength=190)
        txt.pack(fill="x")
        ws = [row, chk, rm, info, txt]
        if deadline:
            badge = tk.Label(info, text=deadline, bg=c["card"], fg=c["rose"] if "overdue" in deadline else c["muted"],
                             font=("Segoe UI", 8), anchor="w")
            badge.pack(fill="x")
            ws.append(badge)
        rm.bind("<Button-1>", lambda e, t=task: self.remove(t))

        def paint(hovering: bool):
            col = c["hover"] if hovering else c["card"]
            for w in ws:
                w.configure(bg=col)
            rm.configure(fg=c["rose"] if hovering else col)
        _hover_group(self, ws, lambda: paint(True), lambda: paint(False))
        for w in ws:
            self._wheel(w)

    def _tick(self):
        try:
            if not self.winfo_exists():
                return
            if self.winfo_viewable():
                self.refresh()
            self._tick_id = self.after(1000, self._tick)
        except tk.TclError:
            pass


class CustomizeStudio(_HudPanel):
    """MISH // STUDIO: theme-aware, every change saved and previewed live (mini Mish on top)."""
    SHAPES = (("Pill", "pill"), ("Round", "round"), ("Slim", "slim"), ("Visor", "visor"), ("Square", "square"))
    THEMES_OPTS = (("Auto", "auto"), ("Dark", "dark"), ("Light", "light"))
    @property
    def INNER(self) -> int:                        # panel width minus outer and card padding
        return self.WIDTH - 2 * 14 - 2 * 10

    def __init__(self, parent, face):
        self.s = face.settings
        super().__init__(parent, face)

    def _build(self, body):
        s, c, th, acc = self.s, self.c, self.face.theme, self.face.eye_col
        W = self.INNER

        pv = self._card(body)                                         # live preview
        self.preview = MiniPreview(pv.body, W, 96, th, acc, s["eye"], self.face._effective_eye_shape(),
                                   s["mood"], bg=c["card"])
        self.preview.pack()

        card = self._card(body, "GLOW COLOUR")
        row = tk.Frame(card.body, bg=c["card"])
        row.pack(fill="x", pady=(6, 0))
        self.sw = []
        for _name, hexv in EYE_PRESETS:
            sw = Swatch(row, hexv, hexv.lower() == str(s["eye"]).lower(), lambda h: self.change(eye=h), th, acc,
                        bg=c["card"])
            sw.pack(side="left")
            self.sw.append(sw)
        PillButton(row, "+ Custom", self._custom, th, acc, height=26, px=8.5, bg=c["card"]).pack(side="right")

        card = self._card(body, "HUD THEME")
        self.theme_seg = SegmentedControl(card.body, self.THEMES_OPTS, s["theme"], lambda k: self.change(theme=k),
                                          th, acc, width=W, bg=c["card"])
        self.theme_seg.pack(pady=(6, 0))

        card = self._card(body, "CAPSULE GEOMETRY")
        self.shape_seg = SegmentedControl(card.body, self.SHAPES, s["shape"], lambda k: self.change(shape=k),
                                          th, acc, width=W, px=8.5, bg=c["card"])
        self.shape_seg.pack(pady=(6, 0))

        card = self._card(body, "HUD OPACITY")
        self.slider = RoundSlider(card.body, 40, 100, int(round(s["opacity"] * 100)), command=self._slide,
                                  on_release=lambda v: self.s.save(), width=W, step=1,
                                  fmt=lambda v: f"{int(round(v))}%", theme=th, accent=acc, bg=c["card"])
        self.slider.pack(pady=(4, 0))

        card = self._card(body, "SIGNAL MOOD TINTS")
        row = tk.Frame(card.body, bg=c["card"])
        row.pack(fill="x", pady=(6, 0))
        tk.Label(row, text="Mood-reactive eye colours", bg=c["card"], fg=c["text"], font=("Segoe UI", 9),
                 anchor="w").pack(side="left")
        self.mood_sw = ToggleSwitch(row, bool(s["mood"]), lambda v: self.change(mood=v), th, acc, bg=c["card"])
        self.mood_sw.pack(side="right")

        card = self._card(body, "STARTUP")
        srow = tk.Frame(card.body, bg=c["card"])
        srow.pack(fill="x", pady=(6, 0))
        tk.Label(srow, text="Start Mish with Windows", bg=c["card"], fg=c["text"], font=("Segoe UI", 9),
                 anchor="w").pack(side="left")
        self.autostart_sw = ToggleSwitch(srow, get_autostart(), self._toggle_autostart, th, acc, bg=c["card"])
        self.autostart_sw.pack(side="right")

        card = self._card(body, "LOCAL MODEL")
        self.model_note = tk.Label(card.body, text="", bg=c["card"], fg=c["muted"], font=("Segoe UI", 9),
                                   anchor="w", justify="left", wraplength=310)
        self.model_note.pack(fill="x", pady=(4, 6))
        mrow = tk.Frame(card.body, bg=c["card"])
        mrow.pack(fill="x")
        PillButton(mrow, "Choose .gguf...", self._pick_model_file, th, acc, kind="primary", height=26, px=8, bg=c["card"]).pack(side="left")
        PillButton(mrow, "Open Folder", self._open_models_dir, th, acc, height=26, px=8, bg=c["card"]).pack(side="left", padx=(6, 0))
        PillButton(mrow, "Get MishV6", lambda: webbrowser.open(MISH_MODEL_URL), th, acc, height=26, px=8, bg=c["card"]).pack(side="right")
        self._refresh_model_note()

        foot = tk.Frame(body, bg=c["bg"])
        foot.pack(fill="x", padx=14, pady=(6, self.BOTTOM_PAD))
        PillButton(foot, "Reset", self._reset, th, acc, height=28, bg=c["bg"]).pack(side="left")

    # ---- state ----
    def change(self, **kw):
        if kw.get("shape") == "auto":
            kw["shape"] = "pill"
        before = getattr(self.face, "_panel_key", None)
        self.s.update(**kw)
        self.face.apply_theme()                                       # may schedule rebuild() via _retheme_panels
        if getattr(self.face, "_panel_key", None) == before:
            self._sync()

    def _custom(self):
        from tkinter import colorchooser                  # the one native dialog left: Windows has no dark picker
        _rgb, picked = colorchooser.askcolor(color=self.s["eye"], parent=self.winfo_toplevel(), title="Glow colour")
        if picked:
            self.change(eye=picked)

    def _reset(self):
        self.s.reset()
        self.face.apply_theme()
        self.after_idle(self.rebuild)

    def _toggle_autostart(self, enabled: bool):
        if not set_autostart(bool(enabled)):
            self.autostart_sw.set(get_autostart(), animate=False)

    def _slide(self, v):
        self.s.data["opacity"] = round(v / 100.0, 2)       # saved on mouse release, not on every pixel
        self.face.apply_theme()

    def _refresh_model_note(self, override: tuple[str, str] | None = None):
        if override is not None:
            self.model_note.configure(text=override[0], fg=self.c[override[1]])
            return
        brain = self.face.mish.brain
        state = brain.model_state()
        if state == "loaded":
            self.model_note.configure(text=f"Loaded: {brain.model_name}", fg=self.c["green"])
        elif state == "unloaded":
            path = brain.available_model_path()
            name = path.name if path else "local .gguf"
            self.model_note.configure(text=f"Ready on demand: {name}", fg=self.c["text"])
        elif state in ("load_failed", "no_runtime") and brain.last_error:
            self.model_note.configure(text=brain.last_error, fg=self.c["rose"])
        else:
            self.model_note.configure(
                text="Zero-LLM mode (no .gguf in models/). Focus, tasks & commands still work.", fg=self.c["amber"])

    def _open_models_dir(self):
        models_dir = user_data_dir() / "models"
        try:
            models_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(models_dir))
        except OSError as error:
            log("settings: open models dir failed:", repr(error))
            self._refresh_model_note(("Could not open models folder.", "rose"))

    def _pick_model_file(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.winfo_toplevel(), title="Select a .gguf model",
                                          filetypes=[("GGUF models", "*.gguf"), ("All files", "*.*")])
        if not path:
            return
        self._refresh_model_note(("Copying model into models/...", "accent"))
        mish, out = self.face.mish, self.face.ui

        def work():
            ok, msg = install_model(path)
            if ok:
                mish.brain.reset_retry()
            out.put(("model_install_result", self, ok, msg))

        threading.Thread(target=work, daemon=True).start()

    def _receive_model_result(self, ok: bool, msg: str):
        self._refresh_model_note((msg, "green" if ok else "rose"))

    def _sync(self):
        try:
            s = self.s
            for sw in self.sw:
                sw.select(sw.color.lower() == str(s["eye"]).lower())
            self.theme_seg.set_value(s["theme"])
            self.shape_seg.set_value(s["shape"])
            if self.mood_sw.get() != bool(s["mood"]):
                self.mood_sw.set(bool(s["mood"]), animate=True)
            self.preview.update_preview(s["eye"], self.face._effective_eye_shape(), s["mood"])
        except tk.TclError:
            pass


class ConnectionsPanel(_HudPanel):
    """MISH // CONNECTIONS: Blackboard and Google on the shared themed widgets."""
    WIDTH = 360

    def __init__(self, parent, face):
        self._status = None
        self._pending = False
        self._queued_action = None
        super().__init__(parent, face)
        self._tick()

    def _snapshot(self) -> dict:
        try:
            return {"bb": self.bb_entry.get()}
        except Exception:
            return {}

    def _restore(self, snap: dict):
        if "bb" in snap:
            self.bb_entry.delete(0, "end")
            self.bb_entry.insert(0, snap["bb"])

    def _conn_card(self, parent, title_text):
        c = self.c
        card = self._card(parent, pady=(0, 8))
        top = tk.Frame(card.body, bg=c["card"])
        top.pack(fill="x")
        tk.Label(top, text=title_text, bg=c["card"], fg=c["text"], font=("Consolas", 8, "bold")).pack(side="left")
        badge = tk.Label(top, text="", bg=c["card"], font=("Consolas", 8, "bold"))
        badge.pack(side="right")
        row = tk.Frame(card.body, bg=c["card"])
        row.pack(fill="x", pady=(8, 0))
        return card, badge, row

    def _build(self, body):
        c, th, acc = self.c, self.face.theme, self.face.eye_col
        self._header(body, "Connections")
        self.status_bar = tk.Label(body, text="Manage Blackboard & Google connections", bg=c["bg"], fg=c["muted"],
                                   font=("Segoe UI", 8), anchor="w")
        self.status_bar.pack(fill="x", padx=16, pady=(0, 8))

        _card, self.bb_badge, row = self._conn_card(body, "LMS / ICAL FEED (BLACKBOARD, CANVAS...)")
        PillButton(row, "Save & Sync", self._save_bb, th, acc, kind="primary", height=28, px=8.5).pack(side="right", padx=(8, 0))
        well, self.bb_entry = self._input_well(row, ("Consolas", 8))
        well.pack(side="left", fill="x", expand=True)

        _card, self.g_badge, row = self._conn_card(body, "GOOGLE (CALENDAR + GMAIL)")
        PillButton(row, "Load JSON", self._pick_google_json, th, acc, height=28, px=8.5).pack(side="left")
        self.g_btn = PillButton(row, "Connect", self._toggle_google, th, acc, kind="primary", height=28, px=8.5, width=96)
        self.g_btn.pack(side="right")

        foot = tk.Frame(body, bg=c["bg"])
        foot.pack(fill="x", padx=14, pady=(2, self.BOTTOM_PAD))
        PillButton(foot, "Sync All Now", self._sync_all, th, acc, kind="primary", height=28, bg=c["bg"]).pack(side="left")
        PillButton(foot, "Edit Config JSON", self._edit_config, th, acc, height=28, bg=c["bg"]).pack(side="right")

        self._fill_saved_fields()
        self._refresh()

    def _fill_saved_fields(self):
        if self._status is None:
            return
        if not self.bb_entry.get() and self._status["bb_url"]:
            self.bb_entry.insert(0, self._status["bb_url"])

    def _note(self, text, color=None):
        self.status_bar.configure(text=text, fg=color or self.c["accent"])

    def _run_hub_task(self, action=None):
        if self._pending:
            if action is not None:
                if self._queued_action is None:
                    self._queued_action = action
                else:
                    self._note("Connections is busy. Try again in a moment.", self.c["amber"])
            return
        self._pending = True
        mish, out = self.face.mish, self.face.ui

        def work():
            status = note = None
            try:
                hub = mish.hub
                if action is not None:
                    note = action(hub)
                status = hub.status()
            except Exception as error:
                log("connections:", repr(error))
                note = ("Connections could not complete the request.", "rose")
            out.put(("connections_result", self, status, note))

        try:
            threading.Thread(target=work, daemon=True).start()
        except Exception:
            self._pending = False
            raise

    def _receive_result(self, status, note):
        self._pending = False
        if status is not None:
            first_status = self._status is None
            self._status = status
            if first_status:
                self._fill_saved_fields()
            self._refresh()
        if note is not None:
            message, color = note
            self._note(message, self.c[color])
        if self._queued_action is not None:
            action, self._queued_action = self._queued_action, None
            self._run_hub_task(action)

    def _save_bb(self):
        url = self.bb_entry.get().strip()
        if not url:
            self._note("Paste an .ics calendar feed link first.", self.c["rose"])
            return

        def action(hub):
            hub.set_blackboard_url(url)
            hub.sync_now_async(announce_empty=True)
            return "Saved iCal feed URL. Syncing...", "green"

        self._run_hub_task(action)

    def _pick_google_json(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.winfo_toplevel(), title="Select Google credentials.json",
                                          filetypes=[("JSON files", "*.json")])
        if not path:
            return

        def action(hub):
            ok, msg = hub.install_google_creds(path)
            return msg, "green" if ok else "rose"

        self._run_hub_task(action)

    def _toggle_google(self):
        def action(hub):
            if hub.status()["google_connected"]:
                hub.disconnect_google()
                return "Google disconnected.", "amber"
            hub.connect_google_async()
            return "Opening browser for Google sign-in...", "accent"

        self._run_hub_task(action)

    def _sync_all(self):
        def action(hub):
            hub.sync_now_async(announce_empty=True)
            return "Syncing Blackboard & Google...", "accent"

        self._run_hub_task(action)

    def _edit_config(self):
        self._run_hub_task(lambda hub: hub.open_config_file())

    @staticmethod
    def _btn_state(btn, text: str, kind: str):
        if btn._text != text:
            btn.set_text(text)
        if btn._kind != kind:
            btn.set_kind(kind)

    def _refresh(self):
        try:
            c, st = self.c, self._status
            if st is None:
                return
            if st.get("bb_error"):
                self.bb_badge.configure(text="\u25cf  SYNC ERROR", fg=c["rose"])
            elif st["bb_connected"]:
                self.bb_badge.configure(text=f"\u25cf  LINKED ({st['bb_count']})", fg=c["green"])
            else:
                self.bb_badge.configure(text="\u25cb NOT SET", fg=c["muted"])
            if st.get("google_error"):
                self.g_badge.configure(text="\u25cf  SYNC ERROR", fg=c["rose"])
                self._btn_state(self.g_btn, "Disconnect" if st["google_connected"] else "Connect",
                                "danger" if st["google_connected"] else "primary")
            elif st["google_connected"]:
                self.g_badge.configure(text="\u25cf  SIGN-IN SAVED", fg=c["green"])
                self._btn_state(self.g_btn, "Disconnect", "danger")
            elif st["google_has_creds"]:
                self.g_badge.configure(text="\u25cf  READY TO SIGN IN", fg=c["amber"])
                self._btn_state(self.g_btn, "Connect", "primary")
            else:
                self.g_badge.configure(text="\u25cb NO CREDENTIALS.JSON", fg=c["muted"])
                self._btn_state(self.g_btn, "Connect", "secondary")
            errors = [err for err in (st.get("bb_error"), st.get("google_error")) if err]
            if errors:
                self._note(" ".join(errors), c["rose"])
        except tk.TclError:
            pass

    def _tick(self):
        try:
            if not self.winfo_exists():
                return
            if self.winfo_viewable():
                self._run_hub_task()
            self._tick_id = self.after(1500, self._tick)
        except tk.TclError:
            pass


class MishPanel(tk.Toplevel):
    """One window for the sidebar sections and the existing Mish controls."""
    SECTIONS = ("Home", "Memory", "Recent", "Tasks", "Connections", "Settings")
    W, H = 720, 600

    def __init__(self, face, section="Home"):
        super().__init__(face.root)
        self.face = face
        self.section = section
        self.pages = {}
        self._status_job = None
        self._status_text = ""
        self._settings_wheel_delta = 0
        self._drag = None
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-alpha", 0.97)
        self.title("Mish Panel")
        l, t, r, b = face._monitor_rect()
        x = int(clamp((l + r - self.W) // 2, l + 10, max(l + 10, r - self.W - 10)))
        y = int(clamp((t + b - self.H) // 2, t + 10, max(t + 10, b - self.H - 10)))
        self.geometry(f"{self.W}x{self.H}+{x}+{y}")
        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<MouseWheel>", self._scroll_settings)

        self.shell = RoundedShell(self, face.theme, radius=14, inset=3)
        self.shell.pack(fill="both", expand=True)
        root_body = self.shell.body

        self.topbar = tk.Frame(root_body, cursor="fleur")
        self.topbar.pack(fill="x", padx=12, pady=(8, 6))
        self.topbar_title = tk.Label(self.topbar, text="MISH PANEL", font=("Consolas", 8, "bold"), cursor="fleur")
        self.topbar_title.pack(side="left")
        self.close_btn = tk.Label(self.topbar, text="\u00d7", font=("Segoe UI", 12), cursor="hand2", padx=4)
        self.close_btn.pack(side="right")
        self.close_btn.bind("<Button-1>", lambda _e: self.destroy())
        self.close_btn.bind("<Enter>", lambda _e: self.close_btn.configure(fg=self.c["text_hi"]))
        self.close_btn.bind("<Leave>", lambda _e: self.close_btn.configure(fg=self.c["muted"]))
        for handle in (self.topbar, self.topbar_title):
            handle.bind("<ButtonPress-1>", self._drag_start)
            handle.bind("<B1-Motion>", self._drag_move)
            handle.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag", None))
        self.topbar_div = tk.Frame(root_body, height=1)
        self.topbar_div.pack(fill="x")

        self.main_body = tk.Frame(root_body)
        self.main_body.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(self.main_body, width=128)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self.divider = tk.Frame(self.main_body, width=1)
        self.divider.pack(side="left", fill="y")
        self.content = tk.Frame(self.main_body)
        self.content.pack(side="left", fill="both", expand=True)

        self.footer = tk.Frame(self.sidebar)
        self.footer.pack(side="bottom", fill="x", padx=10, pady=(4, 12))
        self.sidebar_status = tk.Label(self.footer, anchor="w", justify="left", font=("Segoe UI", 9))
        self.sidebar_status.pack(fill="x")

        image = create_icon_image().resize((42, 42), Image.Resampling.LANCZOS)
        self._icon = ImageTk.PhotoImage(image, master=self)
        self.mascot = tk.Label(self.footer, image=self._icon, borderwidth=0)
        self.mascot.pack(pady=(6, 0))

        self.nav = {}
        for name in self.SECTIONS:
            button = tk.Button(self.sidebar, text=name, anchor="w", padx=10, pady=5, relief="flat",
                               font=("Segoe UI", 10), cursor="hand2", borderwidth=0,
                               highlightthickness=0, default="disabled",
                               command=lambda section=name: self.show_section(section))
            button.pack(fill="x", padx=10, pady=(8 if name == "Home" else 1, 1))
            self.nav[name] = button

        self.rebuild()
        self._tick_status()
        self.deiconify()
        self.update_idletasks()

    def _drag_start(self, e):
        px, py = cursor_pos() or (e.x_root, e.y_root)
        self._drag = (px - self.winfo_x(), py - self.winfo_y())

    def _drag_move(self, e):
        if not self._drag:
            return
        px, py = cursor_pos() or (e.x_root, e.y_root)
        self.geometry(f"{self.W}x{self.H}+{px - self._drag[0]}+{py - self._drag[1]}")

    def rebuild(self):
        self.c = ui_colors(self.face.theme, self.face.eye_col)
        self.shell.retheme(self.face.theme)
        self.topbar.configure(bg=self.c["bg"])
        self.topbar_title.configure(bg=self.c["bg"], fg=self.c["accent"])
        self.close_btn.configure(bg=self.c["bg"], fg=self.c["muted"])
        self.topbar_div.configure(bg=self.c["line"])
        self.main_body.configure(bg=self.c["bg"])
        self.sidebar.configure(bg=self.c["card"])
        self.divider.configure(bg=self.c["line"])
        self.content.configure(bg=self.c["bg"])
        self.footer.configure(bg=self.c["card"])
        status_fg = _mixhex(self.c["text"], self.c["muted"], 0.38)
        self.sidebar_status.configure(bg=self.c["card"], fg=status_fg)
        self.mascot.configure(bg=self.c["card"])

        for section, page in tuple(self.pages.items()):
            if section in ("Home", "Memory", "Recent"):
                page.destroy()
                del self.pages[section]
            elif section == "Settings":
                page.configure(bg=self.c["bg"])
                self.settings_canvas.configure(bg=self.c["bg"])
                self.settings_body.configure(bg=self.c["bg"])
                self.settings_heading.configure(bg=self.c["bg"], fg=self.c["text_hi"])
                self.studio.rebuild()
            else:
                page.rebuild()
        self.show_section()

    def _tick_status(self):
        mish = self.face.mish
        brain = mish.brain
        with mish._mood_lock:
            profile = mish.active_profile
        state = brain.model_state()
        model = "loaded" if state == "loaded" else ("no model" if state == "no_model" else
                                                    "error" if state in ("load_failed", "no_runtime") else "unloaded")
        load = "heavy" if mish.heavy_mode else "normal"
        text = (f"Mish v{__version__}\nProfile: {profile}\nBrain: {brain.want}\n"
                f"Context: {brain.context_window}\nModel: {model}\nLoad: {load}")
        if text != self._status_text:
            self._status_text = text
            self.sidebar_status.configure(text=text)
        self._status_job = self.after(1000, self._tick_status)

    def destroy(self):
        if self._status_job is not None:
            self.after_cancel(self._status_job)
            self._status_job = None
        super().destroy()

    def _button(self, parent, text, action):
        return PillButton(parent, text, action, self.face.theme, self.face.eye_col,
                          height=30, px=11, bg=self.c["bg"])

    def _heading(self, parent, text):
        return tk.Label(parent, text=text, bg=self.c["bg"], fg=self.c["text_hi"],
                        anchor="w", font=("Segoe UI", 14, "bold"))

    def show_section(self, section=None):
        section = self.section if section is None else section
        if section != self.section:
            self._settings_wheel_delta = 0
            if self.section in self.pages:
                self.pages[self.section].pack_forget()
        self.section = section
        if section not in self.pages:
            self.pages[section] = self._make_page(section)
        self.pages[section].pack(fill="both", expand=True)
        c = self.c
        for name, button in self.nav.items():
            selected = name == section
            button.configure(bg=c["hover"] if selected else c["card"],
                             fg=c["text_hi"] if selected else c["text"],
                             activebackground=c["hover"], activeforeground=c["text_hi"])
        self.refresh()

    def _make_page(self, section):
        if section == "Tasks":
            return TaskPanel(self.content, self.face)
        if section == "Connections":
            return ConnectionsPanel(self.content, self.face)
        if section == "Settings":
            return self._make_settings()

        c = self.c
        page = tk.Frame(self.content, bg=c["bg"], padx=16, pady=14)
        self._heading(page, section).pack(anchor="w", pady=(0, 10))
        if section == "Home":
            self.home_status = tk.Label(page, bg=c["bg"], fg=c["text"],
                                        anchor="w", font=("Segoe UI", 11))
            self.home_status.pack(fill="x", pady=(0, 10))
            btn_row = tk.Frame(page, bg=c["bg"])
            btn_row.pack(fill="x", pady=(0, 14))
            for i, (text, action) in enumerate((
                ("Chat", self.face.summon),
                ("Scratchpad", self.face.toggle_scratchpad),
                ("Stats", lambda: self.face.show_speech_bubble(self.face.mish.stats_text())),
            )):
                self._button(btn_row, text, action).pack(side="left", padx=(0 if i == 0 else 8, 0))
            tk.Label(page, text="REMINDERS", bg=c["bg"], fg=c["muted"],
                     font=("Consolas", 8, "bold"), anchor="w").pack(fill="x", pady=(2, 6))
            self.home_reminders = tk.Frame(page, bg=c["card"], highlightthickness=1,
                                           highlightbackground=c["line"], padx=10, pady=8)
            self.home_reminders.pack(fill="x")
            return page

        viewer = tk.Frame(page, bg=c["bg"])
        viewer.pack(fill="both", expand=True)
        scrollbar = tk.Scrollbar(viewer)
        scrollbar.pack(side="right", fill="y")
        viewer_text = tk.Text(viewer, width=1, height=1, wrap="word", bg=c["card"], fg=c["text"],
                              font=("Segoe UI", 11), padx=12, pady=10, spacing2=2, spacing3=4,
                              relief="flat", borderwidth=0, highlightthickness=1,
                              highlightbackground=c["line"], highlightcolor=c["accent"],
                              yscrollcommand=scrollbar.set)
        viewer_text.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=viewer_text.yview)
        self._button(page, "Refresh", self.refresh).pack(anchor="w", pady=(8, 0))
        if section == "Memory":
            self.memory = viewer_text
        else:
            self.recent = viewer_text
        return page

    def _make_settings(self):
        page = tk.Frame(self.content, bg=self.c["bg"])
        scrollbar = tk.Scrollbar(page)
        scrollbar.pack(side="right", fill="y")
        canvas = self.settings_canvas = tk.Canvas(page, bg=self.c["bg"], highlightthickness=0,
                                                   yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=canvas.yview)
        body = self.settings_body = tk.Frame(canvas, bg=self.c["bg"])
        item = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox(item)))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(item, width=event.width))

        self.settings_heading = self._heading(body, "Settings")
        self.settings_heading.pack(anchor="w", padx=14, pady=(12, 6))
        self.studio = CustomizeStudio(body, self.face)
        self.studio.pack(fill="x")
        return page

    def _scroll_settings(self, event):
        if self.section != "Settings" or not event.delta:
            return
        # The wheel event can be delivered to a focused widget on Windows.
        target = self.winfo_containing(event.x_root, event.y_root)
        page = self.pages["Settings"]
        while target is not None and target is not page:
            target = target.master
        if target is None:
            return
        self._settings_wheel_delta += event.delta
        steps = int(self._settings_wheel_delta / 120)
        if steps:
            self.settings_canvas.yview_scroll(-steps, "units")
            self._settings_wheel_delta -= steps * 120
        return "break"

    @staticmethod
    def _show_text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def refresh(self):
        mish = self.face.mish
        if self.section == "Home":
            with mish.store.lock:
                count = sum(not task["done"] for task in mish.store.data["tasks"])
            rems = mish.store.reminders()
            self.home_status.configure(
                text=f"{count} pending task{'s' if count != 1 else ''} · {len(rems)} reminder{'s' if len(rems) != 1 else ''}"
            )
            self._render_home_reminders(rems)
        elif self.section == "Memory":
            with mish.store.lock:
                facts = tuple(mish.store.data["facts"])
            self._show_text(self.memory, "\n".join(f"\u2022 {fact}" for fact in facts) or "No saved facts.")
        elif self.section == "Recent":
            with mish.store.lock:
                recent = [(entry["role"], entry["content"]) for entry in mish.store.data["chat_history"][-12:]]
            text = "\n\n".join(f"{'You' if role == 'user' else 'Mish'}: {message}" for role, message in recent)
            self._show_text(self.recent, text or "No recent conversation.")
        elif self.section == "Tasks":
            self.pages["Tasks"].refresh()
        elif self.section == "Connections":
            self.pages["Connections"]._run_hub_task()

    def _render_home_reminders(self, rems: list[dict]):
        box = getattr(self, "home_reminders", None)
        if box is None or not box.winfo_exists():
            return
        for child in box.winfo_children():
            child.destroy()
        c = self.c
        if not rems:
            tk.Label(box, text="No active reminders. Try Alt+M -> remind me in 20m ...",
                     bg=c["card"], fg=c["muted"], font=("Segoe UI", 9), anchor="w").pack(fill="x")
            return
        for rem in rems[:8]:
            row = tk.Frame(box, bg=c["card"])
            row.pack(fill="x", pady=2)
            tk.Label(row, text=f"{rem['text']}  ({fmt_due(rem['at'])})", bg=c["card"], fg=c["text"],
                     font=("Segoe UI", 9), anchor="w").pack(side="left", fill="x", expand=True)
            cancel = tk.Label(row, text="\u00d7", bg=c["card"], fg=c["muted"], font=("Segoe UI", 11),
                              cursor="hand2", padx=4)
            cancel.pack(side="right")
            cancel.bind("<Button-1>", lambda _e, rid=rem["id"]: self._cancel_home_reminder(rid))
            cancel.bind("<Enter>", lambda _e, w=cancel: w.configure(fg=c["rose"]))
            cancel.bind("<Leave>", lambda _e, w=cancel: w.configure(fg=c["muted"]))

    def _cancel_home_reminder(self, rid: int):
        self.face.mish.store.delete_reminder(rid)
        self.refresh()
