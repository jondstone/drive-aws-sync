import threading
from PySide6.QtCore import QThread, Signal
from synctool.config import Config
from synctool.executor import Executor
from synctool.models import DiffItem
from synctool.runlog import RunLog
from synctool.service import ScanOutcome, scan_and_diff
from synctool.state import StateDB

class ScanWorker(QThread):
    """
    Perform validation and scanning without blocking UI event processing.
    """
    done = Signal(object)
    failed = Signal(str)
    status = Signal(str)

    def __init__(self, src: str, dst: str, cfg: Config, state: StateDB):
        """
        Store the paths and settings needed by the background scan.
        """
        super().__init__()
        self.source_path = src
        self.destination_path = dst
        self.cfg = cfg
        self.state = state

    def run(self) -> None:
        """
        Perform the scan and emit its outcome or error.
        """
        try:
            outcome = scan_and_diff(
                self.source_path,
                self.destination_path,
                self.cfg,
                self.state,
                status=self.status.emit,
            )
            self.done.emit(outcome)
        except Exception as e:
            self.failed.emit(f"{type(e).__name__}: {e}")

class SyncWorker(QThread):
    """
    Bridge executor callbacks to queued Qt signals.
    Snapshots retain Python integer byte counters for large files.
    """

    progress = Signal(object)
    done = Signal(object)
    crashed = Signal(str)

    def __init__(
        self,
        outcome: ScanOutcome,
        items: list[DiffItem],
        state: StateDB,
        cfg: Config,
        cancel: threading.Event,
    ):
        """
        Store the approved plan and callbacks needed by the sync worker.
        """
        super().__init__()
        self.outcome = outcome
        self.items = items
        self.state = state
        self.cfg = cfg
        self.cancel = cancel

    def run(self) -> None:
        """
        Execute the approved plan and emit progress, results or an error.
        """
        try:
            o = self.outcome
            log = RunLog(self.cfg.logs_dir, self.cfg.keep_logs, self.cfg.log_successes)
            ex = Executor(
                o.source,
                o.dest,
                self.items,
                self.state,
                o.target,
                self.cfg,
                log,
                on_progress=self.progress.emit,
                cancel=self.cancel,
            )
            self.done.emit(ex.run())
        except Exception as e:
            self.crashed.emit(f"{type(e).__name__}: {e}")