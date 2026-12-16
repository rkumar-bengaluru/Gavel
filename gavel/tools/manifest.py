"""Tool manifest: the governance facts about a tool, loaded from one YAML file per tool (design 5.4)."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    field_validator,
    model_serializer,
    model_validator,
)

from gavel.core.canon import sha256_hex
from gavel.policies import StrictLoader as _StrictLoader  # shared with rules.yaml and lists.yaml
from gavel.policies import list_name

ToolKey = tuple[str, str]  # (server, tool)


class ManifestError(Exception):
    """A manifest file is unreadable, invalid, misnamed or duplicates another."""


_STRICT = ConfigDict(frozen=True, extra="forbid", strict=True)

# The service probes, and the task and process probes the 5.5/5.6 worked examples name (gavel-probes reads them all).
ProbeName = Literal["svc_state", "svc_config", "svc_dependents", "svc_recovery", "svc_triggers", "task_info",
                    "task_export_xml", "task_running_instances", "task_exists", "proc_snapshot", "proc_alive"]
# The keys of a manifest's args_policy that are rules over the arguments, not argument names (5.6): lifted into
# args_rules at load, so every args_policy loop still sees only arguments.
_RULE_KEYS = ("one_of", "deny_resolved_names", "max_targets")


# D26: the interceptor id(s) that enforce each C11 field. A field counts as enforced only while every one of its ids
# is in the chain in a mode that enforces (ToolRegistry.bind_enforcers). EXECUTOR is the change executor's dispatch,
# which runs the precheck on every non-read call (failing closed without a snapshot): always in the chain
# (bind_enforcers adds it). The post-execution card that carries `compensate` and the rollback that sends a harness
# action happen only on RollbackWrap's planned response, over SettleVerifyWrap's finding and SnapshotWrap's snapshot:
# a shadowed (or absent) one of the three never offers the compensation nor runs the restore, so each field needs
# all three. Every C11 field has an enforcer from M4b-1 Task 9 on: the "unimplemented" staging id is gone.
EXECUTOR = "executor"
# The tools a manifest's `implements` may never name (F4): every tool of the pinned WAM fork (host_mode's
# WAM_READ_TOOLS | WAM_MUTATING, checked lazily there since host_mode imports this module).
_IMPLEMENTS_PREFIXES = ("action_", "sim_action_")
ENFORCERS: Mapping[str, str | tuple[str, ...]] = MappingProxyType({
    "args_policy.min": "policy_gate", "args_policy.max": "policy_gate", "args_policy.enum": "policy_gate",
    "args_policy.allow": "policy_gate", "args_policy.escalate_if_matches": "policy_gate",
    "args_rules.one_of": "policy_gate",
    "args_rules.deny_resolved_names": "target_resolve", "args_rules.max_targets": "target_resolve",
    "transform": "target_resolve", "dispatch_precheck": EXECUTOR,
    "compensate": ("rollback", "settle_verify", "snapshot"),
    "inverse.harness_action": ("rollback", "settle_verify", "snapshot"),
    "args_policy.inventory": "arg_validate",  # M6 D13: the live-inventory repair and the human pick
})


def enforcer_ids(by: str | tuple[str, ...]) -> frozenset[str]:
    """The interceptor ids an ENFORCERS value names: all must enforce for its field to count as enforced. An empty
    tuple (or an empty id) is refused: `frozenset() <= enforced` would count the field enforced by nothing."""
    ids = (by,) if isinstance(by, str) else tuple(by)
    if not ids or not all(isinstance(i, str) and i for i in ids):
        raise ValueError(f"an ENFORCERS value must name at least one interceptor id, got {by!r}")
    return frozenset(ids)


def check_enforcers(table: Mapping[str, str | tuple[str, ...]]) -> None:
    """Every value of an enforcer table names at least one id (ValueError otherwise); run on ENFORCERS at import."""
    for by in table.values():
        enforcer_ids(by)


check_enforcers(ENFORCERS)


class ServerPin(BaseModel):
    model_config = _STRICT

    package: str
    commit: str


class ArgPolicy(BaseModel):
    """One argument's constraints (design 5.2). `deny` names a policy list, `@lists/<name>`, and nothing else."""

    model_config = _STRICT

    required: bool = False
    type: str | None = None
    pattern: str | None = None
    no_wildcards: bool = False
    deny: str | None = None
    default: Any = None
    escalate_if_true: str | None = None
    min: int | None = None  # unenforced in M4a (C11)
    max: int | float | None = None  # enforced only by ManifestArgsDecider (D3): listed unenforced until the gate runs
    enum: list | None = None  # as max
    allow: str | None = None  # a list ref; as max
    escalate_if_matches: str | None = None  # unenforced in M4a (C11); matched with re.IGNORECASE
    inventory: Literal["service"] | None = None  # M6 D13: the target is checked against the live inventory

    @field_validator("deny")
    @classmethod
    def _deny_is_list_ref(cls, v: str | None) -> str | None:
        return _list_ref("deny", v)

    @field_validator("allow")
    @classmethod
    def _allow_is_list_ref(cls, v: str | None) -> str | None:
        return _list_ref("allow", v)

    @model_validator(mode="after")
    def _escalate_if_true_is_boolean(self) -> ArgPolicy:
        if self.escalate_if_true is not None and self.type != "boolean":
            raise ValueError("escalate_if_true needs type: boolean")
        return self

    @field_validator("escalate_if_matches")
    @classmethod
    def _pattern_compiles(cls, v: str | None) -> str | None:
        if v is not None:
            try:
                re.compile(v, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"escalate_if_matches: bad pattern: {exc}") from exc
        return v


