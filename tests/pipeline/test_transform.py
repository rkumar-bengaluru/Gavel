from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.contract import (
    APPROVAL_LABEL,
    Allow,
    Deny,
    Escalate,
    Hook,
    InterceptContext,
    Kind,
    Principal,
    ToolCall,
    Transform,
)
from gavel.intercept.gates import CallDecision
from gavel.intercept.pipeline import Pipeline
from gavel.tools.manifest import ToolManifest

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


class TG:
    """Gate whose verdict is computed from the call it sees."""

    kind = Kind.GATE
    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL})
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0

    def __init__(self, id, fn, priority=10):
        self.id = id
        self.priority = priority
        self.fn = fn
        self.seen = []

    async def evaluate(self, ctx):
        self.seen.append(ctx.tool.args)
        return self.fn(ctx.tool.args)


def make_call(args, risk="read"):
    # model_construct skips validation so the fail-closed "unknown" risk (not a loadable value) stays covered.
    m = ToolManifest.model_construct(tool="t", server="s", risk=risk, model_visible=True, category="c")
    return ToolCall(id="c1", server="s", name="t", args=args, args_hash=sha256_hex(args), manifest=m)


def make_ctx():
    return InterceptContext(
        hook=Hook.PRE_TOOL_CALL, run_id="r", step_id="st", seq=0, mode="live",
        principal=PRINCIPAL, actor="harness", on_behalf_of="u",
    )


def make_pipeline(tmp_path, items):
    log = EventLog.create(tmp_path / "run")
    return Pipeline(items, log, PRINCIPAL, None), log


def coerce(args):
    if args.get("flag") == "true":
        return Transform([{"op": "replace", "path": "/flag", "value": True}], "coerce bool")
    return None


async def test_transform_rechains_with_new_hash(tmp_path):
    g = TG("coerce", coerce)
    p, log = make_pipeline(tmp_path, [g])
    dec = await p.evaluate_tool_call(make_call({"flag": "true"}), make_ctx())
    assert isinstance(dec, CallDecision)
    assert g.seen == [{"flag": "true"}, {"flag": True}]
    assert dec.call.args == {"flag": True}
    assert dec.call.args_hash == sha256_hex({"flag": True})
    assert dec.restarts == 1
    assert isinstance(dec.verdict, Allow)
    ev = [e for e in log.events if e.kind == "args.transformed"]
    assert len(ev) == 1
    assert ev[0].payload == {
        "before": {"flag": "true"},
        "after": {"flag": True},
        "interceptor": "coerce@1",
        "reason": "coerce bool",
        "semantic": False,
    }


async def test_transform_loop(tmp_path):
    n = {"i": 0}

    def always(args):
        n["i"] += 1
        return Transform([{"op": "add", "path": "/n", "value": n["i"]}], "again")

    g = TG("loop", always)
    p, log = make_pipeline(tmp_path, [g])
    dec = await p.evaluate_tool_call(make_call({}), make_ctx())
    assert dec.verdict == Deny("transform_loop")
    assert dec.restarts == 3
    assert len(g.seen) == 4
    assert len([e for e in log.events if e.kind == "args.transformed"]) == 3


def semantic(args):
    if "name" in args and args["name"] != "Spooler":
        return Transform([{"op": "replace", "path": "/name", "value": "Spooler"}], "fuzzy repair", semantic=True)
    return None


async def test_semantic_on_destructive_escalates(tmp_path):
    g = TG("fuzzy", semantic)
    p, log = make_pipeline(tmp_path, [g])
    call = make_call({"name": "spool"}, risk="destructive")
    dec = await p.evaluate_tool_call(call, make_ctx())
    assert dec.call.args == {"name": "spool"}
    assert dec.call.args_hash == call.args_hash
    assert dec.restarts == 0
    assert isinstance(dec.verdict, Escalate)
    assert dec.verdict.reason == "semantic_transform:fuzzy"
    assert len(dec.escalations) == 1
    card = dec.escalations[0].card
    assert card.args == {"name": "spool"}
    assert card.args_hash == call.args_hash
    assert card.preview == {"transformed_args": {"name": "Spooler"}}
    assert card.label == APPROVAL_LABEL
    assert card.tool == "t"
    assert not [e for e in log.events if e.kind == "args.transformed"]


