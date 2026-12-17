"""Persistent tasks, facts, history, and keyword-ranked snapshots."""
from __future__ import annotations

import json
import os
import random
import re
import shutil
import threading
import time
from datetime import date, datetime
from pathlib import Path

from .config import (
    ACTIVITY_KEEP,
    DEADLINE_REMINDER_ANCHORS,
    FACT_LIMIT,
    MAX_RENAGS,
    RENAG_INTERVAL,
    STATS_KEEP_DAYS,
    TASK_SNOOZE_S,
)
from .local_io import log, now_iso


_WORD = re.compile(r"[^\W_]+")


_STOP_WORDS = frozenset("""
    about all also and any are been can could does for from good had has have hello hey how
    just like may me might mish morning much nice now only our out please say should
    some sup tell than that the their them then there these they this those through
    today too use very want was were what when where which who will with would yeah
    you your yours whats thats going evening afternoon greetings thanks thank
""".split())


_SOURCES = {
    "bb": "Blackboard", "blackboard": "Blackboard", "canvas": "Canvas", "lms": "LMS",
    "gcal": "Google Calendar", "google calendar": "Google Calendar", "outlook": "Outlook",
    "todo": "Microsoft To Do", "to do": "Microsoft To Do", "microsoft to do": "Microsoft To Do",
}
_LMS_SOURCES = frozenset({"Blackboard", "Canvas", "LMS"})


def _keywords(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.casefold()) if len(word) >= 3 and word not in _STOP_WORDS}


def match_task_reference(reference: str, tasks: list[dict], *, in_context: bool = False) -> list[dict]:
    """Find unambiguous titles or return all candidates for a short, shared reference."""
    def normalize(text):
        return " ".join(_WORD.findall(text.casefold()))

    query = normalize(reference)
    if not query:
        return []

    titles = []
    for task in tasks:
        title = re.sub(r"^\[[^]]+\]\s*", "", task["text"])
        normalized = normalize(title)
        if normalized:
            titles.append((task, normalized))
    if in_context:
        return [task for task, title in titles if f" {title} " in f" {query} "]

    exact = [task for task, title in titles if title == query]
    if exact:
        return exact
    words = _keywords(query)
    return [task for task, title in titles
            if f" {query} " in f" {title} " or (words and words <= _keywords(title))]


def task_source(task: dict) -> str:
    source = str(task.get("source") or "").strip()
    text = task["text"].lstrip()
    prefix = text[1:text.index("]")] if text.startswith("[") and "]" in text else ""
    tagged_source = _SOURCES.get(prefix.strip().casefold(), "")
    if tagged_source in _LMS_SOURCES:
        return tagged_source
    return _SOURCES.get(source.casefold(), source) if source else tagged_source


def task_due(task: dict) -> datetime | None:
    try:
        due = datetime.fromisoformat(task.get("due"))
        return due.astimezone().replace(tzinfo=None) if due.tzinfo is not None else due
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _task_order(task: dict) -> tuple[bool, float, int]:
    try:
        due = datetime.fromisoformat(task.get("due")).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        due = float("inf")
    return task_source(task) not in _LMS_SOURCES, due, task.get("id", 0)


def _deadline_timestamp(value: str | None) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _deadline_interval(seconds_left: float) -> float:
    anchors = DEADLINE_REMINDER_ANCHORS
    if seconds_left <= anchors[0][0]:
        return random.uniform(*anchors[0][1:])
    for (near, low, high), (far, far_low, far_high) in zip(anchors, anchors[1:]):
        if seconds_left <= far:
            weight = (seconds_left - near) / (far - near)
            return random.uniform(low + (far_low - low) * weight,
                                  high + (far_high - high) * weight)
    return random.uniform(*anchors[-1][1:])


