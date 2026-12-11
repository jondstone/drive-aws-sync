import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import cast
from adapters.base import BatchDeleteDestination, Destination, Source
from .config import Config
from .differ import file_hash, is_hash_flagged
from .errors import explain
from .models import Action, DiffItem
from .runlog import RunLog
from .state import StateDB

@dataclass
class Failure:
    """
    Keep a failed action and its user-facing reason available for retry.
    """

    item: DiffItem
    error_type: str
    message: str
    reason: str

@dataclass
class RunResult:
    """
    Aggregate execution outcomes without coupling the executor to a UI.
    """

    succeeded: list[DiffItem] = field(default_factory=list)
    failed: list[Failure] = field(default_factory=list)
    cancelled: int = 0
    bytes_done: int = 0
    bytes_deleted: int = 0
    duration: float = 0.0
    log_path: str = ""

@dataclass(frozen=True)
class FileProgress:
    """
    One active file's logical transfer bytes, independent of transport retries.
    """

    rel_path: str
    bytes_done: int
    total_bytes: int

@dataclass(frozen=True)
class RunProgress:
    """
    An immutable progress snapshot safe to pass from workers to the UI.
    """

    done: int
    total: int
    bytes_done: int
    total_bytes: int
    active: tuple[FileProgress, ...]
    phase: str
    status: str
    sequence: int = 0

