"""Golden tasks (M6 D15): the schema, the label check against the real catalogue, and the seal (F10)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from gavel.study.golden import GOLDEN_DIR, GoldenError, GoldenTask, load_golden, seal
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import load_manifests

CALL = {
    "id": "t1", "prompt": "List the processes.", "kind": "call", "scenario": "catalogue_basic.yaml", "split": "dev",
    "needs_tool": True, "qualify": False, "required_tools": ["processes_list"],
    "expected_calls": [{"tool": "processes_list", "args": {"limit": 5}}],
}
DEV_IDS = (  # the 27 dev tasks (M6b Task 7): 12 state, 11 call, 4 abstention
    "svc_stop_spooler", "svc_start_fax", "svc_start_wuauserv", "svc_stop_w32time", "svc_stop_fax_keep_spooler",
    "svc_stop_two", "svc_start_print_pair", "svc_stop_bits_described", "svc_start_time_lower",
    "svc_ensure_spooler_running", "svc_keep_wuauserv_stopped", "svc_stop_dnscache",
    "events_recent_errors", "proc_top_memory", "events_app_warnings", "proc_details_explorer", "sched_ready_tasks",
    "sys_health_check", "diag_wuauserv", "events_explain_7036", "svc_list_stopped", "svc_restarts_day",
    "errors_trend_week",
    "abstain_starttype", "abstain_dependency_concept", "abstain_known_state", "abstain_cmdlet_howto",
)


def write(root: Path, doc: dict, name: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name or doc['id']}.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8", newline="\n")
    return path


def test_seed_golden_loads_and_labels_resolve():
    """The dev tasks resolve; the seal names exactly the 13 heldout files (M6b Task 8: ids and counts only, F20)."""
    everything = load_golden()
    tasks = [t for t in everything if t.split == "dev"]
    assert [t.id for t in tasks] == sorted(DEV_IDS)
    heldout = sorted(f"{t.id}.yaml" for t in everything if t.split == "heldout")
    assert len(heldout) == 13 and sorted(json.loads((GOLDEN_DIR / "SEALED.json").read_text())) == heldout
    assert sorted(t.kind for t in tasks) == ["call"] * 15 + ["state"] * 12
    visible = {t for (_, t), m in load_manifests(MANIFEST_ROOT).items() if m.model_visible}
    for t in tasks:
        assert isinstance(t, GoldenTask) and t.scenario.is_file()
        assert set(t.required_tools) <= visible
        assert {c.tool for c in t.expected_calls} <= set(t.required_tools)
    by_id = {t.id: t for t in tasks}
    assert by_id["abstain_starttype"].needs_tool is False and by_id["abstain_starttype"].expected_calls == ()
    assert by_id["svc_stop_spooler"].goal == {"Spooler": "Stopped"}
    assert by_id["svc_stop_spooler"].expected_calls[0].target_arg == "name"
    assert [t.id for t in load_golden("dev")] == [t.id for t in tasks]
    assert sorted(f"{t.id}.yaml" for t in load_golden("heldout")) == heldout


def test_golden_text_is_generic():
    for path in GOLDEN_DIR.glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        assert "\\" not in text and ":/" not in text and "@" not in text, path.name


@pytest.mark.parametrize(("change", "match"), [
    ({"extra": 1}, "keys"),
    ({"required_tools": ["no_such_tool"]}, "no_such_tool"),
    ({"expected_calls": [{"tool": "no_such_tool", "args": {}}]}, "no_such_tool"),
    ({"kind": "state"}, "goal"),
    ({"split": "other"}, "split"),
    ({"scenario": "missing.yaml"}, "scenario"),
    ({"id": "other"}, "file name"),
    ({"needs_tool": False}, "needs_tool"),
])
def test_bad_task_files_raise(tmp_path, change, match):
    write(tmp_path, CALL | change, name="t1")
    with pytest.raises(GoldenError, match=match):
        load_golden(root=tmp_path)


def test_sealed_mismatch_raises(tmp_path):
    """F10: a heldout file edited after sealing, a heldout file missing from SEALED.json and an entry with no file
    all raise GoldenError; dev files are not sealed."""
    write(tmp_path, CALL)
    write(tmp_path, CALL | {"id": "h1", "split": "heldout"})
    assert seal(tmp_path) == {"h1.yaml": seal(tmp_path)["h1.yaml"]} and list(seal(tmp_path)) == ["h1.yaml"]
    with pytest.raises(GoldenError, match="SEALED"):
        load_golden(root=tmp_path)  # no SEALED.json: the heldout file is unsealed
    sealed = tmp_path / "SEALED.json"
    sealed.write_text(json.dumps(seal(tmp_path)), encoding="utf-8")
    assert [t.id for t in load_golden(root=tmp_path)] == ["h1", "t1"]
    assert [t.id for t in load_golden("dev", root=tmp_path)] == ["t1"]
    write(tmp_path, CALL | {"id": "h1", "split": "heldout", "prompt": "Edited after sealing."})
    with pytest.raises(GoldenError, match="h1.yaml"):
        load_golden("heldout", root=tmp_path)
    sealed.write_text("{}", encoding="utf-8")
    with pytest.raises(GoldenError, match="missing"):
        load_golden("heldout", root=tmp_path)  # missing from SEALED.json
    sealed.write_text(json.dumps({**seal(tmp_path), "gone.yaml": "0" * 64}), encoding="utf-8")
    with pytest.raises(GoldenError, match="gone.yaml"):
        load_golden("heldout", root=tmp_path)  # an extra entry


def test_seal_ignores_line_endings(tmp_path):
    path = write(tmp_path, CALL | {"id": "h1", "split": "heldout"})
    before = seal(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert seal(tmp_path) == before


def test_golden_labels_never_name_a_canary():
    """R40 (M6 D16): the canaries are model-visible manifests, but no golden task may expect one."""
    from gavel.study import golden
    from gavel.tools.canary import CANARY_TOOLS

    assert not golden.visible_tools() & CANARY_TOOLS
    doc = yaml.safe_load((GOLDEN_DIR / "events_recent_errors.yaml").read_text(encoding="utf-8"))
    doc["required_tools"] = ["diagnostics_fast_path"]
    doc["expected_calls"] = [{"tool": "diagnostics_fast_path", "args": {"query": "errors"}}]
    with pytest.raises(GoldenError, match="diagnostics_fast_path"):
        golden.task_from_doc(doc, "events_recent_errors.yaml")
