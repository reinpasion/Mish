# Mish Roadmap to 1.0.0

Current baseline: `v0.7.0`  
Target platform: 64-bit Windows 11, CPU-only laptop (Intel i5-1135G7 / 8 GB RAM)  
Distribution target: Standalone Windows `.exe` (GGUF model downloaded separately)

## Product Definition (1.0.0)

Mish 1.0 is a lightweight, local-first Windows 11 desktop companion for **focus, task/deadline tracking, and quick on-demand offline chat**. Routine ambient reactions, timers, and commands run deterministically with zero LLM RAM; the local GGUF loads only on demand and unloads cleanly under idle or heavy system load.

### In Scope for 1.0.0
- Expressive floating mascot + top-edge notch / Dynamic Island (`UpdateLayeredWindow`, clean multi-monitor & DPI behavior).
- Focus & Pomodoro timers, activity awareness, annoyance/mood profiles (`work`, `neutral`, `chill`), and `canned_lines.json` reactions.
- Local tasks, reminders, facts/memory, `!open` app launcher, `!read` file inspection, and `Alt+M` chat with on-demand local GGUF (separate download).
- Read-only external deadline/alert sync: **Blackboard** (iCal) and **Google** (Calendar + Gmail alerts).
- Unified `MishPanel` (Home, Tasks, Connections, Memory, Recent, Settings) and system tray.
- Standalone Windows `.exe` release (with separate GGUF download + clear first-run model setup).

### Explicitly Parked Until 1.1+ (Feature Freeze)
Do not add or expand these until `1.0.0` ships:
- **Microsoft integration** (Outlook / To Do / `msal`).
- **Screen vision** (Ollama / `moondream` / `observe_loop` / "Look at Screen" menu items).
- **Voice / TTS** (`mish/voice.py`, `MISH_VOICE=1`).
- **Autonomous email sending** (`oversleep_failsafe`, scheduled emails, `!mail`).
- New animations, eye packs, skins, or `!` bang commands outside bug fixes.

---

## Milestones

### Phase 0 — `v0.6.1`: Baseline & Checkpoint *(Done)*
*Goal: Commit a clean checkpoint and stop drifting on an uncommitted working tree.*

- Smoke-test and commit the current working tree changes (`MishPanel`, token-budget fix, nudges pause, `GoogleSync` lock hardening, `_LayeredSurface` cleanup, `.gitignore`, docs).
- Sync stale docs: update `docs/version.md` (`0.6.1`) and `AGENTS.md` baseline version, and link `docs/roadmap.md` from `README.md`.
- Add `requirements.txt` / `pyproject.toml` pinning exact runtime dependencies (and explicitly decide on `windnd` vs file-picker).
- **Exit gate:** Clean `git status`, reproducible fresh venv install, app launches and exits cleanly.

### Phase 1 — `v0.7.0`: Kill Ghosting, Motion Trails & Multi-Monitor Offset *(Done)*
*Goal: Fix the rendering foundation permanently instead of adding rollback bandages.*

- **Per-Monitor DPI v2:** Replace `SetProcessDpiAwareness(1)` with Per-Monitor DPI v2 and route all mascot/notch/bubble positioning through Win32 (`GetWindowRect`, `GetCursorPos`, `MonitorFromPoint`/`MonitorFromWindow`), eliminating negative-coordinate Tk `geometry(f"+{x}+{y}")` bugs and primary-screen assumptions (`snap_to_center_punish`, `start_errand`, `DynamicSpeechBubble._place_near`).
- **Eliminate drag & morph trails:**
  - Stop calling `root.geometry()` alongside `UpdateLayeredWindow` on every drag tick, and pause competing `animate_loop()` redraws while actively dragging.
  - Replace per-frame DIB reallocation (`CreateDIBSection` every 16 ms) and end-of-morph `root.geometry()` snaps with a fixed-bounds layered staging surface (relying on native `alpha=0` click-through) or single-owner Win32 positioning so the HWND never fights Tk geometry mid-morph.
- **Delete legacy dual renderer:** Remove `RobotFaceWindow`'s dead Tk-Canvas / `-transparentcolor` / `btn_gear` / `tk.Menu` stack so `LayeredMishWindow` stands alone without `_wma_proxy` hacks.
- **Exit gate:** Zero motion trails, stuck frames, or offsets across 50× float↔handle↔island morphs, fast dragging across mixed-DPI multi-monitor setups (e.g., 125% laptop + 100% external), `Alt+M` summon, speech bubbles, sleep/wake, and fullscreen apps.

