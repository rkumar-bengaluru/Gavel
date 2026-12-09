"""RFC 8785 (JCS) canonical JSON and SHA-256 hashing."""

from __future__ import annotations

import hashlib
from typing import Any

import rfc8785


def canonical(obj: Any) -> bytes:
    """Serialize ``obj`` to RFC 8785 canonical JSON bytes.

    Raises ValueError for values JCS cannot represent (NaN, infinities, unsafe integers).
    """
    try:
        return rfc8785.dumps(obj)
    except rfc8785.CanonicalizationError as exc:
        raise ValueError(str(exc)) from exc


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase hex SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_hex(obj: Any) -> str:
    """Return sha256(JCS(obj)) as lowercase hex."""
    return sha256_bytes(canonical(obj))
