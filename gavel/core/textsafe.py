"""Server text shown to a model as data, never as free instruction text in a user turn (M6 D11b, F15)."""

from __future__ import annotations

import json

CUT = "…[cut]"  # appended when the text was longer than the limit


def quote_server_text(text: str, limit: int) -> str:
    """`text` cut to `limit` characters (CUT appended when it was cut), as one JSON string with every control, bidi
    and non-ASCII character escaped (printable ASCII only; DEL included), so it cannot read as an instruction."""
    cut = text[:limit] + CUT if len(text) > limit else text
    return json.dumps(cut, ensure_ascii=True).replace("\x7f", "\\u007f")
