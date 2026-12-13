"""Host facts read through ctypes only (no PowerShell): may be imported anywhere (M4a C3)."""

from __future__ import annotations

import ctypes


def _is_user_an_admin() -> int:
    return ctypes.windll.shell32.IsUserAnAdmin()


def is_elevated() -> bool:
    """True when this process holds an elevated (admin) token; True on any error, unknown counts as elevated."""
    try:
        return _is_user_an_admin() != 0
    except Exception:  # noqa: BLE001 - fail closed: unknown counts as elevated (C3)
        return True
