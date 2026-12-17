from __future__ import annotations

import queue
from pathlib import Path

from mish import llm
from mish.integrations.scheduler import AutomationHub
from mish.store import Store


_REAL_LOAD = llm.Brain._load


def test_brain_model_state_and_load_error(tmp_path, monkeypatch):
    monkeypatch.setattr(llm.Brain, "_load", _REAL_LOAD)
    monkeypatch.setattr(llm, "_pick_model", lambda: None)
    brain = llm.Brain(want="auto")
    assert brain.model_state() == "no_model"
    brain._load()
    assert brain.model_state() == "no_model"
    assert "No .gguf" in brain.last_error

    fake_gguf = tmp_path / "broken.gguf"
    fake_gguf.write_bytes(b"not-a-real-gguf")
    monkeypatch.setattr(llm, "_pick_model", lambda: fake_gguf)
    brain.reset_retry()
    assert brain.model_state() == "unloaded"
    assert brain.last_error == ""

    class BrokenLlama:
        def __init__(self, **_kw):
            raise RuntimeError("corrupt header")

    import sys
    import types

    monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(Llama=BrokenLlama))
    brain._load()
    assert brain.model_state() == "load_failed"
    assert "broken.gguf" in brain.last_error

    brain.reset_retry()
    assert brain.last_error == ""
    assert brain.model_state() == "unloaded"


def test_install_model_validates_and_copies_atomically(tmp_path):
    dest = tmp_path / "models"
    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("hi", encoding="utf-8")
    ok, msg = llm.install_model(bad_ext, dest_dir=dest)
    assert not ok and ".gguf" in msg

    empty = tmp_path / "empty.gguf"
    empty.write_bytes(b"")
    ok, msg = llm.install_model(empty, dest_dir=dest)
    assert not ok and "empty" in msg

    valid = tmp_path / "mish-test.gguf"
    valid.write_bytes(b"GGUF\x03\x00\x00\x00test")
    ok, msg = llm.install_model(valid, dest_dir=dest)
    assert ok and "mish-test.gguf" in msg
    assert (dest / "mish-test.gguf").read_bytes() == valid.read_bytes()
    assert not (dest / "mish-test.gguf.tmp").exists()


def test_corrupt_and_partial_integrations_config_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr("mish.integrations.scheduler.user_data_dir", lambda: tmp_path)
    cfg_path = tmp_path / "integrations.json"
    cfg_path.write_text("{corrupt json", encoding="utf-8")
    store = Store(tmp_path / "memory.json")
    try:
        hub = AutomationHub(store, queue.Queue())
        assert hub.cfg["blackboard_ics_url"] == ""
        assert "is:unread" in hub.cfg["gmail_query"]

        cfg_path.write_text('{"blackboard_ics_url": "https://example.test/a.ics"}', encoding="utf-8")
        hub2 = AutomationHub(store, queue.Queue())
        assert hub2.cfg["blackboard_ics_url"] == "https://example.test/a.ics"
        assert "is:unread" in hub2.cfg["gmail_query"]
    finally:
        store.close()


def test_sync_errors_surface_in_status(tmp_path, monkeypatch):
    monkeypatch.setattr("mish.integrations.scheduler.user_data_dir", lambda: tmp_path)
    store = Store(tmp_path / "memory.json")
    try:
        hub = AutomationHub(store, queue.Queue())
        hub.bb.ics_url = "https://example.test/broken.ics"

        import requests

        def fail_get(*_a, **_kw):
            raise requests.ConnectionError("offline")

        monkeypatch.setattr(requests, "get", fail_get)
        assert hub.bb.sync(store) == []
        status = hub.status()
        assert status["bb_error"] == "Could not reach Blackboard feed."
        assert status["google_error"] == ""

        hub.google.token_file.write_text("{bad-token", encoding="utf-8")
        assert hub.google.sync_calendar_deadlines(store) == []
        assert "invalid" in hub.status()["google_error"].lower()
    finally:
        store.close()


