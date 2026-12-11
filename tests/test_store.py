import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mish import store as store_module, win_utils
from mish.config import DEADLINE_REMINDER_ANCHORS, FACT_LIMIT, MAX_RENAGS, RENAG_INTERVAL, TASK_SNOOZE_S
from mish.store import Store

NOW = datetime(2026, 1, 15, 12)


@pytest.fixture
def open_store(isolated_data_dir):
    stores = []

    def create(store_type=Store):
        store = store_type(isolated_data_dir / "memory.json")
        stores.append(store)
        return store

    yield create
    for store in stores:
        store.close(timeout=1)


def test_task_lifecycle_and_blackboard_first_order(open_store):
    store = open_store()
    undated = store.add_task("Buy milk")
    local = store.add_task("Urgent report", NOW)
    later_bb = store.add_task("[BB] Essay", NOW + timedelta(days=3))
    first_bb = store.add_task("[Blackboard] Quiz", NOW + timedelta(days=1))
    assert store.add_task("bUY MILK") is None
    assert store.pending() == [first_bb, later_bb, local, undated]

    assert store.resolve_task("#1") is first_bb
    assert store.resolve_task("MILK") is undated
    assert store.resolve_task("0") is None
    assert store.resolve_task("5") is None
    assert store.resolve_task("unknown task") is None

    store.on_complete = Mock()
    store.complete(first_bb)
    store.on_complete.assert_called_once_with(first_bb)
    assert first_bb["done"] and first_bb["done_at"]
    store.delete(later_bb)
    assert store.pending() == [local, undated]
    assert [task["id"] for task in store.data["tasks"]] == [undated["id"], local["id"], first_bb["id"]]
    assert store.add_task(first_bb["text"])["id"] != first_bb["id"]


def test_persistent_store_orders_deadlines_before_undated(open_store):
    store = open_store(win_utils.Store)
    last = store.add_task("No date")
    later = store.add_task("[BB] Later", NOW + timedelta(days=1))
    first = store.add_task("Today", NOW)
    same_due = store.add_task("Also today", NOW)
    assert store.pending() == [first, same_due, later, last]


def test_upcoming_nag_repeats_without_using_overdue_allowance(open_store, monkeypatch):
    store = open_store()
    start = NOW.timestamp()
    task = store.add_task("Upcoming", NOW + timedelta(hours=1))
    interval = DEADLINE_REMINDER_ANCHORS[0][1]
    monkeypatch.setattr(store_module.random, "uniform", lambda low, high: low)

    assert store.due_for_nag(start) == []
    assert store.due_for_nag(start + interval - 1) == []
    now = start + interval
    [(snapshot, overdue)] = store.due_for_nag(now)
    assert snapshot == task and snapshot is not task
    assert not overdue
    assert store.mark_nagged(snapshot, overdue, now)
    assert not store.mark_nagged(snapshot, overdue, now)
    assert task["nags"] == 0 and task["last_nag"] is None
    assert store.due_for_nag(now + interval - 1) == []
    assert store.due_for_nag(now + interval) == [(task, False)]


def test_overdue_nags_allow_initial_alert_and_max_renags(open_store):
    store = open_store()
    task = store.add_task("Overdue", NOW - timedelta(minutes=1))
    now = NOW.timestamp()

    for count in range(1, MAX_RENAGS + 2):
        [(snapshot, overdue)] = store.due_for_nag(now)
        assert overdue and snapshot["id"] == task["id"]
        assert store.mark_nagged(snapshot, overdue, now)
        assert not store.mark_nagged(snapshot, overdue, now)
        assert task["nags"] == count
        assert task["last_nag"] == datetime.fromtimestamp(now).isoformat(timespec="seconds")
        assert store.due_for_nag(now + RENAG_INTERVAL - 1) == []
        now += RENAG_INTERVAL

    assert store.due_for_nag(now + RENAG_INTERVAL) == []


def test_snooze_defers_already_planned_nag(open_store, monkeypatch):
    store = open_store()
    task = store.add_task("Late", NOW - timedelta(hours=1))
    now = NOW.timestamp()
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=lambda: now))
    [(snapshot, overdue)] = store.due_for_nag(now)

    snoozed = store.snooze_task(task["id"])
    assert snoozed["reminder_snoozed_until"] == now + TASK_SNOOZE_S
    assert not store.mark_nagged(snapshot, overdue, now)
    assert store.due_for_nag(now + TASK_SNOOZE_S - 1) == []
    assert store.due_for_nag(now + TASK_SNOOZE_S) == [(snoozed, True)]


