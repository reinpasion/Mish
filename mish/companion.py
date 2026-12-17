"""Companion state, mood, timers, and background worker lifecycle."""
from __future__ import annotations

import psutil
import queue
import random
import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime
from plyer import notification

from .canned import CannedReplies
from .commands import CommandRouting
from .config import (
    AMBIENT_MIN_GAP,
    ANNOYANCE_START,
    ANNOY_DONE_REWARD,
    ANNOY_NAG_STEP,
    BRAIN_CTX,
    BRAIN_CTX_LITE,
    DATA_DIR,
    DEV_AMBIENT_MIN_GAP,
    DEV_REACTION_COOLDOWN,
    DEV_SLACK_BUMP_GAP,
    DEV_SLACK_STREAK_S,
    DEV_WINDOW_SWITCH_CHANCE,
    EVENT_HINTS,
    FOCUS_DEFAULT_MIN,
    HEAVY_CPU,
    HEAVY_ENTER_S,
    HEAVY_EXIT_S,
    HEAVY_RAM_PCT,
    HW_POLL_S,
    IDLE_PAUSE,
    MOOD_FED_UP_AT,
    MOOD_IRRITATED_AT,
    PESTER_MAX,
    PESTER_MIN,
    PROFILES,
    REACTION_COOLDOWN,
    SCHEDULER_TICK,
    SLACK_BUMP_GAP,
    STRIKE_EVENTS,
    WINDOW_SWITCH_CHANCE,
)
from .llm import Brain, CompanionInference
from .local_io import log
from .settings import Settings
from .store import Store, task_due
from .win_utils import (
    clamp,
    classify_detail,
    fmt_due,
    fmt_dur,
    friendly_app_name,
    get_active_window_info,
    idle_seconds,
)

try:
    import winsound
except ImportError:
    winsound = None


_PRODUCTIVE_DETAILS = frozenset({"code", "work"})


