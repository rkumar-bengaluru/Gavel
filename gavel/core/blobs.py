"""Content-addressed blob store: blobs live at ``root/sha256/<sha[:2]>/<sha>``."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from gavel.core.canon import canonical, sha256_bytes


class BlobCorrupt(Exception):
    """Raised when a blob's bytes no longer hash to its name."""


class BlobStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path(self, sha: str) -> Path:
        return self.root / "sha256" / sha[:2] / sha

    def put(self, data: bytes) -> str:
        """Store ``data`` and return its sha256 hex digest. Idempotent."""
        sha = sha256_bytes(data)
        final = self.path(sha)
        if final.exists():
            return sha
        final.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file in the same folder, then rename, so a crash never
        # leaves a partial blob under its final name.
        fd, tmp_name = tempfile.mkstemp(dir=final.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, final)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return sha

    def put_json(self, obj: Any) -> str:
        """Store the canonical (JCS) JSON form of ``obj`` and return its hash."""
        return self.put(canonical(obj))

    def get(self, sha: str) -> bytes:
        """Return the blob's bytes. Raises BlobCorrupt if the content hash does not match."""
        data = self.path(sha).read_bytes()
        if sha256_bytes(data) != sha:
            raise BlobCorrupt(f"blob {sha} does not match its content hash")
        return data

    def get_json(self, sha: str) -> Any:
        return json.loads(self.get(sha).decode("utf-8"))