class Store:
    """Tasks, facts (text -> strength), chat history, screen notes and usage stats, saved atomically."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self._dirty = False
        self.data, needs_save = self._load()
        self._reminder_times: dict[int, tuple[str, bool, float]] = {}
        self.on_complete = None
        self._changes = threading.Condition(self.lock)
        self._revision = self._written_revision = 0
        self._pending = None
        self._write_error = None
        self._closing = False
        self._writer = threading.Thread(target=self._write_loop, name="mish-store-writer", daemon=True)
        self._writer.start()
        if needs_save:
            self.save()

    @staticmethod
    def _defaults() -> dict:
        return {"tasks": [], "reminders": [], "facts": {}, "chat_history": [], "stats": {},
                "next_id": 1, "activity": [], "last_decay": None}

    def _load(self) -> tuple[dict, bool]:
        """Return memory and whether startup needs to persist new or recovered data."""
        data = self._defaults()
        needs_save = True
        bak = self.path.with_suffix(".json.bak")
        for candidate in (self.path, bak):
            if candidate.exists():
                try:
                    saved = json.loads(candidate.read_text(encoding="utf-8"))
                    if not isinstance(saved, dict):
                        raise ValueError("memory must contain a JSON object")
                    needs_save = candidate == bak or not data.keys() <= saved.keys()
                    data.update(saved)
                    if candidate == bak:
                        log("memory restored from backup")
                    break
                except Exception as e:
                    log(f"memory load failed ({candidate.name}):", repr(e))
                    if candidate == self.path:
                        try:
                            self.path.replace(self.path.with_suffix(".broken.json"))
                        except OSError:
                            pass
        facts = data.get("facts")
        if isinstance(facts, list):                      # old format: a plain list of strings
            data["facts"] = {f: 3.0 for f in facts if isinstance(f, str)}
            needs_save = True
        elif not isinstance(facts, dict):
            data["facts"] = {}
            needs_save = True
        if not isinstance(data.get("reminders"), list):
            data["reminders"] = []
            needs_save = True
        return data, needs_save

    def _check_open(self):
        if self._closing:
            raise RuntimeError("The memory store is closing")

    def _queue_snapshot(self):
        payload = json.dumps(self.data, indent=2, ensure_ascii=False).encode("utf-8")
        self._revision += 1
        self._pending = (self._revision, payload)
        self._dirty = False
        self._changes.notify_all()
        return self._revision

    def _wait_written(self, revision: int, timeout: float):
        with self._changes:
            ready = self._changes.wait_for(
                lambda: self._written_revision >= revision
                or (self._write_error is not None and self._write_error[0] == self._revision),
                timeout,
            )
            if not ready:
                raise TimeoutError(f"Timed out saving memory revision {revision}")
            if self._written_revision < revision:
                raise OSError(f"Could not save memory revision {revision}") from self._write_error[1]

    def save(self, wait: bool = False, timeout: float = 10.0):
        """Queue the latest state. Synchronous callers must not hold store.lock."""
        with self._changes:
            self._check_open()
            revision = self._queue_snapshot()
        if wait:
            self._wait_written(revision, timeout)

    def close(self, timeout: float = 10.0):
        """Reject new mutations, write the final snapshot, and join the writer."""
        with self._changes:
            if not self._closing:
                self._queue_snapshot()
                self._closing = True
            revision = self._revision
        self._writer.join(timeout)
        if self._writer.is_alive():
            raise TimeoutError(f"Timed out draining memory revision {revision}")
        self._wait_written(revision, timeout=0)

    def _write_loop(self):
        while True:
            with self._changes:
                self._changes.wait_for(lambda: self._pending is not None or self._closing)
                if self._pending is None:
                    return
                revision, payload = self._pending
                self._pending = None
            try:
                self._write_snapshot(payload)
            except Exception as error:
                with self._changes:
                    self._write_error = (revision, error)
                    if revision == self._revision:
                        self._dirty = True
                    self._changes.notify_all()
                log("memory save failed:", repr(error))
            else:
                with self._changes:
                    self._written_revision = revision
                    self._write_error = None
                    self._changes.notify_all()

    def _write_snapshot(self, payload: bytes):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            try:
                shutil.copy2(self.path, self.path.with_suffix(".json.bak"))
            except OSError:
                pass
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self.path)

    def clear_history(self) -> int:
        with self.lock:
            self._check_open()
            count = len(self.data["chat_history"])
            self.data["chat_history"] = []
            self.save()
            return count

    def reschedule_task(self, task: dict, due: str):
        with self.lock:
            self._check_open()
            if any(item is task for item in self.data["tasks"]) and not task["done"]:
                task["due"] = due
                self.save()

    # ---- tasks ----------------------------------------------------------------
    def add_task(self, text: str, due: datetime | None = None):
        with self.lock:
            self._check_open()
            d = self.data
            if any(t["text"].lower() == text.lower() and not t["done"] for t in d["tasks"]):
                return None
            task = {
                "id": d["next_id"], "text": text, "done": False, "created": now_iso(),
                "due": due.isoformat(timespec="seconds") if due else None,
                "nags": 0, "last_nag": None,
            }
            d["next_id"] += 1
            d["tasks"].append(task)
            self.save()
            return task

    def resolve_task(self, ref: str):
        """A task by its number in the pending list (as shown by `tasks`) or by part of its text."""
        ref = ref.strip().lstrip("#").lower()
        pending = self.pending()
        if ref.isdigit():
            i = int(ref) - 1
            return pending[i] if 0 <= i < len(pending) else None
        return next((t for t in pending if ref in t["text"].lower()), None)

    def complete(self, task: dict):
        with self.lock:
            self._check_open()
            task["done"], task["done_at"] = True, now_iso()
            self.save()
        cb = self.on_complete
        if cb:
            try:
                cb(task)
            except Exception as e:
                log("on_complete failed:", repr(e))

    def delete(self, task: dict):
        with self.lock:
            self._check_open()
            if task in self.data["tasks"]:
                self.data["tasks"].remove(task)
                self.save()

    # ---- one-shot reminders (separate from tasks) ------------------------------
    def reminders(self) -> list[dict]:
        with self.lock:
            items = [r.copy() for r in self.data.get("reminders", [])]
        items.sort(key=lambda r: (_deadline_timestamp(r.get("at")) or float("inf"), r.get("id", 0)))
        return items

    def add_reminder(self, text: str, when: datetime) -> dict:
        clean = text.strip()
        with self.lock:
            self._check_open()
            rem = {
                "id": self.data["next_id"],
                "text": clean,
                "at": when.isoformat(timespec="seconds"),
                "created": now_iso(),
            }
            self.data["next_id"] += 1
            self.data.setdefault("reminders", []).append(rem)
            self.save()
            return rem.copy()

    def delete_reminder(self, ref: str | int) -> dict | None:
        with self.lock:
            self._check_open()
            rems = self.data.get("reminders", [])
            target = None
            if isinstance(ref, int):
                target = next((r for r in rems if r.get("id") == ref), None)
            else:
                ordered = sorted(rems, key=lambda r: (_deadline_timestamp(r.get("at")) or float("inf"), r.get("id", 0)))
                token = ref.strip().lstrip("#").lower()
                if token.isdigit():
                    idx = int(token) - 1
                    target = ordered[idx] if 0 <= idx < len(ordered) else None
                elif token:
                    target = next((r for r in ordered if token in r.get("text", "").lower()), None)
            if target is not None:
                rems.remove(target)
                self.save()
                return target.copy()
            return None

    def pop_due_reminders(self, now: float) -> list[dict]:
        due: list[dict] = []
        keep: list[dict] = []
        with self.lock:
            self._check_open()
            rems = self.data.get("reminders", [])
            for rem in rems:
                ts = _deadline_timestamp(rem.get("at"))
                if ts is not None and ts <= now:
                    due.append(rem.copy())
                else:
                    keep.append(rem)
            if due:
                self.data["reminders"] = keep
                self.save()
        due.sort(key=lambda r: (_deadline_timestamp(r.get("at")) or 0.0, r.get("id", 0)))
        return due

    def snooze_task(self, task_id: int) -> dict | None:
        with self.lock:
            self._check_open()
            for task in self.data["tasks"]:
                if task["id"] == task_id and not task["done"]:
                    task["reminder_snoozed_until"] = time.time() + TASK_SNOOZE_S
                    self._reminder_times.pop(task_id, None)
                    self.save()
                    return task.copy()
        return None

    def due_for_nag(self, now: float, *, reset: bool = False) -> list[tuple[dict, bool]]:
        """Seed or poll deadlines. Return snapshots with an overdue flag, oldest eligible first."""
        ready = []
        with self.lock:
            previous = {} if reset else self._reminder_times
            planned = {}
            for task in self.data["tasks"]:
                if task["done"]:
                    continue
                due = _deadline_timestamp(task.get("due"))
                if due is None or due - now > DEADLINE_REMINDER_ANCHORS[-1][0]:
                    continue
                snoozed_until = task.get("reminder_snoozed_until")
                snoozed = isinstance(snoozed_until, (int, float)) and snoozed_until > now
                overdue = due <= now
                nags = task.get("nags", 0)
                last_nag = _deadline_timestamp(task.get("last_nag")) if overdue and nags else None
                if overdue and (nags > MAX_RENAGS or (nags and last_nag is None)):
                    continue

                key = (task["due"], overdue)
                plan = previous.get(task["id"])
                if snoozed:
                    when = snoozed_until
                elif plan is not None and plan[:2] == key:
                    when = plan[2]
                elif not overdue:
                    when = now + _deadline_interval(due - now)
                elif reset:
                    when = now + RENAG_INTERVAL
                else:
                    when = now if last_nag is None else last_nag + RENAG_INTERVAL
                planned[task["id"]] = (*key, when)
                if when <= now:
                    ready.append((overdue, when, due, task.copy()))
            self._reminder_times = planned
        ready.sort(key=lambda item: (not item[0], item[1], item[2], item[3]["id"]))
        return [(task, overdue) for overdue, _, _, task in ready]

    def mark_nagged(self, snapshot: dict, overdue: bool, now: float) -> bool:
        """Claim one planned reminder if the task has not changed since polling."""
        task_id = snapshot["id"]
        with self.lock:
            self._check_open()
            plan = self._reminder_times.get(task_id)
            if plan is None or plan[:2] != (snapshot["due"], overdue) or plan[2] > now:
                return False
            task = next((item for item in self.data["tasks"] if item["id"] == task_id), None)
            if task is None or task["done"] or task["due"] != snapshot["due"]:
                return False
            if overdue:
                self._reminder_times[task_id] = (*plan[:2], now + RENAG_INTERVAL)
                task["nags"] = task.get("nags", 0) + 1
                task["last_nag"] = datetime.fromtimestamp(now).isoformat(timespec="seconds")
                self.save()
            else:
                due = _deadline_timestamp(task["due"])
                self._reminder_times[task_id] = (*plan[:2], now + _deadline_interval(due - now))
            return True

    # ---- facts ----------------------------------------------------------------
    def facts_sorted(self) -> list:
        """[(fact, strength)] strongest first. The numbers shown by `facts` and used by `forget` come from here."""
        with self.lock:
            return sorted(self.data["facts"].items(), key=lambda kv: kv[1], reverse=True)

    def _add_fact(self, text: str, strength: float = 3.0):
        with self.lock:
            self._check_open()
            facts = self.data["facts"]
            facts[text] = facts.get(text, 0.0) + strength
            self.data["facts"] = dict(self.facts_sorted()[:FACT_LIMIT])
            self.save()

    def forget_fact(self, ref: str):
        """Forget a fact by its number in `facts` or by part of its text. Returns the fact, or None."""
        with self.lock:
            self._check_open()
            items = self.facts_sorted()
            ref = ref.strip().lower()
            if ref.isdigit():
                i = int(ref) - 1
                fact = items[i][0] if 0 <= i < len(items) else None
            else:
                fact = next((f for f, _ in items if ref in f.lower()), None)
            if fact:
                del self.data["facts"][fact]
                self.save()
            return fact

    def decay_facts(self, days: int = 1):
        with self.lock:
            self._check_open()
            kept = {f: s - days for f, s in self.data["facts"].items() if s - days > 1.0}
            self.data["facts"] = kept
            self.save()

    def run_daily_decay(self):
        """Fade unused facts by 1 per day. The last run is stored, so it survives restarts and long gaps."""
        with self.lock:
            self._check_open()
            today = date.today()
            try:
                last = date.fromisoformat(self.data.get("last_decay") or "")
            except ValueError:
                last = today
            if today > last:
                self.decay_facts(min((today - last).days, 30))
            if self.data.get("last_decay") != today.isoformat():
                self.data["last_decay"] = today.isoformat()
                self.save()

    # ---- chat history, screen notes, usage stats ------------------------------
    def add_exchange(self, question: str, answer: str):
        with self.lock:
            self._check_open()
            self.data["chat_history"] = self.data["chat_history"][-10:] + [
                {"role": "user", "content": question},
                {"role": "assistant", "content": answer},
            ]
            self.save()

    def add_activity(self, text: str):
        with self.lock:
            self._check_open()
            self.data["activity"] = (self.data["activity"] + [{"t": now_iso(), "text": text}])[-ACTIVITY_KEEP:]
            self.save()

    def today_stats(self) -> dict:
        with self.lock:
            day = date.today().isoformat()
            stats = self.data["stats"]
            if day not in stats:
                empty = {"work": 0.0, "slack": 0.0, "neutral": 0.0, "apps": {}}
                if self._closing:
                    return empty
                stats[day] = empty
                for old in sorted(stats)[:-STATS_KEEP_DAYS]:
                    del stats[old]
            return stats[day]

    def record_usage(self, app: str, category: str, secs: float):
        with self.lock:
            self._check_open()
            s = self.today_stats()
            s[category] += secs
            s["apps"][app] = s["apps"].get(app, 0.0) + secs
            self._dirty = True

    def add_fact(self, text: str, strength: float = 3.0):
        with self.lock:
            self._check_open()
            previous = self.data.get("fact_touched")
            if not isinstance(previous, dict):
                previous = {}
            updated = {fact: previous[fact] for fact in self.data["facts"] if fact in previous}
            updated[text] = time.time()
            self.data["fact_touched"] = updated
            self._add_fact(text, strength)

    def pending(self) -> list[dict]:
        """Return ranked live task objects for commands and sync updates."""
        with self.lock:
            tasks = [(task, task.copy()) for task in self.data["tasks"] if not task["done"]]
        tasks.sort(key=lambda item: _task_order(item[1]))
        return [task for task, _ in tasks]

    def relevant_facts(self, query: str, limit: int = 3) -> list[dict]:
        words = _keywords(query)
        if not words or limit <= 0:
            return []
        with self.lock:
            facts = list(self.data["facts"].items())
            touched = self.data.get("fact_touched")
            touched = dict(touched) if isinstance(touched, dict) else {}

        matches = []
        for text, strength in facts:
            overlap = len(words & _keywords(text))
            if overlap:
                updated = touched.get(text, 0)
                recent = updated if isinstance(updated, (int, float)) else 0
                matches.append((overlap, strength, recent, text))
        matches.sort(reverse=True)
        return [{"text": text, "strength": strength} for _, strength, _, text in matches[:limit]]

    def pending_snapshot(self) -> list[dict]:
        with self.lock:
            tasks = [task.copy() for task in self.data["tasks"] if not task["done"]]
        return sorted(tasks, key=_task_order)

    def relevant_tasks(self, query: str, limit: int = 3) -> list[dict]:
        if limit <= 0:
            return []
        pending = self.pending_snapshot()
        words = _keywords(query)
        if len(pending) <= 1 or not words or limit == 1:
            return pending[:1]

        selected = pending[:1]
        for task in pending[1:]:
            if words & _keywords(f"{task['text']} {task_source(task)}"):
                selected.append(task)
                if len(selected) == limit:
                    break
        return selected


class _LegacyStore(Store):
    """Keep the original win_utils.Store task ordering and fact insertion."""

    def pending(self) -> list:
        with self.lock:
            return sorted((t for t in self.data["tasks"] if not t["done"]),
                          key=lambda t: (t["due"] is None, t["due"] or "", t["id"]))

    def add_fact(self, text: str, strength: float = 3.0):
        self._add_fact(text, strength)
