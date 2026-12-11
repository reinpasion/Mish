# Mish architecture

Mish is a Windows desktop companion. Tkinter handles the interface. Background workers handle ambient reactions, timers, and local chat. The desktop app targets Python 3.12 on Windows 11 and CPU-only hardware.

## Startup and command flow

1. `mish.pyw` sets up DLL search paths for frozen builds, then calls `mish.ui.main()`. The facade exposes `mish.app.main()`, which starts the Tk event loop.
2. `Mish._route_input()` in `mish/commands.py` handles deterministic replies before sending ordinary chat to the local model. App launching and focus timers use this path.
3. Background workers publish interface events through `self.ui.put(...)`. The Tk thread consumes those events and updates the windows.

## Module responsibilities

| Area | File or folder | Responsibility |
|---|---|---|
| Desktop entry point | `mish/app.py`, `mish/ui.py` | Startup, global hotkey, tray, and desktop compatibility imports |
| Mascot window | `mish/surface.py`, `mish/surface_motion.py`, `mish/sprites.py` | Layered window, input, motion, dock transitions, and sprite composition |
| Desktop controls | `mish/ui_primitives.py`, `mish/theme.py`, `mish/widgets.py` | Palette, text metrics, popups, and Pillow-rendered widgets |
| Panels | `mish/panels.py`, `mish/dev_console.py` | MishPanel and DevConsole |
| Animation | `mish/eyes.py` | Eye geometry, expression selection, and motion |
| Companion behavior | `mish/companion.py`, `mish/brain.py` | State, mood, timers, background workers, and companion compatibility imports |
| Commands and replies | `mish/commands.py`, `mish/canned.py` | Intent routing, deterministic commands, and canned reply selection |
| Model and preferences | `mish/llm.py`, `mish/settings.py` | GGUF lifecycle, prompt budgets, reply cleanup, and settings validation |
| Tasks and memory | `mish/store.py` | Task ordering, reminders, facts, history, and persistence |
| Windows services and logging | `mish/win_utils.py`, `mish/local_io.py` | Window and idle detection, app launching, native layered surfaces, and logging |
| Configuration | `mish/config.py` | Runtime defaults, version, and data directory resolution |
| Integrations | `mish/integrations/` | Blackboard and Google connections, deadline sync, and alert polling |

## Files and local data

- `mish.pyw`, `canned_lines.json`, and `models/` sit at the project root. The [canned lines specification](../spec/canned-lines.md) describes how Mish resolves template files.
- `mish/config.py` resolves the writable data directory to `~/Documents/Mish` by default. A `portable.flag` beside the launcher or frozen executable selects the adjacent `MishData/` folder.
- Settings, memory, logs, provider credentials and tokens, and sync state live in the writable data directory. Keep them and downloaded GGUF models out of Git.

## Runtime boundaries

- Send background updates through the UI queue. Tkinter calls belong on the UI thread.
- Preserve the mood, LLM, canned reply, and store locks. Keep blocking I/O and inference outside locked state updates.
- Preserve `timeBeginPeriod(1)` and keep per-frame `root.geometry()` calls out of `_morph`.
- Keep routine ambient reactions and deterministic commands independent of GGUF loading. Preserve the 768-token lite and 1,536-token main context budgets.
