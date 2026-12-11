import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

def fmt_bytes(n: int | float) -> str:
    """
    Format a byte count using a readable storage unit.
    """
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"

def fmt_time(ts: int | None) -> str:
    """
    Format a file timestamp for display in the diff table.
    """
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""

def open_path(path: str | Path) -> None:
    """
    Open a file or folder with the OS default handler.
    """
    path = str(path)
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])