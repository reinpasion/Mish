from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from time import monotonic

from ..config import user_data_dir
from ..win_utils import log
from .blackboard import BlackboardSync
from .google_sync import GoogleSync


class AutomationHub:
    def __init__(self, store, ui_queue):
        self.store = store
        self.ui = ui_queue
        self.base_dir = user_data_dir()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.base_dir / "integrations.json"
        self.cfg = self._load_config()

        self.bb = BlackboardSync(self.cfg.get("blackboard_ics_url", ""), self.base_dir / "bb_synced.json")
        self.google = GoogleSync(self.base_dir)

        self._stop_event = threading.Event()
        self._ready = threading.Condition()
        self._poller: threading.Thread | None = None
        self._provider_busy = False

    def _load_config(self) -> dict:
        default = {
            "blackboard_ics_url": "",
            "gmail_query": "is:unread newer_than:1d (urgent OR deadline OR exam OR assignment)",
        }
        if not self.cfg_path.exists():
            self.cfg_path.write_text(json.dumps(default, indent=2), encoding="utf-8")
            return default
        try:
            saved = json.loads(self.cfg_path.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                raise ValueError("integrations config must be a JSON object")
            return {**default, **{key: saved[key] for key in default if key in saved}}
        except (OSError, ValueError, TypeError) as error:
            log("hub: invalid integrations.json, using defaults:", repr(error))
            return default

    def save_config(self):
        self.cfg_path.write_text(json.dumps(self.cfg, indent=2), encoding="utf-8")

    def set_blackboard_url(self, url: str):
        self.cfg["blackboard_ics_url"] = url.strip()
        self.bb.ics_url = url.strip()
        self.save_config()

    def open_config_file(self):
        try:
            os.startfile(str(self.cfg_path))
        except Exception as e:
            log("hub: open_config_file failed:", repr(e))

    def status(self) -> dict:
        """Inspect saved credentials without invoking the auth client."""
        google_connected = False
        try:
            token = json.loads(self.google.token_file.read_text(encoding="utf-8"))
            google_connected = bool(token.get("refresh_token") or token.get("token"))
        except (AttributeError, OSError, ValueError):
            pass

        return {
            "bb_url": self.bb.ics_url,
            "bb_connected": bool(self.bb.ics_url),
            "bb_count": len(self.bb._seen),
            "bb_error": self.bb.last_error,
            "google_has_creds": self.google.creds_file.exists(),
            "google_connected": google_connected,
            "google_error": self.google.last_error,
        }

    def install_google_creds(self, src_path: str) -> tuple[bool, str]:
        try:
            data = json.loads(Path(src_path).read_text(encoding="utf-8"))
            if "installed" not in data and "web" not in data:
                return False, "Not a valid Google OAuth client JSON."
            self.google.creds_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return True, "Saved credentials.json!"
        except Exception as e:
            return False, f"Invalid JSON: {e}"

    def disconnect_google(self):
        self.google.disconnect()

    def start(self):
        """Start one polling worker for this hub's lifetime."""
        with self._ready:
            if self._poller is not None or self._stop_event.is_set():
                return
            poller = threading.Thread(target=self._poll_loop, name="mish-integrations", daemon=True)
            poller.start()
            self._poller = poller

    def shutdown(self):
        with self._ready:
            self._stop_event.set()
            self._ready.notify_all()
            poller = self._poller
        if poller is not None and poller is not threading.current_thread():
            poller.join(timeout=1.5)

    def _poll_loop(self):
        started = monotonic()
        jobs = [
            (self.sync_all_deadlines, 900, started),
            (self.poll_alerts, 300, started + 300),
        ]
        while not self._stop_event.is_set():
            for index, (action, interval, due) in enumerate(jobs):
                if self._stop_event.is_set():
                    return
                now = monotonic()
                if now < due:
                    continue
                # Skip missed ticks if a provider call runs long.
                jobs[index] = action, interval, now + interval
                try:
                    action()
                except Exception as error:
                    if not self._stop_event.is_set():
                        log("hub: polling job failed:", action.__name__, repr(error))

            next_due = min(due for _, _, due in jobs)
            self._stop_event.wait(max(0.0, next_due - monotonic()))

    @contextmanager
    def _provider_operation(self):
        """Reserve sync state for one operation while leaving the lock free during I/O."""
        with self._ready:
            self._ready.wait_for(lambda: self._stop_event.is_set() or not self._provider_busy)
            allowed = not self._stop_event.is_set()
            if allowed:
                self._provider_busy = True
        try:
            yield allowed
        finally:
            if allowed:
                with self._ready:
                    self._provider_busy = False
                    self._ready.notify_all()

    def sync_now_async(self, announce_empty: bool = True):
        def work():
            try:
                added = self.sync_all_deadlines(silent=True)
            except Exception as error:
                if not self._stop_event.is_set():
                    log("hub: manual sync failed:", repr(error))
                    self.ui.put(("say", "Deadline sync could not complete.", "sad"))
                return
            if self._stop_event.is_set():
                return
            if added:
                preview = ", ".join(added[:2]) + (f" (+{len(added) - 2} more)" if len(added) > 2 else "")
                self.ui.put(("say", f"Synced {len(added)} new deadline(s): {preview}", "happy"))
            elif announce_empty:
                errors = [err for err in (self.bb.last_error, self.google.last_error) if err]
                if errors:
                    self.ui.put(("say", f"Sync issue: {' '.join(errors)}", "sad"))
                else:
                    self.ui.put(("say", "All Blackboard & Google deadlines are up to date.", "neutral"))
        threading.Thread(target=work, daemon=True).start()

    def connect_google_async(self):
        def work():
            if self._stop_event.is_set():
                return
            ok, msg = self.google.authorize_interactive()
            if self._stop_event.is_set():
                return
            self.ui.put(("say", msg, "happy" if ok else "sad"))
            if ok:
                try:
                    self.sync_all_deadlines()
                except Exception as error:
                    if not self._stop_event.is_set():
                        log("hub: post-sign-in sync failed:", repr(error))
        threading.Thread(target=work, daemon=True).start()

    def sync_all_deadlines(self, silent: bool = False) -> list[str]:
        with self._provider_operation() as allowed:
            if not allowed:
                return []
            added = self.bb.sync(self.store)
            if not self._stop_event.is_set():
                added.extend(self.google.sync_calendar_deadlines(self.store))
        if added and not silent and not self._stop_event.is_set():
            preview = ", ".join(added[:2]) + (f" (+{len(added) - 2} more)" if len(added) > 2 else "")
            self.ui.put(("say", f"Synced {len(added)} new deadline(s): {preview}", "curious"))
        return added

    def poll_alerts(self):
        with self._provider_operation() as allowed:
            if not allowed:
                return
            self.google.check_imminent_events(self.ui, minutes_ahead=15)
            if not self._stop_event.is_set():
                self.google.poll_priority_gmail(self.ui, self.cfg.get("gmail_query", ""))
