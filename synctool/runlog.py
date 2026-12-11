import threading
from datetime import datetime
from pathlib import Path

def latest_log(logs_dir: Path) -> Path | None:
    """
    Return the most recent sync log, if one exists.
    """
    files = sorted(Path(logs_dir).glob("sync_*.log"))
    return files[-1] if files else None

class RunLog:
    """
    One plain-text log file per run.
    """
    def __init__(self, logs_dir: Path, keep: int = 30, log_successes: bool = True):
        """
        Open a unique timestamped log and initialize retention settings.
        """
        self.dir = Path(logs_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.keep, self.log_successes = keep, log_successes
        self.path = self.dir / f"sync_{datetime.now():%Y-%m-%d_%H%M%S}.log"
        n = 1
        while self.path.exists():
            self.path = self.dir / f"sync_{datetime.now():%Y-%m-%d_%H%M%S}_{n}.log"
            n += 1
        self._f = open(self.path, "w", encoding="utf-8")
        self._lock = threading.Lock()
        self._failures: list[tuple[str, str, str]] = []

    def start(self, src: str, dst: str, count: int) -> None:
        """
        Write the source, destination and selected action count to the log.
        """
        self._w(f"{self._ts()} START  {src} -> {dst}  mode=mirror  items={count}")

    def ok(self, action: str, rel: str, nbytes: int = 0) -> None:
        """
        Log one successful action when success logging is enabled.
        """
        if self.log_successes:
            extra = f"  {nbytes} bytes" if nbytes else ""
            self._w(f"{self._ts()} OK     {action.upper():7s} {rel}{extra}")

    def fail(self, action: str, rel: str, etype: str, msg: str, reason: str) -> None:
        """
        Log an action failure and retain its reason for the final summary.
        """
        self._w(f"{self._ts()} FAIL   {action.upper():7s} {rel}")
        self._w(f"                           {etype}: {msg}")
        self._w(f"                           Reason: {reason}")
        self._failures.append((action.upper(), rel, reason))

    def end(
        self, succeeded: int, failed: int, cancelled: int, duration: float, nbytes: int
    ) -> None:
        """
        Write final run totals, close the log and prune older logs.
        """
        line = f"{self._ts()} END    Succeeded: {succeeded}  Failed: {failed}"
        if cancelled:
            line += f"  Cancelled: {cancelled}"
        self._w(line + f"  Bytes: {nbytes}  Duration: {duration:.0f}s")
        if self._failures:
            self._w("")
            self._w("FAILED ITEMS")
            for action, rel, reason in self._failures:
                self._w(f"  {action:7s} {rel}    {reason}")
        with self._lock:
            self._f.close()
        self._prune()

    def _w(self, line: str) -> None:
        """
        Write and flush a log line under the file lock.
        """
        with self._lock:
            self._f.write(line + "\n")
            self._f.flush()

    @staticmethod
    def _ts() -> str:
        """
        Format the current timestamp for a log entry.
        """
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _prune(self) -> None:
        """
        Remove logs beyond the configured retention count.
        """
        files = sorted(self.dir.glob("sync_*.log"))
        for old in files[: max(0, len(files) - self.keep)]:
            try:
                old.unlink()
            except OSError:
                pass