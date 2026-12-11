"""Compatibility imports for the former desktop UI module."""

from .app import _HotkeyListener, _run_app, ensure_portable_setup, ensure_single_instance, main
from .companion import Mish
from .config import __version__
from .dev_console import DevConsole
from .panels import ConnectionsPanel, CustomizeStudio, MishPanel, TaskPanel, _HudPanel
from .settings import EYE_PRESETS
from .sprites import (
    EYE_CY,
    EYE_GAP,
    EYE_PAD,
    HALO_H,
    HALO_W,
    NOTCH_BG,
    SHAPE_DIMS,
    _gear_points,
    _mmss,
    _q,
    _squircle_points,
)
from .surface import LayeredMishWindow
from .theme import DynamicSpeechBubble, GhostMenu
from .ui_primitives import (
    THEMES,
    _EMOJI_FILES,
    _FONT_CACHE,
    _FONT_FILES,
    _SS,
    _aa,
    _bg_rgb,
    _cache_put,
    _down,
    _flatten,
    _font,
    _hover_group,
    _is_emoji,
    _lum,
    _measure,
    _mixhex,
    _parent_bg,
    _primary_rect,
    _runs,
    _soft_shadow,
    _wrap,
    adaptive_accent,
    create_icon_image,
    ease_in_cubic,
    ease_out_back,
    get_theme,
    smoothstep,
    system_is_light,
    ui_colors,
)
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
    _PilCanvas,
    render_card,
    render_check,
    render_mini_preview,
    render_pill_button,
    render_segmented,
    render_shell,
    render_slider,
    render_swatch,
    render_toggle,
)
