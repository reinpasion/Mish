"""Windows services, parsing, file inspection, launching, and layered surfaces."""
from __future__ import annotations

import ast
import ctypes
import ctypes.wintypes as _wt
import json
import os
import psutil
import re
import shutil
import subprocess
import sys
import time
import win32gui
import win32process
import winreg
from PIL import Image
from datetime import datetime, timedelta
from pathlib import Path

from .config import APP_DIR, FILE_CHAR_LIMIT, FILE_READ_BYTES, SLACK_KEYWORDS, TEXT_EXTS, WORK_KEYWORDS
from .local_io import log, now_iso
from .store import _LegacyStore as Store


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "Mish"


def _startup_command() -> str:
    exe = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False):
        return f'"{exe}"'
    pyw = exe.with_name("pythonw.exe")
    runner = pyw if pyw.is_file() else exe
    launcher = (APP_DIR / "mish.pyw").resolve()
    return f'"{runner}" "{launcher}"'


def get_autostart() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _RUN_NAME)
            return bool(isinstance(val, str) and val.strip())
    except FileNotFoundError:
        return False
    except OSError as error:
        log("autostart read failed:", repr(error))
        return False


def set_autostart(enabled: bool) -> bool:
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _RUN_NAME, 0, winreg.REG_SZ, _startup_command())
            else:
                try:
                    winreg.DeleteValue(key, _RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError as error:
        log("autostart update failed:", repr(error))
        return False


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def fmt_dur(secs: float) -> str:
    secs = int(secs)
    h, m = divmod(secs // 60, 60)
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m" if m else f"{secs}s"


def fmt_due(iso: str) -> str:
    due = datetime.fromisoformat(iso)
    now = datetime.now()
    if due.date() == now.date():
        label = f"today {due:%H:%M}"
    elif due.date() == (now + timedelta(days=1)).date():
        label = f"tomorrow {due:%H:%M}"
    else:
        label = f"{due:%a %d %b %H:%M}"
    return label + (" (overdue)" if due < now else "")


REL_RE = re.compile(r"\bin\s+(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|s|m|h|d)\b", re.I)


ABS_RE = re.compile(r"\b(?:(tomorrow)\s+)?at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)


TOMORROW_RE = re.compile(r"\btomorrow\b", re.I)


UNIT_SECS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_when(text: str, now: datetime | None = None):
    """Split "buy milk in 30m" / "call mum at 6pm" / "gym tomorrow" into (task text, due datetime | None)."""
    now = now or datetime.now()
    due = None
    m = REL_RE.search(text)
    if m:
        due = now + timedelta(seconds=int(m.group(1)) * UNIT_SECS[m.group(2)[0].lower()])
        text = text[: m.start()] + " " + text[m.end():]
    else:
        m = ABS_RE.search(text)
        if m:
            tomorrow, hour, minute, ampm = m.group(1), int(m.group(2)), int(m.group(3) or 0), m.group(4)
            if minute <= 59 and hour <= 23:
                if ampm:
                    hours = [hour % 12 + (12 if ampm.lower() == "pm" else 0)]
                elif 1 <= hour <= 11:
                    hours = [hour, hour + 12]
                else:
                    hours = [hour]
                base = now + timedelta(days=1) if tomorrow else now
                cands = []
                for h in hours:
                    c = base.replace(hour=h, minute=minute, second=0, microsecond=0)
                    if c <= now:
                        c += timedelta(days=1)
                    cands.append(c)
                due = min(cands)
                text = text[: m.start()] + " " + text[m.end():]
        elif TOMORROW_RE.search(text):
            m = TOMORROW_RE.search(text)
            due = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
            text = text[: m.start()] + " " + text[m.end():]

    cleaned = re.sub(r"\s+", " ", text).strip(" ,.-")
    cleaned = re.sub(r"^(to|about|that)\s+", "", cleaned, flags=re.I)
    return cleaned, due


def bundle_dir() -> Path:
    """Directory containing bundled read-only assets (works for both .pyw and frozen .exe)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return APP_DIR


def get_active_window_info():
    """(window title, process name) of the foreground window."""
    try:
        hwnd = win32gui.GetForegroundWindow()
        title = win32gui.GetWindowText(hwnd) or "Desktop / Idle"
        app_name = ""
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            app_name = psutil.Process(pid).name().lower()
        except Exception:
            pass
        return title, app_name
    except Exception:
        return "Unknown Window", ""


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def idle_seconds() -> float:
    try:
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:
        pass
    return 0.0


def is_fullscreen_foreground() -> bool:
    """True if the active foreground window covers the entire monitor (games, videos, presentations)."""
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or win32gui.IsIconic(hwnd):
            return False
        cls = win32gui.GetClassName(hwnd)
        if cls in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return False
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        hm = ctypes.windll.user32.MonitorFromWindow(hwnd, 2)
        mi = _MONINFO()
        mi.cbSize = ctypes.sizeof(_MONINFO)
        if ctypes.windll.user32.GetMonitorInfoW(hm, ctypes.byref(mi)):
            mr = mi.rcMonitor
            return l <= mr.left and t <= mr.top and r >= mr.right and b >= mr.bottom
    except Exception:
        pass
    return False


def _compile_tokens(tokens):
    """Tokens are matched at a word start. A trailing '*' means prefix match ("steam*" hits steamwebhelper.exe);
    without it the token must also end on a word boundary ("git" must not match "digital")."""
    parts = []
    for t in tokens:
        prefix = t.endswith("*")
        t = t.rstrip("*")
        p = re.escape(t)
        if t[0].isalnum():
            p = r"(?<![a-z0-9])" + p
        if not prefix and t[-1].isalnum():
            p += r"(?![a-z0-9])"
        parts.append(p)
    return re.compile("|".join(parts))


_DETAIL_RULES = (
    ("game", _compile_tokens((
        "steam*", "epicgames*", "epic games*", "riot*", "valorant*", "league of legends*", "leagueclient*",
        "roblox*", "minecraft*", "genshin*", "fallout*", "cyberpunk*", "overwatch*", "eldenring*", "elden ring*",
        "fortnite*", "battle.net", "dota", "cs2", "-win64-shipping.exe", "-win32-shipping.exe"))),
    ("media", _compile_tokens(("youtube*", "spotify*", "netflix*", "twitch*", "vlc", "mpv"))),
    ("social", _compile_tokens(("discord*", "reddit*", "messenger*", "instagram*", "tiktok*", "facebook*",
                                "x.com", "twitter*"))),
    ("code", _compile_tokens(("code.exe", "visual studio code", "pycharm*", "devenv*", "windowsterminal*",
                              "powershell*", "pwsh", "cmd.exe", "git", "github*"))),
)


def classify_detail(title: str, app: str) -> str:
    """'game' | 'media' | 'social' | 'code' | 'work' | 'neutral'.
    The exe name is checked first, so 'steam-api.py - Visual Studio Code' is code, not a game.
    Browsers are never classified as 'game' from a tab title."""
    app_l = (app or "").lower()
    is_browser = app_l.removesuffix(".exe") in _BROWSER_EXES or bool(_BROWSER_SUFFIX.match((title or "").strip()))
    blob = f"{title or ''} {app_l}".lower()
    for text in (app_l, blob):
        if not text.strip():
            continue
        for label, rx in _DETAIL_RULES:
            if is_browser and label == "game":
                continue
            if rx.search(text):
                return label
    if any(k in blob for k in SLACK_KEYWORDS):        # legacy lists keep old behaviour (anime, 9gag, vortex...)
        return "media"
    if any(k in blob for k in WORK_KEYWORDS):
        return "work"
    return "neutral"


_BROWSER_EXES = {
    "chrome", "msedge", "firefox", "waterfox", "librewolf", "floorp",
    "zen", "brave", "opera", "opera_gx", "vivaldi", "arc", "chromium",
}


_BROWSER_NAMES = (
    r"(?:Google Chrome|Microsoft\W{0,3}Edge|Mozilla Firefox|Waterfox|LibreWolf|Floorp|"
    r"Zen Browser|Brave|Opera(?: GX)?|Vivaldi|Arc|Chromium)"
)


_BROWSER_SUFFIX = re.compile(rf"^(?P<page>.*)\s+[-\u2013\u2014]\s+{_BROWSER_NAMES}\s*$", re.I)


_SITES = (("youtube", "YouTube"), ("twitch", "Twitch"), ("netflix", "Netflix"), ("reddit", "Reddit"),
          ("instagram", "Instagram"), ("tiktok", "TikTok"), ("facebook", "Facebook"), ("twitter", "Twitter"),
          ("x.com", "X"), ("github", "GitHub"), ("stack overflow", "Stack Overflow"), ("spotify", "Spotify"),
          ("gmail", "Gmail"), ("discord", "Discord"), ("messenger", "Messenger"))


_APP_NAMES = {
    "code": "VS Code", "devenv": "Visual Studio", "windowsterminal": "Windows Terminal", "powershell": "PowerShell",
    "pwsh": "PowerShell", "cmd": "Command Prompt", "discord": "Discord", "spotify": "Spotify", "steam": "Steam",
    "steamwebhelper": "Steam", "epicgameslauncher": "Epic Games", "explorer": "File Explorer", "winword": "Word",
    "excel": "Excel", "powerpnt": "PowerPoint", "notepad": "Notepad", "pycharm64": "PyCharm", "vlc": "VLC",
    "mpv": "mpv", "eldenring": "Elden Ring", "cs2": "CS2", "leagueclient": "League of Legends",
    "riotclientservices": "Riot Client", "applicationframehost": "",
}


_SHIPPING_RE = re.compile(r"[-_ ]?(?:win64|win32)[-_ ]?shipping$|[-_](?:x64|x86)$", re.I)


def _cap(s: str, n: int = 32) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "\u2026"


def friendly_app_name(title: str, app: str) -> str:
    """'YouTube - Google Chrome' -> 'YouTube', 'Valorant-Win64-Shipping.exe' -> 'Valorant', 'Code.exe' -> 'VS Code'."""
    title = (title or "").strip()
    base = (app or "").lower().removesuffix(".exe")
    base = _SHIPPING_RE.sub("", base)

    m = _BROWSER_SUFFIX.match(title)
    if base in _BROWSER_EXES or m:
        content = (m.group("page") if m else title).strip()
        low = content.lower()
        for key, pretty in _SITES:
            if key in low:
                return pretty
        segs = [s for s in re.split(r"\s+[-\u2013\u2014|]\s+", content) if s]
        if len(segs) > 1 and len(segs[-1]) <= 28:         # "Page title - SiteName"
            return _cap(segs[-1])
        return _cap(segs[0]) if segs else (base.title() or "your browser")

    if base in _APP_NAMES and _APP_NAMES[base]:
        return _APP_NAMES[base]
    if base and base not in _APP_NAMES:
        return _cap(base.replace("_", " ").replace("-", " ").title())
    return _cap(title) or "that window"


def _key_event(vk: int, up: bool = False):
    ctypes.windll.user32.keybd_event(vk, 0, 2 if up else 0, 0)


def _tap_key(vk: int):
    _key_event(vk)
    _key_event(vk, up=True)


def _type_text(text: str, delay: float = 0.04, focus_check=None) -> bool:
    """Type a string while the optional foreground check continues to pass."""
    user32 = ctypes.windll.user32
    user32.VkKeyScanW.restype = ctypes.c_short
    for ch in text:
        if focus_check is not None and not focus_check():
            return False
        key = user32.VkKeyScanW(ord(ch))
        if key == -1 or (key >> 8) & ~1:
            return False  # This keyboard layout needs a modifier we do not send.
        code, shift = key & 0xFF, (key >> 8) & 1
        if shift:
            _key_event(0x10)
        try:
            _tap_key(code)
        finally:
            if shift:
                _key_event(0x10, up=True)
        time.sleep(delay)
    return True


def inspect_file(raw_path: str):
    """Safely read a text/code file. Returns (info, None) or (None, error text).
    Python and JSON files get a real syntax check, so the model reacts to facts instead of guessing."""
    p = Path(raw_path.strip().strip('"'))
    try:
        if not p.is_file():
            return None, "That isn't a file I can read."
        ext = p.suffix.lower()
        if ext not in TEXT_EXTS:
            return None, f"I only read text and code files, not {ext or 'that kind'}."
        size = p.stat().st_size
        with open(p, "rb") as f:
            data = f.read(FILE_READ_BYTES)
    except OSError as e:
        log("inspect_file failed:", repr(e))
        return None, "I couldn't open that file."
    if b"\x00" in data[:2048]:
        return None, "That looks like a binary file, not text."

    text = data.decode("utf-8", errors="replace")
    partial = size > FILE_READ_BYTES
    check = "no automatic syntax check for this file type"
    if ext in (".py", ".pyw", ".json"):
        kind = "JSON" if ext == ".json" else "Python"
        if partial:
            check = "file too large for a syntax check"
        else:
            try:
                json.loads(text) if ext == ".json" else ast.parse(text)
                check = f"{kind} syntax check passed, no errors"
            except (SyntaxError, json.JSONDecodeError) as e:
                check = f"{kind} syntax ERROR on line {e.lineno}: {e.msg}"
    snippet = text[:FILE_CHAR_LIMIT]
    facts = f"file {p.name}, {size} bytes, about {text.count(chr(10)) + 1} lines, {check}"
    if partial or len(text) > FILE_CHAR_LIMIT:
        facts += f"; only the first {len(snippet)} characters are shown"
    return dict(name=p.name, facts=facts, snippet=snippet, error="ERROR" in check), None


EXEC_EXTS = (".exe", ".bat", ".cmd", ".com")


def _known_apps() -> dict:
    """Apps that live in predictable places: name -> (path, default args)."""
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    roaming = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    pf = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
    pf86 = Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
    code = (local / "Programs" / "Microsoft VS Code" / "Code.exe", [])
    return {
        "discord": (local / "Discord" / "Update.exe", ["--processStart", "Discord.exe"]),
        "spotify": (roaming / "Spotify" / "Spotify.exe", []),
        "chrome": (pf / "Google" / "Chrome" / "Application" / "chrome.exe", []),
        "code": code, "vscode": code,
        "steam": (pf86 / "Steam" / "steam.exe", []),
        "epic": (pf86 / "Epic Games" / "Launcher" / "Portal" / "Binaries" / "Win64" / "EpicGamesLauncher.exe", []),
    }


def _spawn(path, args):
    subprocess.Popen([str(path), *args], creationflags=0x08000000, close_fds=True)   # CREATE_NO_WINDOW


def launch_app(target: str, args: list[str], aliases: dict, allow_any: bool = True) -> bool:
    """Start an app without a shell. Order: user/default aliases, known install spots, an explicit path,
    PATH, common folders, then Windows' own lookup. With allow_any=False (used when the *model* asks for an app)
    only aliases and known apps are allowed, never arbitrary programs or paths."""
    key = target.lower().removesuffix(".exe")
    try:
        alias = aliases.get(target.lower()) or aliases.get(key)
        if alias:
            target = alias
        known = _known_apps().get(key)
        if known and known[0].exists():
            _spawn(known[0], [*known[1], *args])
            return True
        if not alias and not allow_any:
            return False

        p = Path(target)
        if p.exists():
            if p.suffix.lower() in EXEC_EXTS:
                _spawn(p, args)
            else:
                os.startfile(str(p))                 # folders and documents open in their default app
            return True
        exe = shutil.which(target)
        if exe:
            _spawn(exe, args)
            return True
        name = target if target.lower().endswith(".exe") else target + ".exe"
        home = Path.home()
        for folder in (home / "AppData/Local/Programs", home / "AppData/Local", home / "AppData/Roaming",
                       Path("C:/Program Files"), Path("C:/Program Files (x86)")):
            if (folder / name).exists():
                _spawn(folder / name, args)
                return True
        if not args:
            os.startfile(target)                     # registered "App Paths" programs, URLs, etc.
            return True
    except Exception as e:
        log("launch failed:", target, repr(e))
    return False


_U32 = ctypes.WinDLL("user32", use_last_error=True)


_G32 = ctypes.WinDLL("gdi32", use_last_error=True)


_VP = ctypes.c_void_p


class _BLEND(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _BMIH(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32), ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32), ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]


class _BMI(ctypes.Structure):
    _fields_ = [("header", _BMIH), ("pad", ctypes.c_uint32 * 3)]


class _MONINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("rcMonitor", _wt.RECT), ("rcWork", _wt.RECT),
                ("dwFlags", ctypes.c_uint32)]


def _win_setup():
    P = ctypes.POINTER
    _U32.GetDC.argtypes, _U32.GetDC.restype = [_VP], _VP
    _U32.ReleaseDC.argtypes, _U32.ReleaseDC.restype = [_VP, _VP], ctypes.c_int
    _U32.GetAncestor.argtypes, _U32.GetAncestor.restype = [_VP, ctypes.c_uint], _VP
    _U32.GetCursorPos.argtypes, _U32.GetCursorPos.restype = [P(_wt.POINT)], _wt.BOOL
    _U32.GetWindowRect.argtypes, _U32.GetWindowRect.restype = [_VP, P(_wt.RECT)], ctypes.c_int
    _U32.UpdateLayeredWindow.argtypes = [_VP, _VP, P(_wt.POINT), P(_wt.SIZE), _VP, P(_wt.POINT),
                                         ctypes.c_uint32, P(_BLEND), ctypes.c_uint32]
    _U32.UpdateLayeredWindow.restype = ctypes.c_int
    _U32.MonitorFromWindow.argtypes, _U32.MonitorFromWindow.restype = [_VP, ctypes.c_uint32], _VP
    _U32.MonitorFromPoint.argtypes, _U32.MonitorFromPoint.restype = [_wt.POINT, ctypes.c_uint32], _VP
    _U32.GetMonitorInfoW.argtypes, _U32.GetMonitorInfoW.restype = [_VP, P(_MONINFO)], ctypes.c_int
    get = getattr(_U32, "GetWindowLongPtrW", None) or _U32.GetWindowLongW
    put = getattr(_U32, "SetWindowLongPtrW", None) or _U32.SetWindowLongW
    get.argtypes, get.restype = [_VP, ctypes.c_int], ctypes.c_ssize_t
    put.argtypes, put.restype = [_VP, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
    _G32.CreateCompatibleDC.argtypes, _G32.CreateCompatibleDC.restype = [_VP], _VP
    _G32.CreateDIBSection.argtypes = [_VP, P(_BMI), ctypes.c_uint, P(_VP), _VP, ctypes.c_uint32]
    _G32.CreateDIBSection.restype = _VP
    _G32.SelectObject.argtypes, _G32.SelectObject.restype = [_VP, _VP], _VP
    _G32.DeleteObject.argtypes, _G32.DeleteObject.restype = [_VP], ctypes.c_int
    _G32.DeleteDC.argtypes, _G32.DeleteDC.restype = [_VP], ctypes.c_int
    return get, put


_GWL, _SWL = _win_setup()


def enable_dpi_awareness():
    """Set the best available process DPI mode before Tk creates any windows."""
    set_context = getattr(_U32, "SetProcessDpiAwarenessContext", None)
    if set_context is not None:
        set_context.argtypes, set_context.restype = [_VP], _wt.BOOL
        if set_context(ctypes.c_void_p(-4)):
            return
    try:
        set_awareness = ctypes.windll.shcore.SetProcessDpiAwareness
    except (AttributeError, OSError):
        return
    set_awareness.argtypes, set_awareness.restype = [ctypes.c_int], ctypes.c_long
    if set_awareness(2) != 0:
        set_awareness(1)


def cursor_pos() -> tuple[int, int] | None:
    point = _wt.POINT()
    if _U32.GetCursorPos(ctypes.byref(point)):
        return point.x, point.y
    return None


def _monitor_rect(monitor) -> tuple[int, int, int, int] | None:
    info = _MONINFO()
    info.cbSize = ctypes.sizeof(info)
    if monitor and _U32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        rect = info.rcMonitor
        return rect.left, rect.top, rect.right, rect.bottom
    return None


def monitor_rect_for_point(x: int, y: int) -> tuple[int, int, int, int] | None:
    return _monitor_rect(_U32.MonitorFromPoint(_wt.POINT(x, y), 2))  # MONITOR_DEFAULTTONEAREST


def monitor_rect_for_hwnd(hwnd) -> tuple[int, int, int, int] | None:
    return _monitor_rect(_U32.MonitorFromWindow(hwnd, 2)) if hwnd else None


class _LayeredSurface:
    """A top-level HWND shown through UpdateLayeredWindow: premultiplied BGRA, true per-pixel alpha."""

    GWL_EXSTYLE, WS_EX_LAYERED, ULW_ALPHA, AC_SRC_ALPHA, GA_ROOT = -20, 0x00080000, 2, 1, 2

    def __init__(self):
        self.hwnd = None
        self.memdc = self.bmp = self.old = None
        self.bits = None
        self.size = (0, 0)
        self._presented_alpha = None

    def attach(self, root) -> bool:
        if self.hwnd:
            return True
        inner = root.winfo_id()
        top = _U32.GetAncestor(inner, self.GA_ROOT) or inner
        ex = _GWL(top, self.GWL_EXSTYLE)
        # drop + re-add the bit so an earlier SetLayeredWindowAttributes() cannot make UpdateLayeredWindow fail
        _SWL(top, self.GWL_EXSTYLE, ex & ~self.WS_EX_LAYERED)
        _SWL(top, self.GWL_EXSTYLE, ex | self.WS_EX_LAYERED)
        self.hwnd = top
        return True

    def _alloc(self, w: int, h: int):
        self.free()
        screen = _U32.GetDC(None)
        try:
            self.memdc = _G32.CreateCompatibleDC(screen)
            if not self.memdc:
                raise OSError("Could not create the layered-window memory DC")
            bmi = _BMI()
            bmi.header.biSize = ctypes.sizeof(_BMIH)
            bmi.header.biWidth, bmi.header.biHeight = w, -h          # negative = top-down rows
            bmi.header.biPlanes, bmi.header.biBitCount = 1, 32
            bits = _VP()
            self.bmp = _G32.CreateDIBSection(screen, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            self.bits = bits.value
            if not self.bmp or not self.bits:
                raise OSError("Could not allocate the layered-window bitmap")
            self.old = _G32.SelectObject(self.memdc, self.bmp)
            if not self.old:
                raise OSError("Could not select the layered-window bitmap")
        except OSError:
            self.free()
            raise
        finally:
            _U32.ReleaseDC(None, screen)
        self.size = (w, h)

    def free(self):
        if self.memdc:
            if self.old:
                _G32.SelectObject(self.memdc, self.old)
            if self.bmp:
                _G32.DeleteObject(self.bmp)
            _G32.DeleteDC(self.memdc)
        self.memdc = self.bmp = self.old = self.bits = None
        self.size = (0, 0)
        self._presented_alpha = None

    def upload(self, rgba: "Image.Image"):
        w, h = rgba.size
        if (w, h) != self.size or not self.bits:
            self._alloc(w, h)
        data = rgba.tobytes("raw", "BGRa")  # BGRA with premultiplied alpha for UpdateLayeredWindow
        ctypes.memmove(self.bits, data, len(data))
        self._presented_alpha = None

    def bounds(self):
        rc = _wt.RECT()
        if self.hwnd and _U32.GetWindowRect(self.hwnd, ctypes.byref(rc)):
            return rc.left, rc.top, rc.right, rc.bottom
        return None

    def rect(self):
        bounds = self.bounds()
        return bounds[:2] if bounds is not None else (0, 0)

    def present(self, x=None, y=None, alpha: float = 1.0):
        if not (self.hwnd and self.memdc):
            return False
        if x is None or y is None:
            x, y = self.rect()
        pt = _wt.POINT(int(x), int(y))
        alpha_byte = int(clamp(alpha, 0.0, 1.0) * 255)
        if alpha_byte == self._presented_alpha:
            # A NULL source DC moves the existing layered bitmap without copying it.
            return bool(_U32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(pt), None, None,
                                                 None, 0, None, 0))
        sz, src = _wt.SIZE(*self.size), _wt.POINT(0, 0)
        blend = _BLEND(0, 0, alpha_byte, self.AC_SRC_ALPHA)
        screen = _U32.GetDC(None)
        try:
            presented = bool(_U32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(pt), ctypes.byref(sz),
                                                      self.memdc, ctypes.byref(src), 0, ctypes.byref(blend),
                                                      self.ULW_ALPHA))
            if presented:
                self._presented_alpha = alpha_byte
            return presented
        finally:
            _U32.ReleaseDC(None, screen)
