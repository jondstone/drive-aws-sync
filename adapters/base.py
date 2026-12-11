from collections.abc import Callable
from threading import Event
from typing import Protocol
from synctool.models import FileEntry, ScanResult

ProgressCallback = Callable[[int], None]

class Source(Protocol):
    """
    A readable local tree. Relative paths always use forward slashes.
    """
    root: str
    kind: str

    @property
    def label(self) -> str:
        """
        Return the display label for this storage endpoint.
        """

    def abs(self, rel: str) -> str:
        """
        Resolve a relative file path for this storage endpoint.
        """
    def check(self) -> None:
        """
        Validate that this storage endpoint can be accessed.
        """
    def scan(self) -> ScanResult:
        """
        Return a listing of files and any scan errors.
        """

class Destination(Protocol):
    """
    A writable tree; scanning must never mutate its contents.
    """
    kind: str

    @property
    def label(self) -> str:
        """
        Return the display label for this storage endpoint.
        """

    def abs(self, rel: str) -> str:
        """
        Resolve a relative file path for this storage endpoint.
        """
    def check(self) -> None:
        """
        Validate that this storage endpoint can be accessed.
        """
    def scan(self) -> ScanResult:
        """
        Return a listing of files and any scan errors.
        """
    def put(
        self, src_abs: str, rel: str, progress_cb: ProgressCallback | None = None
    ) -> FileEntry:
        """
        Copy or upload one file while reporting transferred bytes.
        """
    def delete(self, rel: str) -> None:
        """
        Delete the selected destination file.
        """

class BatchDeleteDestination(Protocol):
    """
    Report each selected file after all its versions have been processed.
    """

    def delete_many(
        self,
        rel_paths: list[str],
        on_done: Callable[[str, Exception | None], None],
        cancel: Event | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        """
        Delete selected files in batches and report each file outcome.
        """