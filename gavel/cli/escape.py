"""Escaping for text the CLI prints that it did not write: logs, server definitions, model answers."""

from __future__ import annotations

import unicodedata

_FORMAT_CATEGORIES = frozenset({"Cf", "Zl", "Zp"})


def escape(text: str, *, c0: bool) -> str:
    """Escape what could drive a terminal. c0=False leaves C0 to json.dumps."""
    out = []
    for ch in text:
        o = ord(ch)
        if unicodedata.category(ch) in _FORMAT_CATEGORIES:
            out.append(f"\\u{o:04x}" if o <= 0xFFFF else f"\\U{o:08x}")
        elif o == 0x7F or 0x80 <= o <= 0x9F or (c0 and o < 0x20):
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    return "".join(out)


def escape_text(v: object) -> str:
    """One line, never raw controls (no backslash doubling)."""
    return escape(v if isinstance(v, str) else str(v), c0=True)


def escape_lines(text: str) -> str:
    """Like escape_text, but keeps line breaks ("\\n"): for multi-line text such as a final answer."""
    return "\n".join(escape_text(line) for line in text.split("\n"))