class Executor:
    """
    Execute selected actions independently and record only successful uploads.
    Cancellation stops queued actions. An in-flight copy finishes atomically.
    Failures are collected per item so remaining work can continue.
    """

    def __init__(
        self,
        source: Source,
        dest: Destination,
        items: list[DiffItem],
        state: StateDB,
        target: str,
        cfg: Config,
        runlog: RunLog,
        on_progress=None,
        cancel: threading.Event | None = None,
    ):
        """
        Store the approved actions and initialize progress and cancellation state.
        """
        self.source, self.dest, self.state, self.target, self.cfg = source, dest, state, target, cfg
        self.runlog = runlog
        self.items = [i for i in items if i.selected]
        self.on_progress = on_progress
        self.cancel = cancel or threading.Event()
        self._lock = threading.Lock()
        self._bytes = 0
        self._done = 0
        self._last_emit = 0.0
        self._active: dict[str, FileProgress] = {}
        self._copy_count = sum(item.action is Action.COPY for item in self.items)
        self._copies_done = 0
        self._status = ""
        self._sequence = 0
        self.total_bytes = sum(i.transfer_bytes for i in self.items)

    def run(self) -> RunResult:
        """
        Execute the selected plan and return its logged outcome.
        """
        t0 = time.monotonic()
        res = RunResult(log_path=str(self.runlog.path))
        self.runlog.start(self.source.label, self.dest.label, len(self.items))
        workers = self.cfg.workers_s3 if self.dest.kind == "s3" else self.cfg.workers_local
        cloud_deletes = [
            item for item in self.items
            if self.dest.kind == "s3" and item.action is Action.DELETE
        ]
        ordered = [
            item for item in self.items
            if not (self.dest.kind == "s3" and item.action is Action.DELETE)
        ]
        ordered.sort(key=lambda item: item.action is Action.DELETE)
        try:
            self._emit(force=True)
            with ThreadPoolExecutor(max(1, workers)) as ex:
                futs = {ex.submit(self._do, it): it for it in ordered}
                for fut in as_completed(futs):
                    item = futs[fut]
                    status, exc = fut.result()
                    self._record_result(res, item, status, exc)
            if cloud_deletes:
                self._delete_s3_batch(cloud_deletes, res)
        finally:
            res.bytes_done = sum(i.transfer_bytes for i in res.succeeded)
            res.bytes_deleted = sum(i.delete_bytes for i in res.succeeded)
            res.duration = time.monotonic() - t0
            self.runlog.end(
                len(res.succeeded), len(res.failed), res.cancelled, res.duration, res.bytes_done
            )
        return res

    #  Progress Bar
    def _emit(self, status: str | None = None, force: bool = False) -> None:
        """
        Publish a throttled immutable snapshot of overall and per-file progress.
        """
        if not self.on_progress:
            return
        with self._lock:
            if status is not None:
                self._status = status
            now = time.monotonic()
            if not force and now - self._last_emit < 0.1:
                return
            self._last_emit = now
            self._sequence += 1
            snapshot = RunProgress(
                self._done,
                len(self.items),
                min(self._bytes, self.total_bytes),
                self.total_bytes,
                tuple(self._active.values()),
                "delete" if self._copies_done == self._copy_count else "transfer",
                self._status,
                self._sequence,
            )
        self.on_progress(snapshot)

    def _add_bytes(self, rel: str, n: int) -> None:
        """
        Update one active file and the overall byte count from a transfer callback.
        """
        with self._lock:
            previous = self._active[rel]
            done = max(0, min(previous.total_bytes, previous.bytes_done + n))
            self._active[rel] = FileProgress(rel, done, previous.total_bytes)
            self._bytes += done - previous.bytes_done
        self._emit()

    # Work
    def _copy(self, item: DiffItem) -> None:
        """
        Transfer one selected file and record successful S3 upload state.
        """
        rel = item.rel_path
        src_abs = self.source.abs(rel)
        st = os.stat(src_abs)
        with self._lock:
            self._active[rel] = FileProgress(rel, 0, item.transfer_bytes)
        self._emit()
        entry = self.dest.put(src_abs, rel, lambda n: self._add_bytes(rel, n))
        after = os.stat(src_abs)
        if (st.st_size, st.st_mtime_ns, st.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise OSError("Source changed during transfer. Scan again and retry this file.")
        if self.dest.kind == "s3":
            chash = (
                file_hash(src_abs)
                if is_hash_flagged(rel, self.cfg.hash_ext, self.cfg.hash_all)
                else None
            )
            self.state.upsert(
                self.target, rel, st.st_size, int(st.st_mtime), entry.size, entry.etag, chash
            )

    def _delete(self, item: DiffItem) -> None:
        """
        Delete one destination file and remove its saved S3 state when applicable.
        """
        self.dest.delete(item.rel_path)
        if self.dest.kind == "s3":
            self.state.delete(self.target, item.rel_path)

    def _do(self, item: DiffItem):
        """
        Execute one selected action and return its status or exception.
        """
        if self.cancel.is_set():
            return "cancelled", None
        try:
            self._copy(item) if item.action is Action.COPY else self._delete(item)
            return "ok", None
        except Exception as e:  # one failure never aborts the run
            return "fail", e

    def _record_result(self, res: RunResult, item: DiffItem, status: str, error=None) -> None:
        """
        Record one completed file consistently for individual and batched actions.
        """
        with self._lock:
            self._done += 1
            self._active.pop(item.rel_path, None)
            if item.action is Action.COPY:
                self._copies_done += 1
        if status == "ok":
            res.succeeded.append(item)
            self.runlog.ok(item.action.value, item.rel_path, item.transfer_bytes)
        elif status == "fail":
            error_type, message, reason = explain(error)
            res.failed.append(Failure(item, error_type, message, reason))
            self.runlog.fail(item.action.value, item.rel_path, error_type, message, reason)
        else:
            res.cancelled += 1
        self._emit(force=(self._done == len(self.items)))

    def _delete_s3_batch(self, items: list[DiffItem], res: RunResult) -> None:
        """
        Batch cloud deletes while retaining per-file results, retry and cancellation.
        """
        pending = {item.rel_path: item for item in items}

        def _completed(rel: str, error: Exception | None) -> None:
            """
            Record the result of a batched S3 file deletion.
            """
            item = pending.pop(rel)
            if error is None:
                try:
                    self.state.delete(self.target, rel)
                except Exception as state_error:
                    error = state_error
            self._record_result(res, item, "fail" if error else "ok", error)

        try:
            cast(BatchDeleteDestination, self.dest).delete_many(
                list(pending),
                _completed,
                cancel=self.cancel,
                on_status=lambda text: self._emit(text, force=True),
            )
        except Exception as error:
            for rel in list(pending):
                _completed(rel, error)
        else:
            for item in pending.values():
                self._record_result(res, item, "cancelled")