### Phase 2 — `v0.8.0`: De-Monolith, Dependency Diet & Test Safety Net
*Goal: Make the codebase safe to change and light enough to freeze cleanly into an `.exe`.*

- **Split monoliths along clear module boundaries:**
  - `mish/ui.py` (~4,259 lines) → `surface.py` (layered renderer & sprites), `widgets.py` (Pillow UI controls), `panels.py` (`MishPanel`, Tasks, Connections, Settings, DevConsole), `app.py` (tray, hotkey, startup/shutdown).
  - `mish/brain.py` (~2,442 lines) → `llm.py` (GGUF lifecycle & token budget), `commands.py` (deterministic router & `!` commands), `companion.py` (mood/profiles/focus/ambient loops), `settings.py`.
  - Move `Store` completely out of `mish/win_utils.py` into `mish/store.py`.
- **Prune parked scope & heavy packages:**
  - Remove dead Vision menu items / `observe_loop` startup, park Microsoft/voice/auto-email code paths from default startup, and replace `APScheduler` + `SQLAlchemy` with a tiny built-in polling thread for Blackboard + Google sync (major RAM & `.exe` size reduction).
- **Add headless `pytest` suite (no Tk or GGUF needed):**
  - Deterministic command routing (verify `!open`, focus timers, tasks never wake GGUF).
  - `canned_lines.json` lookup order, `[slot]` grammar, and required event keys.
  - `Store` task ordering, snoozing, nag cadence, fact decay, and atomic persistence.
  - `Brain` prompt token-budget fitting (`768` lite / `1536` main) and `clean_reply`.
  - `Settings._clean` validation and corrupt JSON recovery.
- **Exit gate:** No source file > ~800 lines, `pytest` passes in <5 s, all locks and runtime boundaries from `docs/architecture.md` preserved.

### Phase 3 — `v0.9.0` (Beta): Daily-Driver Polish & Hardware Budget
*Goal: Prove stability on target hardware before packaging.*

- **Zero-LLM & separate-model UX:** Clear first-run status when no `.gguf` is present (Mish works fully for focus, tasks, and canned reactions), plus a Settings file picker / folder opener and direct link to download `MishV6`, with readable errors for invalid/corrupt GGUF files.
- **Measured hardware budget (i5-1135G7 / 8 GB RAM):**
  - Idle docked (brain off): <1% CPU, <100 MB RAM, no constant disk writes.
  - Verify heavy-mode unload under RAM/CPU spikes and 15-minute idle GGUF unload with zero UI stalls.
- **Google & Blackboard reliability:** Clear, non-spammy UI status for expired OAuth tokens, missing `credentials.json`, invalid `.ics` URLs, or offline network.
- **Shutdown & UI audit:** Unify help text, context menu (including dock/undock access), tray menu, and `MishPanel`. Verify zero orphan tray icons or corrupt `memory.json`/`settings.json` on exit or Windows logoff.
- **Exit gate:** **7-day dogfood run** — daily use for one week with zero crashes, zero ghosting/offset regressions, and zero manual restarts.

### Phase 4 — `v1.0.0`: Standalone `.exe` Packaging & Release
*Goal: Anyone on Windows 11 can download, install/run Mish without Python, and optionally drop in a GGUF.*

- **Build pipeline:** Reproducible PyInstaller spec (handling `llama_cpp` CPU DLLs, `canned_lines.json`, `assets/`, and `pywin32` hidden imports cleanly).
  - Deliver a Windows `.exe` installer (e.g., Inno Setup `Mish-Setup-1.0.0.exe` wrapping the fast `--onedir` app — avoids `--onefile` `%TEMP%` extraction slowdowns, DLL path fragility, and heavy Defender false positives) plus optional portable zip with `portable.flag`.
- **Fresh-machine smoke test:** Run the built `.exe` on a clean Windows 11 environment without Python installed: launch → dock/undock → focus timer → tasks → Blackboard/Google sync → drop in `MishV6` GGUF → `Alt+M` chat → clean quit.
- **Release polish:** Final pass on `README.md`, `docs/architecture.md`, `docs/version.md`, `CHANGELOG.md`, SmartScreen note for unsigned binary, and tagged GitHub Release `v1.0.0`.
- **Exit gate:** Fresh Windows 11 install passes the full smoke test end-to-end with zero console popups or crashes.
