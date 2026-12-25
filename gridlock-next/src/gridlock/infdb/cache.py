"""Files that are either complete or absent, named by what determines their content."""

import hashlib
import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


def digest(*parts: object) -> str:
    """Return a short name for a combination of JSON-serialisable values."""
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]


def write(path: Path, text: str) -> None:
    """Write a file so that a crash or a concurrent run never leaves a partial one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def log_reuse(what: str, path: Path) -> None:
    """Say that no download happens, and how old the reused data is."""
    downloaded = datetime.fromtimestamp(path.stat().st_mtime)
    logger.info("%s: cached copy of %s", what, downloaded.strftime("%Y-%m-%d %H:%M"))
