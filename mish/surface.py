"""Layered mascot window, input handlers, and UI event dispatch."""
from __future__ import annotations

import math
import queue
import threading
import time
import tkinter as tk
from collections import OrderedDict

from .companion import Mish
from .dev_console import DevConsole
from .eyes import (
    ProfileEyeEngine,
    effective_eye_shape,
    is_eye_shape_pinned,
    pick_expression,
    speech_duration_ms,
)
from .panels import MishPanel
from .scratchpad import ScratchpadWindow
from .sprites import SpriteRenderer
from .surface_motion import SurfaceMotion
from .theme import GhostMenu
from .ui_primitives import _primary_rect, ease_in_cubic, ease_out_back, get_theme, smoothstep, ui_colors
from .widgets import RoundedShell
from .win_utils import _LayeredSurface, clamp, cursor_pos, log, monitor_rect_for_point


class LayeredMishWindow(SpriteRenderer, SurfaceMotion):
    """Floating mascot, top handle and Dynamic Island on a single layered HWND."""

    SIZE, DOCK_CANVAS = (240, 130), (408, 176)

    FRAME_MS = 33

    ERRAND_DIVE_S, ERRAND_RETURN_S, ERRAND_TIMEOUT_MS = 0.55, 0.70, 15000

    HANDLE, HANDLE_WIDE = (150, 22), (212, 28)       # notch: resting / hovered

    HANDLE_EYE_SCALE, ISLAND_EYE_SCALE = 0.33, 0.38

    SLEEP_MASK_SIZE = (116, 40)

    MORPH_FRAME_MS, MORPH_SS = 16, 2

    ISLAND_W, ISLAND_MIN_H, ISLAND_MAX_LINES = 368, 56, 6

    ISLAND_Y, DOCK_Y, DOCK_ZONE_Y, PULL_DY = 8, 18, 30, 14

    BODY_RECT, BODY_PAD = (48, 12, 192, 92), 4       # obsidian squircle inside the 240x130 window

    GEAR_RECT = (164, 62, 184, 82)                   # shown on hover only

    FACE_CENTER = (120, 44)

    # ------------------------------------------------------------------ setup
    def __init__(self, root: tk.Tk, mish: Mish, ui_queue: queue.Queue):
        self.root, self.mish, self.ui = root, mish, ui_queue
        self.settings = mish.settings
        self.eyes = ProfileEyeEngine()
        self.active_bubble = None
        self._bubble_is_timer = False

        self.vel_x = self.vel_y = 0.0
        self.shake_energy = self.idle_t = 0.0
        self.moved = False
        self.poke_times: list[float] = []
        self.edge_hold_start = self.strike_until = 0.0
        self.is_scared = self.is_sleeping = self.is_held = False
        self.is_listening = self.is_dizzy = False
        self.errand = None

        self._sf = _LayeredSurface()
        self._frame_buffers = {}
        self._shell_cache = OrderedDict()
        self._isl_cache = OrderedDict()
        self._alpha = float(self.settings["opacity"])
        self._mode = self._dock_view = "handle"
        self._notch_wide = False
        self._last_sys_check = 0.0
        self._st = None
        self._frame_ready = False
        self._invalidate()

        self._anim_tok = 0
        self._anim_on = self._tucking = False
        self._dock_mon = None
        self._summoned_chat: dict[str, int] | None = None
        self._speech_revision = 0
        self._isl = self._isl_after = None
        self._isl_end = self._timer_mute_until = 0.0
        self._press = None
        self._pulled = False

        root.title("Mish")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        for seq, fn in (("<ButtonPress-1>", self._ev_press), ("<B1-Motion>", self._ev_drag),
                        ("<ButtonRelease-1>", self._ev_release), ("<Button-3>", self._ev_right),
                        ("<Motion>", self._ev_motion), ("<Map>", self._ev_map)):
            root.bind(seq, fn, add="+")
        root.bind("<Destroy>", lambda e: self._sf.free() if e.widget is root else None, add="+")
        self.apply_theme()
        self._prepare_startup_dock()
        self.enable_file_drop()
        root.after(0, self._start_ui)
        if self.settings.get("dev", 0) == 1:
            root.after(600, self.open_dev_console)

    def _prepare_startup_dock(self):
        """Upload the first handle frame while the root is withdrawn."""
        self._dock_mon = monitor_rect_for_point(0, 0) or _primary_rect()
        self._g = self._target("handle")
        x, y = self._dock_xy()
        self._sync_tk_geometry(x, y, *self.DOCK_CANVAS)
        # Tk creates the top-level wrapper during the geometry sync.
        self._sf.attach(self.root)
        self.render_16bit_eyes(present=False)
        self._compose()
        if not self._apply():
            raise RuntimeError("Could not present Mish's docked startup frame")

    def _start_ui(self):
        self.last_pos_x, self.last_pos_y = self._win_xy()
        self.last_move_t = time.time()
        self.animate_loop()
        self.poll()

    def _animate(self, seconds: float, frame, done=None, *, token=None, frame_ms=12):
        """Run a time-based animation on the Tk thread."""
        t0 = time.perf_counter()

        def step():
            if token is not None and token != self._anim_tok:
                return
            started = time.perf_counter()
            t = min(1.0, (started - t0) / seconds) if seconds > 0 else 1.0
            try:
                frame(t)
                if t < 1.0:
                    spent_ms = (time.perf_counter() - started) * 1000
                    self.root.after(max(1, int(frame_ms - spent_ms)), step)
                elif done:
                    done()
            except tk.TclError:
                pass

        step()

    def start_errand(self, app: str):
        """Hop up, dive off the bottom of the screen and fade out. The search starts as he drops out of sight."""
        if self.errand:
            return
        self._interrupt_dock_motion()
        x0, y0 = self._win_xy()
        _, mon_top, _, mon_bottom = self._monitor_rect()
        off_y = mon_bottom + 12
        hop, base = 16, self._base_alpha()
        e = self.errand = {"x": x0, "y": y0, "app": app, "away": False, "ok": None,
                           "launched": False, "returning": False, "mon_top": mon_top}
        self.vel_x = self.vel_y = 0.0
        self.is_held = False
        self._press = None
        if self.active_bubble and self.active_bubble.winfo_exists():
            self.active_bubble._close()                            # fades out instead of vanishing
        self.eyes.set_expression("smug", 1.5)
        self.eyes.blink_now(time.time(), 0.2)

        def frame(t):
            if t < 0.22:                                           # 1) anticipation: a quick hop up
                y = y0 - hop * math.sin(math.pi / 2 * (t / 0.22))
            else:                                                  # 2) the dive: speeds up toward the bottom
                y = (y0 - hop) + (off_y - (y0 - hop)) * ease_in_cubic((t - 0.22) / 0.78)
            self._place(x0, y, base * (1.0 - smoothstep((t - 0.6) / 0.4)))
            if t >= 0.5 and not e["launched"]:                     # start typing while he is still dropping
                e["launched"] = True
                self.mish.do_os_search(app)

        def done():
            e["away"] = True
            self.root.after(self.ERRAND_TIMEOUT_MS, self._errand_timeout, e)
            if e["ok"] is not None:                                # the search already finished
                self._errand_return()
        self._animate(self.ERRAND_DIVE_S, frame, done)

    def errand_finished(self, ok: bool):
        """The search thread is done. He comes back as soon as he is out of sight."""
        e = self.errand
        if not e:
            return
        e["ok"] = ok
        if e["away"]:
            self._errand_return()

    def _errand_timeout(self, e):
        if self.errand is e and e["away"] and not e["returning"]:
            e["ok"] = bool(e["ok"])
            self._errand_return()

    def _errand_return(self):
        """Spring back up from below the screen to exactly where he was, with a small overshoot."""
        e = self.errand
        if not e or e["returning"]:
            return
        e["returning"] = True
        x0, y0, app, ok = e["x"], e["y"], e["app"], e["ok"]
        sx, sy = self._win_xy()
        top = min(y0, e["mon_top"])
        self.root.lift()
        self.eyes.set_expression("happy" if ok else "sad", 2.2)

        def frame(t):
            spring = ease_out_back(t)
            x, y = sx + (x0 - sx) * smoothstep(t), sy + (y0 - sy) * spring
            self._place(x, max(y, top), self._base_alpha() * smoothstep(t / 0.35))

        def done():
            self._sync_tk_geometry(x0, y0, *self.SIZE)
            self.errand = None
            self.eyes.blink_now(time.time(), 0.2)
            self.speak(f"Submitted a Windows search for {app}." if ok else f"I couldn't search for {app}.",
                       "happy" if ok else "sad")
        self._animate(self.ERRAND_RETURN_S, frame, done)

    def _derive_theme(self):
        s = self.settings
        self.theme = get_theme(s["theme"])
        self.bg, self.eye_col = s["bg"], s["eye"]

    def _eye_profile_mood(self) -> tuple[str, int]:
        with self.mish._mood_lock:
            return self.mish.active_profile, self.mish.annoyance

    def _effective_eye_shape(self, profile_mood: tuple[str, int] | None = None) -> str:
        profile, annoyance = profile_mood if profile_mood is not None else self._eye_profile_mood()
        saved = self.settings["shape"]
        return effective_eye_shape(saved, annoyance, is_eye_shape_pinned(saved), profile=profile)

    def _retheme_panels(self):
        """Re-skin any open HUD panel when the theme (Light/Dark) or the accent colour actually changed."""
        key = (self.theme["name"], self.eye_col)
        old = getattr(self, "_panel_key", None)
        self._panel_key = key
        if old is None or old == key:
            return
        win = getattr(self, "mish_win", None)
        if win is not None and win.winfo_exists():
            win.after_idle(win.rebuild)
        pad = getattr(self, "scratchpad_win", None)
        if pad is not None and pad.winfo_exists():
            pad.after_idle(pad.rebuild)

    def open_mish_panel(self, section=None):
        win = getattr(self, "mish_win", None)
        if win is None or not win.winfo_exists():
            win = self.mish_win = MishPanel(self, section or "Home")
        else:
            win.show_section(section)
        win.deiconify()
        win.lift()
        win.focus_set()

    def open_tasks(self):
        self.open_mish_panel("Tasks")

    def open_connections(self):
        self.open_mish_panel("Connections")

    def open_customize(self):
        self.open_mish_panel("Settings")

    def toggle_scratchpad(self):
        win = getattr(self, "scratchpad_win", None)
        if win is not None and win.winfo_exists():
            if win.state() == "withdrawn":
                win.show()
            else:
                win.hide()
            return
        self.scratchpad_win = ScratchpadWindow(self)

    def sync_scratchpad(self):
        win = getattr(self, "scratchpad_win", None)
        if win is not None and win.winfo_exists():
            win.sync_from_mish()

    def open_dev_console(self):
        win = getattr(self, "dev_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.lift()
                return
        except tk.TclError:
            pass
        self.dev_win = DevConsole(self)

    def close_dev_console(self):
        win = getattr(self, "dev_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.destroy()
        except tk.TclError:
            pass
        self.dev_win = None

    def dev_out(self, text: str):
        win = getattr(self, "dev_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.log(text)
        except tk.TclError:
            pass

    def speak(self, text: str, hint: str | None = None):
        """Bubble + the face that matches his words + a talking pulse."""
        dur = speech_duration_ms(text)
        self.eyes.set_expression(pick_expression(text, hint), dur / 1000.0 * 0.9)
        self.eyes.start_talking(len(text))
        self.show_speech_bubble(text, dur)

    def enable_file_drop(self):
        """Drop a text/code file on his face. Needs the small `windnd` package (pip install windnd)."""
        try:
            import windnd
        except ImportError:
            log("windnd not installed: file drop disabled (use !read <file> instead)")
            return

        def on_drop(files):
            paths = [f.decode("utf-8", "replace") if isinstance(f, bytes) else str(f) for f in files]
            self.eyes.set_expression("curious", 1.2)
            self.mish.handle_files(paths, use_llm=False)
        try:
            windnd.hook_dropfiles(self.root, func=on_drop, force_unicode=True)
        except Exception as e:
            log("file drop hook failed:", repr(e))

    def snap_to_center_punish(self, window_name: str):
        """Focus mode: jump to the middle of the screen and demand that the distraction be closed."""
        self._interrupt_dock_motion()
        l, t, r, b = self._monitor_rect()
        w, h = self.SIZE
        cx, cy = (l + r - w) // 2, (t + b - h) // 2
        self.is_held = False
        self._press = None
        self._place(cx, cy)
        self._sync_tk_geometry(cx, cy, w, h)
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        threading.Thread(target=self.mish.focus_punish_say, args=(window_name,), daemon=True).start()

    def trigger_dizzy_state(self):
        self.is_dizzy = True
        self.mish.react_async("dizzy")

        def recover():
            self.is_dizzy = False
            self.ui.put(("expr", "sad", 2.5))                   # the "never again" look
        self.root.after(3000, recover)

    def trigger_strike_mode(self):
        self.is_scared = False
        self.mish.strike_mode = True
        self.strike_until = time.time() + 60.0
        self.mish.react_async("strike_start")

    def animate_loop(self):
        started = time.perf_counter()
        try:
            self.update_physics()
            self.render_16bit_eyes()
        except Exception as e:
            log("animate_loop error:", repr(e))
        spent_ms = (time.perf_counter() - started) * 1000
        self.root.after(max(1, int(self.FRAME_MS - spent_ms)), self.animate_loop)

    def poke(self):
        if self.mish.strike_mode:
            return
        now = time.time()
        self.poke_times = [t for t in self.poke_times if now - t < 6.0] + [now]
        n = len(self.poke_times)
        self.eyes.set_expression("angry" if n >= 5 else "squint" if n >= 3 else "surprised", 2.0)
        self.mish.react_async("poke", extra=f"poked {n} time{'s' if n > 1 else ''} in the last few seconds")

    def poll(self):
        try:
            while True:
                item = self.ui.get_nowait()
                kind = item[0]
                if kind == "quit":
                    self.root.destroy()
                    return
                try:
                    if kind == "say":
                        self.speak(item[1], item[2] if len(item) > 2 else None)
                    elif kind == "chat_done":
                        item[1]()
                    elif kind == "errand_start":
                        self.start_errand(item[1])
                    elif kind == "errand_done":
                        self.errand_finished(bool(item[1]))
                    elif kind == "expr":
                        self.eyes.set_expression(item[1], item[2] if len(item) > 2 else 2.0)
                    elif kind == "timer":
                        self.show_timer_bubble(item[1], item[2], item[3] if len(item) > 3 else "work")
                    elif kind == "timer_clear":
                        self.clear_timer_bubble()
                    elif kind == "focus_punish":
                        self.snap_to_center_punish(item[1])
                    elif kind == "show":
                        self.root.deiconify()
                    elif kind == "hide":
                        self.root.withdraw()
                    elif kind == "summon":
                        self.summon()
                    elif kind == "connections":
                        self.open_connections()
                    elif kind == "connections_result":
                        panel, status, note = item[1:]
                        if panel.winfo_exists():
                            panel._receive_result(status, note)
                    elif kind == "model_install_result":
                        panel, ok, msg = item[1:]
                        if panel.winfo_exists():
                            panel._receive_model_result(ok, msg)
                    elif kind == "dev_panel":
                        self.open_dev_console() if item[1] else self.close_dev_console()
                    elif kind == "dev_out":
                        self.dev_out(item[1])
                    elif kind == "scratchpad":
                        self.toggle_scratchpad()
                    elif kind == "scratchpad_sync":
                        self.sync_scratchpad()
                except Exception as e:
                    log("ui event failed:", kind, repr(e))
        except queue.Empty:
            pass
        self.root.after(150, self.poll)

    # ------------------------------------------------------------------ mouse
    def _in_gear(self, x, y) -> bool:
        x0, y0, x1, y1 = self.GEAR_RECT
        return self._mode == "float" and x0 <= x <= x1 and y0 <= y <= y1

    def _ev_press(self, e):
        if e.widget is self.root:
            self.on_press(e)

    def _ev_drag(self, e):
        if e.widget is self.root:
            self.on_drag(e)

    def _ev_release(self, e):
        if e.widget is self.root:
            self.on_release(e)

    def _ev_motion(self, e):
        if e.widget is self.root:
            x, y = cursor_pos() or (e.x_root, e.y_root)
            wx, wy = self._win_xy()
            hand = self._hover((x, y)) if self.docked() else self._in_gear(x - wx, y - wy)
            self.root.configure(cursor="hand2" if hand else "")

    def _ev_map(self, e):
        if e.widget is self.root:
            self._invalidate()

    # ------------------------------------------------------------------ Ghost command bar (Alt+M / Ask Mish)
    def open_chat_dialog(self):
        existing = getattr(self, "_chat_dlg", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.destroy()
                    return
            except tk.TclError:
                pass
        if self.mish.strike_mode:
            self.mish.react_async("strike_chat", extra="they tried to open the chat box")
            return
        th = self.theme
        c = ui_colors(th, self.eye_col)
        BG, MUTED, accent = c["bg"], c["muted"], c["accent"]
        W, H = 316, 42
        l, t, r, b = self._monitor_rect()
        left, top, right, bottom = self.visible_bounds()
        cx = (left + right) // 2
        y = bottom + 6 if bottom + 6 + H <= b - 8 else top - H - 6
        px = int(clamp(cx - W // 2, l + 8, max(l + 8, r - W - 8)))
        py = int(clamp(y, t + 8, max(t + 8, b - H - 8)))

        dlg = self._chat_dlg = tk.Toplevel(self.root)
        dlg.withdraw()
        dlg.overrideredirect(True)
        dlg.attributes("-topmost", True)
        dlg.attributes("-alpha", 0.96)
        dlg.geometry(f"{W}x{H}+{px}+{int(py)}")
        shell = RoundedShell(dlg, th, radius=14, inset=3)                 # 14px chrome; hairline lights up on typing
        shell.pack(fill="both", expand=True)
        row = tk.Frame(shell.body, bg=BG)
        row.pack(fill="both", expand=True, padx=(10, 8))
        tk.Label(row, text=">", bg=BG, fg=accent, font=("Consolas", 11, "bold")).pack(side="left")
        var = tk.StringVar(master=dlg)
        tasks = tk.Label(row, text="tasks", bg=BG, fg=MUTED, cursor="hand2", font=("Segoe UI", 9))
        tasks.pack(side="right", padx=(8, 0))
        entry = tk.Entry(row, textvariable=var, bg=BG, fg=c["text_hi"], insertbackground=accent, relief="flat",
                         bd=0, highlightthickness=0, font=("Segoe UI", 10))
        entry.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=3)
        ph = tk.Label(row, text="ask mish...", bg=BG, fg=MUTED, font=("Segoe UI", 10))
        ph.place(in_=entry, x=0, rely=0.5, anchor="w")
        ph.bind("<Button-1>", lambda e: entry.focus_force())

        def close(_e=None):
            try:
                dlg.destroy()
            except tk.TclError:
                pass

        def on_text(*_):
            if var.get():
                ph.place_forget()
                shell.set_line(accent)                                     # hairline lights up while typing
            else:
                ph.place(in_=entry, x=0, rely=0.5, anchor="w")
                shell.set_line(None)

        def send(_e=None):
            txt = var.get().strip()
            close()
            if not txt:
                return
            session = self._summoned_chat

            def complete():
                session["pending"] -= 1

            if session is not None:
                session["pending"] += 1
            try:
                threading.Thread(target=self.mish.handle_user_input, args=(txt,),
                                 kwargs={"on_complete": complete if session is not None else None},
                                 daemon=True).start()
            except RuntimeError:
                if session is not None:
                    complete()
                raise

        def open_tasks(_e=None):
            close()
            self.open_tasks()

        var.trace_add("write", on_text)
        tasks.bind("<Button-1>", open_tasks)
        tasks.bind("<Enter>", lambda e: tasks.configure(fg=accent))
        tasks.bind("<Leave>", lambda e: tasks.configure(fg=MUTED))
        entry.bind("<Return>", send)
        entry.bind("<Escape>", close)
        entry.bind("<FocusOut>", close)
        self.is_listening = True                                           # eyes look down while it is open
        dlg.bind("<Destroy>", lambda e: setattr(self, "is_listening", False) if e.widget is dlg else None)
        dlg.deiconify()
        dlg.update_idletasks()
        entry.focus_force()

    # ------------------------------------------------------------------ Ghost context menu
    def open_context_menu(self, x, y):
        old = getattr(self, "_ctx", None)
        try:
            if old is not None and old.winfo_exists():
                old.destroy()
        except tk.TclError:
            pass
        docked = self.docked()
        items = [
            ("Chat", "Alt+M", self.summon, False),
            ("Scratchpad", "", self.toggle_scratchpad, False),
            ("Pop Out" if docked else "Tuck to Top Notch", "", self.pop_out if docked else self.tuck_to_top, False),
            ("Stats", "", lambda: self.show_speech_bubble(self.mish.stats_text()), False),
            None,
            ("Open Mish Panel", "", self.open_mish_panel, False),
        ]
        if self.settings.get("dev", 0) == 1:
            items.append(("Dev Console", "", self.open_dev_console, False))
        items += [None, ("Exit", "", self.root.destroy, True)]
        self._ctx = GhostMenu(self.root, items, int(x), int(y), accent=self.eye_col,
                              bounds=self._monitor_rect(), theme=self.theme)

    def show_menu(self):
        x, y = self._win_xy()
        self.open_context_menu(x + self.GEAR_RECT[0], y + self.GEAR_RECT[3])

    def _ev_right(self, e):
        if e.widget is not self.root or self.errand:
            return
        point = cursor_pos() or (e.x_root, e.y_root)
        if self._hover(point):
            self.open_context_menu(*point)

    def on_press(self, event):
        x, y = cursor_pos() or (event.x_root, event.y_root)
        if self.errand or self._anim_on or not self._hover((x, y)):
            self._press = None
            return
        wx, wy = self._win_xy()
        self._press = dict(x=x, y=y, wx=wx, wy=wy, gear=self._in_gear(x - wx, y - wy))
        self.moved = False
        self._pulled = False

    def on_release(self, event):
        p = self._press
        if self.errand or not p or self._anim_on:
            self._press = None
            return
        if self.is_held:
            self.on_drag(event)
        self._press = None
        if not self.docked():
            if self.is_held:
                self.is_held = False
                x, y = self._win_xy()
                if y <= self._monitor_rect()[1] + self.DOCK_Y and self._in_dock_band(x):
                    self.tuck_to_top()
                else:
                    self._sync_tk_geometry(x, y, *self.SIZE)
                    self.eyes.set_expression("happy", 1.4)
                    self._invalidate()
            elif not self.moved:
                if p["gear"]:
                    self.show_menu()
                else:
                    self.poke()
        elif not self.moved and not self._pulled:
            if self._mode == "handle":
                self.pop_out()
            else:
                self.collapse_island(dismissed=True)