def test_scratchpad_commands_stay_in_ram_without_model(dummy_mish, tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(dummy_mish, "get_clipboard_text", lambda _n=2000: "Vgs = 3.3V")

    assert dummy_mish.handle_command("note") == ""
    while not dummy_mish.ui.empty():
        events.append(dummy_mish.ui.get_nowait())
    assert ("scratchpad",) in events

    reply = dummy_mish.handle_command("note check resistor 4.7k")
    assert "scratchpad" in reply.lower()
    assert dummy_mish.get_scratchpad() == "check resistor 4.7k"

    clip_reply = dummy_mish.handle_command("note clip")
    assert "clipboard" in clip_reply.lower()
    assert dummy_mish.get_scratchpad() == "check resistor 4.7k\nVgs = 3.3V"

    assert not list(tmp_path.glob("*note*"))
    assert not list(tmp_path.glob("*scratch*"))
    dummy_mish.brain.load.assert_not_called()
    dummy_mish.brain.chat.assert_not_called()


def test_windows_autostart_registry_helpers(monkeypatch):
    from mish import win_utils

    reg_store: dict[str, str] = {}

    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(win_utils.winreg, "OpenKey", lambda *_a: FakeKey())
    monkeypatch.setattr(win_utils.winreg, "CreateKeyEx", lambda *_a: FakeKey())
    monkeypatch.setattr(win_utils.winreg, "QueryValueEx", lambda _k, name: (reg_store[name], 1) if name in reg_store else (_ for _ in ()).throw(FileNotFoundError()))
    monkeypatch.setattr(win_utils.winreg, "SetValueEx", lambda _k, name, _r, _t, val: reg_store.__setitem__(name, val))
    monkeypatch.setattr(win_utils.winreg, "DeleteValue", lambda _k, name: reg_store.pop(name) if name in reg_store else (_ for _ in ()).throw(FileNotFoundError()))

    assert win_utils.get_autostart() is False
    assert win_utils.set_autostart(True) is True
    assert win_utils.get_autostart() is True
    assert "mish.pyw" in reg_store["Mish"]
    assert win_utils.set_autostart(False) is True
    assert win_utils.get_autostart() is False


def test_waterfox_and_browsers_are_not_misclassified_as_games():
    from mish.win_utils import classify_detail, friendly_app_name

    assert classify_detail("Waterfox", "waterfox.exe") == "neutral"
    assert classify_detail("Minecraft OST - YouTube — Waterfox", "waterfox.exe") == "media"
    assert classify_detail("steam-api - GitHub — Waterfox", "waterfox.exe") == "code"
    assert classify_detail("Valorant patch notes - Reddit — Waterfox", "waterfox.exe") == "social"
    assert classify_detail("Steam Store — Waterfox", "waterfox.exe") != "game"
    assert friendly_app_name("YouTube — Waterfox", "waterfox.exe") == "YouTube"
    assert friendly_app_name("Lab 4 Docs — Waterfox", "waterfox.exe") == "Lab 4 Docs"
    assert classify_detail("Valorant", "VALORANT-Win64-Shipping.exe") == "game"
    assert classify_detail("Steam", "steam.exe") == "game"


def test_reminders_separate_from_tasks_persist_and_pop_once(dummy_mish, tmp_path):
    from datetime import datetime, timedelta

    hint = dummy_mish.handle_command("remind me check the rice")
    assert "when" in hint.lower()
    assert dummy_mish.store.reminders() == []

    reply = dummy_mish.handle_command("remind me in 20m to check the rice")
    assert "Reminder set: check the rice" in reply
    assert dummy_mish.store.pending() == []
    assert len(dummy_mish.store.reminders()) == 1
    assert "check the rice" in dummy_mish.handle_command("reminders")

    past = datetime.now() - timedelta(minutes=1)
    dummy_mish.store.add_reminder("stretch", past)
    due = dummy_mish.store.pop_due_reminders(datetime.now().timestamp())
    assert [r["text"] for r in due] == ["stretch"]
    assert dummy_mish.store.pop_due_reminders(datetime.now().timestamp()) == []

    cancelled = dummy_mish.handle_command("cancel reminder 1")
    assert "Cancelled reminder: check the rice" in cancelled
    assert dummy_mish.store.reminders() == []
    dummy_mish.brain.load.assert_not_called()
    dummy_mish.brain.chat.assert_not_called()


def test_profile_eye_mood_work_hysteresis_and_smooth_color():
    from mish.eyes import ProfileEyeEngine, STATE_RGB, effective_eye_shape

    eng = ProfileEyeEngine()
    assert eng.inertia == (0.0, 0.0)
    assert effective_eye_shape("pill", 45, False, profile="work") == "visor"
    assert effective_eye_shape("pill", 85, False, profile="work") == "slim"
    assert effective_eye_shape("pill", 30, False, profile="chill") == "pill"

    now = eng.last_t + 0.05
    base_ctx = {
        "strike": False, "sleeping": False, "scared": False, "dizzy": False, "held": False,
        "thinking": False, "listening": False, "focus": False, "idle_t": 0.0,
        "profile": "work", "annoyance": 45, "mood_tier": "irritated", "shape_pinned": False,
        "pointer": None, "face": (0, 0), "inertia": (0.0, 0.0),
    }
    eng.update(now, base_ctx)
    assert eng.active == "irritated"

    # Hysteresis: dropping to 38 (< 40 but >= 36) should hold "irritated" without flickering.
    eng.update(now + 0.05, {**base_ctx, "annoyance": 38, "mood_tier": "chill"})
    assert eng.active == "irritated"

    # Dropping below hysteresis (30) relaxes; focus=True shows "focus".
    eng.update(now + 0.10, {**base_ctx, "annoyance": 30, "mood_tier": "chill", "focus": True})
    assert eng.active == "focus"

    # Returning to idle glides color smoothly instead of snapping immediately to base_rgb.
    eng.color = STATE_RGB["angry"]
    eng.update(now + 0.13, {**base_ctx, "annoyance": 10, "mood_tier": "chill", "focus": False})
    assert eng.active == "idle"
    assert eng.color != eng.base_rgb and eng.color != STATE_RGB["angry"]
