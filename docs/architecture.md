# Mish architecture

Mish is a Windows desktop companion. Tkinter handles the interface. Background workers handle ambient reactions, timers, and local chat. The desktop app targets Python 3.12 on Windows 11 and CPU-only hardware.

## Startup and command flow

1. `mish.pyw` sets up DLL search paths for frozen builds before importing the desktop app. `mish.ui.main()` handles startup and starts the Tk event loop.
2. `Mish._route_input()` in `mish/brain.py` handles commands and other deterministic replies before sending ordinary chat to the local model. Keep app launching and focus timers on this deterministic path.
3. Background workers publish interface events through `self.ui.put(...)`. The Tk thread consumes those events and updates the windows.

## Module responsibilities

| Area | File or folder | Responsibility |
|---|---|---|
| Desktop UI | `mish/ui.py` | Windows, panels, hotkey handling, tray, and animation rendering |
| Animation | `mish/eyes.py` | Eye geometry, expression selection, and motion |
| Companion behavior | `mish/brain.py` | Intent routing, focus and ambient behavior, canned replies, settings, and GGUF inference |
| Tasks and memory | `mish/store.py`, `mish/win_utils.py` | Task helpers and the underlying persistent store |
| Windows services | `mish/win_utils.py` | Window and idle detection, app launching, layered surfaces, and logging |
| Voice | `mish/voice.py` | Speech playback |
| Configuration | `mish/config.py` | Runtime defaults, version, and data directory resolution |
| Integrations | `mish/integrations/` | Provider connections, deadline sync, and scheduled jobs |

## Files and local data

- `mish.pyw`, `canned_lines.json`, and `models/` sit at the project root. The [canned lines specification](../spec/canned-lines.md) describes how Mish resolves template files.
- `mish/config.py` resolves the writable data directory to `~/Documents/Mish` by default. A `portable.flag` beside the launcher or frozen executable selects the adjacent `MishData/` folder.
- Settings, memory, logs, provider credentials and tokens, and scheduler data live in the writable data directory. Keep them and downloaded GGUF models out of Git.

## Runtime boundaries

- Send background updates through the UI queue. Tkinter calls belong on the UI thread.
- Preserve the mood, LLM, canned reply, and store locks. Keep blocking I/O and inference outside locked state updates.
- Preserve `timeBeginPeriod(1)` and keep per-frame `root.geometry()` calls out of `_morph`.
- Keep routine ambient reactions and deterministic commands independent of GGUF loading. Preserve the 768-token lite and 1,536-token main context budgets.
