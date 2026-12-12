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
