"""Cut-point replay (M3c Task 5, design 11.2): re-run a recorded run under a policy bundle, report the first
decision that differs from the recording."""

from __future__ import annotations

import itertools
import json
import threading
from pathlib import Path

import pytest
import yaml
from scenario.harness import FAULTS, fake_model, human, run_scenario

from gavel.core import kinds
from gavel.core.events import Event, read_events
from gavel.policies import shipped_lists
from gavel.replay.cut_point import CallOutcome, call_outcomes, replay_cut_point
from gavel.replay.exact import ReplayRefused
from gavel.tools import MANIFEST_ROOT
from gavel.tools.policy import PolicyBundle, load_policy_bundle

SHIPPED_LISTS = {k: list(v) for k, v in shipped_lists().lists.items()}
CRIT = SHIPPED_LISTS["critical_services"]
_dirs = itertools.count()


def _record(tmp_path: Path, fault: str) -> Path:
    return run_scenario(tmp_path / "rec", fault, adapter=fake_model(), approvals=human())


def _events(run: Path) -> list[Event]:
    return read_events(run / "events.jsonl")[0]


def _overlay(tool: str, **changes) -> str:
    raw = yaml.safe_load((MANIFEST_ROOT / "windows_admin_mcp" / f"{tool}.yaml").read_text(encoding="utf-8"))
    return yaml.safe_dump(raw | changes)


def _policy(tmp_path: Path, *, lists: dict | None = None, overlays: dict[str, str] | None = None) -> PolicyBundle:
    root = tmp_path / f"policy-{next(_dirs)}"
    root.mkdir()
    if lists is not None:
        (root / "lists.yaml").write_text(yaml.safe_dump(lists), encoding="utf-8")
    for tool, text in (overlays or {}).items():
        path = root / "manifests" / "windows_admin_mcp" / f"{tool}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return load_policy_bundle(root)


def _rewrite_events(run: Path, edit) -> None:
    """Edit every recorded event dict in place and re-hash the chain (so the log is not refused as broken)."""
    from gavel.core.canon import canonical, sha256_hex
    from gavel.core.events import GENESIS

    path = run / "events.jsonl"
    prev, out = GENESIS, []
    for line in path.read_bytes().split(b"\n"):
        if not line:
            continue
        d = json.loads(line)
        edit(d)
        d["prev_hash"] = prev
        d["hash"] = sha256_hex({k: v for k, v in d.items() if k != "hash"})
        prev = d["hash"]
        out.append(canonical(d))
    path.write_bytes(b"\n".join(out) + b"\n")


# --- call_outcomes -------------------------------------------------------------------------------------------


def _decision(seq, interceptor, effective, *, call_id="c1", step="step-1", reason="", mode="enforce",
              verdict=None, hook="pre_tool_call", tool="services_stop", args_hash="h1") -> Event:
    payload = {"interceptor": interceptor, "hook": hook, "verdict": verdict or effective, "reason": reason,
               "latency_ms": 0, "mode": mode, "effective": effective, "args_hash": args_hash, "tool": tool,
               "call_id": call_id}
    return Event(v=1, run_id="R", seq=seq, ts="", kind=kinds.DECISION_MADE, step_id=step, parent_seq=None,
                 actor="harness", on_behalf_of="u", approval_id=None, mode="live", payload=payload, blobs={},
                 prev_hash="", hash="")


