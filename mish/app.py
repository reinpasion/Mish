"""Desktop launch, global hotkey, system tray, and teardown."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as _wt
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path

from .companion import Mish
from .config import FOCUS_DEFAULT_MIN, HOTKEY_MOD, HOTKEY_VK, user_data_dir
from .surface import LayeredMishWindow
from .ui_primitives import create_icon_image
from .win_utils import _U32, enable_dpi_awareness, log


def ensure_single_instance() -> bool:
    """A second copy would load a second model into RAM, so it quits instead."""
    try:
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\MishCompanionSingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
            log("another Mish is already running - exiting this copy")
            return False
    except Exception:
        pass
    return True


class _HotkeyListener(threading.Thread):
    """Own the Win32 message queue for the global Alt+M registration."""

    WM_HOTKEY, WM_QUIT, HK_ID = 0x0312, 0x0012, 1

    def __init__(self, ui_queue: queue.Queue):
        super().__init__(name="mish-hotkey", target=self._hotkey_loop, daemon=True)
        self._ui = ui_queue
        self._lock = threading.Lock()
        self._stopping = False
        self._thread_id = None

    def stop(self):
        with self._lock:
            self._stopping = True
            if self._thread_id is None:
                return
            if _U32.PostThreadMessageW(self._thread_id, self.WM_QUIT, 0, 0):
                self._thread_id = None
                return
            error = ctypes.get_last_error()
        log("hotkey: PostThreadMessageW failed:", error)

    def _hotkey_loop(self):
        msg = _wt.MSG()
        if not _U32.RegisterHotKey(None, self.HK_ID, HOTKEY_MOD, HOTKEY_VK):
            log("hotkey: RegisterHotKey failed (Alt+M may already be bound by another app)")
            return
        try:
            # Create the queue before publishing the thread ID to the shutdown path.
            _U32.PeekMessageW(ctypes.byref(msg), None, 0x0400, 0x0400, 0)
            with self._lock:
                if self._stopping:
                    return
                self._thread_id = _wt.DWORD(ctypes.windll.kernel32.GetCurrentThreadId())
            log("hotkey: registered Alt+M")
            while True:
                result = _U32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result == -1:
                    log("hotkey: GetMessageW failed:", ctypes.get_last_error())
                    return
                if result == 0:
                    return
                if msg.message == self.WM_HOTKEY and msg.wParam == self.HK_ID:
                    self._ui.put(("summon",))
        finally:
            with self._lock:
                self._thread_id = None
            _U32.UnregisterHotKey(None, self.HK_ID)


def ensure_portable_setup(base_dir: Path):
    """Create portable data/models directories and a quickstart note for new users."""
    models_dir = base_dir / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    readme = models_dir / "README_MODELS.txt"
    if not readme.exists():
        readme.write_text(
            "Mish Local Models Folder\n"
            "========================\n"
            "Place one quantized .gguf model here, such as reiHien/MishV6.\n"
            "Auto loads it for chat, file analysis, or clipboard summaries.\n"
            "Use !brain on to keep it loaded, !brain off to unload it, or !brain auto to restore on-demand loading.\n"
            "Press Alt+M anytime to summon Mish!\n",
            encoding="utf-8",
        )


def main():
    if not ensure_single_instance():
        return
    for stream in ("stdout", "stderr"):                       # the windowed exe has none; llama.cpp wants one
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w"))
    enable_dpi_awareness()

    timer_resolution = False
    try:
        try:
            timer_resolution = ctypes.windll.winmm.timeBeginPeriod(1) == 0
        except OSError as error:
            log("Windows timer resolution unavailable:", repr(error))
        _run_app()
    finally:
        if timer_resolution:
            ctypes.windll.winmm.timeEndPeriod(1)


def _run_app():
    try:
        ensure_portable_setup(user_data_dir())
    except OSError as error:
        log("portable setup failed:", repr(error))
    ui_queue: queue.Queue = queue.Queue()
    mish = Mish(ui_queue)
    hotkey = _HotkeyListener(ui_queue)
    icon = None
    quitting = threading.Event()

    def quit_app(tray_icon=None, _item=None):
        if quitting.is_set():
            return
        quitting.set()
        hotkey.stop()
        target_icon = tray_icon if tray_icon is not None else icon
        if target_icon is not None:
            try:
                target_icon.stop()
            except Exception:
                pass
        mish.shutdown()
        ui_queue.put(("quit",))

    try:
        root = tk.Tk()
        root.withdraw()
        LayeredMishWindow(root, mish, ui_queue)
        root.deiconify()
        root.protocol("WM_DELETE_WINDOW", quit_app)

        import pystray

        icon = pystray.Icon(
            "Mish", create_icon_image(), "Mish",
            menu=pystray.Menu(
                pystray.MenuItem("Open Mish", lambda i, it: ui_queue.put(("show",)), default=True),
                pystray.MenuItem("Remind me now", lambda i, it: mish.react_async("reminder")),
                pystray.MenuItem(f"Start focus ({FOCUS_DEFAULT_MIN}m)", lambda i, it: mish.say(mish.start_focus(FOCUS_DEFAULT_MIN))),
                pystray.MenuItem("Stop focus", lambda i, it: mish.say(mish.stop_focus())),
                pystray.MenuItem("Focus status", lambda i, it: mish.say(f"Focus: {'ON' if mish.in_focus() else 'OFF'}")),
                pystray.MenuItem("Exit", quit_app),
            ),
        )

        for target in (mish.watcher_loop, mish.scheduler_loop, mish.timer_loop, mish.pester_loop,
                       mish.hardware_loop):
            threading.Thread(target=target, daemon=True).start()
        hotkey.start()
        threading.Thread(target=icon.run, daemon=True).start()
        root.after_idle(lambda: threading.Thread(target=mish.startup_briefing, daemon=True).start())

        root.mainloop()
    finally:
        quit_app(icon)
        if hotkey.ident is not None:
            hotkey.join(timeout=1.0)
