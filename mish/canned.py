"""Canned templates, grammar slots, and ambient reaction selection."""
from __future__ import annotations

import json
import random
import re
import time

from .config import AMBIENT_EVENTS, DATA_DIR, PROFILE_CANNED_DEFAULTS, STRIKE_EVENTS
from .local_io import log
from .win_utils import bundle_dir, fmt_due, is_fullscreen_foreground


class CannedReplies:
    """Canned templates, grammar slots, and ambient reaction selection."""

    def _load_canned(self) -> dict:
        """Load the canned reaction and fallback templates."""
        for p in (DATA_DIR / "canned_lines.json", bundle_dir() / "canned_lines.json"):
            if p.exists():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    log(f"canned lines loaded: {sum(len(v) for v in data.values())}")
                    return {**PROFILE_CANNED_DEFAULTS, **data}
                except Exception as e:
                    log("canned lines failed to load:", repr(e))
        return dict(PROFILE_CANNED_DEFAULTS)

    _PLACEHOLDER_RE = re.compile(r"\{(app|task|due|mins|tier)\}")

    # ---- phrase / grammar expander (v0.5.32) ----
    _SLOT_RE = re.compile(r"\[([a-zA-Z0-9_]+)\]")

    _SLOT_MAX_DEPTH = 6                  # nesting levels of [slot] inside [slot]

    _CANNED_TRIES = 20                   # rejection-sampling draws per call

    def _warn_slot(self, name: str, why: str):
        if name not in self._slot_warned:
            self._slot_warned.add(name)
            log(f"canned: slot [{name}] {why}; left as typed")

    def _slot_lines(self, name: str, tier: str) -> list:
        """Options for [name]: the tier variant first (irritated / fed_up only), then the plain slot.
        Empty-string options are kept on purpose, so a slot can be optional filler."""
        keys = [f"{name}__{tier}"] if tier in ("irritated", "fed_up") else []
        keys.append(name)
        for key in keys:
            opts = self.canned.get(key)
            if isinstance(opts, str):
                opts = [opts]
            if isinstance(opts, list):
                opts = [o for o in opts if isinstance(o, str)]
                if opts:
                    return opts
        return []

    def _expand_slots(self, text: str, tier: str, depth: int = 0, seen: frozenset = frozenset()) -> str:
        """Recursively replace [slot] tags. Missing/empty slots, cycles (name already on the active path)
        and anything deeper than _SLOT_MAX_DEPTH are left as typed. Never raises."""
        if depth >= self._SLOT_MAX_DEPTH or "[" not in text:
            return text

        def repl(m):
            name = m.group(1)
            if name in seen:
                self._warn_slot(name, "is circular")
                return m.group(0)
            options = self._slot_lines(name, tier)
            if not options:
                self._warn_slot(name, "is missing or empty")
                return m.group(0)
            return self._expand_slots(random.choice(options), tier, depth + 1, seen | {name})
        return self._SLOT_RE.sub(repl, text)

    def _canned_vars(self, extra: dict | None = None) -> dict:
        """Safe template values for {app}, {task}, {due}, {mins}, and {tier}."""
        with self._mood_lock:
            vars_out = {
                "app": self._live_friendly if self._live_friendly != "(none yet)" else "that app",
                "task": "your task",
                "due": "soon",
                "mins": str(max(1, int(round(self.cat_streak_s / 60.0)))),
                "tier": self._mood_tier().replace("_", " "),
            }
        try:
            pending = self.store.pending()
            if pending:
                top = pending[0]
                if top.get("text"):
                    vars_out["task"] = str(top["text"])
                if top.get("due"):
                    vars_out["due"] = fmt_due(top["due"])
        except Exception:
            pass
        if extra:
            for k, v in extra.items():
                if v is not None and str(v) != "":
                    vars_out[k] = str(v)
        return vars_out

    def _recent_snapshot(self) -> list:
        with self._recent_lock:
            return list(self.recent)

    def _recent_add(self, line: str):
        with self._recent_lock:
            self.recent.append(line)

    def _canned(self, event: str, **vars) -> str:
        """Expand templates first, then select and record against the shared history."""
        with self._mood_lock:
            profile, tier = self.active_profile, self._mood_tier()
        keys = [f"{event}__{profile}"]
        if tier in ("irritated", "fed_up"):
            keys.append(f"{event}__{tier}")
        keys.append(event)
        if event == "gaming":
            keys.append("slacking")
        for key in keys:
            lines = self.canned.get(key)
            if isinstance(lines, str):
                lines = [lines]
            if isinstance(lines, list):
                lines = [line for line in lines if isinstance(line, str) and line.strip()]
                if lines:
                    break
        else:
            return ""

        live = None
        candidates = {}
        for _ in range(self._CANNED_TRIES):
            template = random.choice(lines)
            text = self._expand_slots(template, tier)
            slotted = text != template
            if "{" in text:
                if live is None:
                    live = self._canned_vars({"tier": tier.replace("_", " "), **vars})
                text = self._PLACEHOLDER_RE.sub(lambda m: live.get(m.group(1), m.group(0)), text)
            text = re.sub(r"\s{2,}", " ", text).strip()
            if slotted and text and text[0].islower():
                text = text[0].upper() + text[1:]
            if text:
                candidates[text] = None
        if not candidates:
            return ""
        with self._canned_lock:
            last_seen = {line: i for i, line in enumerate(self._canned_recent)}
            chosen = min(candidates, key=lambda line: last_seen.get(line, -1))
            self._canned_recent.append(chosen)
        self._recent_add(chosen)
        return chosen

    _NUDGE_EVENTS = (AMBIENT_EVENTS - {"reminder"}) | {"gaming", "nag"}

    def _paused_nudge(self, event: str, bypass_cooldown: bool) -> bool:
        return not bypass_cooldown and event in self._NUDGE_EVENTS and self.nudges_paused

    def _ambient_line(self, event: str, window: str = "", extra: str = "",
                      bypass_cooldown: bool = False) -> str:
        if (self._paused_nudge(event, bypass_cooldown) or self._profile_mutes(event)
                or (self.strike_mode and event not in STRIKE_EVENTS)):
            return ""
        if event in AMBIENT_EVENTS:
            if self.heavy_mode or is_fullscreen_foreground():
                return ""
            with self._mood_lock:
                if not bypass_cooldown and time.time() - self._last_ambient_say < self._ambient_min_gap():
                    return ""
        values = {"app": window} if window else {}
        if event == "nag" and extra:
            values["task"] = extra
        bucket = "focus_end" if event == "focus_done" else event
        line = self._canned(bucket, **values)
        self._last_prompt = f"(template, no LLM) event={event} tier={self._mood_tier()}\n{line}"
        self._last_gen_ms = 0
        with self._mood_lock:
            if self._paused_nudge(event, bypass_cooldown) or self._profile_mutes(event):
                return ""
            if line and event in AMBIENT_EVENTS:
                self._last_ambient_say = time.time()
        return line
