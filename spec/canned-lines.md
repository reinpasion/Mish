# Canned lines

`canned_lines.json` supplies built-in reactions and fallback replies independently of the GGUF model. `Mish._load_canned()` and `Mish._canned()` in [mish/brain.py](../mish/brain.py) load the file and select the reply.

## File format and lookup

- Write a UTF-8 JSON object keyed by event name. Use an array of non-empty strings for each event. The picker also accepts a single string.
- Mish tries the file in the writable data directory first, then the bundled file. The first file that loads overlays the built-in profile defaults.
- For an event, Mish checks `<event>__<profile>` first, then `<event>__irritated` or `<event>__fed_up` when that tier is active, then the plain `<event>` bucket. `gaming` can also fall back to `slacking`.
- A bucket with no usable lines falls through to the next candidate. If no candidate supplies a line, the picker returns an empty string and the caller can supply a fallback.

## Template syntax

- Square-bracket grammar slots such as `[slot]` use the slot grammar in `mish/brain.py`.
- Curly-brace placeholders use runtime values. The recognized names are `{app}`, `{task}`, `{due}`, `{mins}`, and `{tier}`.
- Preserve event keys used by runtime transitions, including `heavy_end`, `heavy_load`, `brain_off`, and `brain_on`, and preserve existing `__irritated` and `__fed_up` variants.