async def test_semantic_on_read_applies(tmp_path):
    p, log = make_pipeline(tmp_path, [TG("fuzzy", semantic)])
    dec = await p.evaluate_tool_call(make_call({"name": "spool"}, risk="read"), make_ctx())
    assert dec.call.args == {"name": "Spooler"}
    assert dec.restarts == 1
    ev = [e for e in log.events if e.kind == "args.transformed"]
    assert len(ev) == 1 and ev[0].payload["semantic"] is True


async def test_bad_patch_denies(tmp_path):
    bad = TG("bad", lambda a: Transform([{"op": "remove", "path": "/missing"}], "x"))
    p, _ = make_pipeline(tmp_path, [bad])
    dec = await p.evaluate_tool_call(make_call({}), make_ctx())
    assert dec.verdict == Deny("host_error:transform_patch")


async def test_shadow_transform_not_applied(tmp_path):
    g = TG("coerce", coerce)
    g.mode = "shadow"
    p, _ = make_pipeline(tmp_path, [g])
    dec = await p.evaluate_tool_call(make_call({"flag": "true"}), make_ctx())
    assert dec.call.args == {"flag": "true"}
    assert dec.restarts == 0


async def test_result_transform_ignored(tmp_path):
    g = TG("r", lambda a: Transform([{"op": "add", "path": "/x", "value": 1}], "r", target="result"))
    p, _ = make_pipeline(tmp_path, [g])
    dec = await p.evaluate_tool_call(make_call({}), make_ctx())
    assert dec.call.args == {}
    assert isinstance(dec.verdict, Allow)


def eff(log):
    return [(e.payload["interceptor"], e.payload["verdict"], e.payload["effective"])
            for e in log.events if e.kind == "decision.made"]


async def test_semantic_effective_logged_as_escalate(tmp_path):
    p, log = make_pipeline(tmp_path, [TG("fuzzy", semantic)])
    await p.evaluate_tool_call(make_call({"name": "spool"}, risk="destructive"), make_ctx())
    assert eff(log) == [("fuzzy@1", "Transform", "Escalate")]


async def test_shadow_effective_logged_as_allow(tmp_path):
    g = TG("coerce", coerce)
    g.mode = "shadow"
    p, log = make_pipeline(tmp_path, [g])
    await p.evaluate_tool_call(make_call({"flag": "true"}), make_ctx())
    assert eff(log) == [("coerce@1", "Transform", "Allow")]


async def test_result_transform_effective_logged_as_abstain(tmp_path):
    g = TG("r", lambda a: Transform([{"op": "add", "path": "/x", "value": 1}], "r", target="result"))
    p, log = make_pipeline(tmp_path, [g])
    await p.evaluate_tool_call(make_call({}), make_ctx())
    assert eff(log) == [("r@1", "Transform", "Abstain")]


async def test_semantic_write_and_unknown_risk_escalate(tmp_path):
    for risk in ("write", "unknown"):
        p, _ = make_pipeline(tmp_path / risk, [TG("fuzzy", semantic)])
        dec = await p.evaluate_tool_call(make_call({"name": "spool"}, risk=risk), make_ctx())
        assert isinstance(dec.verdict, Escalate), risk
        assert dec.call.args == {"name": "spool"}


async def test_lower_priority_gate_sees_new_args_on_restart(tmp_path):
    early = TG("early", lambda a: None, priority=5)
    p, _ = make_pipeline(tmp_path, [early, TG("coerce", coerce, priority=10)])
    dec = await p.evaluate_tool_call(make_call({"flag": "true"}), make_ctx())
    assert early.seen == [{"flag": "true"}, {"flag": True}]
    assert dec.restarts == 1


async def test_semantic_escalation_then_later_deny_wins(tmp_path):
    p, _ = make_pipeline(tmp_path, [TG("fuzzy", semantic, 10), TG("d", lambda a: Deny("no"), 20)])
    dec = await p.evaluate_tool_call(make_call({"name": "spool"}, risk="write"), make_ctx())
    assert dec.verdict == Deny("no")
    assert len(dec.escalations) == 1
