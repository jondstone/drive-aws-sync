import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from adapters import open_dest, open_source, same_location
from adapters.base import Destination, Source
from .config import Config
from .differ import Hasher, compute_diff
from .models import Action, DiffItem, ScanResult
from .state import StateDB

S3_EXCLUDED_UPLOAD_EXTENSIONS = (".adi",)

@dataclass
class ScanOutcome:
    """
    A reviewed mirror plan tied to the exact source and destination scanned.
    """
    source: Source
    dest: Destination
    src_scan: ScanResult
    dst_scan: ScanResult
    items: list[DiffItem]
    target: str

def scan_and_diff(
    src_text: str,
    dst_text: str,
    cfg: Config,
    state: StateDB,
    status: Callable[[str], None] = lambda s: None,
) -> ScanOutcome:
    """
    Validate endpoints, scan concurrently, then compute a side-effect-free plan.
    """
    source = open_source(src_text, cfg)
    dest = open_dest(dst_text, cfg)
    if same_location(source, dest):
        raise ValueError("Source and destination must be separate, non-overlapping folders.")
    source.check()
    dest.check()
    status("Scanning source and destination…")
    with ThreadPoolExecutor(2) as ex:
        fs, fd = ex.submit(source.scan), ex.submit(dest.scan)
        src_scan, dst_scan = fs.result(), fd.result()
    # A partial tree is unsafe for mirror deletion, even when some files were read.
    if src_scan.errors or dst_scan.errors:
        raise OSError(
            "Scan incomplete. Resolve unreadable paths and scan again. "
            + (src_scan.errors + dst_scan.errors)[0]
        )
    target = f"{source.root}=>{dest.label}"
    rows = state.get_all(target) if dest.kind == "s3" else {}
    status("Comparing…")
    hasher = Hasher(
        source.abs, dest.abs if dest.kind == "local" else None, cfg.hash_ext, cfg.hash_all
    )
    items = compute_diff(
        src_scan.entries,
        dst_scan.entries,
        dest_kind=dest.kind,
        state_rows=rows,
        tolerance=cfg.tolerance,
        hasher=hasher,
        fold_case=(dest.kind == "local" and os.name == "nt"),
        protected_dirs=tuple(src_scan.failed_dirs),
    )
    if dest.kind == "s3":
        items = [item for item in items if not (
            item.action is Action.COPY
            and item.rel_path.casefold().endswith(S3_EXCLUDED_UPLOAD_EXTENSIONS)
        )]
    return ScanOutcome(source, dest, src_scan, dst_scan, items, target)