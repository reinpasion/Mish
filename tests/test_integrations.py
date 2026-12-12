import json
import queue
import threading
from time import monotonic
from unittest.mock import Mock

import pytest

from mish.integrations import scheduler


@pytest.fixture
def hub(isolated_data_dir):
    hub = scheduler.AutomationHub(Mock(), queue.Queue())
    assert hub.base_dir == isolated_data_dir
    try:
        yield hub
    finally:
        hub.shutdown()


def test_legacy_integration_config_keeps_supported_settings(isolated_data_dir):
    supported = {
        "blackboard_ics_url": "https://calendar.example.invalid/feed.ics",
        "gmail_query": "is:unread",
    }
    previous = {
        **supported,
        "microsoft_client_id": "legacy-client",
        "scheduled_emails": [{"id": "legacy-job"}],
        "oversleep_failsafe": {"enabled": True},
    }
    path = isolated_data_dir / "integrations.json"
    path.write_text(json.dumps(previous), encoding="utf-8")

    hub = scheduler.AutomationHub(Mock(), queue.Queue())
    assert hub.cfg == supported
    assert hub.bb.ics_url == supported["blackboard_ics_url"]
    assert json.loads(path.read_text(encoding="utf-8")) == previous


def test_status_reflects_local_feed_and_oauth_files(hub):
    assert hub.status() == {
        "bb_url": "",
        "bb_connected": False,
        "bb_count": 0,
        "bb_error": "",
        "google_has_creds": False,
        "google_connected": False,
        "google_error": "",
    }
    url = "https://calendar.example.invalid/feed.ics"
    hub.set_blackboard_url(url)
    hub.google.creds_file.write_text('{"installed": {}}', encoding="utf-8")
    hub.google.token_file.write_text('{"refresh_token":', encoding="utf-8")
    assert hub.status()["google_has_creds"]
    assert not hub.status()["google_connected"]

    hub.google.token_file.write_text('{"refresh_token": "local-test-token"}', encoding="utf-8")
    assert hub.status() == {
        "bb_url": url,
        "bb_connected": True,
        "bb_count": 0,
        "bb_error": "",
        "google_has_creds": True,
        "google_connected": True,
        "google_error": "",
    }


def test_poller_starts_once_and_shuts_down_promptly(hub, monkeypatch):
    started = threading.Event()
    sync = Mock(side_effect=started.set)
    alerts = Mock()
    monkeypatch.setattr(hub, "sync_all_deadlines", sync)
    monkeypatch.setattr(hub, "poll_alerts", alerts)

    hub.start()
    assert started.wait(timeout=1)
    worker = hub._poller
    hub.start()

    assert worker is hub._poller
    assert worker.daemon and worker.is_alive()
    sync.assert_called_once_with()
    alerts.assert_not_called()

    before = monotonic()
    hub.shutdown()
    assert monotonic() - before <= 1.5
    assert hub._stop_event.is_set()
    assert not worker.is_alive()
    assert getattr(scheduler, "_ACTIVE_HUB", None) is None
