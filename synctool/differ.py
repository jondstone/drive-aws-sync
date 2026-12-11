import hashlib
import os
from typing import Callable
from .models import Action, DiffItem, FileEntry, Kind

def file_hash(path: str) -> str:
    """
    Compute the BLAKE2 content digest used by cached change detection.
    """
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def is_hash_flagged(rel: str, hash_ext, hash_all: bool) -> bool:
    """
    Return whether this file requires content hashing.
    """
    return hash_all or os.path.splitext(rel)[1].lower() in hash_ext

class Hasher:
    """
    Lazy, cached content hashing. Only used when size/mtime can't decide.
    """
    def __init__(
        self,
        src_abs: Callable[[str], str],
        dst_abs: Callable[[str], str] | None,
        hash_ext,
        hash_all,
    ):
        """
        Store path resolvers and initialize the content-hash cache.
        """
        self._src_abs, self._dst_abs = src_abs, dst_abs
        self.hash_ext, self.hash_all = hash_ext, hash_all
        self._cache: dict = {}

    def flagged(self, rel: str) -> bool:
        """
        Return whether the relative file path requires content hashing.
        """
        return is_hash_flagged(rel, self.hash_ext, self.hash_all)

    def src(self, rel: str) -> str:
        """
        Return the cached source content hash.
        """
        return self._get(("s", rel), lambda: file_hash(self._src_abs(rel)))

    def dst(self, rel: str) -> str:
        """
        Return the cached destination content hash.
        """
        return self._get(("d", rel), lambda: file_hash(self._dst_abs(rel)))

    def src_md5(self, rel: str) -> str:
        """
        Return the cached source MD5 digest for S3 ETag comparison.
        """
        return self._get(("m", rel), lambda: _file_md5(self._src_abs(rel)))

    def _get(self, key, fn):
        """
        Compute a hash once and reuse its cached value.
        """
        if key not in self._cache:
            self._cache[key] = fn()
        return self._cache[key]

def compute_diff(
    src: dict[str, FileEntry],
    dst: dict[str, FileEntry],
    *,
    dest_kind: str,
    state_rows: dict[str, dict],
    tolerance: int,
    hasher: Hasher,
    fold_case: bool = False,
    protected_dirs=(),
) -> list[DiffItem]:
    """
    Build sorted mirror actions from the source and destination listings.
    """
    items: list[DiffItem] = []
    matched: set[str] = set()
    folded = {k.casefold(): k for k in dst} if fold_case else None

    for rel, s in src.items():
        dk = rel if rel in dst else (folded.get(rel.casefold()) if folded else None)
        if dk is None:
            items.append(DiffItem(rel, Kind.NEW, Action.COPY, s, None))
            continue
        matched.add(dk)
        d = dst[dk]
        try:
            if dest_kind == "s3":
                changed = _changed_s3(rel, s, d, state_rows.get(rel), tolerance, hasher)
            else:
                changed = _changed_local(rel, s, d, tolerance, hasher)
        except OSError:
            changed = True  # unreadable: surface it; the executor logs the real reason
        if changed:
            items.append(DiffItem(rel, Kind.CHANGED, Action.COPY, s, d))

    for k, d in dst.items():
        if k in matched or any(k.startswith(p) for p in protected_dirs):
            continue
        items.append(DiffItem(k, Kind.DELETED, Action.DELETE, None, d))

    items.sort(key=lambda i: i.rel_path.lower())
    return items

def _file_md5(path: str) -> str:
    """
    Compute an MD5 digest for comparison with a single-part S3 ETag.
    """
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def _changed_local(rel: str, s: FileEntry, d: FileEntry, tol: int, hasher: Hasher) -> bool:
    """
    Compare local file metadata and optional content hashes.
    """
    if s.size != d.size or abs(s.mtime - d.mtime) > tol:
        return True
    if hasher.flagged(rel):
        return hasher.src(rel) != hasher.dst(rel)
    return False

def _changed_s3(
    rel: str, s: FileEntry, d: FileEntry, row: dict | None, tol: int, hasher: Hasher
) -> bool:
    # Remote object is exactly what this tool uploaded: compare local file to what we recorded.
    """
    Compare source metadata against the S3 listing and saved upload state.
    """
    if row and row["etag"] == d.etag and row["remote_size"] == d.size:
        if s.size != row["local_size"] or abs(s.mtime - row["local_mtime"]) > tol:
            return True
        if hasher.flagged(rel):
            # Enabling hashing later requires one upload to establish a baseline.
            return not row["content_hash"] or hasher.src(rel) != row["content_hash"]
        return False
    # Remote differs from what we uploaded, or we have never synced this key.
    if s.size != d.size:
        return True
    if row:
        return True  # replaced out-of-band; restore source version
    if hasher.flagged(rel):
        return True  # Establish a trusted baseline without per-object reads.
    # First run against an existing bucket: no per-object calls, hash only if ambiguous.
    if d.mtime >= s.mtime:
        return False  # uploaded after the last local modification
    if d.etag and "-" not in d.etag:
        return hasher.src_md5(rel) != d.etag
    return True