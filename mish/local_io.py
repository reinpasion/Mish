"""Log and timestamp helpers for Mish's local data."""
from __future__ import annotations

from datetime import datetime

from .config import DATA_DIR


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def log(*parts):
    """Append to Documents/Mish/Mish.log (the exe has no console). Never raises."""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        p = DATA_DIR / "Mish.log"
        if p.exists() and p.stat().st_size > 200_000:
            p.unlink()
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{now_iso()} {' '.join(str(x) for x in parts)}\n")
    except Exception:
        pass
