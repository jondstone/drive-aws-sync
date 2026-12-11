import os
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from dotenv import load_dotenv

@dataclass(frozen=True)
class Config:
    """
    Mirror paths from .env, with fixed execution defaults.
    """
    home: Path
    drive_a: str = ""
    drive_b: str = ""
    aws_bucket: str = ""
    ignore_patterns: tuple[str, ...] = ()
    workers_local: int = 8
    workers_s3: int = 16
    tolerance: int = 2
    hash_ext: frozenset[str] = frozenset()
    hash_all: bool = False
    log_successes: bool = True
    keep_logs: int = 30

    @property
    def logs_dir(self) -> Path:
        """
        Return the directory containing sync logs.
        """
        return self.home / "logs"

    @property
    def state_path(self) -> Path:
        """
        Return the SQLite state database path.
        """
        return self.home / "state.db"

def load_config() -> Config:
    """
    Load AWS credentials and the three configured mirror locations.
    """
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    home = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "SyncTool"
    home.mkdir(parents=True, exist_ok=True)
    return Config(
        home=home,
        drive_a=(os.getenv("DRIVE_A") or "").strip(),
        drive_b=(os.getenv("DRIVE_B") or "").strip(),
        aws_bucket=(os.getenv("AWS_BUCKET") or "").strip(),
        ignore_patterns=tuple(
            pattern.strip().replace("\\", "/").strip("/").casefold()
            for pattern in (os.getenv("IGNORE_PATTERNS") or "").split(",")
            if pattern.strip().strip("/\\")
        ),
    )

def is_ignored(rel_path: str, patterns: tuple[str, ...]) -> bool:
    """
    Match names or relative paths, including ignored ancestor folders, without case sensitivity.
    """
    if not patterns:
        return False
    parts = rel_path.replace("\\", "/").strip("/").casefold().split("/")
    for pattern in patterns:
        candidates = ("/".join(parts[:i]) for i in range(1, len(parts) + 1)) if "/" in pattern else parts
        if any(fnmatchcase(candidate, pattern) for candidate in candidates):
            return True
    return False