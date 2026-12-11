"""Compatibility imports for the former companion and model module."""

from .companion import Mish, _PRODUCTIVE_DETAILS, winsound
from .config import DATA_DIR, __version__
from .llm import (
    Brain,
    CompanionInference,
    ECHO_RE,
    LABEL_RE,
    META_RE,
    OPEN_RE,
    _INVALID_OPEN_REPLY,
    _OPEN_MARKER,
    _OPEN_NAME,
    _brain_mode,
    _open_target,
    _pick_model,
    _prepare_messages,
    clean_reply,
)
from .settings import BG_PRESETS, EXE_RE, EYE_PRESETS, HEX_RE, NAME_RE, Settings, _clean
from .store import Store
from .win_utils import _known_apps, launch_app