class Mish(CannedReplies, CommandRouting, CompanionInference):
    # ---- setup ------------------------------------------------------------------
    def __init__(self, ui_queue: queue.Queue):
        self.ui = ui_queue
        self._chat_reply = threading.local()
        self.store = Store(DATA_DIR / "memory.json")
        self.settings = Settings(DATA_DIR / "settings.json")
        self.stop_event = threading.Event()
        context_window = BRAIN_CTX_LITE if self.settings["brain_context"] == "lite" else BRAIN_CTX
        self.brain = Brain(self.settings["brain_mode"], stop_event=self.stop_event, context_window=context_window)
        self._hub_ready = threading.Condition()
        self._hub = None
        self._hub_building = False
        self._hub_starting = False
        self.canned = self._load_canned()
        self.llm_lock = threading.Lock()
        self._inference = threading.Condition(self.llm_lock)
        self._inferring = False
        self._shutdown_done = threading.Event()
        self.recent = deque(maxlen=5)
        self._recent_lock = threading.Lock()
        self._canned_recent: deque[str] = deque(maxlen=80)   # long-margin dedup for canned/generated lines
        self._canned_lock = threading.Lock()                  # guards selection + append, never held while rendering
        self._slot_warned: set = set()                        # unresolved [slot] names already logged
        self.focus_until = 0.0
        self.focus_paused_rem = 0.0          # remaining seconds when paused
        self.focus_phase = "off"             # off | work | break
        self.focus_duration_min = FOCUS_DEFAULT_MIN   # length of the last started focus block
        self.pomo_cycle = None               # (work_min, break_min) when running a Pomodoro loop
        self.pomo_sessions = 0
        self._nudges_paused = False
        self.strike_mode = False
        self.heavy_mode = False
        self._ram_sample: tuple[float, float] | None = None
        self._heavy_since = self._clear_since = None
        self._last_pressure_nag = 0.0
        self._task_reference: tuple[float, int] | None = None
        self._task_ack_choices: tuple[float, dict[int, int]] | None = None
        self._last_ambient_say = 0.0
        self._errand_busy = False                   # an !open errand is running
        self._errand_t = 0.0
        self._busy = 0                              # any work he is doing (used for the CPU check)
        self._busy_visible = 0                      # ...of which the user should see as "thinking" eyes
        self._busy_lock = threading.Lock()
        self._mood_lock = threading.RLock()
        self._timer_changed = threading.Condition(self._mood_lock)
        self._pinned_profile = self.settings["profile"]
        self.profile_auto = bool(self.settings["profile_auto"])
        self.active_profile = "neutral" if self.profile_auto else self._pinned_profile
        self._annoyance = ANNOYANCE_START
        self.current_cat = "neutral"               # raw detail; remains game/media/social even in chill
        self.cat_streak_s = 0.0
        self._last_annoyance_decay = time.time()
        self._last_slack_bump = 0.0
        self.store.on_complete = lambda _t: self._bump_annoyance(-ANNOY_DONE_REWARD)
        self.dev_mode: bool = bool(self.settings.get("dev", 0))
        self._dev_fast_timers: bool = self.dev_mode
        self._last_prompt: str = "(none yet)"
        self._last_gen_ms: int = 0
        self._live_friendly: str = "(none yet)"     # last window name seen by watcher_loop
        self._scratchpad_lock = threading.Lock()
        self._scratchpad: str = ""
        self._scrub_history()

    def get_scratchpad(self) -> str:
        with self._scratchpad_lock:
            return self._scratchpad

    def set_scratchpad(self, text: str):
        with self._scratchpad_lock:
            self._scratchpad = text

    def append_scratchpad(self, text: str) -> str:
        line = text.strip()
        if not line:
            return self.get_scratchpad()
        with self._scratchpad_lock:
            self._scratchpad = f"{self._scratchpad}\n{line}" if self._scratchpad else line
            updated = self._scratchpad
        self.ui.put(("scratchpad_sync",))
        return updated

    @property
    def hub(self):
        """Construct one hub on demand, releasing the condition during setup."""
        with self._hub_ready:
            self._hub_ready.wait_for(lambda: not self._hub_building)
            if self.stop_event.is_set():
                raise RuntimeError("Mish is shutting down")
            if self._hub is not None:
                return self._hub
            self._hub_building = True
        try:
            from .integrations import AutomationHub

            hub = AutomationHub(self.store, self.ui)
            with self._hub_ready:
                self._hub = hub
            return hub
        finally:
            with self._hub_ready:
                self._hub_building = False
                self._hub_ready.notify_all()

    @property
    def annoyance(self) -> int:
        with self._mood_lock:
            return self._annoyance

    @annoyance.setter
    def annoyance(self, value: int):
        self._set_annoyance(value)

    def _mood_tier(self) -> str:
        a = self.annoyance
        if a >= MOOD_FED_UP_AT:
            return "fed_up"
        return "irritated" if a >= MOOD_IRRITATED_AT else "chill"

    def _bump_annoyance(self, delta: int) -> int:
        with self._mood_lock:
            return self._set_annoyance(self._annoyance + delta)

    def _profile_mutes(self, event: str) -> bool:
        with self._mood_lock:
            return event in PROFILES[self.active_profile]["muted"]

    def _activate_profile_locked(self, profile: str):
        self.active_profile = profile
        self._annoyance = min(self._annoyance, PROFILES[profile]["annoy_cap"])

    def _pick_profile_locked(self, now: datetime, task_flags=None) -> str | None:
        if self.in_focus():
            return "work"
        if not self.profile_auto:
            return self._pinned_profile
        if self.current_cat == "game":
            return "chill"
        working = self.current_cat in _PRODUCTIVE_DETAILS and self.cat_streak_s >= 180
        late = now.hour >= 23 or now.hour < 5
        if not (working or late):
            return "neutral"
        if task_flags is None:
            return None
        has_tasks, due_soon = task_flags
        if working and has_tasks:
            return "work"
        return "chill" if late and not due_soon else "neutral"

    def _refresh_profile(self, now: datetime | None = None):
        now = now or datetime.now()
        with self._mood_lock:
            selection = self._pick_profile_locked(now)
            if selection is not None:
                self._activate_profile_locked(selection)
                return

        tasks = self.store.pending()
        cutoff = now.timestamp() + 6 * 3600
        due_soon = False
        for task in tasks:
            due = task.get("due")
            if due:
                try:
                    if datetime.fromisoformat(due).timestamp() <= cutoff:
                        due_soon = True
                        break
                except (TypeError, ValueError, OverflowError, OSError):
                    continue
        with self._mood_lock:
            # The focus timer, a manual pin, or the observed app can change during the task lookup.
            selection = self._pick_profile_locked(now, (bool(tasks), due_soon))
            self._activate_profile_locked(selection)

    @property
    def nudges_paused(self) -> bool:
        with self._mood_lock:
            return self._nudges_paused

    def toggle_nudges(self) -> bool:
        with self._mood_lock:
            self._nudges_paused = not self._nudges_paused
            return self._nudges_paused

    def remind_now(self):
        tasks = self.store.pending()
        if not tasks:
            self.say("No pending tasks right now.")
            return
        task = tasks[0]
        deadline = task_due(task)
        due = fmt_due(deadline.isoformat()) if deadline else "soon"
        line = self._canned("nag", task=task["text"], due=due)
        if task["text"].casefold() not in line.casefold():
            line = f"{line}\nPending task: {task['text']}.".lstrip()
        with self._mood_lock:
            self._task_reference = (time.monotonic(), task["id"])
            self.say(line, expr="squint")

    def focus_punish_say(self, window_title: str):
        if not self.strike_mode:
            self.say(self._canned("focus_punish", app=friendly_app_name(window_title, "")),
                     expr="angry")

    # ---- mood updates (called from the watcher thread) ----
    def _track_streak(self, detail: str, dt: float, friendly: str):
        with self._mood_lock:
            continuous_work = detail in _PRODUCTIVE_DETAILS and self.current_cat in _PRODUCTIVE_DETAILS
            self.cat_streak_s = self.cat_streak_s + dt if detail == self.current_cat or continuous_work else 0.0
            self.current_cat, self._live_friendly = detail, friendly

    def _mood_decay(self, now: float, cat: str, detail: str):
        """Decay once per calm minute, with faster recovery during sustained productive work."""
        with self._mood_lock:
            elapsed = now - self._last_annoyance_decay
            if elapsed < 60:
                return
            periods = int(elapsed // 60)
            self._last_annoyance_decay += periods * 60
            if cat == "slack":
                return
            working = detail in _PRODUCTIVE_DETAILS and self.current_cat in _PRODUCTIVE_DETAILS and self.cat_streak_s >= 60
            per = PROFILES[self.active_profile]["work_decay"] if working else 1
            self._bump_annoyance(-per * periods)

    def _slack_streak_need(self) -> float:
        with self._mood_lock:
            grace = PROFILES[self.active_profile]["slack_grace_s"]
            if self._dev_fast_timers:
                grace *= DEV_SLACK_STREAK_S / PROFILES["neutral"]["slack_grace_s"]
            return grace

    def _reaction_cooldown(self) -> float:
        with self._mood_lock:
            return DEV_REACTION_COOLDOWN if self._dev_fast_timers else REACTION_COOLDOWN

    def _ambient_min_gap(self) -> float:
        with self._mood_lock:
            return DEV_AMBIENT_MIN_GAP if self._dev_fast_timers else AMBIENT_MIN_GAP

    def _switch_chance(self) -> float:
        with self._mood_lock:
            return DEV_WINDOW_SWITCH_CHANCE if self._dev_fast_timers else WINDOW_SWITCH_CHANCE

    def _slack_bump(self, now: float) -> bool:
        with self._mood_lock:
            profile = PROFILES[self.active_profile]
            if profile["categories"].get(self.current_cat) != "slack":
                return False
            gap = DEV_SLACK_BUMP_GAP if self._dev_fast_timers else SLACK_BUMP_GAP
            if self.cat_streak_s < self._slack_streak_need() or now - self._last_slack_bump < gap:
                return False
            self._last_slack_bump = now
            self._bump_annoyance(profile["slack_step"])
            return True

    def _set_annoyance(self, n) -> int:
        with self._mood_lock:
            self._annoyance = int(clamp(int(n), 0, PROFILES[self.active_profile]["annoy_cap"]))
            return self._annoyance

    # ---- busy tracking + speech ---------------------------------------------------
    @contextmanager
    def busy(self, visible: bool = True):
        with self._busy_lock:
            self._busy += 1
            self._busy_visible += visible
        try:
            yield
        finally:
            with self._busy_lock:
                self._busy -= 1
                self._busy_visible -= visible

    @property
    def thinking(self) -> bool:
        return self._busy > 0

    @property
    def thinking_visible(self) -> bool:
        return self._busy_visible > 0

    @staticmethod
    def _speech_text(text: str) -> str:
        text = re.sub(r"[ \t]+", " ", text or "")
        return re.sub(r"\s*\n\s*", "\n", text).strip()

    def say(self, text: str, toast: bool = False, expr: str | None = None):
        text = self._speech_text(text)
        if not text:
            return
        self.ui.put(("say", text, expr))
        if toast:
            try:
                notification.notify(title="Mish", message=text[:250], app_name="Mish", timeout=8)
            except Exception:
                pass

    def react_async(self, event: str, window: str = "", extra: str = "",
                    bypass_cooldown: bool = False):
        """Run reactions off the UI thread and emit UI updates through the queue."""
        if self._paused_nudge(event, bypass_cooldown) or self._profile_mutes(event):
            return

        def work():
            if self.stop_event.is_set() or (self.strike_mode and event not in STRIKE_EVENTS):
                return
            if event == "reminder":
                self.remind_now()
                return
            line = self._ambient_line(event, window, extra, bypass_cooldown)
            text = self._speech_text(line)
            expr = EVENT_HINTS.get(event)
            if text:
                with self._mood_lock:
                    if not self._paused_nudge(event, bypass_cooldown) and not self._profile_mutes(event):
                        self.ui.put_nowait(("say", text, expr))
        threading.Thread(target=work, daemon=True).start()

    # ---- focus, tasks, stats ----------------------------------------------------------
    def _timer_snapshot(self) -> tuple[str, float, float]:
        with self._mood_lock:
            return self.focus_phase, self.focus_paused_rem, max(0.0, self.focus_until - time.time())

    def in_focus(self) -> bool:
        with self._mood_lock:
            return self.focus_phase == "work" and self.focus_paused_rem <= 0 and time.time() < self.focus_until

    def in_break(self) -> bool:
        with self._mood_lock:
            return self.focus_phase == "break" and self.focus_paused_rem <= 0 and time.time() < self.focus_until

    def _play_chime(self, ascending: bool = True):
        if winsound is None:
            return
        def beep():
            try:
                freqs = (587, 880) if ascending else (784, 523)
                for f in freqs:
                    winsound.Beep(f, 110)
            except Exception:
                pass
        threading.Thread(target=beep, daemon=True).start()

    def start_focus(self, minutes: int = FOCUS_DEFAULT_MIN, break_min: int | None = None) -> str:
        minutes = max(1, min(240, int(minutes)))
        cycle = (minutes, max(1, min(60, int(break_min)))) if break_min else None
        with self._mood_lock:
            self.focus_duration_min = minutes
            self.focus_phase = "work"
            self.focus_paused_rem = 0.0
            self.focus_until = time.time() + minutes * 60
            self.pomo_cycle = cycle
            self._activate_profile_locked("work")
            self.ui.put(("timer", minutes, 0, "work"))
            self._timer_changed.notify()
        if cycle:
            return f"Pomodoro ON: {minutes}m focus / {cycle[1]}m break."
        return f"Focus mode ON ({minutes}m)."

    def pause_focus(self) -> str:
        with self._mood_lock:
            if self.focus_phase == "off" or self.focus_paused_rem > 0:
                return "No active timer to pause."
            rem = max(1.0, self.focus_until - time.time())
            self.focus_paused_rem = rem
            self.focus_until = 0.0
            self.ui.put(("timer_clear",))
            self._timer_changed.notify()
        self._refresh_profile()
        return f"Timer paused ({fmt_dur(rem)} left). Say: resume focus"

    def resume_focus(self) -> str:
        with self._mood_lock:
            if self.focus_paused_rem <= 0:
                return "No paused timer."
            rem, phase = self.focus_paused_rem, self.focus_phase
            self.focus_paused_rem = 0.0
            self.focus_until = time.time() + rem
            if phase == "work":
                self._activate_profile_locked("work")
            self.ui.put(("timer", int(rem // 60), int(rem % 60), phase))
            self._timer_changed.notify()
        return f"Resumed {phase} ({fmt_dur(rem)} left)."

    def stop_focus(self) -> str:
        with self._mood_lock:
            was = self.focus_phase != "off" or self.focus_paused_rem > 0
            self.focus_until = 0.0
            self.focus_paused_rem = 0.0
            self.focus_phase = "off"
            self.pomo_cycle = None
            self.ui.put(("timer_clear",))
            self._timer_changed.notify()
        self._refresh_profile()
        return "Focus off." if was else "Focus wasn't on."

    def _tick_timer(self, now: float):
        with self._mood_lock:
            if (self.stop_event.is_set() or self.focus_phase not in ("work", "break")
                    or self.focus_paused_rem > 0 or self.focus_until > now):
                return
            finished, cycle = self.focus_phase, self.pomo_cycle
            self.ui.put(("timer_clear",))
            if finished == "work":
                self.pomo_sessions += 1
                sessions = self.pomo_sessions
            if cycle is None:
                self.focus_phase, self.focus_until = "off", 0.0
            elif finished == "work":
                self.focus_phase, self.focus_until = "break", now + cycle[1] * 60
            else:
                self.focus_phase, self.focus_until = "work", now + cycle[0] * 60
                self._activate_profile_locked("work")
        if finished == "work" or cycle is None:
            self._refresh_profile()
        self._play_chime(ascending=finished == "work")
        if finished == "work":
            if cycle:
                self.say(f"Focus block #{sessions} done! Take a {cycle[1]}m break.", toast=True, expr="happy")
            else:
                self.say(self._canned("focus_end") or "Focus session complete.", expr="happy")
        elif cycle:
            self.say(f"Break's over! Back to work for {cycle[0]}m.", toast=True, expr="focus")

    _TASK_ACK_TTL = 300

    _TASK_ACK = re.compile(
        r"^(?:(?:yes|yeah|okay|ok|sure|hey mish)[,\s]+)?"
        r"(?:(?:i(?:'ve| have)? (?:(?:just|already) )?)?"
        r"(?:started|began|got started)(?: (?:to work on|working on|on))?\b"
        r"|(?:i(?:'m| am|'ve been| have been) (?:(?:already|currently|now|actively) )?)?"
        r"(?:working on|handling|taking care of|getting started on|starting(?: on)?|doing)\b"
        r"|i(?:'ll| will) (?:handle|take care of)\b"
        r"|i(?:'m| am) (?:already )?on (?=it\b|this\b|that\b)"
        r"|(?:i(?:'ve| have) )?got (?=it\b|this\b|that\b))"
        r"\s*(.*)$"
    )

    _TASK_ACK_PRONOUNS = frozenset({"", "it", "this", "that", "that one", "this one",
                                   "the task", "that task", "this task", "my task"})

    # ---- automatic brain unloading --------------------------------------------------------
    def heavy_apps(self) -> set:
        return {name.lower() for name in self.settings["heavy"] if name}

    def sample_hw(self):
        """Return RAM and CPU use percentages and the running heavy apps."""
        ram = psutil.virtual_memory().percent
        self._ram_sample = (ram, time.monotonic())
        cpu = psutil.cpu_percent(interval=None)
        wanted, running = self.heavy_apps(), set()
        if wanted:
            for process in psutil.process_iter(["name"]):
                name = (process.info.get("name") or "").lower()
                if name in wanted:
                    running.add(name)
        return ram, cpu, running

    def cached_ram_percent(self) -> float | None:
        """Return the latest RAM reading while the hardware poll is current."""
        sample = self._ram_sample
        if sample is None or time.monotonic() - sample[1] > 2 * HW_POLL_S:
            return None
        return sample[0]

    def hw_tick(self, now: float, sample=None):
        ram, cpu, running = sample if sample is not None else self.sample_hw()
        ram_limit = HEAVY_RAM_PCT - 5 if self.heavy_mode else HEAVY_RAM_PCT
        cpu_limit = HEAVY_CPU - 30 if self.heavy_mode else HEAVY_CPU
        pressure = ram >= ram_limit or (cpu >= cpu_limit and not self.thinking) or bool(running)
        was_heavy = self.heavy_mode
        if pressure:
            self._clear_since = None
            if self._heavy_since is None:
                self._heavy_since = now
            if now - self._heavy_since >= HEAVY_ENTER_S:
                self.heavy_mode = True
        else:
            self._heavy_since = None
            if self._clear_since is None:
                self._clear_since = now
            if now - self._clear_since >= HEAVY_EXIT_S:
                self.heavy_mode = False
        self.brain.auto_manage(self.heavy_mode, idle_seconds())
        if was_heavy and not self.heavy_mode and self.brain.want == "auto" and not self.brain.available:
            self.say(self._canned("heavy_end") or "Hardware load cleared. Brain will load on the next request.",
                     expr=EVENT_HINTS["heavy_end"])

    def _profile_category(self, detail: str) -> str:
        with self._mood_lock:
            return PROFILES[self.active_profile]["categories"].get(detail, "neutral")

    def shutdown(self):
        """Stop admission, drain memory writes, and unload GGUF weights."""
        with self._inference:
            start_shutdown = not self.stop_event.is_set()
            self.stop_event.set()
            self._inference.notify_all()
        if not start_shutdown:
            self._shutdown_done.wait()
            return
        try:
            with self._timer_changed:
                self._timer_changed.notify()
            with self._inference:
                self._inference.wait_for(lambda: not self._inferring)
            with self._hub_ready:
                self._hub_ready.wait_for(lambda: not (self._hub_building or self._hub_starting))
                hub = self._hub
            try:
                if hub is not None:
                    hub.shutdown()
            except Exception as error:
                log("shutdown hub error:", repr(error))
            try:
                self.store.close()
            except OSError as error:
                log("shutdown memory flush error:", repr(error))
            self.settings.save()
            try:
                self.brain.set_want("off")
            except Exception as error:
                log("shutdown brain unload error:", repr(error))
        finally:
            self._shutdown_done.set()

    def _run_reply_work(self, work):
        """A tracked chat already runs on a worker, so include deferred replies in its lifetime."""
        if getattr(self._chat_reply, "tracked", False):
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    def handle_user_input(self, text: str, *, on_complete=None):
        """Run chat on a worker and queue its optional completion callback for the UI."""
        self._chat_reply.tracked = on_complete is not None
        try:
            with self.busy():                                # thinking eyes while he works
                try:
                    self._route_input(text)
                except Exception as e:
                    log("handle_user_input error:", repr(e))
                    self.say("My brain hiccuped on that one. Try saying it differently?", expr="sad")
        finally:
            self._chat_reply.tracked = False
            if on_complete is not None:
                self.ui.put(("chat_done", on_complete))

    # ---- background loops ----------------------------------------------------------------------
    def startup_briefing(self):
        if self.stop_event.wait(1):
            return
        with self._hub_ready:
            if self.stop_event.is_set() or self._hub_starting:
                return
            self._hub_starting = True
        hub_online = False
        try:
            hub = self.hub
            if not self.stop_event.is_set():
                hub.start()
                hub_online = True
        except Exception as error:
            if not self.stop_event.is_set():
                log("startup hub error:", repr(error))
        finally:
            with self._hub_ready:
                self._hub_starting = False
                self._hub_ready.notify_all()
        with self._inference_slot(wait=True) as acquired:
            if not acquired:
                return
            if self.brain.want == "on":
                with self.busy():
                    self.brain.load()
        if hub_online:
            self.say("Automation hub online. Deadlines & alerts active.", expr="happy")

    def hardware_loop(self):
        while not self.stop_event.wait(HW_POLL_S):
            try:
                self.hw_tick(time.time())
            except Exception as e:
                log("hardware_loop error:", repr(e))

    def pester_loop(self):
        while not self.stop_event.wait(random.randint(PESTER_MIN * 60, PESTER_MAX * 60)):
            try:
                if (not self._profile_mutes("pester") and idle_seconds() < IDLE_PAUSE
                        and not self.in_focus() and not self.strike_mode):
                    self.react_async("pester")
            except Exception as e:
                log("pester_loop error:", repr(e))

    def timer_loop(self):
        while True:
            try:
                with self._timer_changed:
                    self._timer_changed.wait_for(
                        lambda: self.stop_event.is_set() or (
                            self.focus_phase in ("work", "break") and self.focus_paused_rem <= 0
                        )
                    )
                    if self.stop_event.is_set():
                        return
                    now = time.time()
                    remaining = self.focus_until - now
                    if remaining > 0:
                        # Recheck the wall clock at least once a second while a timer is running.
                        self._timer_changed.wait(min(remaining, 1.0))
                        continue
                self._tick_timer(now)
            except Exception as e:
                log("timer_loop error:", repr(e))
                if self.stop_event.wait(1.0):
                    return

    def scheduler_loop(self):
        last_poll = None
        while not self.stop_event.is_set():
            try:
                now = time.time()
                idle = idle_seconds()
                reset = last_poll is None
                if last_poll is not None:
                    last_time, last_idle = last_poll
                    elapsed = now - last_time
                    reset = (not 0 <= elapsed <= 2 * SCHEDULER_TICK or last_idle >= IDLE_PAUSE
                             or (idle < elapsed and last_idle + elapsed - idle >= IDLE_PAUSE))
                paused = self.nudges_paused
                last_poll = None if paused else (now, idle)
                for rem in self.store.pop_due_reminders(now):
                    self._play_chime(True)
                    self.say(f"Reminder: {rem['text']}", toast=True, expr="surprised")
                self.store.run_daily_decay()
                if not paused and idle < IDLE_PAUSE:
                    ready = self.store.due_for_nag(now, reset=reset)
                    for task, overdue in ready:
                        if self._profile_mutes("nag"):
                            break
                        if overdue:
                            line = self._ambient_line("nag", extra=task["text"])
                            if task["text"].casefold() not in line.casefold():
                                line = f"{line}\nTask due: {task['text']}".lstrip()
                        else:
                            due = task_due(task)
                            line = f"Upcoming deadline: {task['text']} — due {fmt_due(due.isoformat())}."
                        with self._mood_lock, self.store.lock:
                            if self._nudges_paused or self._profile_mutes("nag"):
                                break
                            if not self.store.mark_nagged(task, overdue, now):
                                continue
                            if overdue:
                                self._bump_annoyance(ANNOY_NAG_STEP)
                            self._task_reference = (time.monotonic(), task["id"])
                            self.say(line, expr="squint")
                        break  # Let one reminder display at a time.
                self._nag_memory_pressure()
            except Exception as e:
                log("scheduler_loop error:", repr(e))
            if self.stop_event.wait(SCHEDULER_TICK):
                break

    def _nag_memory_pressure(self):
        """With his brain unloaded he can still complain (canned lines) when RAM is nearly full."""
        now = time.time()
        if self.brain.available or now - self._last_pressure_nag <= 180:
            return
        ram = self.cached_ram_percent()
        if ram is not None and ram >= HEAVY_RAM_PCT:
            self._last_pressure_nag = now
            self.say(self._canned("heavy_load"), expr="angry")

    def watcher_loop(self):
        last_title, last_react, last_flush, last_tick = "", 0.0, time.time(), time.time()
        while not self.stop_event.wait(1.5):
            try:
                now = time.time()
                dt = clamp(now - last_tick, 0.0, 5.0)
                last_tick = now
                focus = self.in_focus()
                local_now = datetime.fromtimestamp(now)
                if idle_seconds() >= IDLE_PAUSE and not focus:
                    self._track_streak("neutral", 0.0, "(idle)")
                    self._refresh_profile(local_now)
                    self._mood_decay(now, "neutral", "neutral")
                    last_title = ""
                    continue
                title, app = get_active_window_info()
                with self._mood_lock:
                    dev_mode = self.dev_mode
                if dev_mode and title == "Mish Dev Console":
                    continue
                if not (title or app):
                    self._track_streak("neutral", 0.0, "(empty title/app)")
                    self._refresh_profile(local_now)
                    last_title = ""
                    continue
                detail = classify_detail(title, app)
                friendly = friendly_app_name(title, app) or title or app or "(unnamed)"
                self._track_streak(detail, dt, friendly)
                self._refresh_profile(local_now)
                cat = self._profile_category(detail)
                focus = self.in_focus()
                self.store.record_usage(app or title[:30], cat, 1.5)
                self._mood_decay(now, cat, detail)

                if focus and cat == "slack":
                    if now - last_react >= min(15, self._reaction_cooldown()):
                        last_react = now
                        self.ui.put(("focus_punish", title))
                        self._slack_bump(now)
                elif title != last_title:
                    last_title = title
                    event = ("gaming" if detail == "game" else "slacking") if cat == "slack" else "switch"
                    if (not self._profile_mutes(event) and now - last_react >= self._reaction_cooldown()
                            and random.random() < self._switch_chance()):
                        last_react = now
                        self.react_async(event, friendly)
                if cat == "slack" and not focus and self._slack_bump(now):
                    if now - last_react >= self._reaction_cooldown():   # a long streak earns a callout, {mins} is live
                        last_react = now
                        self.react_async("gaming" if detail == "game" else "slacking", friendly)
                if now - last_flush > 60:
                    last_flush = now
                    if self.store._dirty:
                        self.store.save()
            except Exception as e:
                log("watcher_loop error:", repr(e))