def test_fact_strength_accumulates_and_retains_only_strongest(open_store):
    store = open_store()
    store.add_fact("strong anchor", strength=30)
    store.add_fact("strong anchor", strength=4)
    store.add_fact("weak anchor", strength=0.5)
    for number in range(FACT_LIMIT):
        store.add_fact(f"fact {number}", strength=1 + number)

    facts = dict(store.facts_sorted())
    assert len(facts) == FACT_LIMIT
    assert facts["strong anchor"] == 34
    assert "weak anchor" not in facts and "fact 0" not in facts


def test_relevant_facts_match_whole_keywords_and_rank_overlap(open_store):
    store = open_store()
    store.add_fact("Likes mint tea", strength=3)
    store.add_fact("Drinks tea", strength=9)
    store.add_fact("Teak furniture", strength=10)
    store.add_fact("Prefers coffee", strength=12)

    assert store.relevant_facts("Do you like MINT TEA?", limit=2) == [
        {"text": "Likes mint tea", "strength": 3},
        {"text": "Drinks tea", "strength": 9},
    ]
    assert store.relevant_facts("Do you like MINT TEA?", limit=1)[0]["text"] == "Likes mint tea"
    assert store.relevant_facts("you and I") == []


def test_daily_decay_caps_long_gaps_and_runs_once_per_day(open_store, monkeypatch):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 1, 15)

    monkeypatch.setattr(store_module, "date", FixedDate)
    store = open_store()
    store.add_fact("old strong fact", strength=45)
    store.add_fact("temporary fact", strength=31)
    store.data["last_decay"] = (FixedDate.today() - timedelta(days=45)).isoformat()
    store.run_daily_decay()
    assert store.facts_sorted() == [("old strong fact", 15)]
    assert store.data["last_decay"] == "2026-01-15"

    store.run_daily_decay()
    assert store.facts_sorted() == [("old strong fact", 15)]

    store.data["last_decay"] = (FixedDate.today() - timedelta(days=3)).isoformat()
    store.run_daily_decay()
    assert store.facts_sorted() == [("old strong fact", 12)]


def test_exchange_history_keeps_six_complete_pairs_on_disk(open_store):
    store = open_store()
    for number in range(9):
        store.add_exchange(f"Question {number}", f"Answer {number}")
    expected = [
        {"role": role, "content": f"{text} {number}"}
        for number in range(3, 9)
        for role, text in (("user", "Question"), ("assistant", "Answer"))
    ]
    assert store.data["chat_history"] == expected
    store.close(timeout=1)
    assert json.loads(store.path.read_text(encoding="utf-8"))["chat_history"] == expected
    assert not store.path.with_suffix(".tmp").exists()


@pytest.mark.parametrize("broken", ['{"tasks": [', "[]"], ids=["truncated", "wrong-shape"])
def test_corrupt_memory_recovers_defaults(open_store, isolated_data_dir, broken):
    path = isolated_data_dir / "memory.json"
    path.write_text(broken, encoding="utf-8")
    store = open_store()
    assert store.pending() == []
    assert store.facts_sorted() == []
    assert store.data["chat_history"] == []
    assert store.add_task("Recovered")["id"] == 1
    store.close(timeout=1)
    assert path.with_suffix(".broken.json").read_text(encoding="utf-8") == broken
    assert json.loads(path.read_text(encoding="utf-8"))["tasks"][0]["text"] == "Recovered"


def test_corrupt_memory_restores_backup(open_store, isolated_data_dir):
    path = isolated_data_dir / "memory.json"
    path.write_text('{"tasks": [', encoding="utf-8")
    path.with_suffix(".json.bak").write_text('{"facts": ["old format fact"]}', encoding="utf-8")

    store = open_store()
    assert store.facts_sorted() == [("old format fact", 3)]
    store.close(timeout=1)
    assert json.loads(path.read_text(encoding="utf-8"))["facts"] == {"old format fact": 3}
