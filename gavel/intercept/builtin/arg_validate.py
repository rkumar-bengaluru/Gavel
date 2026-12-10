"""ArgValidate: JSON Schema validation with syntactic coercion only (design 4.6; fuzzy repair is M6)."""

from __future__ import annotations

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

_INT = re.compile(r"^-?[0-9]+$")
_NUM = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")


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
            elif want == "integer" and isinstance(value, str) and _INT.match(value):
                patch.append({"op": "replace", "path": f"/{_escape(key)}", "value": int(value)})
            elif want == "number" and isinstance(value, str) and _NUM.match(value):
                number = int(value) if _INT.match(value) else float(value)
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
