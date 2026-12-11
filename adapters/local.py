import os
import shutil
import stat
from synctool.models import FileEntry, ScanResult
from synctool.config import is_ignored

EXCLUDE_DIRS = {"$RECYCLE.BIN", "System Volume Information"}
TMP_SUFFIX = ".synctmp"

class LocalSource:
    """
    Walk a local tree without following links or modifying files.
    """

    kind = "local"

    def __init__(self, root: str, ignore_patterns: tuple[str, ...] = ()):
        """
        Store the local root and ignore patterns used during scanning.
        """
        self.root = os.path.abspath(root)
        self.ignore_patterns = ignore_patterns

    @property
    def label(self) -> str:
        """
        Return the display label for this storage endpoint.
        """
        return self.root

    def abs(self, rel: str) -> str:
        """
        Resolve a relative file path for this storage endpoint.
        """
        return _long_path(os.path.join(self.root, *rel.split("/")))

    def check(self) -> None:
        """
        Validate that this storage endpoint can be accessed.
        """
        if not os.path.isdir(self.root):
            raise FileNotFoundError(f"Folder not found or drive not connected: {self.root}")

    def scan(self) -> ScanResult:
        """
        Return a listing of files and any scan errors.
        """
        self.check()
        res = ScanResult()
        stack = [""]
        while stack:
            rel_dir = stack.pop()
            full = os.path.join(self.root, *rel_dir.split("/")) if rel_dir else self.root
            try:
                with os.scandir(_long_path(full)) as it:
                    for e in it:
                        name = e.name
                        try:
                            if e.is_symlink():
                                continue
                            rel = f"{rel_dir}/{name}" if rel_dir else name
                            if is_ignored(rel, self.ignore_patterns):
                                continue
                            if e.is_dir(follow_symlinks=False):
                                if name not in EXCLUDE_DIRS:
                                    stack.append(rel)
                            elif e.is_file(follow_symlinks=False):
                                if name.endswith(TMP_SUFFIX):
                                    continue
                                st = e.stat(follow_symlinks=False)
                                res.entries[rel] = FileEntry(rel, st.st_size, int(st.st_mtime))
                        except OSError as ex:
                            res.errors.append(f"{rel_dir}/{name}: {ex}")
            except OSError as ex:
                res.errors.append(f"{rel_dir or '.'}: {ex}")
                if rel_dir:
                    res.failed_dirs.append(rel_dir + "/")
        return res

class LocalDest(LocalSource):
    """
    Publish copies atomically and permanently delete approved destination files.
    """

    def check(self) -> None:
        # destination folder may not exist yet; create on first copy
        """
        Validate that this storage endpoint can be accessed.
        """
        if os.path.exists(self.root) and not os.path.isdir(self.root):
            raise NotADirectoryError(self.root)

    def scan(self) -> ScanResult:
        """
        Return a listing of files and any scan errors.
        """
        if not os.path.isdir(self.root):
            return ScanResult()
        return super().scan()

    def put(self, src_abs: str, rel: str, progress_cb=None) -> FileEntry:
        """
        Copy or upload one file while reporting transferred bytes.
        """
        dst = self.abs(rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + TMP_SUFFIX
        try:
            # A previous failed replacement may have left a read-only temp file.
            self._clear_readonly(tmp)
            with open(src_abs, "rb") as fi, open(tmp, "wb") as fo:
                while True:
                    buf = fi.read(1024 * 1024)
                    if not buf:
                        break
                    fo.write(buf)
                    if progress_cb:
                        progress_cb(len(buf))
            shutil.copystat(src_abs, tmp)
            # Windows refuses to replace read-only destinations, including Git objects.
            previous_mode = self._clear_readonly(dst)
            try:
                os.replace(tmp, dst)
            except BaseException:
                if previous_mode is not None:
                    try:
                        os.chmod(dst, previous_mode)
                    except OSError:
                        pass  # Preserve the original transfer error.
                raise
        except BaseException:
            try:
                self._clear_readonly(tmp)
                os.remove(tmp)
            except OSError:
                pass
            raise
        st = os.stat(dst)
        return FileEntry(rel, st.st_size, int(st.st_mtime))

    def delete(self, rel: str) -> None:
        """
        Delete the selected destination file.
        """
        path = self.abs(rel)
        os.remove(path)
        self._prune_empty(os.path.dirname(path))

    @staticmethod
    def _clear_readonly(path: str) -> int | None:
        """
        Clear Windows read-only attributes without changing source permissions.
        """
        if os.name != "nt":
            return None
        try:
            mode = os.stat(path).st_mode
        except FileNotFoundError:
            return None
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode | stat.S_IWRITE)
            return mode
        return None

    def _prune_empty(self, d: str) -> None:
        """
        Remove empty parent directories without removing the destination root.
        """
        root = _long_path(self.root)
        while d and os.path.normcase(d) != os.path.normcase(root):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)

def _long_path(p: str) -> str:
    """
    Windows extended-length path so >260 char paths work.
    """
    if os.name != "nt":
        return p
    p = os.path.abspath(p)
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p