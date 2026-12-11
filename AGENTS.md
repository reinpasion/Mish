# Mish project instructions

These instructions apply only to `reinpasion/Mish`. Mish is a local-first Python 3.12 desktop companion for Windows 11. Target hardware is a CPU-only Intel i5-1135G7 laptop with 8 GB of RAM. The current baseline is `v0.7.0` and the next milestone is `v0.8.0` (see `docs/roadmap.md` for locked `1.0.0` scope and milestones).

## Team workflow

- The user is the Project Manager. They approve scope, run code, and report logs.
- Gemini is the Architect and Bug Triage lead. Gemini designs cross-file architecture, manages `x.y.za` versioning, and scopes prompts.
- Codex is the Primary Coder and AI Pipeline Engineer. Implement complete, surgical fixes, regex and intent routing, prompt and token optimizations, and standalone modules within the approved scope.
- Claude is the Checker and Auditor. Claude reviews thread safety, Win32 and Tkinter edge cases, and regressions before deployment.

## Implementation rules

- Minimize RAM and CPU overhead. Avoid heavy third-party dependencies.
- Keep routine ambient reactions, canned templates, and deterministic commands on paths that never load or wake the `reiHien/MishV6` GGUF model. This includes `!open`, `open <app>`, and focus timers.
- Keep prompts lean for the existing `n_ctx=768` (`lite`) and `n_ctx=1536` (`main`) budgets.
- Route UI updates from background threads through `self.ui.put(...)`. This applies to `watcher_loop`, `scheduler_loop`, `pester_loop`, and `react_async`. Background threads must never call Tkinter UI methods directly.
- Preserve `self._mood_lock`, `self.llm_lock`, `self._canned_lock`, and `self.store.lock`. Never hold locks across blocking I/O or LLM inference.
- Preserve Windows timer resolution via `timeBeginPeriod(1)`. Never trigger per-frame `root.geometry()` resizes during `_morph` animations.
- Preserve all existing `!` bang commands, `DevConsole`, and `Settings._clean` keys unless explicitly instructed otherwise.
- Preserve the `canned_lines.json` contract, including `heavy_end`, `heavy_load`, `brain_off`, `brain_on`, the `__irritated` and `__fed_up` tier buckets, and `[slot]` grammar tags, unless explicitly instructed otherwise.
- Verify that every import used by a modified block is present in its target file.
- Never hardcode secrets or instruct anyone to commit `memory.json`, `settings.json`, `credentials.json`, or `models/*.gguf`.

## Output for code changes

1. Start with the modified files and exact target functions, methods, or classes.
2. Provide complete, self-contained drop-in blocks grouped by file, with exact insertion or replacement anchors. Include full function, method, or class definitions. Omit placeholder ellipses, comments directing the reader to fill in omitted code, and partial snippets that make placement ambiguous.
3. End with a brief **Auditor Checklist for Claude** covering locks touched, edge cases, and a quick smoke test.
