from copy import deepcopy
from unittest.mock import Mock

import pytest

from mish import brain, commands, config

REPLY_TOKENS = 72
TEMPLATE_TOKENS = 16


@pytest.fixture(params=[768, 1536], ids=["lite", "main"])
def model(request, monkeypatch):
    if request.param == 768:
        assert config.BRAIN_CTX_LITE == request.param
    else:
        assert config.BRAIN_CTX == request.param
    model = brain.Brain(context_window=request.param)
    monkeypatch.setattr(model, "_prompt_size", lambda messages: TEMPLATE_TOKENS + sum(
        len(message["content"]) for message in messages
    ))
    return model


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (' "ASSISTANT:  Mish: (sighs)  *waves* \n Hello   there!" ', "Hello there!"),
        ("User: Bot - Reaction number 4. got it. \n Good morning.", "Good morning."),
        (" (shrugs) *blinks* ", ""),
        ("Tea, please.", "Tea, please."),
    ],
)
def test_clean_reply(raw, expected):
    assert brain.clean_reply(raw) == expected


def test_fit_prompt_leaves_valid_messages_intact(model):
    messages = [
        {"role": "system", "content": "Keep it brief."},
        {"role": "user", "content": "How are you?"},
        {"role": "assistant", "content": "Fine."},
        {"role": "user", "content": "Can we talk about tea?"},
    ]

    fitted = model._fit_prompt(messages, REPLY_TOKENS)
    assert fitted == messages
    assert model._prompt_size(fitted) + REPLY_TOKENS <= model.context_window


def test_fit_prompt_drops_oldest_complete_pair_first(model):
    messages = [
        {"role": "system", "content": "Keep it brief."},
        {"role": "user", "content": "Old question " * model.context_window},
        {"role": "assistant", "content": "Old answer."},
        {"role": "user", "content": "Newer question."},
        {"role": "assistant", "content": "Newer answer."},
        {"role": "user", "content": "Current question."},
    ]
    original = deepcopy(messages)

    fitted = model._fit_prompt(messages, REPLY_TOKENS)
    assert fitted == messages[:1] + messages[3:]
    assert model._prompt_size(fitted) + REPLY_TOKENS <= model.context_window
    assert messages == original


def test_fit_prompt_prioritizes_intact_request_over_system_context(model):
    budget = model.context_window - REPLY_TOKENS - TEMPLATE_TOKENS
    request = "Q" * (budget * 3 // 4)
    messages = [
        {"role": "system", "content": "Context " * model.context_window},
        {"role": "user", "content": request},
    ]
    original = deepcopy(messages)

    fitted = model._fit_prompt(messages, REPLY_TOKENS)
    assert fitted[-1]["content"] == request
    assert 0 < len(fitted[0]["content"]) < len(messages[0]["content"])
    assert fitted[0]["content"].endswith("…")
    assert model._prompt_size(fitted) + REPLY_TOKENS == model.context_window
    assert messages == original


def test_fit_prompt_can_truncate_an_oversized_request_to_fit_exactly(model):
    request = "Question " * model.context_window
    fitted = model._fit_prompt([
        {"role": "system", "content": "Context."},
        {"role": "user", "content": request},
    ], REPLY_TOKENS)

    content = fitted[-1]["content"]
    assert content.endswith("…") and request.startswith(content[:-1])
    assert model._prompt_size(fitted) + REPLY_TOKENS == model.context_window


def test_fit_prompt_only_rejects_budget_below_template_overhead(model):
    messages = [{"role": "system", "content": "Context"}, {"role": "user", "content": "Question"}]
    max_reply = model.context_window - TEMPLATE_TOKENS

    fitted = model._fit_prompt(messages, max_reply)
    assert not any(message["content"] for message in fitted)
    with pytest.raises(ValueError, match="Chat template leaves insufficient room"):
        model._fit_prompt(messages, max_reply + 1)


def test_focus_tasks_and_facts_route_without_model(dummy_mish):
    mish = dummy_mish
    for command in ("focus 25", "stop focus", "add buy milk", "tasks", "remember i like tea", "facts"):
        mish._route_input(command)

    events = []
    while not mish.ui.empty():
        events.append(mish.ui.get_nowait())
    assert ("timer", 25, 0, "work") in events
    assert ("timer_clear",) in events
    assert [event[1] for event in events if event[0] == "say"] == [
        "Focus mode ON (25m).",
        "Focus off.",
        "Task added: buy milk",
        "Tasks:\n#1 buy milk",
        "I'll remember that. It's burned into my brain now.",
        "I remember:\n1. i like tea",
    ]
    assert not mish.in_focus()
    assert mish.brain.want == "auto"


def test_app_commands_route_without_model_or_launching_apps(dummy_mish, monkeypatch):
    launch = Mock(return_value=True)
    monkeypatch.setattr(commands, "launch_app", launch)
    monkeypatch.setattr(commands, "_known_apps", lambda: {"test-tool": True})
    mish = dummy_mish

    mish._route_input("!open notepad")
    name, args, aliases = launch.call_args.args
    assert (name, args) == ("notepad", [])
    assert launch.call_args.kwargs == {"allow_any": True}
    assert "notepad" in aliases
    assert mish.ui.get_nowait()[0] == "say"

    mish._route_input("open notepad")
    assert launch.call_count == 2
    assert launch.call_args.args[:2] == ("notepad", [])
    assert launch.call_args.kwargs == {"allow_any": False}
    assert mish.ui.get_nowait()[0] == "say"

    assert "test-tool" in mish.handle_bang("!apps")
    assert mish.handle_bang("!ver").startswith(f"Mish v{config.__version__}")


def test_profile_brain_and_sync_commands_stay_deterministic(dummy_mish):
    mish = dummy_mish
    for command in ("!profile chill", "!sync", "!brain off"):
        mish._route_input(command)

    assert mish.active_profile == "chill"
    assert mish.settings["profile"] == "chill"
    assert mish.settings["brain_mode"] == "off"
    mish.brain.set_want.assert_called_once_with("off")
    mish.hub.sync_now_async.assert_called_once_with(announce_empty=True)
    assert [mish.ui.get_nowait()[:2] for _ in range(3)] == [
        ("say", "Profile: chill (pinned to chill). Options: work, neutral, chill, auto."),
        ("say", "Syncing Blackboard & Google..."),
        ("say", "Brain: off"),
    ]