def _list_ref(what: str, v: str | None) -> str | None:
    if v is not None and not list_name(v):
        raise ValueError(f"{what} {v!r} must be '@lists/<name>'")
    return v


class ArgsRules(BaseModel):
    """Rules over the arguments together (5.6), lifted out of args_policy at load. All unenforced in M4a (C11)."""

    model_config = _STRICT

    one_of: list[str] = []
    deny_resolved_names: str | None = None
    max_targets: int | None = None

    @field_validator("deny_resolved_names")
    @classmethod
    def _deny_is_list_ref(cls, v: str | None) -> str | None:
        return _list_ref("deny_resolved_names", v)


class DispatchPrecheck(BaseModel):
    """Probes re-run at dispatch and the facts they must show (5.5, 5.6), enforced by the executor (D8)."""

    model_config = _STRICT

    probes: list[ProbeName]
    require: dict[str, Any] = {}


class ManifestTransform(BaseModel):
    """A semantic argument transform (5.6), enforced by TargetResolve (M4b-1 D7)."""

    model_config = _STRICT

    name_to_pids: bool = False


class Compensate(BaseModel):
    """What the human is offered when there is no inverse (5.6): shown on the post-execution card (D14)."""

    model_config = _STRICT

    offer_to_human: str


class ProbePlan(BaseModel):
    """preview and snapshot: which probes to run, the preview's render template, the snapshot's scope."""

    model_config = _STRICT

    probes: list[ProbeName]
    render: str | None = None
    scope: list[str] = []


class Effect(BaseModel):
    """One expected_effect or invariant row: exactly one of equals, unchanged or absent."""

    model_config = _STRICT

    resource: str
    field: str
    equals: str | int | bool | None = None
    unchanged: bool | None = None
    absent: bool | None = None
    when: Literal["force", "not force"] | None = None

    @model_validator(mode="after")
    def _one_comparator(self) -> Effect:
        if sum(v is not None for v in (self.equals, self.unchanged, self.absent)) != 1:
            raise ValueError("an effect needs exactly one of equals, unchanged or absent")
        return self


class Verifier(BaseModel):
    model_config = _STRICT

    probes: list[ProbeName]


def _finite(v: float, what: str, *, positive: bool = False) -> None:
    if not math.isfinite(v) or v < 0 or (positive and v == 0):
        raise ValueError(f"{what} must be a finite {'positive' if positive else 'non-negative'} number, got {v!r}")


