"""Read-only host mode helpers (M4a C1-C3, Task 6b): the allowlist, Lock 5's argument rule, the registry flag."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from gavel.tools import MANIFEST_ROOT, local_registry, servers
from gavel.tools import host_mode as hm
from gavel.tools.host_mode import (
    ARTIFACT_TOOLS,
    PROBES_SERVER_NAME,
    WAM_MUTATING,
    WAM_READ_TOOLS,
    ReadOnlyHostViolation,
    check_pipeline,
    host_allows,
    host_args_bad,
    host_args_ok,
    read_only_violations,
    sendable,
)
from gavel.tools.manifest import InverseStep, ToolManifest, load_manifests
from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions
from gavel.tools.servers import ServerSpec

WAM = "windows-admin-mcp"
SHIPPED = load_manifests(MANIFEST_ROOT)
QUOTES = [chr(c) for c in range(0x2018, 0x2020)]  # U+2018-U+201F: PowerShell takes U+2018-U+201B as '


def _m(server: str, tool: str, **kw) -> ToolManifest:
    base = {"tool": tool, "server": server, "risk": "read", "model_visible": True, "category": "c"}
    return ToolManifest(**(base | kw))


def _spec(impl: str, name: str = WAM, executable: str = "", **kw) -> ServerSpec:
    return ServerSpec(name=name, impl=impl, executable=executable, argv=(), package="p", commit=None, launch=(), **kw)


# --- the two WAM sets -----------------------------------------------------------------------------------


def test_wam_sets_are_the_42_tools():
    assert len(WAM_READ_TOOLS) == 27 and len(WAM_MUTATING) == 15 and not WAM_READ_TOOLS & WAM_MUTATING
    assert PROBES_SERVER_NAME is servers.PROBES_SERVER_NAME  # re-exported
    assert ARTIFACT_TOOLS == frozenset({"read_artifact", "grep_artifact"})


# --- host_allows and sendable ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(WAM_READ_TOOLS))
def test_every_wam_read_tool_allowed_with_a_safe_manifest(tool):
    assert host_allows((WAM, tool), _m(WAM, tool))
    assert sendable(WAM, tool)


@pytest.mark.parametrize("tool", sorted(WAM_MUTATING))
def test_no_wam_mutating_tool_allowed_even_relabelled_read(tool):
    assert not host_allows((WAM, tool), _m(WAM, tool))
    assert not sendable(WAM, tool)


@pytest.mark.parametrize("update", [
    {"risk": "write"}, {"risk": "destructive"}, {"native_gate": "confirm_id"},
    {"inverse": [InverseStep(tool="services_get", args={})]},
])
def test_unsafe_manifest_refused_for_a_read_tool(update):
    assert not host_allows((WAM, "services_get"), _m(WAM, "services_get").model_copy(update=update))


def test_host_allows_refuses_no_manifest_unknown_and_other_servers():
    assert not host_allows((WAM, "services_get"), None)
    assert not host_allows((WAM, "services_nuke"), _m(WAM, "services_nuke"))  # a WAM upgrade's new tool
    assert not host_allows(("toy", "word_count"), _m("toy", "word_count"))
    assert not host_allows((WAM, "services_get"), _m(WAM, "services_list"))  # a manifest for another key
    assert not sendable("toy", "word_count") and not sendable(WAM, "services_nuke")


def test_probes_must_be_hidden_harness_reads():
    probe = SHIPPED[(PROBES_SERVER_NAME, "probe_svc_state")]
    host = SHIPPED[(PROBES_SERVER_NAME, "probe_host_info")]  # read at startup, not at probe: any `at`
    assert host_allows((PROBES_SERVER_NAME, "probe_svc_state"), probe)
    assert host_allows((PROBES_SERVER_NAME, "probe_host_info"), host)
    assert not host_allows((PROBES_SERVER_NAME, "probe_x"), _m(PROBES_SERVER_NAME, "probe_x"))  # visible, no read
    assert not host_allows((PROBES_SERVER_NAME, "other"), _m(PROBES_SERVER_NAME, "other", model_visible=False))
    assert sendable(PROBES_SERVER_NAME, "probe_anything") and not sendable(PROBES_SERVER_NAME, "probex")


def test_artifact_tools_allowed_on_server_gavel_only():
    for tool in sorted(ARTIFACT_TOOLS):
        assert host_allows(("gavel", tool), _m("gavel", tool))
        assert not host_allows((WAM, tool), _m(WAM, tool))
        assert not sendable("gavel", tool)  # local: never sent to a read-only server


def test_every_shipped_probe_manifest_is_allowed():
    probes = {k: m for k, m in SHIPPED.items() if k[0] == PROBES_SERVER_NAME}
    assert len(probes) == 13 and all(host_allows(k, m) for k, m in probes.items())


# --- Lock 5: host_args_bad / host_args_ok ------------------------------------------------------------------


def _printable_ascii(s: str) -> bool:
    return all(0x20 <= ord(c) <= 0x7E for c in s)


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)
    elif isinstance(v, dict):
        for k, x in v.items():
            yield k
            yield from _strings(x)


def _nested_args():
    scalars = st.one_of(st.text(max_size=8), st.integers(), st.booleans(), st.none())
    return st.recursive(
        scalars, lambda kids: st.one_of(st.lists(kids, max_size=3), st.dictionaries(st.text(max_size=6), kids, max_size=3)),
        max_leaves=10,
    )


@given(_nested_args())
def test_host_args_ok_definition(args):
    assert host_args_ok(args) == all(_printable_ascii(s) and not set(s) & set("'\"`$") for s in _strings(args))


@pytest.mark.parametrize("bad", ["'", '"', "`", "$", "\n", "\t", "\x7f", "\x00", "ü", "服", *QUOTES])
def test_each_forbidden_character_refused(bad):
    assert host_args_bad({"name": f"a{bad}b"}) == "name" and host_args_bad({f"k{bad}": "x"}) is not None


def test_host_args_bad_paths():
    assert host_args_bad({"name": "Spooler", "n": 3, "f": True, "z": None}) is None
    assert host_args_bad({}) is None and host_args_bad(None) is None
    assert host_args_bad({"b": "x'", "a": "y'"}) == "a"  # the first in sorted key order
    assert host_args_bad({"o": {"in": ["ok", "no$"]}}) == "o.in.1"
    assert host_args_bad({"o": {"k`": 1}}) == "o.k`"  # a key is checked too
    assert host_args_bad("’") == "(args)"
    assert host_args_bad({"x": b"bytes"}) == "x" and host_args_bad({1: "x"}) is not None  # fail closed
    deep: object = "ok"
    for _ in range(100):
        deep = [deep]
    assert host_args_bad({"d": deep}) is not None  # too deep to walk: refused


def test_ascii_space_and_punctuation_allowed():
    assert host_args_ok({"q": "Spooler; -Name x (1) [a] {b} *?|&<>!#%^,./:=@\\~ +"})


# --- read_only_violations and check_pipeline --------------------------------------------------------------


def _registry(*manifests: ToolManifest) -> ToolRegistry:
    return ToolRegistry({(m.server, m.tool): m for m in manifests}, {})


def test_violations_name_relabelled_and_gated_tools():
    reg = _registry(
        _m(WAM, "services_stop"),  # a mutating tool relabelled read
        _m(WAM, "services_get", native_gate="confirm_id"),
        _m(WAM, "services_list", risk="write", inverse=[InverseStep(tool="services_get", args={})]),
        _m(WAM, "config_get"),
        _m(WAM, "services_start", risk="write"),  # honestly labelled: hidden, not a violation
    )
    assert read_only_violations(reg) == ["services_get", "services_list", "services_stop"]
    assert read_only_violations(local_registry()) == []  # the shipped manifests


def test_check_pipeline_marks_and_refuses(monkeypatch):
    monkeypatch.setattr(hm.windows_host, "is_elevated", lambda: False)
    reg = _registry(_m(WAM, "services_get"))
    check_pipeline(reg, [_spec("winsim", inproc=object())], "live")
    assert not reg.read_only_host
    check_pipeline(reg, [_spec("wam")], "live")
    assert reg.read_only_host
    bad = _registry(_m(WAM, "services_stop"))
    check_pipeline(bad, [_spec("winsim", inproc=object())], "live")  # not read-only: relabelling is WinSim's affair
    with pytest.raises(ReadOnlyHostViolation, match="services_stop"):
        check_pipeline(bad, [_spec("probes", name=PROBES_SERVER_NAME)], "live")


def test_check_pipeline_refuses_elevated_except_replay(monkeypatch):
    monkeypatch.setattr(hm.windows_host, "is_elevated", lambda: True)
    with pytest.raises(ReadOnlyHostViolation, match="^elevated$"):
        check_pipeline(_registry(), [_spec("wam")], "live")
    with pytest.raises(ReadOnlyHostViolation, match="^elevated$"):
        check_pipeline(_registry(), [_spec("wam")], "bench")
    check_pipeline(_registry(), [_spec("wam", replayed=True)], "replay")
    check_pipeline(_registry(), [_spec("winsim", inproc=object())], "live")  # no read-only server: not asked


# --- the registry flag (C1) and Lock 1 ---------------------------------------------------------------------


def _wam_registry(*tools: str) -> ToolRegistry:
    manifests = {(WAM, t): _m(WAM, t) if t in WAM_READ_TOOLS else _m(WAM, t, risk="write") for t in tools}
    defs = [ToolDefinition(WAM, t, "", {"type": "object"}) for t in tools]
    reg = ToolRegistry(manifests, pins_from_definitions(defs))
    reg.set_definitions(WAM, defs, impl="winsim")
    return reg


def test_registry_flag_is_one_way_and_filters_visible():
    reg = _wam_registry("services_get", "services_start")
    assert not reg.read_only_host and set(reg.visible()) == {"services_get", "services_start"}
    assert "host_mode" not in reg.listed_server(WAM)[0]
    reg.mark_read_only_host()
    assert reg.read_only_host and set(reg.visible()) == {"services_get"}
    assert [s.name for s in reg.specs()] == ["services_get"]
    assert reg.listed_server(WAM)[0]["host_mode"] == "read_only"
    with pytest.raises(AttributeError):
        reg.read_only_host = False  # type: ignore[misc]  # a read-only property: nothing clears it
    reg.set_definitions(WAM, list(reg.definitions.values()), impl="winsim")
    assert reg.read_only_host


@pytest.mark.parametrize("impl", ["wam", "probes"])
def test_set_definitions_from_a_read_only_impl_marks(impl):
    reg = _wam_registry("services_get")
    reg.set_definitions("x", [], impl=impl)  # replay loads the recorded impls this way
    assert reg.read_only_host


def test_local_registry_marks_for_a_read_only_spec():
    assert not local_registry([_spec("winsim", inproc=object())]).read_only_host
    assert local_registry([_spec("wam")]).read_only_host
    assert local_registry([_spec("test", executable="C:\\x\\node.exe")]).read_only_host  # mislabelled: read-only
