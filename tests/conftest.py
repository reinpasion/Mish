import os
import queue
import socket
import subprocess
import sys
from unittest.mock import Mock

import pytest

from mish import brain, canned, commands, companion, config, integrations, llm, local_io, win_utils
from mish.integrations import blackboard, google_sync, scheduler


def forbidden_side_effect(*args, **kwargs):
    pytest.fail("Headless test attempted desktop, network, or model I/O")


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    def data_dir():
        return tmp_path

    for module in (config, canned, commands, companion, llm, local_io):
        monkeypatch.setattr(module, "DATA_DIR", tmp_path)
    for module in (config, llm, blackboard, google_sync, scheduler):
        monkeypatch.setattr(module, "user_data_dir", data_dir)

    for name in ("tkinter", "_tkinter", "llama_cpp"):
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setattr(llm, "_pick_model", forbidden_side_effect)
    monkeypatch.setattr(brain.Brain, "_load", forbidden_side_effect)
    monkeypatch.setattr(companion, "winsound", None)
    monkeypatch.setattr(win_utils, "_spawn", forbidden_side_effect)
    monkeypatch.setattr(subprocess, "Popen", forbidden_side_effect)
    monkeypatch.setattr(os, "startfile", forbidden_side_effect, raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden_side_effect)
    monkeypatch.setattr(socket.socket, "connect", forbidden_side_effect)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden_side_effect)
    return tmp_path


@pytest.fixture
def dummy_mish(isolated_data_dir, monkeypatch):
    def make_brain(want, *, stop_event, context_window):
        model = Mock(spec=brain_class)
        model.want = want
        model.context_window = context_window
        model.load.side_effect = forbidden_side_effect
        model.chat.side_effect = forbidden_side_effect

        def set_want(want, *, context_window=None):
            model.want = want
            if context_window is not None:
                model.context_window = context_window

        model.set_want.side_effect = set_want
        model.status_text.side_effect = lambda: f"Brain: {model.want}"
        return model

    brain_class = brain.Brain
    hub = Mock(spec=scheduler.AutomationHub)
    hub.start.side_effect = forbidden_side_effect
    monkeypatch.setattr(companion, "Brain", make_brain)
    monkeypatch.setattr(brain.Mish, "generate", forbidden_side_effect)
    monkeypatch.setattr(integrations, "AutomationHub", Mock(return_value=hub))

    mish = brain.Mish(queue.Queue())
    try:
        assert mish.settings.path == isolated_data_dir / "settings.json"
        assert mish.store.path == isolated_data_dir / "memory.json"
        assert mish.hub is hub
        yield mish
    finally:
        mish.shutdown()
        mish.brain.load.assert_not_called()
        mish.brain.chat.assert_not_called()
        hub.start.assert_not_called()
