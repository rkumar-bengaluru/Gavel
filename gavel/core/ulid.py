"""Monotonic ULID generation (Crockford base32, 26 characters)."""

from __future__ import annotations

import os
import threading
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RANDOM_MASK = (1 << 80) - 1
_lock = threading.Lock()
_last_ms = -1
_last_random = 0


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(_ALPHABET[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_ulid() -> str:
    """Return a 26-character ULID, strictly increasing within this process.

    Layout: 48-bit millisecond timestamp followed by 80 random bits. When the
    millisecond repeats, the random part is incremented instead of re-drawn so
    that IDs generated in the same millisecond still sort in creation order.
    """
    global _last_ms, _last_random
    with _lock:
        now_ms = max(time.time_ns() // 1_000_000, _last_ms)  # never move backwards
        if now_ms == _last_ms:
            _last_random = (_last_random + 1) & _RANDOM_MASK
            if _last_random == 0:
                # 80-bit space exhausted within one millisecond; advance the clock.
                now_ms += 1
                _last_random = int.from_bytes(os.urandom(10), "big")
        else:
            _last_random = int.from_bytes(os.urandom(10), "big")
        _last_ms = now_ms
        ts_part = _encode(now_ms & ((1 << 48) - 1), 10)
        rand_part = _encode(_last_random, 16)
    return ts_part + rand_part
