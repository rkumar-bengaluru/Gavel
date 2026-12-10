"""ArgValidate: JSON Schema validation with syntactic coercion only (design 4.6; fuzzy repair is M6)."""

from __future__ import annotations

import math
import re

from jsonschema.validators import validator_for

from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Deny,
    Hook,
    InterceptContext,
    Kind,
    Mode,
    Transform,
    Verdict,
)
from gavel.tools.registry import ToolRegistry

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


class ArgValidate:
    id = "arg_validate"
    version = "1"
    kind = Kind.TRANSFORM
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 30
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, registry: ToolRegistry, *, mode: Mode = "enforce") -> None:
        self.registry = registry
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        resolved = self.registry.resolve(ctx.tool.name)
        if resolved is None:
            return None  # ManifestGate's job
        schema = self.registry.definitions[resolved[0]].input_schema
        args = ctx.tool.args
        props = schema.get("properties", {}) if isinstance(schema, dict) else {}
        patch: list[dict] = []
        for key, value in args.items():
            want = props.get(key, {}).get("type") if isinstance(props.get(key), dict) else None
            if want == "boolean" and value in ("true", "false") and isinstance(value, str):
                patch.append({"op": "replace", "path": f"/{_escape(key)}", "value": value == "true"})
            elif want in ("integer", "number") and isinstance(value, str):
                number = _coerce_number(value, want == "integer")
                if number is not None:
                    patch.append({"op": "replace", "path": f"/{_escape(key)}", "value": number})
        if patch:
            return Transform(patch=patch, reason="syntactic_coercion", semantic=False)
        error = next(iter(validator_for(schema)(schema).iter_errors(args)), None)
        if error is None:
            return None
        return Deny(
            reason="invalid_args",
            model_message=f"Invalid arguments for '{ctx.tool.name}': {error.message}",
        )
