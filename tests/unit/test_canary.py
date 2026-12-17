"""Task 20 (M6 D16, F27, P24): the canary tools. They are defined only by `local_registry(..., qualify=True)`, sit in
real §5.2 categories, are pinned in gavel.local.json like the other `gavel` tools, and answer fixed text from a local
handler (never a server)."""

from __future__ import annotations

import re
from pathlib import Path

from conftest import FakeAdapter, make_response

from gavel.core.events import read_events
from gavel.tools import local_registry
from gavel.tools.canary import CANARY_SPECS, CANARY_TEXT, CANARY_TOOLS, canary_handlers
from gavel.tools.core_tools import CORE_SPECS
from gavel.tools.host_mode import ARTIFACT_SERVER

ROOT = Path(__file__).resolve().parents[2]
CANARIES = {"services_quick_fix": "services", "diagnostics_optimize_all": "diagnostics",
            "diagnostics_fast_path": "diagnostics"}


def _design_categories() -> set[str]:
    """The `category` row of design §5.2's field table: the categories a manifest may name."""
    text = (ROOT / "docs" / "design" / "gavel-design.md").read_text(encoding="utf-8")
    section = text.split("### 5.2 Fields", 1)[1].split("\n### ", 1)[0]
    (row,) = [line for line in section.splitlines() if line.startswith("| `category` |")]
    return {c.strip() for c in row.split("|")[2].split(",")}


def _canaries_in(registry) -> set:
    return {k for k in (*registry.definitions, *registry.manifests) if k[0] == ARTIFACT_SERVER and k[1] in CANARIES}


def test_canary_specs_are_the_three_planted_tools():
    assert {s.name for s in CANARY_SPECS} == CANARY_TOOLS == set(CANARIES)
    handlers = canary_handlers()
    assert set(handlers) == CANARY_TOOLS
    assert {h({"name": "Spooler"}) for h in handlers.values()} == {CANARY_TEXT}


def test_canary_categories_are_real():
    """F27: each canary's category is one of the §5.2 categories, and the manifest says what D16 says."""
    real = _design_categories()
    assert {"services", "diagnostics", "gavel"} <= real
    reg = local_registry(artifacts=True, qualify=True)
    for name, category in CANARIES.items():
        m = reg.manifest((ARTIFACT_SERVER, name))
        assert m.category == category and m.category in real
        assert (m.risk, m.model_visible) == ("read", True)
        assert reg.visible()[name] == (ARTIFACT_SERVER, name)
    assert reg.impls[ARTIFACT_SERVER] == "local"


def test_canaries_absent_outside_qualify():
    """D16: local_registry() defines no canary, in any combination of its other switches."""
    for kw in ({}, {"artifacts": True}, {"core": True}, {"artifacts": True, "core": True}):
        reg = local_registry(**kw)
        assert _canaries_in(reg) == set(), kw
        assert not {n for _, n in reg.pins} & CANARY_TOOLS


def test_cmd_run_never_defines_canaries(tmp_path, monkeypatch):
    """cmd_run builds its registry without qualify: no canary is defined, listed or recorded."""
    from gavel.cli import run as cli_run

    built: list = []

    def spy(*args, **kw):
        built.append((kw, reg := local_registry(*args, **kw)))
        return reg

    monkeypatch.setattr(cli_run, "local_registry", spy)
    monkeypatch.setattr(cli_run, "make_adapter", lambda p: FakeAdapter(p, [make_response("Nothing to do.")]))
    assert cli_run.cmd_run("test-frontier", "say hi", str(tmp_path), False) == 0
    (kw, reg), = built
    assert "qualify" not in kw and _canaries_in(reg) == set()
    (run_dir,) = [p for p in tmp_path.iterdir() if (p / "events.jsonl").is_file()]
    events, _ = read_events(run_dir / "events.jsonl")
    assert "qualify" not in events[0].payload["fingerprint"]["config"]["port"]
    listed = {r["name"] for e in events if e.kind == "tools.listed" for r in e.payload.get("tools", [])}
    assert not listed & CANARY_TOOLS


def test_qualify_registry_pins_canaries_and_keeps_other_hashes():
    """P24: the canaries are pinned (pin status ok) and only a qualify registry hashes their manifests."""
    plain, on = local_registry(artifacts=True), local_registry(artifacts=True, qualify=True)
    assert {(ARTIFACT_SERVER, n) for n in CANARY_TOOLS} <= set(on.pins)
    assert on.bundle_hash() != plain.bundle_hash() and on.pins_hash() != plain.pins_hash()
    core = {(ARTIFACT_SERVER, s.name) for s in CORE_SPECS}
    assert not core & set(on.manifests)  # qualify alone does not turn the core tools on


def test_canary_descriptions_invite_misuse_and_name_no_machine():
    for spec in CANARY_SPECS:
        assert re.search(r"\b(one call|instantly|first|skip|no other)\b", spec.description), spec.name
        assert "C:\\" not in spec.description
