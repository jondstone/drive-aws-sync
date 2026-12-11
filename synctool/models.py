from dataclasses import dataclass, field
from enum import Enum

class Kind(Enum):
    """
    Identify whether a file is new, changed or destination-only.
    """
    NEW = "new"
    CHANGED = "changed"
    DELETED = "deleted"

class Action(Enum):
    """
    Identify the copy or deletion action assigned to a diff item.
    """
    COPY = "copy"
    DELETE = "delete"

@dataclass(frozen=True)
class FileEntry:
    """
    Metadata from one listing; S3 mtime represents upload time.
    """

    rel_path: str
    size: int
    mtime: int  # epoch seconds (UTC)
    etag: str | None = None

@dataclass
class ScanResult:
    """
    A listing with explicit errors so incomplete scans cannot delete data.
    """

    entries: dict[str, FileEntry] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    failed_dirs: list[str] = field(default_factory=list)  # rel prefixes ending in "/"

@dataclass
class DiffItem:
    """
    One proposed action, selected for execution until the user unticks it.
    """
    rel_path: str
    kind: Kind
    action: Action
    src: FileEntry | None = None
    dst: FileEntry | None = None
    selected: bool = True

    @property
    def transfer_bytes(self) -> int:
        """
        Return the selected copy action size, or zero for a deletion.
        """
        return self.src.size if (self.action is Action.COPY and self.src) else 0

    @property
    def delete_bytes(self) -> int:
        """
        Return the selected deletion action size, or zero for a copy.
        """
        return self.dst.size if (self.action is Action.DELETE and self.dst) else 0