class Poll(BaseModel):
    """Settle never loops forever: every interval is positive and the backoff never shrinks it (Task 11)."""

    model_config = _STRICT

    initial_ms: int
    backoff: float = 1.0
    max_ms: int | None = None

    @model_validator(mode="after")
    def _bounded(self) -> Poll:
        _finite(self.initial_ms, "poll.initial_ms", positive=True)
        _finite(self.backoff, "poll.backoff", positive=True)
        if self.backoff < 1:
            raise ValueError(f"poll.backoff must be at least 1, got {self.backoff!r}")
        if self.max_ms is not None:
            _finite(self.max_ms, "poll.max_ms", positive=True)
        return self


class Settle(BaseModel):
    """A .inf or NaN deadline or window would loop forever or skip the window: refused at load (Task 11)."""

    model_config = _STRICT

    consistency: Literal["strong", "eventual"]
    poll: Poll
    deadline_s: float
    pending: list[str]
    terminal: list[str]
    stability: Literal["derived"] | float = 5.0
    trigger_window_s: float = 120.0

    @model_validator(mode="after")
    def _finite_times(self) -> Settle:
        _finite(self.deadline_s, "settle.deadline_s")
        _finite(self.trigger_window_s, "settle.trigger_window_s")
        if not isinstance(self.stability, str):
            _finite(self.stability, "settle.stability")
        return self


class InverseStep(BaseModel):
    """One inverse action: a tool call or a harness action (5.5; a harness action runs on gavel-actions, M4b-1 D12)."""

    model_config = _STRICT

    tool: str | None = None
    harness_action: str | None = None
    args: dict[str, str]
    for_each: str | None = None
    caveat: str | None = None

    @model_validator(mode="after")
    def _tool_or_harness_action(self) -> InverseStep:
        if (self.tool is None) == (self.harness_action is None):
            raise ValueError("an inverse step needs exactly one of tool or harness_action")
        return self


class OnOutcome(BaseModel):
    """The response per outcome, as declared. ToolManifest checks it against the 6.7 table the code applies
    (gavel.change.response.plan_response, certainty exact): a disagreement is a load error, never a silent
    override either way. unknown names the code's response exactly (ledger_receipt: ledger open, receipt)."""

    model_config = _STRICT

    verified: Literal["allow"]
    mismatch: Literal["receipt", "rollback_then_receipt", "rollback_then_escalate", "escalate"]
    unknown: Literal["receipt", "ledger_receipt", "ledger_escalate"]

    def as_responses(self) -> dict[str, str]:
        """The declaration in the code's 6.7 response names (rollback_then_X is rollback_X)."""
        return {"verified": self.verified, "mismatch": _response_name(self.mismatch),
                "unknown": self.unknown}


def _response_name(declared: str) -> str:
    """A declared on_outcome name in the code's 6.7 response names (rollback_then_X is rollback_X)."""
    return declared.replace("rollback_then_", "rollback_")


class HarnessRead(BaseModel):
    """The harness may read this tool on its own behalf (owner decision 2): when, and with which args, each
    a str that must fullmatch its regex. Only Dispatcher.harness_read honours it."""

    model_config = _STRICT

    at: Literal["startup", "probe", "shutdown"]
    args: dict[str, str] = {}

    @field_validator("args")
    @classmethod
    def _patterns_compile(cls, v: dict[str, str]) -> dict[str, str]:
        for name, pattern in v.items():
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"harness_read arg {name!r}: bad pattern: {exc}") from exc
        return v


class Display(BaseModel):
    """How a result is shown to the model (render policy v3, C9): `enums` maps a JSON key, spelled as the server
    spells it, to the enum table whose names replace its ints; `as_list` makes an object or null a list."""

    model_config = _STRICT

    enums: dict[str, Literal["service_status", "service_start_mode", "task_state", "process_priority"]] = {}
    as_list: bool = False