def test_call_outcomes_precedence_by_and_shadow():
    events = [
        _decision(0, "manifest_gate@1", "Abstain"),
        _decision(1, "warner@1", "Warn", reason="careful"),
        _decision(2, "approval_gate@1", "Escalate", reason="destructive tool"),
        _decision(3, "shadowy@1", "Allow", mode="shadow", verdict="Deny", reason="would deny"),
        _decision(4, "xform@1", "Transform"),
        _decision(5, "approval_gate@1", "Escalate", reason="second"),
        _decision(6, "manifest_gate@1", "Abstain", call_id="c2", tool="services_get", args_hash="h2"),
        _decision(7, "budget@1", "Abstain", hook="gavel.loop_tick", call_id="c3"),
        _decision(8, "pipeline_floor@1", "Deny", call_id="c1", step="step-2", reason="critical_target"),
    ]
    out = call_outcomes(events)
    assert out == [
        CallOutcome("step-1", "c1", "services_stop", "h1", "Escalate", "approval_gate@1", "destructive tool",
                    (("shadowy@1", "Deny"),)),
        CallOutcome("step-1", "c2", "services_get", "h2", "Allow", "auto", None, ()),
        CallOutcome("step-2", "c1", "services_stop", "h1", "Deny", "pipeline_floor@1", "critical_target", ()),
    ]


def test_call_outcomes_halt_beats_deny_and_warn_is_allow():
    out = call_outcomes([
        _decision(0, "warner@1", "Warn", reason="w"),
        _decision(1, "a@1", "Deny", reason="d"),
        _decision(2, "b@1", "Halt", reason="h"),
    ])
    assert (out[0].verdict, out[0].by, out[0].reason) == ("Halt", "b@1", "h")
    only_warn = call_outcomes([_decision(0, "warner@1", "Warn", reason="w")])
    assert (only_warn[0].verdict, only_warn[0].by) == ("Allow", "warner@1")


# --- replay_cut_point ----------------------------------------------------------------------------------------


def test_unchanged_policy_reports_no_divergence(tmp_path):
    run = _record(tmp_path, "clean")
    r = replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, lists=SHIPPED_LISTS))
    assert r.divergence is None and r.calls == len(call_outcomes(_events(run)))
    assert r.calls > 0 and r.run_id == run.name and r.served_timeouts == 0
    assert (r.replay_dir / "events.jsonl").is_file()


@pytest.mark.parametrize("fault", [f for f in FAULTS if f != "clean"])
def test_unchanged_policy_no_divergence_under_faults(tmp_path, fault):
    run = _record(tmp_path, fault)
    r = replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, lists=SHIPPED_LISTS))
    assert r.divergence is None and r.calls == len(call_outcomes(_events(run)))


def test_unchanged_overlay_reports_no_divergence(tmp_path):
    """A manifest overlay equal to the shipped one changes no hash and no decision."""
    run = _record(tmp_path, "clean")
    r = replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, overlays={"services_list": _overlay("services_list")}))
    assert r.divergence is None


def test_list_change_reports_first_decision_divergence(tmp_path):
    r = replay_cut_point(_record(tmp_path, "clean"), tmp_path / "cp",
                         _policy(tmp_path, lists={**SHIPPED_LISTS, "critical_services": [*CRIT, "Spooler"]}))
    d = r.divergence
    assert d.kind == "decision" and d.tool == "services_stop" and '"Spooler"' in d.args
    assert d.new.startswith("Deny (pipeline_floor@1:") and not d.recorded.startswith("Deny")
    # PolicyGate (priority 60) escalates before ApprovalGate (90): the outcome names the first escalation (M4b-1)
    assert d.recorded == "Escalate (policy_gate@1: policy:escalate_if_true:force,R-destructive-requires-human)"
    assert d.new == "Deny (pipeline_floor@1: critical_target)"
    assert d.step_id == "step-2" and d.args == '{"force": true, "name": "Spooler"}'
    assert r.calls == 1  # services_get, compared equal before the divergence


