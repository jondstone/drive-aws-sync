import sqlite3
import threading
from pathlib import Path

class StateDB:
    """
    Remembers what was last uploaded so scans need no per-object S3 calls.
    """
    def __init__(self, path: str | Path):
        """
        Open the SQLite connection and create the upload-state table if needed.
        """
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS synced (
                target TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                local_size INTEGER NOT NULL,
                local_mtime INTEGER NOT NULL,
                remote_size INTEGER NOT NULL,
                etag TEXT,
                content_hash TEXT,
                PRIMARY KEY (target, rel_path))"""
        )
        self._db.commit()

    def get_all(self, target: str) -> dict[str, dict]:
        """
        Read the saved upload metadata for one source and destination pair.
        """
        with self._lock:
            cur = self._db.execute(
                "SELECT rel_path, local_size, local_mtime, remote_size, etag, content_hash "
                "FROM synced WHERE target=?",
                (target,),
            )
            return {
                r[0]: {
                    "local_size": r[1],
                    "local_mtime": r[2],
                    "remote_size": r[3],
                    "etag": r[4],
                    "content_hash": r[5],
                }
                for r in cur
            }

    def upsert(self, target, rel, local_size, local_mtime, remote_size, etag, content_hash=None):
        """
        Commit the latest successful upload metadata for one file.
        """
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO synced VALUES (?,?,?,?,?,?,?)",
                (target, rel, local_size, local_mtime, remote_size, etag, content_hash),
            )
            self._db.commit()

    def delete(self, target: str, rel: str) -> None:
        """
        Commit removal of the saved upload record for one file.
        """
        with self._lock:
            self._db.execute("DELETE FROM synced WHERE target=? AND rel_path=?", (target, rel))
            self._db.commit()

    def close(self) -> None:
        """
        Close the shared SQLite connection under its lock.
        """
        with self._lock:
            self._db.close()