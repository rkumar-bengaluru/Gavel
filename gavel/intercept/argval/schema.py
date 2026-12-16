"""Syntactic coercion and schema validation of a call's arguments (design 4.6). Moved out of ArgValidate (M6 D12)."""

from __future__ import annotations

import math
import re
from typing import Any

from jsonschema.exceptions import ValidationError
from jsonschema.validators import validator_for

_INT = re.compile(r"-?[0-9]+")
_NUM = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_SAFE = 2**53 - 1  # the largest integer JCS (design 3.2) can hash


def _coerce_number(value: str, integer: bool) -> int | float | None:
    """The number a string spells, or None when it is malformed, non-finite or outside the JCS-safe range."""
    if _INT.fullmatch(value):
        n = int(value) if len(value) < 40 else None
        return n if n is not None and abs(n) <= _SAFE else None
    if integer or not _NUM.fullmatch(value):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _escape(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def properties(schema: Any) -> dict | None:
    """The declared properties, or None when the schema declares none (an open schema: no key is undeclared)."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    return props if isinstance(props, dict) else None


def coercion_patch(schema: Any, args: dict) -> list[dict]:
    """RFC 6902 replaces for "true"/"false" strings of boolean arguments and numeric strings of number arguments."""
    props = properties(schema) or {}
    patch: list[dict] = []
    for key, value in args.items():
        want = props.get(key, {}).get("type") if isinstance(props.get(key), dict) else None
        if want == "boolean" and value in ("true", "false") and isinstance(value, str):
            patch.append({"op": "replace", "path": f"/{_escape(key)}", "value": value == "true"})
        elif want in ("integer", "number") and isinstance(value, str):
            number = _coerce_number(value, want == "integer")
            if number is not None:
                patch.append({"op": "replace", "path": f"/{_escape(key)}", "value": number})
    return patch


def first_error(schema: Any, args: dict) -> ValidationError | None:
    """The first schema error in path, then message, order: the same call always gets the same one."""
    errors = validator_for(schema)(schema).iter_errors(args)
    return min(errors, key=lambda e: (tuple(map(str, e.absolute_path)), e.message), default=None)


def error_field(error: ValidationError, args: dict) -> str | None:
    """The argument an error names: the first missing required one, else the first path element."""
    if error.validator == "required" and isinstance(error.validator_value, list):
        return next((r for r in error.validator_value if r not in args), None)
    return str(error.absolute_path[0]) if error.absolute_path else None


def undeclared(schema: Any, args: dict) -> list[str]:
    """The argument keys the schema does not declare; none for a schema that declares no properties."""
    props = properties(schema)
    return [] if props is None else [k for k in args if k not in props]
