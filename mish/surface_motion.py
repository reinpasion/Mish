"""Window movement, animation, and dock transitions."""
from __future__ import annotations

import math
import time

from .config import AUTO_SLEEP_TIMEOUT
from .eyes import speech_duration_ms
from .theme import DynamicSpeechBubble
from .ui_primitives import _SS, _primary_rect, _wrap, ease_out_back, smoothstep
from .win_utils import clamp, cursor_pos, idle_seconds, monitor_rect_for_hwnd, monitor_rect_for_point


class SurfaceMotion:
    """Position and animate the floating mascot, notch, and island."""

    # ------------------------------------------------------------------ placement: window + surface always move together
    def _sync_tk_geometry(self, x: int, y: int, w: int, h: int):
        # The explicit "+" requests an absolute coordinate, including "+-N" left of or above primary.
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.update_idletasks()

    def _place(self, x: float, y: float, alpha: float | None = None):
        if alpha is not None:
            self._alpha = float(clamp(alpha, 0.0, 1.0))
        if self._apply(round(x), round(y)) and not self.errand:
            if self.active_bubble and self.active_bubble.winfo_exists():
                self.active_bubble.update_position()

    def set_alpha(self, val: float):
        self._alpha = float(clamp(val, 0.0, 1.0))
        if self._frame_ready and not self._anim_on:
            self._apply()

    def _base_alpha(self) -> float:
        return 0.35 if self.is_sleeping else self.settings["opacity"]

    def _sleep_wake(self):
        idle_t = self.idle_t = idle_seconds()
        if idle_t >= AUTO_SLEEP_TIMEOUT and not self.is_sleeping and not self.mish.strike_mode:
            self.is_sleeping = True
            if not self.errand:
                self.set_alpha(self._base_alpha())
        elif idle_t < AUTO_SLEEP_TIMEOUT and self.is_sleeping:
            self.is_sleeping = False
            if not self.errand:
                self.set_alpha(self._base_alpha())
            self.mish.react_async("wake")

    def on_drag(self, event):
        p = self._press
        if self.errand or not p or self._anim_on:
            return
        x, y = cursor_pos() or (event.x_root, event.y_root)
        dx, dy = x - p["x"], y - p["y"]
        if not self.moved:
            if math.hypot(dx, dy) < 5:
                return
            self.moved = True
            if not self.docked():
                self._summoned_chat = None
                self.is_held = True
        if not self.docked():
            self._place(p["wx"] + dx, p["wy"] + dy)
        elif dy >= self.PULL_DY and not self._pulled:
            self._pulled = True
            self.pop_out()

    # ------------------------------------------------------------------ geometry / island / timers
    def _target(self, mode: str) -> dict:
        if mode == "float":
            x0, y0, x1, y1 = self.BODY_RECT
            return dict(w=x1 - x0, h=y1 - y0, r=24.0, flat=0.0, y=y0)
        if mode == "handle":
            w, h = self.HANDLE_WIDE if self._notch_wide else self.HANDLE
            return dict(w=w, h=h, r=h / 2, flat=1.0, y=0)
        w, h = (self._isl["w"], self._isl["h"]) if self._isl else (self.ISLAND_W, self.ISLAND_MIN_H)
        return dict(w=w, h=h, r=min(36.0, h / 2), flat=0.0, y=self.ISLAND_Y)

    def _layout_island(self, text: str) -> dict:
        tx = 58                                                       # mini eyes + divider + gap
        lines = _wrap(text, self.ISLAND_FONT_PX, self.ISLAND_W - tx - 20, self.ISLAND_MAX_LINES)
        return dict(text=text, lines=lines, tx=tx, w=self.ISLAND_W,
                    h=max(self.ISLAND_MIN_H, len(lines) * self.LINE_H + 26))

    def show_timer_bubble(self, minutes: int, seconds: int, phase: str = "work"):
        """No bubble any more: the micro-status line / notch reads the countdown from mish state."""

    def clear_timer_bubble(self):
        """Nothing to clear: the status line falls back to 'idle' by itself."""

    # ------------------------------------------------------------------ geometry helpers
    def _win_xy(self) -> tuple[int, int]:
        return self._sf.rect()

    def _dock_xy(self) -> tuple[int, int]:
        l, t, r, _ = self._dock_mon
        return (l + r) // 2 - self.DOCK_CANVAS[0] // 2, t

    def _pill_rect(self, canvas_size, g) -> tuple[int, int, int, int]:
        cw, ch = canvas_size
        w = max(1, min(cw, round(g["w"])))
        x = round((cw - w) / 2)
        y = max(0, min(ch - 1, round(g["y"])))
        h = max(1, min(ch - y, round(g["h"])))
        return x, y, x + w, y + h

    def visible_bounds(self) -> tuple[int, int, int, int]:
        if self.docked():
            x, y = self._dock_xy()
            x0, y0, x1, y1 = self._pill_rect(self.DOCK_CANVAS, self._g)
        elif self._anim_on:
            x, y = self._win_xy()
            x0, y0, x1, y1 = self._pill_rect(self._sf.size, self._g)
        else:
            x, y = self._win_xy()
            x0, y0, x1, y1 = self.BODY_RECT
        return x + x0, y + y0, x + x1, y + y1

    def _monitor_rect(self) -> tuple[int, int, int, int]:
        """Return the physical screen rect for Mish's current or docked monitor."""
        return (self._dock_mon or monitor_rect_for_hwnd(self._sf.hwnd)
                or monitor_rect_for_point(*(cursor_pos() or (0, 0))) or _primary_rect())

    def docked(self) -> bool:
        return self._mode in ("handle", "island")

    # ------------------------------------------------------------------ rendering (Pillow, 4x supersampled)
    def _invalidate(self):
        self._dirty = True
        self._last_cells = None

    def _apply(self, x=None, y=None):
        if not self._frame_ready:
            self._compose()
        if self.docked():
            x, y = self._dock_xy()
        return self._sf.present(x, y, self._alpha)

    def apply_theme(self):
        """Apply settings to the layered renderer, eyes and open panels."""
        self._derive_theme()
        s = self.settings
        self.eyes.configure(color=self.eye_col, mood=s["mood"], shape=self._effective_eye_shape())
        if not self.errand:
            self.set_alpha(self._base_alpha())
        self._invalidate()
        self._retheme_panels()

    # ------------------------------------------------------------------ cancellable morph animation
    def _morph(self, mode: str, seconds: float, done=None, spring: bool = False):
        """Animate the pill inside the fixed dock canvas."""
        source = self._g
        target = self._target(mode)
        self._anim_tok += 1
        self._mode = mode
        self._anim_on = True

        def frame(t):
            e = ease_out_back(t, 0.7) if spring else smoothstep(t)
            self._g = {key: start + (target[key] - start) * e for key, start in source.items()}
            width = self._g["w"]
            if mode == "island" and (width >= self.ISLAND_W * 0.72 or t >= 0.25):
                self._dock_view = "island"
            elif mode == "handle" and width <= self.HANDLE_WIDE[0] * 1.15:
                self._dock_view = "handle"
            self._compose(shell_scale=self.MORPH_SS if t < 1.0 else _SS)
            self._apply()

        def finish():
            self._anim_on = False
            self._invalidate()
            if done:
                done()

        self._animate(seconds, frame, finish, token=self._anim_tok, frame_ms=self.MORPH_FRAME_MS)

    # ------------------------------------------------------------------ top handle
    def tuck_to_top(self):
        if self.docked() or self.errand or self._anim_on:
            return
        sx, sy = self._win_xy()
        self._dock_mon = self._monitor_rect()
        l, top, r, _ = self._dock_mon
        x = (l + r) // 2 - self.SIZE[0] // 2
        self.is_held = self.is_scared = False
        self._press = None
        self.edge_hold_start = 0.0
        if self.active_bubble and self.active_bubble.winfo_exists():
            self.active_bubble._close()
        self.eyes.set_expression("smug", 1.0)
        self._notch_wide = False
        source, target = self._target("float"), self._target("handle")
        self._g = source
        self._tucking = self._anim_on = True
        self._anim_tok += 1

        def frame(t):
            e = smoothstep(t)
            self._g = {key: start + (target[key] - start) * e for key, start in source.items()}
            artwork = "body" if t < 0.55 else "handle"
            self._compose_transition(self.SIZE, self._g, artwork,
                                     shell_scale=self.MORPH_SS if t < 1.0 else _SS,
                                     body_mix=1.0 - smoothstep(e / smoothstep(0.55)))
            self._place(sx + (x - sx) * e, sy + (top - sy) * e)

        self._animate(0.34, frame, self._finish_tuck, token=self._anim_tok, frame_ms=self.MORPH_FRAME_MS)

    def _finish_tuck(self):
        self._anim_tok += 1
        self._tucking = self._anim_on = False
        self._mode = self._dock_view = "handle"
        self._notch_wide = False
        self._g = self._target("handle")
        if self.active_bubble and self.active_bubble.winfo_exists():
            self.active_bubble.destroy()
        self._compose()
        self._apply()
        self._sync_tk_geometry(*self._dock_xy(), *self.DOCK_CANVAS)
        self._invalidate()

    def _interrupt_dock_motion(self):
        """Hand the floating surface to a scripted move such as an errand."""
        if self.docked():
            self.pop_out(immediate=True)
        elif self._anim_on:
            x, y = self._win_xy() if self._tucking else self._float_target
            self._anim_tok += 1
            self._g = self._target("float")
            self._compose()
            self._place(x, y)
            self._sync_tk_geometry(x, y, *self.SIZE)
            self._tucking = self._anim_on = False
            self._dock_mon = self._isl = None
            self._invalidate()

    def summon(self):
        """Open hotkey chat after any docked pop-out has settled."""
        self.root.deiconify()
        self.root.lift()
        if self._tucking:
            self._finish_tuck()
        session = self._summoned_chat
        start_docked = self.docked() and session is None
        if start_docked:
            session = self._summoned_chat = {"opening": 0, "pending": 0, "pop_started": 0}
            self.root.after(150, self._restore_summoned_dock, session)
        if session is not None:
            session["opening"] += 1

        def open_when_settled():
            if self._anim_on:
                self.root.after(12, open_when_settled)
                return
            if session is not None:
                if self._summoned_chat is session and self.docked() and not session["pop_started"]:
                    session["pop_started"] = 1
                    self.pop_out(preserve_chat=True)
                    self.root.after(12, open_when_settled)
                    return
                session["opening"] -= 1
            self.open_chat_dialog()

        if start_docked:
            open_when_settled()
        else:
            self.root.after(40, open_when_settled)

    def _restore_summoned_dock(self, session: dict[str, int]):
        if self._summoned_chat is not session:
            return
        island_visible = self._mode == "island" and self._isl is not None and self._isl_after is not None
        if (session["opening"] or session["pending"] or self.is_listening or self.mish.thinking
                or self.errand or self._anim_on or island_visible):
            self.root.after(150, self._restore_summoned_dock, session)
            return

        bubble = self.active_bubble
        if bubble is not None and bubble.winfo_exists():
            def on_close(event):
                if event.widget is bubble:
                    # A new bubble can destroy this one as it is being constructed.
                    self.root.after(0, self._restore_summoned_dock, session)

            bubble.bind("<Destroy>", on_close, add="+")
            return
        self._summoned_chat = None
        if not self.docked():
            self.tuck_to_top()

    def pop_out(self, immediate: bool = False, *, preserve_chat: bool = False):
        if not immediate and not preserve_chat:            # click or pull out of the dock
            self._summoned_chat = None
        if not self.docked():
            return
        l, t, r, _ = self._monitor_rect()
        source = dict(self._g)
        artwork = self._dock_view
        source_scale = self.MORPH_SS if self._anim_on else _SS
        fixed_dock = artwork == "island" or round(source["w"]) > self.SIZE[0]
        island = self._isl if self._mode == "island" and self._isl_after is not None else None
        expires = self._isl_end
        is_timer = self._bubble_is_timer
        revision = self._speech_revision
        self._cancel_island_timer()
        self._float_target = ((l + r) // 2 - self.SIZE[0] // 2, t + 36)
        self.eyes.set_expression("happy", 1.4)

        def done():
            self._dock_mon = None
            self._isl = None
            self._invalidate()
            if island is None or expires - time.time() <= 0.9:
                return
            transition = self._anim_tok

            def carry_message():
                if (self._mode != "float" or self._anim_tok != transition
                        or self._speech_revision != revision):
                    return
                remaining = int((expires - time.time()) * 1000)
                if remaining > 0:
                    self.show_speech_bubble(island["text"], remaining, timer=is_timer)

            self.root.after(60, carry_message)

        x, target_y = self._float_target
        target = self._target("float")
        self._anim_tok += 1
        self._mode = "float"

        def finish():
            self._g = self._target("float")
            self._compose()
            self._place(x, target_y)
            self._sync_tk_geometry(x, target_y, *self.SIZE)
            self._anim_on = False
            done()

        if immediate:
            finish()
            return

        self._anim_on = True
        if fixed_dock:
            canvas = self.DOCK_CANVAS
            stage_x, stage_y = self._dock_xy()
            target["y"] += target_y - stage_y
            travel = 0
        else:
            canvas = self.SIZE
            stage_x, stage_y = x, t
            travel = target_y - stage_y
            self._compose_transition(canvas, source, artwork, shell_scale=source_scale)
            self._apply(stage_x, stage_y)
            self._sync_tk_geometry(stage_x, stage_y, *canvas)

        def frame(progress):
            e = ease_out_back(progress, 0.7)
            self._g = {key: start + (target[key] - start) * e for key, start in source.items()}
            show_body = progress >= 0.45 or (artwork == "island" and self._g["w"] <= 220)
            self._compose_transition(canvas, self._g, "body" if show_body else artwork,
                                     shell_scale=self.MORPH_SS if progress < 1.0 else _SS,
                                     body_mix=smoothstep((progress - 0.45) / 0.55))
            self._place(stage_x, stage_y + travel * e)

        self._animate(0.42, frame, finish, token=self._anim_tok, frame_ms=self.MORPH_FRAME_MS)

    # ------------------------------------------------------------------ Dynamic Island
    def _cancel_island_timer(self):
        if self._isl_after is not None:
            try:
                self.root.after_cancel(self._isl_after)
            except Exception:
                pass
            self._isl_after = None

    def show_speech_bubble(self, text: str, duration: int | None = None, timer: bool = False):
        if timer and (self.docked() or self._tucking) and time.time() < self._timer_mute_until:
            return
        self._speech_revision += 1
        if self._tucking:
            self._finish_tuck()
        self._bubble_is_timer = timer
        dur = duration or speech_duration_ms(text)
        if not self.docked():
            if self.active_bubble and self.active_bubble.winfo_exists():
                self.active_bubble.destroy()
            self.active_bubble = DynamicSpeechBubble(self, text, dur, accent=self.eye_col, theme=self.theme)
            return
        new = self._layout_island(text)
        same_box = self._mode == "island" and not self._anim_on and self._isl \
            and (self._isl["w"], self._isl["h"]) == (new["w"], new["h"])
        self._isl, self._isl_end = new, time.time() + dur / 1000.0
        self._cancel_island_timer()
        self._isl_after = self.root.after(dur, self.collapse_island)
        if same_box:
            self._invalidate()                                       # same size: just swap the text
        else:
            self._morph("island", 0.42, spring=True)

    def collapse_island(self, dismissed: bool = False):
        if self._mode != "island":
            return
        self._cancel_island_timer()
        if dismissed and self._bubble_is_timer:
            self._timer_mute_until = time.time() + 300

        def done():
            self._isl = None

        self._morph("handle", 0.36, done=done)

    # ------------------------------------------------------------------ physics: never panic near / at the top edge
    def update_physics(self):
        now = time.time()
        dt = max(now - self.last_move_t, 0.001)
        cur_x, cur_y = self._win_xy()
        if self.mish.strike_mode and now > self.strike_until:
            self.mish.strike_mode = False
            self.mish.react_async("strike_end")
        l, t, r, b = self._monitor_rect()
        top_zone = self.docked() or self._anim_on or (self.is_held and cur_y <= t + self.DOCK_ZONE_Y and self._in_dock_band(cur_x))

        if self.errand or self.docked() or self._anim_on:            # scripted / docked movement is not "shaking"
            self.vel_x = self.vel_y = self.shake_energy = 0.0
            self.last_pos_x, self.last_pos_y, self.last_move_t = cur_x, cur_y, now
            self.is_scared, self.edge_hold_start = False, 0.0
            self._sleep_wake()
            return
        vx, vy = (cur_x - self.last_pos_x) / dt, (cur_y - self.last_pos_y) / dt
        self.vel_x += (vx - self.vel_x) * 0.25
        self.vel_y += (vy - self.vel_y) * 0.25
        if math.hypot(vx - self.vel_x, vy - self.vel_y) > 2500:
            self.shake_energy += 1.0
            if self.shake_energy > 4.0 and not self.is_dizzy and not self.mish.strike_mode:
                self.trigger_dizzy_state()
        else:
            self.shake_energy = max(0.0, self.shake_energy - 0.1)
        self.last_pos_x, self.last_pos_y, self.last_move_t = cur_x, cur_y, now
        self._sleep_wake()

        off_edge = cur_x < l - 20 or cur_x > r - 180 or cur_y < t - 20 or cur_y > b - 90
        if top_zone:
            off_edge = False                                         # docking at the top is not falling off the screen
        if off_edge and not self.mish.strike_mode:
            self.is_scared = True
            if self.edge_hold_start == 0.0:
                self.edge_hold_start = now
                self.mish.react_async("scared")
            elif now - self.edge_hold_start > 6.0:
                self.trigger_strike_mode()
        else:
            self.is_scared = False
            self.edge_hold_start = 0.0
