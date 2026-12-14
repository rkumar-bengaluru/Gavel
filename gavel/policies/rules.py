"""YAML argument-policy rules (design 10.1) and the decider that applies them (design 10.6)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from gavel.core.canon import sha256_hex
from gavel.intercept.pdp import AuthzRequest, PolicyDecision
from gavel.policies import PolicyError, PolicyLists, load_strict, shipped_lists

RULES_PATH = Path(__file__).with_name("rules.yaml")
VERSION = 1
MAX_VALUE_LEN = 4096  # F23: a longer string is never given to a regex (a CPU-bound gate cannot be pre-empted)
_RISKS = ("read", "write", "destructive")
_WHEN_KEYS = ("tool_in", "tool_prefix", "server", "risk", "risk_in", "arg")
_ARG_OPS = ("in_list", "equals", "matches")
_EFFECTS = ("allow", "deny", "escalate")


@dataclass(frozen=True)
class Rule:
    id: str
    when: dict
    then: str | dict


@dataclass(frozen=True)
class PolicyRules:
    version: int
    rules: tuple[Rule, ...]

    @classmethod
    def load(cls, path: Path, lists: PolicyLists) -> PolicyRules:
        try:
            raw = load_strict(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
            raise PolicyError(f"{path}: {exc}") from exc
        rules = _parse(raw, Path(path))
        rules.validate(lists, Path(path))
        return rules

    def validate(self, lists: PolicyLists, source: Path | None = None) -> None:
        """Every rule must compile against these lists (PolicyError naming `source`)."""
        try:
            _compile_all(self, lists)
        except PolicyError as exc:
            raise PolicyError(f"{source}: {exc}" if source is not None else str(exc)) from exc

    def hash(self) -> str:
        return sha256_hex({"version": self.version, "rules": [{"id": r.id, "when": r.when, "then": r.then} for r in self.rules]})


def _parse(raw: object, path: Path) -> PolicyRules:
    def bad(msg: str) -> PolicyError:
        return PolicyError(f"{path}: {msg}")

    if not isinstance(raw, dict) or set(raw) - {"version", "rules"}:
        raise bad("rules.yaml holds exactly `version` and `rules`")
    if raw.get("version") != VERSION or isinstance(raw.get("version"), bool):
        raise bad(f"rules.yaml needs `version: {VERSION}`")
    items = raw.get("rules")
    if not isinstance(items, list):
        raise bad("`rules` must be a list")
    rules, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"id", "when", "then"}:
            raise bad("every rule is exactly {id, when, then}")
        if not isinstance(item["id"], str) or not item["id"] or item["id"] in seen:
            raise bad(f"rule id {item['id']!r} is not a unique non-empty string")
        seen.add(item["id"])
        rules.append(Rule(item["id"], item["when"], item["then"]))
    return PolicyRules(raw["version"], tuple(rules))


@dataclass
class _ArgCond:
    arg: str
    op: str
    want: Any  # equals: the scalar; in_list: the folded members; matches: unused
    pattern: Any = None  # matches: the compiled regex (anything with .search)


@dataclass
class _Compiled:
    id: str
    effect: str
    text: str
    tool_in: frozenset[str] | None = None
    tool_prefix: str | None = None
    server: str | None = None
    risks: frozenset[str] | None = None
    args: list[_ArgCond] = field(default_factory=list)


def _compile_rule(rule: Rule, lists: PolicyLists) -> _Compiled:
    def bad(msg: str) -> PolicyError:
        return PolicyError(f"rule {rule.id}: {msg}")

    then = rule.then
    if isinstance(then, str):
        effect, text = then, ""
    elif isinstance(then, dict) and len(then) == 1 and next(iter(then)) in ("deny", "escalate") and isinstance(next(iter(then.values())), str):
        effect, text = next(iter(then)), next(iter(then.values()))
    else:
        raise bad(f"`then` must be allow, deny, escalate, or a single {{deny: text}} or {{escalate: text}}, got {then!r}")
    if effect not in _EFFECTS:
        raise bad(f"unknown effect {effect!r}")
    when = rule.when
    if not isinstance(when, dict) or not when:
        raise bad("`when` must be a non-empty mapping")
    unknown = set(when) - set(_WHEN_KEYS)
    if unknown:
        raise bad(f"unknown `when` key {min(unknown, key=str)!r}")
    if effect == "deny" and not text:
        text = f"denied by policy rule {rule.id}"
    c = _Compiled(rule.id, effect, text)
    for key in ("tool_in", "risk_in"):
        if key in when:
            v = when[key]
            if not isinstance(v, list) or not v or not all(isinstance(x, str) for x in v):
                raise bad(f"{key} must be a non-empty list of strings")
            if key == "tool_in":
                c.tool_in = frozenset(v)
            else:
                if not set(v) <= set(_RISKS):
                    raise bad(f"risk_in names an unknown risk in {v!r}")
                c.risks = frozenset(v)
    for key in ("tool_prefix", "server", "risk"):
        if key in when:
            if not isinstance(when[key], str) or not when[key]:
                raise bad(f"{key} must be a non-empty string")
            if key == "risk" and when[key] not in _RISKS:
                raise bad(f"unknown risk {when[key]!r}")
    c.tool_prefix, c.server = when.get("tool_prefix"), when.get("server")
    if "risk" in when:
        if c.risks is not None:
            raise bad("risk and risk_in cannot both be given")
        c.risks = frozenset([when["risk"]])
    if "arg" in when:
        if not isinstance(when["arg"], dict) or not when["arg"]:
            raise bad("arg must be a non-empty mapping of argument name to one condition")
        for name, cond in when["arg"].items():
            if not isinstance(name, str) or not isinstance(cond, dict) or len(cond) != 1 or next(iter(cond)) not in _ARG_OPS:
                raise bad(f"arg {name!r} needs exactly one of {', '.join(_ARG_OPS)}")
            op, val = next(iter(cond.items()))
            if op == "in_list":
                if not isinstance(val, str) or val not in lists.lists:
                    raise bad(f"arg {name!r}: in_list names no known list ({val!r})")
                c.args.append(_ArgCond(name, op, lists.folded(val)))
            elif op == "equals":
                if not isinstance(val, (str, int, float, bool)):
                    raise bad(f"arg {name!r}: equals needs a scalar")
                c.args.append(_ArgCond(name, op, val))
            else:
                if not isinstance(val, str):
                    raise bad(f"arg {name!r}: matches needs a regex string")
                try:
                    pat = re.compile(val, re.IGNORECASE)
                except re.error as exc:
                    raise bad(f"arg {name!r}: regex does not compile ({exc})") from exc
                c.args.append(_ArgCond(name, op, None, pat))
    return c


def _compile_all(rules: PolicyRules, lists: PolicyLists) -> list[_Compiled]:
    return [_compile_rule(r, lists) for r in rules.rules]


def _arg_matches(cond: _ArgCond, args: dict, effect: str) -> bool:
    if cond.arg not in args:
        return False  # an absent argument matches nothing
    v = args[cond.arg]
    if cond.op == "equals":
        return type(v) is type(cond.want) and v == cond.want
    if not isinstance(v, str) or len(v) > MAX_VALUE_LEN:
        return effect != "allow"  # fail closed: odd values trip deny and escalate rules, never an allow (F23)
    if cond.op == "in_list":
        return v.casefold() in cond.want
    return cond.pattern.search(v) is not None


def _rule_matches(c: _Compiled, tool: str, server: str, risk: object, args: dict) -> bool:
    return (
        (c.tool_in is None or tool in c.tool_in)
        and (c.tool_prefix is None or tool.startswith(c.tool_prefix))
        and (c.server is None or server == c.server)
        and (c.risks is None or risk in c.risks)
        and all(_arg_matches(a, args, c.effect) for a in c.args)
    )


class YamlRulesDecider:
    id = "yaml_rules"
    version = "1"

    def __init__(self, rules: PolicyRules, lists: PolicyLists) -> None:
        self._compiled = _compile_all(rules, lists)

    async def decide(self, req: AuthzRequest) -> PolicyDecision:
        server, _, tool = req.action.partition("::")
        args = req.resource.get("args")
        args = args if isinstance(args, dict) else {}
        risk = req.context.get("risk")
        hits = [c for c in self._compiled if _rule_matches(c, tool, server, risk, args)]
        for effect in ("deny", "escalate", "allow"):
            won = [c for c in hits if c.effect == effect]
            if won:
                return PolicyDecision(effect, tuple(c.id for c in won), "; ".join(c.text for c in won if c.text))
        return PolicyDecision("abstain")


@cache
def shipped_rules() -> PolicyRules:
    return PolicyRules.load(RULES_PATH, shipped_lists())