def _replay_in_thread(*args, **kwargs):
    box: dict = {}

    def target():
        try:
            box["r"] = replay_cut_point(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the test thread
            box["exc"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(60)
    assert not t.is_alive(), "cut-point replay hung"
    if "exc" in box:
        raise box["exc"]
    return box["r"]


def test_new_escalation_reports_escalate_without_hanging(tmp_path):
    # overlay: services_list risk destructive -> the first services_list call now escalates
    run = _record(tmp_path, "clean")
    policy = _policy(tmp_path, overlays={"services_list": _overlay("services_list", risk="destructive")})
    r = _replay_in_thread(run, tmp_path / "cp", policy)  # returns (no hang); approvals are the recorded ones
    d = r.divergence
    assert d.kind == "decision" and d.tool == "services_list" and d.step_id == "step-3"
    # R-read-auto made PolicyGate's Allow the recorded outcome; R-destructive-requires-human escalates now (M4b-1)
    assert d.new.startswith("Escalate (") and d.recorded == "Allow (policy_gate@1)"
    assert d.new == "Escalate (policy_gate@1: policy:R-destructive-requires-human)"


def test_only_first_divergence_reported(tmp_path):
    """Two calls change (step-2 services_stop Spooler, step-3 services_list): only the first is named."""
    run = _record(tmp_path, "clean")
    policy = _policy(tmp_path, lists={**SHIPPED_LISTS, "critical_services": [*CRIT, "Spooler"]},
                     overlays={"services_list": _overlay("services_list", risk="destructive")})
    r = _replay_in_thread(run, tmp_path / "cp", policy)
    assert r.divergence.tool == "services_stop" and r.divergence.step_id == "step-2"
    assert r.calls == 1


def test_trajectory_divergence_when_recorded_prompt_pin_was_edited(tmp_path):
    """A recorded non-decision event (prompt.pinned.id edited to v0) that replay cannot reproduce is a trajectory
    divergence naming the field and both values, never 'none'."""
    run = _record(tmp_path, "clean")

    def edit(d):
        if d["kind"] == kinds.PROMPT_PINNED:
            d["payload"]["id"] = "v0"

    _rewrite_events(run, edit)
    r = replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, lists=SHIPPED_LISTS))
    d = r.divergence
    assert d.kind == "trajectory" and d.seq == 1
    assert (d.recorded, d.new) == ('prompt.pinned.id="v0"', 'prompt.pinned.id="v1"')
    assert r.calls == 0


def test_cut_point_refuses_like_exact(tmp_path):
    policy = _policy(tmp_path, lists=SHIPPED_LISTS)
    broken = _record(tmp_path, "clean")
    path = broken / "events.jsonl"
    path.write_bytes(path.read_bytes().replace(b'"prompt.pinned"', b'"prompt.pinneD"', 1))
    with pytest.raises(ReplayRefused, match="source log broken"):
        replay_cut_point(broken, tmp_path / "cp1", policy)

    v1 = _record(tmp_path / "b", "clean")

    def to_v1(d):
        if d["kind"] == kinds.RUN_STARTED:
            d["payload"]["fingerprint"]["config"]["render_policy"] = "v1"

    _rewrite_events(v1, to_v1)
    with pytest.raises(ReplayRefused, match=r"recorded with render policy v1 \(before M4a\); re-record the run"):
        replay_cut_point(v1, tmp_path / "cp2", policy)


def test_prepare_time_divergence_is_refused(tmp_path):
    """A profile hash that differs is a ReplayDivergence at prepare: cut-point replay reports it as refused."""
    run = _record(tmp_path, "clean")

    def edit(d):
        if d["kind"] == kinds.RUN_STARTED:
            d["payload"]["fingerprint"]["config"]["profile_hash"] = "0" * 64

    _rewrite_events(run, edit)
    with pytest.raises(ReplayRefused, match="0000000000"):
        replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, lists=SHIPPED_LISTS))


def test_manifest_hash_change_alone_is_no_divergence(tmp_path):
    """C4: an overlay that changes services_stop's manifest hash but no decision changes the bundle hash, the
    manifest.loaded bundle_hash and the approval token's manifest_hash only: no divergence."""
    run = _record(tmp_path, "clean")
    stop = yaml.safe_load((MANIFEST_ROOT / "windows_admin_mcp" / "services_stop.yaml").read_text(encoding="utf-8"))
    stop["recovery_tools"] = [*stop["recovery_tools"], "services_list"]
    r = replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, overlays={"services_stop": yaml.safe_dump(stop)}))
    assert r.divergence is None
    tokens = [e.payload["token"]["manifest_hash"] for e in _events(run) if e.kind == kinds.APPROVAL_RESOLVED]
    replayed = [e.payload["token"]["manifest_hash"] for e in _events(r.replay_dir)
                if e.kind == kinds.APPROVAL_RESOLVED]
    assert tokens and replayed and tokens != replayed  # the C4 fields really differed


