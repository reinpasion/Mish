"""Validation and persistence for desktop preferences."""
from __future__ import annotations

import json
import math
import os
import re
import threading
from pathlib import Path

from .config import DEFAULT_HEAVY, DEFAULT_SETTINGS, PROFILE_NAMES
from .eyes import SHAPES
from .llm import _brain_mode
from .local_io import log
from .win_utils import clamp


EYE_PRESETS = [
    ("White", "#ffffff"), ("Cyan", "#00e6ff"), ("Emerald", "#34d399"),
    ("Amber", "#fbbf24"), ("Rose", "#fb7185"), ("Violet", "#a78bfa"),
]


BG_PRESETS = [
    ("Dark", "#08080a"), ("Black", "#000000"), ("Navy", "#0a1024"),
    ("Wine", "#1a0a14"), ("Forest", "#07140d"), ("Slate", "#1b1f27"),
]


HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


NAME_RE = re.compile(r"[a-z0-9_-]{1,24}")


EXE_RE = re.compile(r"[a-z0-9._ -]{1,40}")


class Settings:
    DEFAULTS = dict(eye="#ffffff", bg="#08080a", shape="pill", mood=True, opacity=0.95, apps=None, heavy=None,
                    theme="auto", **DEFAULT_SETTINGS)

    @classmethod
    def fresh(cls) -> dict:
        d = dict(cls.DEFAULTS)
        d["apps"] = {}
        d["heavy"] = list(DEFAULT_HEAVY)
        return d

    def __init__(self, path):
        self.path = Path(path)
        self.data = self.fresh()
        self._save_ready = threading.Condition()
        self._saving = False
        self.load()

    @staticmethod
    def _clean(key, v):
        """A safe value, or None if invalid (a bad settings file must never break startup)."""
        if key == "brain_mode":
            return _brain_mode(v)
        if key == "brain_context":
            return v if v in ("main", "lite") else None
        if key == "dev":
            return 1 if v in (1, True, "1") else 0
        if key == "theme":
            return v if v in ("auto", "dark", "light") else None
        if key in ("eye", "bg"):
            ok = isinstance(v, str) and HEX_RE.fullmatch(v) and v.lower() != "#000001"   # #000001 = window chroma key
            return v.lower() if ok else None
        if key == "shape":
            return v if isinstance(v, str) and v in SHAPES else None
        if key == "mood":
            return bool(v) if isinstance(v, (bool, int)) else None
        if key == "profile":
            return v if isinstance(v, str) and v in PROFILE_NAMES else "neutral"
        if key == "profile_auto":
            return 1 if v in (1, True, "1") else 0 if v in (0, False, "0") else None
        if key == "apps":
            if not isinstance(v, dict):
                return None
            return {k.lower(): p for k, p in v.items() if isinstance(k, str) and isinstance(p, str)
                    and NAME_RE.fullmatch(k.lower()) and 0 < len(p) <= 300}
        if key == "heavy":
            if not isinstance(v, list):
                return None
            out: list = []
            for n in v:
                if isinstance(n, str) and EXE_RE.fullmatch(n.lower()) and n.lower() not in out:
                    out.append(n.lower())
            return out[:50]
        if key == "opacity":
            try:
                value = float(v)
                return round(clamp(value, 0.4, 1.0), 2) if math.isfinite(value) else None
            except (TypeError, ValueError, OverflowError):
                return None
        return None

    def load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if "brain_mode" not in raw:
                raw["brain_mode"] = raw.get("brain", raw.get("brain_override"))
            if "brain_context" not in raw:
                legacy = raw["brain_mode"]
                if isinstance(legacy, str) and legacy.strip().lower() in ("main", "lite"):
                    raw["brain_context"] = legacy.strip().lower()
            for k in self.DEFAULTS:
                v = self._clean(k, raw.get(k))
                if v is not None:
                    self.data[k] = v
        except FileNotFoundError:
            pass
        except Exception as e:
            log("settings load failed:", repr(e))

    def save(self):
        with self._save_ready:
            self._save_ready.wait_for(lambda: not self._saving)
            self._saving = True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as e:
            log("settings save failed:", repr(e))
        finally:
            with self._save_ready:
                self._saving = False
                self._save_ready.notify()

    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        return self.data.get(key, default)

    def reset(self):
        defaults = self.fresh()
        for key in ("dev", "brain_mode", "brain_context", "profile", "profile_auto"):
            defaults.pop(key)
        self.data.update(defaults)
        self.save()

    def update(self, **kw):
        for k, v in kw.items():
            c = self._clean(k, v)
            if c is not None:
                self.data[k] = c
        self.save()


_clean = Settings._clean
