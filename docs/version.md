# Mish version history

The app version comes from `__version__` in [mish/config.py](../mish/config.py). Add confirmed release notes here when a version ships.

| Version | Recorded change |
|---|---|
| `0.8.0` | Split the desktop and companion modules, consolidated Store persistence, and added 64 headless tests. Replaced APScheduler and SQLAlchemy with Blackboard and Google polling and removed parked Microsoft, auto-email, screen vision, and voice code. |
| `0.7.0` | Rendering overhaul: fixed-size transparent dock canvas (`408×160`) with zero per-frame morph resizes, NULL-DC move-only dragging with live eye animation, Per-Monitor DPI v2 + Win32 multi-monitor coordinates, and removal of the legacy `RobotFaceWindow` Tk-Canvas stack. |
| `0.6.1` | Unified `MishPanel` for Tasks/Connections/Settings, smarter prompt token-budget trimming, nudge pause support, safer Google token & scheduler handling, `_LayeredSurface` cleanup, `requirements.txt`, and locked `1.0.0` roadmap. |
| `0.6.00` | The 0.6 update touched command handling, task storage, integrations, and the desktop UI, and introduced a voice module. Commit `66bf0b2`. |
| `0.5.70` | The faster-startup update reworked startup across the companion, desktop UI, and integrations. Commit `5d33c8d`. |
