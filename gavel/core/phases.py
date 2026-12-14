"""The phases of a small-profile step (M6 D7-D8). Task 7 adds only the parse status; Task 8 adds the phase layout and
prompts."""

from __future__ import annotations

from typing import Literal

# How a phase answer was read (D7): only the expected tokens (`strict`), found in other text (`recovered`), or not
# found at all (`failed`).
ParseStatus = Literal["strict", "recovered", "failed"]
