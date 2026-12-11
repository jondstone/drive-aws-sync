import os
import re
from synctool.config import Config
from .base import Destination
from .local import LocalDest, LocalSource

_S3_RE = re.compile(r"^s3://([^/]+)/?(.*)$", re.I)

def open_source(text: str, cfg: Config) -> LocalSource:
    """
    Create a local source using the configured ignore patterns.
    """
    text = text.strip()
    if not text:
        raise ValueError("Choose a source folder.")
    if _is_s3(text):
        raise ValueError("Source must be a local folder.")
    return LocalSource(text, cfg.ignore_patterns)

def open_dest(text: str, cfg: Config) -> Destination:
    """
    Create the local or S3 destination for the configured path.
    """
    text = text.strip()
    if not text:
        raise ValueError("Choose a destination (folder or s3://bucket/prefix).")
    m = _S3_RE.match(text)
    if m:
        from .s3 import S3Dest

        return S3Dest(m.group(1), m.group(2), cfg.workers_s3, cfg.ignore_patterns)
    return LocalDest(text, cfg.ignore_patterns)

def same_location(src: LocalSource, dst) -> bool:
    """
    Reject identical or nested trees, including paths resolved through links.
    """
    if dst.kind != "local":
        return False
    source = os.path.normcase(os.path.realpath(src.root))
    destination = os.path.normcase(os.path.realpath(dst.root))
    try:
        return os.path.commonpath((source, destination)) in (source, destination)
    except ValueError:  # Different Windows drives cannot overlap.
        return False

def _is_s3(text: str) -> bool:
    """
    Identify an S3 destination URI.
    """
    return text.strip().lower().startswith("s3://")