ALIAS = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class Overlay(BaseModel):
    """What one model profile sees of a tool (M6 D14, design 7.5): a reworded description, the result shape in words
    (`returns`: a key to its enum names or a sentence), the schema defaults it mentions, and a friendlier name.
    Gates never see the alias: the loop maps it to the canonical name before any gate runs."""

    model_config = _STRICT

    description: str
    returns: dict[str, list[str] | str] = {}
    defaults: dict[str, Any] = {}
    alias: str | None = None

    @field_validator("alias")
    @classmethod
    def _alias_shape(cls, v: str | None) -> str | None:
        if v is not None and not ALIAS.fullmatch(v):
            raise ValueError(f"alias {v!r} must match {ALIAS.pattern}")
        return v


class ToolManifest(BaseModel):
    """Pinned definition hashes live only in pin files (design 10.3), never here."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, protected_namespaces=())

    tool: str
    server: str
    category: str
    model_visible: bool
    exposure_closure: list[str] = []  # M6 D6: model-visible reads of the same server exposed with this tool
    risk: Literal["read", "write", "destructive"]
    server_pin: ServerPin | None = None
    reversibility: Literal["snapshot_restore", "inverse_op", "compensate", "irreversible"] | None = None
    idempotent: bool | None = None
    retry_safe: Literal["idempotent", "keyed", "verify_first", "never"] | None = None
    args_policy: dict[str, ArgPolicy] = {}
    args_rules: ArgsRules | None = None
    native_gate: Literal["confirm_id", "none"] = "none"
    # Design 5.4 safe-change fields.
    preview: ProbePlan | None = None
    snapshot: ProbePlan | None = None
    expected_effect: list[Effect] = []
    invariants: list[Effect] = []
    verifier: Verifier | None = None
    settle: Settle | None = None
    dispatch_precheck: DispatchPrecheck | None = None
    transform: ManifestTransform | None = None
    inverse: list[InverseStep] | None = None
    compensate: Compensate | None = None
    recovery_tools: list[str] = []
    on_outcome: OnOutcome | None = None
    harness_read: HarnessRead | None = None
    display: Display | None = None
    implements: str | None = None  # M4b-1 D12: the harness action this hidden write tool serves (F4: validated)
    description_overlays: dict[str, Overlay] = {}  # M6 D14: by profile name; none shipped active in M6a

    @model_serializer(mode="wrap")
    def _omit_empty_overlays(self, handler: Any) -> dict:
        """No overlay, no key: a manifest without one dumps (and so hashes) as it did before M6 (P2)."""
        out = handler(self)
        if not out.get("description_overlays"):
            out.pop("description_overlays", None)
        return out

    @model_validator(mode="after")
    def _alias_only_on_a_visible_tool(self) -> ToolManifest:
        for profile, o in self.description_overlays.items():
            if o.alias is not None and not self.model_visible:
                raise ValueError(f"{self.tool}: overlay {profile!r} gives an alias to a tool that is not model_visible")
        return self

    @model_validator(mode="before")
    @classmethod
    def _lift_args_rules(cls, data: Any) -> Any:
        """Move the rule keys of args_policy into args_rules, so args_policy holds argument names only."""
        if not isinstance(data, Mapping) or not isinstance(data.get("args_policy"), Mapping):
            return data
        policy = dict(data["args_policy"])
        rules = {k: policy.pop(k) for k in _RULE_KEYS if k in policy}
        if not rules:
            return data
        if data.get("args_rules") is not None:
            raise ValueError(f"args rules declared both in args_policy ({', '.join(rules)}) and in args_rules")
        return {**data, "args_policy": policy, "args_rules": rules}

    @model_validator(mode="after")
    def _harness_read_is_hidden_read(self) -> ToolManifest:
        if self.harness_read is not None and (self.risk != "read" or self.model_visible is not False):
            raise ValueError("harness_read is only for a hidden read (risk: read, model_visible: false)")
        return self

    @model_validator(mode="after")
    def _implements_only_on_an_action_tool(self) -> ToolManifest:
        """F4: `implements` ties a hidden write tool named action_<a> or sim_action_<a> to the harness action <a>, and
        nothing else: never a WAM tool, never a visible or non-write manifest. So a --policies overlay cannot aim a
        rollback ticket at a WAM tool by declaring `implements` on it."""
        a = self.implements
        if a is None:
            return self
        from gavel.tools.host_mode import (  # lazily: host_mode imports this module
            WAM_MUTATING,
            WAM_READ_TOOLS,
        )

        if self.tool in WAM_READ_TOOLS | WAM_MUTATING:
            raise ValueError(f"{self.tool}: implements is never allowed on a windows-admin-mcp tool")
        if self.tool not in {f"{p}{a}" for p in _IMPLEMENTS_PREFIXES}:
            raise ValueError(f"{self.tool}: implements {a!r} needs the tool to be named action_{a} or sim_action_{a}")
        if self.risk != "write" or self.model_visible is not False:
            raise ValueError(f"{self.tool}: implements is only for a hidden write (risk: write, model_visible: false)")
        return self

    @model_validator(mode="after")
    def _verified_change_has_snapshot(self) -> ToolManifest:
        """A mutating tool that is verified must also be snapshotted: without the capture there is no collateral
        or invariant check, so the 6.7 "mismatch, heuristic" row could never fire (fail at load, not at run)."""
        if self.risk != "read" and (self.settle is not None or self.verifier is not None) and self.snapshot is None:
            raise ValueError(f"{self.tool}: a mutating tool that declares settle or verifier must declare snapshot")
        return self

    @model_validator(mode="after")
    def _enforced_where_the_code_runs(self) -> ToolManifest:
        """D26 (Task 8 review): a field is enforced only where its enforcer runs. The dispatch precheck runs in
        executor.dispatch (never reached by a read) on a task or process target; TargetResolve acts on a process
        target. Declared anywhere else the field would count as enforced while nothing checks it: refuse at load."""
        scope = self.snapshot.scope if self.snapshot is not None else []
        kind = scope[0].partition(":")[0] if scope else "service"
        rules = self.args_rules
        for field, declared, kinds in (
            ("dispatch_precheck", self.dispatch_precheck is not None, ("task", "process")),
            ("args_rules.deny_resolved_names", rules is not None and rules.deny_resolved_names is not None,
             ("process",)),
            ("args_rules.max_targets", rules is not None and rules.max_targets is not None, ("process",)),
            ("transform", self.transform is not None, ("process",)),
        ):
            if declared and (self.risk == "read" or kind not in kinds):
                raise ValueError(f"{self.tool}: {field} needs risk other than read and a {' or '.join(kinds)} "
                                 f"snapshot scope (it has risk {self.risk}, scope kind {kind})")
        return self

    @model_validator(mode="after")
    def _verifier_needs_settle(self) -> ToolManifest:
        """A verifier with no settle spec has no deadline or poll to read it with (after the snapshot check)."""
        if self.verifier is not None and self.settle is None:
            raise ValueError(f"{self.tool}: verifier needs settle")
        return self

    @model_validator(mode="after")
    def _on_outcome_agrees_with_table(self) -> ToolManifest:
        """A declared on_outcome must be the 6.7 response the code applies for this risk and reversibility
        (final review M2): the code never reads on_outcome, so a disagreement would be documentation that lies."""
        if self.on_outcome is not None:
            problems = on_outcome_disagreements(self.risk, self.reversibility, self.on_outcome.model_dump())
            if problems:
                raise ValueError(f"{self.tool}: " + "; ".join(problems))
        return self

    def hash(self) -> str:
        return sha256_hex(self.model_dump(mode="json"))

    def declared(self) -> list[tuple[str, str | tuple[str, ...]]]:
        """(field, enforcer id or ids) for each C11 field this manifest declares, sorted by field (D26)."""
        out = [f"args_policy.{arg}.{f}" for arg, pol in self.args_policy.items()
               for f in ("min", "max", "enum", "allow", "escalate_if_matches", "inventory") if getattr(pol, f) is not None]
        if (rules := self.args_rules) is not None:
            out += ["args_rules.one_of"] * bool(rules.one_of)
            out += [f"args_rules.{f}" for f in ("deny_resolved_names", "max_targets") if getattr(rules, f) is not None]
        out += [f for f in ("compensate", "dispatch_precheck", "transform") if getattr(self, f) is not None]
        if any(step.harness_action is not None for step in self.inverse or []):
            out.append("inverse.harness_action")
        return sorted((f, ENFORCERS[_generic(f)]) for f in out)

    def unenforced(self, enforced: frozenset[str]) -> list[str]:
        """The declared C11 fields whose enforcer is not in `enforced` (the interceptor ids that enforce in this
        chain, D26), sorted. A tool with any is never model-visible (C11): a declared but unenforced field would be
        a fail-open (the M3 on_outcome precedent). There is no default: a caller must say what enforces."""
        return [f for f, by in self.declared() if not enforcer_ids(by) <= enforced]



def _generic(field: str) -> str:
    """args_policy.<arg>.<f> -> args_policy.<f>, the ENFORCERS key; any other field is its own key."""
    parts = field.split(".")
    return f"args_policy.{parts[2]}" if parts[0] == "args_policy" else field


def on_outcome_disagreements(risk: str, reversibility: str | None, on_outcome: Mapping[str, str]) -> list[str]:
    """The keys of a declared on_outcome that differ from the 6.7 response the code applies (exact certainty) for
    this risk and reversibility; [] means it agrees. rollback_then_X is read as rollback_X, as
    OnOutcome.as_responses does."""
    from gavel.change.response import plan_response  # lazily: gavel.change imports this module

    problems = []
    for outcome, declared in on_outcome.items():
        shown = _response_name(declared)
        applied = plan_response(risk, reversibility, outcome, "exact")
        if shown != applied:
            problems.append(f"on_outcome.{outcome} is {declared!r}, but the 6.7 table the code applies "
                            f"(risk {risk}, reversibility {reversibility}) gives {applied!r}")
    return problems


def check_aliases(manifests: Mapping[ToolKey, ToolManifest]) -> None:
    """The load-time alias refusals that need every manifest (D14, F28): an alias equal to any manifest's tool name or
    to a core tool, an alias on a core tool, or two tools sharing an alias in one profile. (Server definitions with no
    manifest are checked when the registry receives them: ToolRegistry.set_definitions.)"""
    from gavel.tools.core_tools import CORE_SPECS  # lazily: it is only needed here

    core = {s.name for s in CORE_SPECS}
    taken = {m.tool for m in manifests.values()} | core
    seen: dict[tuple[str, str], ToolKey] = {}
    for key, m in sorted(manifests.items()):
        for profile, o in sorted(m.description_overlays.items()):
            if o.alias is None:
                continue
            if m.server == "gavel" and m.tool in core:
                raise ManifestError(f"{key[0]}/{key[1]}: a core tool is never aliased (profile {profile!r})")
            if o.alias in taken:
                raise ManifestError(f"{key[0]}/{key[1]}: alias {o.alias!r} (profile {profile!r}) is already a tool name")
            if (other := seen.setdefault((profile, o.alias), key)) != key:
                raise ManifestError(f"{key[0]}/{key[1]}: alias {o.alias!r} (profile {profile!r}) is also {other[1]}'s")


def load_manifests(root: Path) -> dict[ToolKey, ToolManifest]:
    """Load `<root>/<server-dir>/<tool>.yaml` files, keyed (server, tool)."""
    out: dict[ToolKey, ToolManifest] = {}
    for path in sorted(Path(root).glob("*/*.yaml")):
        try:
            raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)
            manifest = ToolManifest.model_validate(raw)
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
            raise ManifestError(f"{path}: {exc}") from exc
        if manifest.tool != path.stem:
            raise ManifestError(f"{path}: tool {manifest.tool!r} does not match the file stem {path.stem!r}")
        key = (manifest.server, manifest.tool)
        if key in out:
            raise ManifestError(f"{path}: duplicate manifest for {key}")
        out[key] = manifest
    check_aliases(out)
    return out
