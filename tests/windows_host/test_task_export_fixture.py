"""The real task export fixture (M4b-1 Task 7, F10), read on this machine. Read-only.

One `\\Microsoft\\Windows\\` task whose principal is SYSTEM, read through the read-only gavel-probes server's
`probe_task_export_xml` tool (the real Dispatcher, a harness read; no task is created, changed or deleted). The
text was written once to tests/change/fixtures/task_export_real.xml by this helper with GAVEL_WRITE_TASK_FIXTURE=1
and reviewed for personal data before commit. Each run asserts the committed file still parses like a fresh read:
the same actions and principal, and the same root element.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from gavel.change.executor import InProcessChangeExecutor
from gavel.change.probes import McpProbes
from gavel.change.rows import TASK_NS, task_xml_fields, xml_core_hash
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.tools import local_registry
from gavel.tools.servers import probes_spec

pytestmark = pytest.mark.windows_host

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
FIXTURE = Path(__file__).resolve().parents[1] / "change" / "fixtures" / "task_export_real.xml"
TASK = {"path": "\\Microsoft\\Windows\\Defrag\\", "task": "ScheduledDefrag"}  # principal SYSTEM (S-1-5-18)


async def _fresh_read(shell: dict, tmp_path: Path) -> str:
    spec = probes_spec(**shell)
    servers = [spec]
    reg = local_registry(servers)
    log = EventLog.create(tmp_path / "live")
    ex = InProcessChangeExecutor(reg, servers=servers)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL, None,
                 registry=reg, servers=servers, executor=ex)
    try:
        await p.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": p.fingerprint()}}})
        await p.agent_startup()
        value = await McpProbes.for_servers(ex._ports.read, servers).probe("task_export_xml", TASK)
    finally:
        await p.aclose()
        log.close()
    assert isinstance(value, dict) and isinstance(value.get("xml"), str), value
    return value["xml"]


async def test_committed_fixture_parses_like_a_fresh_read(shell, tmp_path):
    fresh = await _fresh_read(shell, tmp_path)
    if os.environ.get("GAVEL_WRITE_TASK_FIXTURE") == "1" and shell["shell"] == "powershell":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(fresh.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
    committed = FIXTURE.read_text(encoding="utf-8")
    assert ET.fromstring(committed).tag == ET.fromstring(fresh).tag == f"{{{TASK_NS}}}Task"
    assert task_xml_fields(committed) == task_xml_fields(fresh)
    assert xml_core_hash(fresh)  # the fresh read hashes over its actions too (F10)
    assert "S-1-5-21-" not in committed  # no user SID (the task runs as SYSTEM)
