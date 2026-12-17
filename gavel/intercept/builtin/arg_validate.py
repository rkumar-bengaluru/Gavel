"""ArgValidate v2 (design 4.6, 7.6; M6 D12, D13): terminal-alone, syntactic coercion, schema validation with the
wrong-tool check, write-after-failed-read, then the live-inventory check of the target. A read's target may be
repaired from the inventory; a write's never is (the human picks, argval/inventory.py)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from gavel.core import kinds
from gavel.core.exposure import TERMINAL
from gavel.intercept.argval import inventory as inv
from gavel.intercept.argval import schema as sch
from gavel.intercept.argval.finding import ArgFinding
from gavel.intercept.argval.siblings import failed_read_target, inventory_arg, wrong_tool
from gavel.intercept.contract import (
    DEFAULT_TIMEOUT_S,
    Deny,
    Hook,
    InterceptContext,
    Kind,
    Mode,
    ToolCall,
    Transform,
    Verdict,
)
from gavel.tools.registry import ToolRegistry


def _deny(reason: str, message: str, field: str | None = None, candidates: tuple[str, ...] = ()) -> Deny:
    return Deny(reason, model_message=message, finding=ArgFinding(field, message, candidates).as_payload())


class ArgValidate:
    id = "arg_validate"
    version = "2"
    kind = Kind.TRANSFORM
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    priority = 30
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, registry: ToolRegistry, *, executor: Any = None, mode: Mode = "enforce") -> None:
        self.registry = registry
        if executor is not None:  # the batch-prefetched inventory (D13); the Pipeline checks it is its own
            self.executor = executor
        self.mode: Mode = mode

    async def evaluate(self, ctx: InterceptContext) -> Verdict | None:
        assert ctx.tool is not None
        call = ctx.tool
        if (denied := self._terminal_alone(ctx, call)) is not None:
            return denied
        resolved = self.registry.resolve(call.name)
        if resolved is None:
            return None  # ManifestGate's job
        schema = self.registry.definitions[resolved[0]].input_schema
        if patch := sch.coercion_patch(schema, call.args):
            return Transform(patch=patch, reason="syntactic_coercion", semantic=False)
        error = sch.first_error(schema, call.args)
        stray = sch.undeclared(schema, call.args)
        failed = error is not None or bool(stray)
        sibling = wrong_tool(call.args, call.name, call.manifest.risk, self._schemas(call)) if failed else None
        if sibling is not None:  # D7: the call and the sibling as the model knows them (an alias where there is one)
            field = stray[0] if stray else sch.error_field(error, call.args) if error else None
            sibling = self._shown(sibling)
            return _deny("wrong_tool", f"'{call.shown}' does not take these arguments; did you mean {sibling}?",
                         field, (sibling,))
        if error is not None:
            field = sch.error_field(error, call.args)
            detail = f"missing required argument '{field}'" if error.validator == "required" else error.message
            return _deny("invalid_args", f"Invalid arguments for '{call.shown}': {detail}", field)
        if (denied := self._write_after_failed_read(ctx, call)) is not None:
            return denied
        return self._inventory(ctx, call)

    def _inventory(self, ctx: InterceptContext, call: ToolCall) -> Verdict | None:
        """D13: the target against the inventory the batch prefetched for this step. No executor, or no rows for the
        step (not prefetched, or the read failed), raises: host_error, then fail closed by risk (F20); never skipped."""
        arg = inventory_arg(call.manifest)
        value = call.args.get(arg) if arg is not None else None
        if arg is None or value is None:
            return None  # no target to check (a required one missing is the schema's or the floor's refusal)
        executor = getattr(self, "executor", None)
        if executor is None:
            raise LookupError("no inventory source: ArgValidate was built without the executor")
        rows = executor.cached_inventory(call.manifest.args_policy[arg].inventory, ctx.step_id)
        if not isinstance(value, str):
            return _deny("invalid_args", f"Invalid arguments for '{call.shown}': '{arg}' must name one service", arg)
        return inv.check(call, arg, value, rows)

    def _terminal_alone(self, ctx: InterceptContext, call: ToolCall) -> Deny | None:
        """finish or escalate batched with another call is denied and never ends the run (D5, D12)."""
        if call.server != "gavel" or call.name not in TERMINAL or ctx.history is None:
            return None
        proposed = 0
        for n in range(len(ctx.history) - 1, -1, -1):
            e = ctx.history[n]
            if e.step_id is not None and e.step_id != ctx.step_id:
                break
            proposed += e.kind == kinds.TOOL_PROPOSED and e.step_id == ctx.step_id
        if proposed < 2:
            return None
        return _deny("terminal_not_alone", f"'{call.name}' must be the only call in its response; "
                     "make the other calls first, then call it alone.")

    def _schemas(self, call: ToolCall) -> Mapping[str, tuple[str, dict]]:
        """name -> (risk, input schema) for the visible tools of the call's category (F30: `schemas`)."""
        out = {}
        for name, key in self.registry.visible().items():
            m = self.registry.manifests[key]
            if m.category == call.manifest.category:
                out[name] = (m.risk, self.registry.definitions[key].input_schema)
        return out

    def _write_after_failed_read(self, ctx: InterceptContext, call: ToolCall) -> Deny | None:
        arg = inventory_arg(call.manifest)
        target = call.args.get(arg) if arg is not None else None
        if call.manifest.risk == "read" or not isinstance(target, str) or ctx.history is None:
            return None
        if (read := failed_read_target(ctx.history, self.registry, call.manifest.category, target)) is None:
            return None
        return _deny("write_after_failed_read",
                     f"your {self._shown(read)} of {target} failed; read it again before changing it.", arg)

    def _shown(self, name: str) -> str:
        """A tool named as the model sees it: its alias when it has one (D7, the inverted alias map)."""
        return {canonical: alias for alias, canonical in self.registry.aliases().items()}.get(name, name)