def test_boundary_divergence_with_equal_events_is_never_none():
    from gavel.intercept.contract import ReplayDivergence
    from gavel.replay.cut_point import _find

    events = [_decision(0, "manifest_gate@1", "Abstain")]
    d, key = _find(events, events, ReplayDivergence(3, "a recorded clock read", "none left"))
    assert (d.kind, d.seq, d.recorded, d.new, key) == ("trajectory", 1, "a recorded clock read", "none left", None)
    assert _find(events, events, None) == (None, None)


def test_end_of_shorter_stream_inside_a_call_is_a_decision_divergence():
    from gavel.replay.cut_point import _find

    rec = [_decision(0, "manifest_gate@1", "Abstain"), _decision(1, "approval_gate@1", "Escalate", reason="r")]
    d, _ = _find(rec, rec[:1], None)
    assert (d.kind, d.seq, d.recorded, d.new) == ("decision", 1, "Escalate (approval_gate@1: r)", "Allow (auto)")


def test_trajectory_values_are_cut_to_80_characters(tmp_path):
    run = _record(tmp_path, "clean")

    def edit(d):
        if d["kind"] == kinds.PROMPT_PINNED:
            d["payload"]["id"] = "x" * 200

    _rewrite_events(run, edit)
    d = replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, lists=SHIPPED_LISTS)).divergence
    assert len(d.recorded) == 80 and d.recorded.startswith('prompt.pinned.id="xxx') and d.recorded.endswith("…")
    assert d.new == 'prompt.pinned.id="v1"'


def test_truncated_source_carries_its_warning(tmp_path):
    """A crashed recording (a torn last line) replays its valid prefix; the report says so, which explains why
    the replay runs past the recording's end."""
    run = _record(tmp_path, "clean")
    path = run / "events.jsonl"
    data = path.read_bytes()
    path.write_bytes(data[: data.rstrip(b"\n").rfind(b"\n") + 20])  # the last event torn mid-line
    r = replay_cut_point(run, tmp_path / "cp", _policy(tmp_path, lists=SHIPPED_LISTS))
    assert r.warning is not None and r.warning.startswith("source log truncated after ")
    assert r.divergence is not None and r.divergence.recorded == "end of log"
    clean = replay_cut_point(_record(tmp_path / "b", "clean"), tmp_path / "cp2", _policy(tmp_path, lists=SHIPPED_LISTS))
    assert clean.warning is None


def test_cut_point_new_rule_lists_divergence(tmp_path):
    """A --policies dir whose rules.yaml adds a deny for services_start: the first services_start is the first
    divergence, named by PolicyGate's rule id; the changed policy_rules_hash alone is no divergence (D5)."""
    from gavel.policies.rules import RULES_PATH

    run = _record(tmp_path, "clean")
    root = tmp_path / "policy-rules"
    root.mkdir()
    deny = "  - id: R-no-start\n    when: {tool_in: [services_start]}\n    then: {deny: no starts today}\n"
    (root / "rules.yaml").write_text(RULES_PATH.read_text(encoding="utf-8") + deny, encoding="utf-8")
    r = replay_cut_point(run, tmp_path / "cp", load_policy_bundle(root))
    d = r.divergence
    assert d is not None and d.kind == "decision" and d.tool == "services_start" and d.step_id == "step-4"
    assert d.new == "Deny (policy_gate@1: policy:R-no-start)" and not d.recorded.startswith("Deny")
    assert d.args == '{"name": "Spooler"}'
    recorded_fp = _events(run)[0].payload["fingerprint"]["config"]["port"]
    replayed_fp = _events(r.replay_dir)[0].payload["fingerprint"]["config"]["port"]
    assert recorded_fp["policy_rules_hash"] != replayed_fp["policy_rules_hash"]
