"""Local model lifecycle, prompt budgets, and reply cleanup."""
from __future__ import annotations

import gc
import os
import re
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .config import (
    BRAIN_CTX,
    BRAIN_CTX_LITE,
    BRAIN_IDLE_UNLOAD_S,
    CONTEXT_CHARS_LITE,
    CONTEXT_CHARS_MAIN,
    DATA_DIR,
    EVENT_INSTRUCTIONS,
    MODEL_GLOB,
    OPEN_RULE,
    PERSONA,
    PROFILES,
    RULES,
    user_data_dir,
)
from .local_io import log
from .store import task_due
from .win_utils import bundle_dir, fmt_dur


def _brain_mode(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    value = {"main": "on", "lite": "auto"}.get(value, value)
    return value if value in ("auto", "on", "off") else None


MISH_MODEL_URL = "https://huggingface.co/reiHien/MishV6"


def install_model(src_path: str | Path, dest_dir: Path | None = None) -> tuple[bool, str]:
    """Validate and atomically copy a user-selected .gguf file into the models folder."""
    src = Path(src_path)
    if src.suffix.lower() != ".gguf":
        return False, "Please choose a .gguf model file."
    try:
        if not src.is_file() or src.stat().st_size <= 0:
            return False, "Selected .gguf file is missing or empty."
        models_dir = Path(dest_dir) if dest_dir is not None else (user_data_dir() / "models")
        models_dir.mkdir(parents=True, exist_ok=True)
        dst = models_dir / src.name
        if src.resolve() == dst.resolve():
            return True, f"Using {dst.name}."
        tmp = dst.with_suffix(".gguf.tmp")
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return True, f"Installed {dst.name}."
    except OSError as error:
        log("brain: model install failed:", repr(error))
        return False, f"Could not install model: {error}"


def _pick_model() -> Path | None:
    """Prefer the largest GGUF so an existing installation keeps its former primary model."""
    folders = [DATA_DIR / "models"]
    if getattr(sys, "frozen", False):
        folders.append(Path(sys.executable).parent / "models")
    folders.append(bundle_dir() / "models")
    candidates = []
    seen = set()
    for folder in dict.fromkeys(folders):
        try:
            paths = list(folder.glob(MODEL_GLOB))
        except OSError:
            continue
        for path in paths:
            name = path.name.casefold()
            if name in seen:
                continue
            try:
                if path.is_file():
                    candidates.append((path.stat().st_size, name, path))
                    seen.add(name)
            except OSError:
                continue
    return max(candidates)[2] if candidates else None


def _prepare_messages(messages: list, model_name: str = "") -> list:
    """Most models take a real system prompt. Only Gemma has no system role and needs strictly alternating turns."""
    if "gemma" not in model_name.lower():
        return messages
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns: list = []
    for m in messages:
        if m["role"] == "system":
            continue
        if turns and turns[-1]["role"] == m["role"]:
            turns[-1]["content"] += "\n" + m["content"]
        else:
            turns.append({"role": m["role"], "content": m["content"]})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    if system:
        if turns:
            turns[0]["content"] = f"{system}\n\n{turns[0]['content']}"
        else:
            turns = [{"role": "user", "content": system}]
    return turns


LABEL_RE = re.compile(r"^\s*(?:mish\w*|mitch|assistant|ai|bot|jules|user)\s*[:\-\u2013\u2014]\s*", re.I)


META_RE = re.compile(r"gremlin|annoying personality|my personality|as an ai|language model|pixel companion", re.I)


ECHO_RE = re.compile(r"(?:reaction|poke) number \d+\.?\s*(?:got it\.?)?", re.I)


def clean_reply(raw: str) -> str:
    """Tidy model output: drop (actions) and *actions*, echoed prompt bits, name labels ("Mish:") and stray quotes."""
    t = re.sub(r"\([^)]*\)", "", raw or "")
    t = re.sub(r"\*[^*]*\*", "", t)
    t = ECHO_RE.sub("", t)
    t = re.sub(r"\s+", " ", t).strip().strip("\"'\u201c\u201d").strip()
    for _ in range(3):
        n = LABEL_RE.sub("", t, count=1).strip().strip("\"'\u201c\u201d").strip()
        if n == t:
            break
        t = n
    return t


class Brain:
    """Own one local GGUF. Reservations serialize model operations without holding a lock during them."""

    def __init__(self, want: str = "auto", stop_event: threading.Event | None = None, *,
                 context_window: int = BRAIN_CTX):
        self.want = _brain_mode(want) or "auto"
        self._preferred_context = context_window
        self._loaded_context = None
        self.llm = None
        self.model_name = ""
        self.last_error = ""
        self._model_state = "unloaded"
        self.last_used = time.monotonic()
        self._retry_at = 0.0
        self._heavy = False
        self._pending_context_unload = False
        self._working = False
        self._state = threading.Condition()
        self._stop_event = stop_event if stop_event is not None else threading.Event()

    @contextmanager
    def _operation(self, wait: bool = True):
        with self._state:
            if wait:
                self._state.wait_for(lambda: not self._working)
            acquired = not self._working
            if acquired:
                self._working = True
        try:
            yield acquired
        finally:
            if acquired:
                with self._state:
                    unload = self.available and (
                        self._loaded_context != self.context_window
                        or (self._pending_context_unload and self._loaded_context > BRAIN_CTX_LITE)
                    )
                    if not unload:
                        self._release_operation()
                if unload:
                    try:
                        self._unload()
                    finally:
                        with self._state:
                            self._release_operation()

    def _release_operation(self):
        """Clear the reservation with _state held, after any deferred unload."""
        self._pending_context_unload = False
        self._working = False
        self._state.notify_all()

    @property
    def available(self) -> bool:
        return self.llm is not None

    @property
    def context_window(self) -> int:
        return min(self._preferred_context, BRAIN_CTX_LITE) if self._heavy else self._preferred_context

    def available_model_path(self) -> Path | None:
        return _pick_model()

    def model_state(self) -> str:
        if self.available:
            return "loaded"
        if self._model_state in ("no_runtime", "load_failed"):
            return self._model_state
        return "unloaded" if _pick_model() is not None else "no_model"

    def reset_retry(self):
        with self._state:
            self._retry_at = 0.0
            self.last_error = ""
            if not self.available:
                self._model_state = "unloaded"

    def status_text(self) -> str:
        model = self.model_name
        state = f"loaded ({model})" if model else self.model_state().replace("_", " ")
        if self._heavy:
            state += ", heavy"
        return f"Brain: {self.want} | {self.context_window} tokens | {state}"

    def _unload(self):
        llm, self.llm = self.llm, None
        self._loaded_context = None
        self.model_name = ""
        if llm is None:
            return
        try:
            llm.close()
        except Exception as error:
            log("brain: close failed:", repr(error))
        del llm
        gc.collect()
        log("brain: unloaded")

    def _load(self):
        if self._stop_event.is_set() or self.want == "off":
            return
        context_window = self.context_window
        if self.available:
            if self._loaded_context == context_window:
                return
            self._unload()
        if time.monotonic() < self._retry_at:
            return
        try:
            path = _pick_model()
            if path is None:
                self._model_state = "no_model"
                self.last_error = "No .gguf model found in models/."
                log("brain: no .gguf found")
            else:
                from llama_cpp import Llama

                threads = max(2, (os.cpu_count() or 4) // 2)
                model_path = path.resolve().as_posix()
                if self._stop_event.is_set() or context_window != self.context_window:
                    return
                self.llm = Llama(model_path=model_path, n_ctx=context_window,
                                 n_threads=threads, n_gpu_layers=0, embedding=False, verbose=False)
                self._loaded_context = context_window
                self.model_name = path.name
                self._model_state = "loaded"
                self.last_error = ""
                self.last_used = time.monotonic()
                log("brain: loaded", path.name, f"context={context_window}")
                return
        except ImportError as error:
            self._model_state = "no_runtime"
            self.last_error = "llama-cpp-python is not installed."
            log("brain: llama_cpp is not available:", repr(error))
        except Exception as error:
            self._model_state = "load_failed"
            name = path.name if "path" in locals() and path is not None else "model"
            self.last_error = f"Could not load {name} (invalid or unsupported GGUF)."
            log("brain: load failed:", repr(error))
        self._retry_at = time.monotonic() + 45

    def load(self):
        """Preload only an explicitly enabled brain. Auto loads through chat()."""
        with self._operation():
            if self.want == "on":
                self._load()

    def set_want(self, want: str, *, context_window: int | None = None):
        mode = _brain_mode(want)
        if mode is None:
            raise ValueError(f"Invalid brain mode: {want!r}")
        with self._operation():
            if mode != "off" and self._stop_event.is_set():
                return
            if context_window is not None:
                self._preferred_context = context_window
            self.want = mode
            self._retry_at = 0.0
            if mode == "off":
                self._unload()
            elif mode == "on":
                self._load()

    def auto_manage(self, heavy: bool, idle: float):
        with self._state:
            if heavy and not self._heavy and self._preferred_context > BRAIN_CTX_LITE:
                self._pending_context_unload = True
            self._heavy = heavy
        with self._operation(wait=False) as acquired:
            if acquired and self.want == "auto":
                idle = max(idle, time.monotonic() - self.last_used)
                if idle >= BRAIN_IDLE_UNLOAD_S:
                    self._unload()

    def _format_chat(self, messages: list, complete, **options):
        """Use the model's active llama-cpp chat handler for the tokenized prompt."""
        llm = self.llm
        handler = llm.chat_handler or llm._chat_handlers.get(llm.chat_format)
        if not handler:
            from llama_cpp.llama_chat_format import get_chat_completion_handler

            handler = get_chat_completion_handler(llm.chat_format)

        class ChatBackend:
            def __getattr__(self, name):
                return getattr(llm, name)

            def create_completion(self, prompt, **kwargs):
                if not isinstance(prompt, list) or kwargs.get("suffix") is not None:
                    raise ValueError("Chat handler did not supply a tokenized prompt")
                return complete(prompt, **kwargs)

        return handler(llama=ChatBackend(), messages=_prepare_messages(messages, self.model_name), **options)

    def _prompt_size(self, messages: list) -> int:
        """Measure the handler's formatted prompt without running inference."""
        class PromptMeasured(Exception):
            pass

        def measure(prompt, **kwargs):
            raise PromptMeasured(len(prompt))

        try:
            self._format_chat(messages, measure)
        except PromptMeasured as measured:
            return measured.args[0]
        raise ValueError("Chat handler did not format a completion prompt")

    def _fit_prompt(self, messages: list, max_tokens: int) -> list:
        """Fit the formatted prompt, dropping the oldest exchange first."""
        context_window = self._loaded_context or self.context_window
        budget = context_window - max_tokens
        fitted = [message.copy() for message in messages]
        size = self._prompt_size(fitted)
        while size > budget and len(fitted) > 2:
            del fitted[1:3]
            size = self._prompt_size(fitted)
        if size <= budget:
            return fitted

        def restore_prefix(message, original, limit=budget):
            low, high = 0, len(original)
            best = message["content"]
            while low < high:
                middle = (low + high + 1) // 2
                candidate = original[:middle] + ("…" if middle < len(original) else "")
                message["content"] = candidate
                if self._prompt_size(fitted) <= limit:
                    low, best = middle, candidate
                else:
                    high = middle - 1
            message["content"] = best

        system, request = fitted[0], fitted[-1]
        original_request, request["content"] = request["content"], ""
        original_system, system["content"] = system["content"], ""
        overhead = self._prompt_size(fitted)
        if overhead > budget:
            raise ValueError("Chat template leaves insufficient room for the reply")
        # Preserve the whole request if it fits without system/context text.
        request["content"] = original_request
        if self._prompt_size(fitted) <= budget:
            if system is not request:
                restore_prefix(system, original_system)
            return fitted

        # An oversized request still shares the budget with the system instructions.
        request["content"] = ""
        restore_prefix(request, original_request, overhead + (budget - overhead) // 2)
        if system is not request:
            restore_prefix(system, original_system)
        restore_prefix(request, original_request)
        return fitted

    def chat(self, messages: list, max_tokens: int, temperature: float, *,
             expected_context: int | None = None) -> str:
        with self._operation():
            if expected_context is not None and expected_context != self.context_window:
                return ""
            self._load()
            if (self._stop_event.is_set() or not self.available
                    or self._loaded_context != self.context_window
                    or (expected_context is not None and self._loaded_context != expected_context)):
                return ""
            try:
                messages = self._fit_prompt(messages, max_tokens)
                def complete(prompt, **kwargs):
                    if len(prompt) + max_tokens > self._loaded_context:
                        raise ValueError("Formatted prompt exceeds reply headroom")
                    return self.llm.create_completion(prompt, **kwargs)

                result = self._format_chat(
                    messages, complete,
                    max_tokens=max_tokens, temperature=temperature,
                    repeat_penalty=1.3, stop=["\n"])
                return result["choices"][0]["message"]["content"] or ""
            finally:
                self.last_used = time.monotonic()


OPEN_RE = re.compile(r"\[OPEN:([^\[\]]*)\]", re.I)


_OPEN_MARKER = re.compile(r"\[\s*open\s*:", re.I)


_OPEN_NAME = re.compile(r"[\w][\w .+'#()-]{0,47}")


_INVALID_OPEN_REPLY = "I couldn't use that app name."


def _open_target(reply: str) -> str | None:
    match = OPEN_RE.fullmatch(reply.strip())
    if not match:
        return None
    raw = match.group(1)
    if any(not char.isprintable() or char in "[];&|$`" for char in raw):
        return None
    app = raw.strip()
    if len(app) >= 2 and app[0] == app[-1] and app[0] in "\"'":
        app = app[1:-1].strip()
    return app if "\"" not in app and "'" not in app and _OPEN_NAME.fullmatch(app) else None


class CompanionInference:
    """Build prompts and reserve companion inference slots."""

    @contextmanager
    def _inference_slot(self, wait: bool = False):
        with self._inference:
            if wait:
                self._inference.wait_for(lambda: not self._inferring or self.stop_event.is_set())
            acquired = not self._inferring and not self.stop_event.is_set()
            if acquired:
                self._inferring = True
        try:
            yield acquired
        finally:
            if acquired:
                with self._inference:
                    self._inferring = False
                    self._inference.notify_all()

    def _generate_owned(self, event: str, **kwargs) -> str:
        with self._inference_slot(wait=True) as acquired:
            return self.generate(event, **kwargs) if acquired else ""

    def _scrub_history(self):
        """Old saved replies with "Mish:" labels or self-descriptions would teach him to repeat them."""
        hist = []
        for m in self.store.data.get("chat_history", []):
            if m.get("role") == "assistant":
                m["content"] = clean_reply(m.get("content", ""))
                if not m["content"] or META_RE.search(m["content"]):
                    continue
            hist.append(m)
        self.store.data["chat_history"] = hist

    # ---- prompts + generation -----------------------------------------------------
    def context(self, query: str = "", *, context_window: int | None = None) -> str:
        lite = (context_window or self.brain.context_window) <= BRAIN_CTX_LITE
        budget = CONTEXT_CHARS_LITE if lite else CONTEXT_CHARS_MAIN
        width = 56 if lite else 100

        def short(value, limit):
            text = " ".join(str(value).split())
            return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"

        with self._mood_lock:
            profile, mood = self.active_profile, self._mood_tier()
            app = self._live_friendly
            phase, paused, left = self._timer_snapshot()
        state = f"State: mood={mood} | app={short(app, 36)} | {profile} | {datetime.now():%a %H:%M}"
        if paused > 0:
            state += f" | focus paused {fmt_dur(paused)}"
        elif phase in ("work", "break") and left > 0:
            label = "focus" if phase == "work" else "break"
            state += f" | {label} {fmt_dur(left)} left"

        entries = []
        for task in self.store.relevant_tasks(query):
            due = task_due(task)
            suffix = f" (due {due:%a %H:%M})" if due else ""
            entries.append(("Task: ", task["text"], suffix))
        for fact in self.store.relevant_facts(query):
            entries.append(("Fact: ", fact["text"], ""))
        if not entries:
            return state

        # Give each selected item space within the grounded context cap.
        item_width = min(width, (budget - len(state)) // len(entries) - 1)
        lines = [state]
        for label, text, suffix in entries:
            lines.append(f"{label}{short(text, item_width - len(label) - len(suffix))}{suffix}")
        return "\n".join(lines)

    def generate(self, event: str, window: str = "", user_text: str | None = None,
                 extra: str = "", bypass_cooldown: bool = False) -> str:
        """Only direct conversation and file requests can reach the local model."""
        if event not in ("chat", "file"):
            return self._ambient_line(event, window, extra, bypass_cooldown)
        if self.strike_mode or self.brain.want == "off":
            return ""
        chat = event == "chat"
        instruction = EVENT_INSTRUCTIONS[event]

        context_window = self.brain.context_window
        lite = context_window <= BRAIN_CTX_LITE
        grounded = self.context(query=user_text or "", context_window=context_window)
        parts = [PERSONA, RULES, f"CONTEXT:\n{grounded}"]
        recent = self._recent_snapshot()[-2:] if not lite else []
        if recent:
            parts.append("Lines you already said (do NOT repeat or reuse their wording):\n"
                         + "\n".join(f"- {r[:60]}" for r in recent))
        if chat:
            with self._mood_lock:
                hint = PROFILES[self.active_profile]["persona"]
            parts.extend((hint, OPEN_RULE))
        system = "\n\n".join(parts)

        messages = [{"role": "system", "content": system}]
        if chat:
            with self.store.lock:
                history = self.store.data["chat_history"][-6:]
            for user, assistant in zip(history, history[1:]):
                if user["role"] == "user" and assistant["role"] == "assistant":
                    messages.extend({"role": entry["role"], "content": entry["content"][:144]}
                                    for entry in (user, assistant))
            messages.append({"role": "user", "content": user_text or ""})
        else:
            job = instruction.format(extra=extra)
            messages.append({"role": "user", "content": f"Your job right now: {job}\n\nReply in one line, max 25 words."})

        try:
            for _ in range(2):
                with self.busy():
                    self._last_prompt = "\n".join(f"[{m['role']}]\n{m['content']}" for m in messages)
                    t0 = time.time()
                    max_tok = 72 if chat else 32
                    raw = self.brain.chat(messages, max_tok, 0.75, expected_context=context_window)
                    if not raw:
                        return ""
                    self._last_gen_ms = int((time.time() - t0) * 1000)
                    log(f"generated in {self._last_gen_ms / 1000:.1f}s ({self.brain.model_name})")
                if chat and _OPEN_MARKER.search(raw):
                    app = _open_target(raw)
                    return f"[OPEN: {app}]" if app else _INVALID_OPEN_REPLY
                text = clean_reply(raw)
                if text and META_RE.search(text):             # he started describing himself: retry once
                    log("dropped self-describing line:", text[:80])
                    messages[0] = {"role": "system", "content": system +
                                   "\nIMPORTANT: Do not talk about yourself, your personality or your name. Just say the line."}
                    continue
                if text:
                    text = text if len(text) <= 250 else text[:247] + "..."
                    self._recent_add(text)
                    return text
                break
        except Exception as e:
            log("generate failed:", repr(e))
        return ""
