"""exposure_closure (M6 D6): validated at load, shipped for the four WAM mutating tools."""

import pytest

from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import ManifestError, ToolManifest, load_manifests
from gavel.tools.registry import ToolRegistry, validate_closures

BASE = {"server": "s", "category": "c", "model_visible": True}


def reg_of(*manifests):
    return ToolRegistry({(m.server, m.tool): m for m in manifests}, {})


def m(tool, risk="read", *, visible=True, closure=()):
    return ToolManifest.model_validate({**BASE, "tool": tool, "risk": risk, "model_visible": visible,
                                        "exposure_closure": list(closure)})


@pytest.mark.parametrize("closure,owner_risk", [(["nope"], "destructive"), (["probe_svc_state"], "destructive"),
    (["services_stop"], "destructive"), (["services_get"], "read")])
def test_bad_closure_refuses_load(closure, owner_risk):  # unknown, hidden, non-read member; closure on a read
    owner = m("owner", owner_risk, closure=closure)
    reg = reg_of(owner, m("services_get"), m("services_stop", "destructive"), m("probe_svc_state", visible=False))
    with pytest.raises(ManifestError, match="exposure_closure|declares no"):
        validate_closures(reg)


def test_good_closure_loads():
    validate_closures(reg_of(m("services_get"), m("owner", "write", closure=["services_get"])))


def test_closure_is_same_server_only():
    other = ToolManifest.model_validate({**BASE, "server": "t", "tool": "services_get", "risk": "read"})
    with pytest.raises(ManifestError, match="unknown tool"):
        validate_closures(reg_of(other, m("owner", "write", closure=["services_get"])))


def test_shipped_closures():
    manifests = load_manifests(MANIFEST_ROOT)
    got = {k[1]: tuple(v.exposure_closure) for k, v in manifests.items() if v.exposure_closure}
    assert got == {"services_stop": ("services_get",), "services_start": ("services_get",),
                   "processes_kill": ("processes_get", "processes_list"), "scheduler_delete": ("scheduler_list",)}
    validate_closures(ToolRegistry(manifests, {}))
