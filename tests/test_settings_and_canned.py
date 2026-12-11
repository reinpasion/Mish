import json
import re

import pytest

from mish import config
from mish.brain import Settings

SLOT = re.compile(r"\[[a-zA-Z0-9_]+\]")
TIER_LEVELS = {"irritated": config.MOOD_IRRITATED_AT, "fed_up": config.MOOD_FED_UP_AT}


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("eye", "#A0B1CF", "#a0b1cf"),
        ("bg", "#1a2b3c", "#1a2b3c"),
        ("eye", "#000001", None),
        ("bg", "#000001", None),
        ("eye", "#abc", None),
        ("bg", "#ff00zz", None),
        ("eye", "#abcdef\n", None),
        ("shape", "pill", "pill"),
        ("shape", "unknown shape", None),
        ("opacity", "0.876", 0.88),
        ("opacity", -0.2, 0.4),
        ("opacity", 1.2, 1.0),
        ("opacity", float("nan"), None),
        ("opacity", float("inf"), None),
        ("opacity", float("-inf"), None),
        ("brain_mode", " OFF ", "off"),
        ("brain_mode", "MAIN", "on"),
        ("brain_mode", "lite", "auto"),
        ("brain_mode", 1, None),
        ("brain_context", "lite", "lite"),
        ("brain_context", "main", "main"),
        ("brain_context", "auto", None),
        ("profile", "chill", "chill"),
        ("profile", "unknown", "neutral"),
        ("heavy", ["Game.EXE", "game.exe", "App.exe", "bad/path.exe", "", 42], ["game.exe", "app.exe"]),
        ("heavy", "app.exe", None),
    ],
)
def test_clean_settings_values(key, value, expected):
    assert Settings._clean(key, value) == expected


def test_heavy_apps_are_capped_after_sanitizing():
    apps = ["invalid/path.exe"] + [f"app{index}.exe" for index in range(60)]
    assert Settings._clean("heavy", apps) == apps[1:51]


def test_corrupt_settings_recover_defaults_and_can_be_saved(isolated_data_dir):
    path = isolated_data_dir / "settings.json"
    path.write_text('{"opacity":', encoding="utf-8")

    settings = Settings(path)
    assert settings.data == Settings.fresh()
    settings.update(opacity=0.8, shape="pill")
    assert Settings(path).data == {**Settings.fresh(), "opacity": 0.8, "heavy": []}
    assert not path.with_suffix(".tmp").exists()


def test_shipped_canned_contract_expands_all_slot_templates(dummy_mish, monkeypatch):
    path = config.APP_DIR / "canned_lines.json"
    canned = json.loads(path.read_text(encoding="utf-8"))
    for key in ("heavy_end", "heavy_load", "brain_off", "brain_on"):
        assert canned[key] and all(isinstance(line, str) and line.strip() for line in canned[key])
        assert dummy_mish._canned(key)

    expanded_tiers = set()
    for key, templates in canned.items():
        event, _, tier = key.partition("__")
        for template in templates:
            if not SLOT.search(template):
                continue
            if tier in TIER_LEVELS:
                dummy_mish.annoyance = TIER_LEVELS[tier]
                expanded_tiers.add(tier)
            else:
                dummy_mish.annoyance = 0
            with monkeypatch.context() as patch:
                patch.setitem(dummy_mish.canned, key, [template])
                text = dummy_mish._canned(event, app="Example App", task="Example Task", mins="5")
            assert text and not SLOT.search(text) and not re.search(r"\{\w+\}", text), (key, template, text)

    assert expanded_tiers == set(TIER_LEVELS)
    assert not dummy_mish._slot_warned


@pytest.mark.parametrize("tier", TIER_LEVELS)
def test_canned_prefers_profile_then_tier_then_event(dummy_mish, tier):
    dummy_mish.active_profile = "neutral"
    dummy_mish.annoyance = TIER_LEVELS[tier]
    profile_key = "nag__neutral"
    tier_key = f"nag__{tier}"
    dummy_mish.canned = {profile_key: ["profile line"], tier_key: ["tier line"], "nag": ["base line"]}

    assert dummy_mish._canned("nag") == "profile line"
    dummy_mish.canned[profile_key] = [" "]
    assert dummy_mish._canned("nag") == "tier line"
    del dummy_mish.canned[tier_key]
    assert dummy_mish._canned("nag") == "base line"


def test_canned_gaming_falls_back_to_slacking(dummy_mish):
    dummy_mish.canned = {"gaming": [], "slacking": ["slacking fallback"]}
    assert dummy_mish._canned("gaming") == "slacking fallback"
    assert dummy_mish._canned("missing_event") == ""
