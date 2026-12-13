"""Real windows-admin-mcp on this machine (M4a Task 5): the pinned build, launched as `node dist/index.js`, only
lists its tools. No test here sends tools/call, so no WAM tool and no PowerShell runs. The EOF test starts its
own `node -e` child and nothing else; the child exits by itself."""

from __future__ import annotations

import asyncio
import shutil
import time

import pytest

from gavel.intercept.pipeline import Pipeline
from gavel.mcp.dispatch import McpTransport
from gavel.tools.pins import load_pins
from gavel.tools.registry import pins_from_definitions
from gavel.tools.servers import ServerSpec, wam_spec
from gavel.tools.wam import check_wam_checkout

pytestmark = pytest.mark.windows_host

# The 42 tools of the pinned fork (plan C2), taken from its source. Task 6b defines them in gavel.tools.host_mode.
WAM_READ_TOOLS = frozenset({
    "diagnose_service", "system_health", "events_query", "events_logs_list", "events_sources_list", "events_explain",
    "events_summary", "network_ping", "network_check_port", "network_dns", "network_connections", "events_watch",
    "services_watch", "system_changes", "error_trends", "service_restarts", "processes_list", "processes_get",
    "processes_ports", "config_get", "pending_actions", "audit_query", "scheduler_list", "scheduler_get",
    "scheduler_history", "services_list", "services_get",
})
WAM_MUTATING = frozenset({
    "services_start", "services_stop", "services_restart", "services_set_startup", "services_bulk", "scheduler_bulk",
    "scheduler_enable", "scheduler_disable", "scheduler_run", "scheduler_create", "scheduler_delete", "processes_kill",
    "confirm_action", "cancel_action", "config_reload",
})

# Answers initialize and tools/list, then ends its stdout the only way a node process can on Windows: by exiting.
# Node keeps its own handle to stdout, so fs.closeSync(1), process.stdout.destroy() and _handle.close() leave the
# pipe open while the process lives (checked on this machine, node 24.11.1).
MUTE_NODE = """
const fs = require('fs');
const rl = require('readline').createInterface({ input: process.stdin });
const send = (o) => fs.writeSync(1, JSON.stringify(o) + '\\n');
rl.on('line', (line) => {
  const m = JSON.parse(line);
  if (m.id === undefined) return;
  if (m.method === 'initialize') {
    send({ jsonrpc: '2.0', id: m.id, result: { protocolVersion: '2025-11-25', capabilities: { tools: {} },
      serverInfo: { name: 'mute', version: '1' } } });
  } else if (m.method === 'tools/list') {
    send({ jsonrpc: '2.0', id: m.id, result: { tools: [{ name: 'noop', inputSchema: { type: 'object' } }] } });
    setTimeout(() => process.exit(0), 200);
  }
});
"""


def test_real_wam_lists_42_tools(wam_root, tmp_path):
    root = wam_root.resolve()
    check_wam_checkout(root)
    spec = wam_spec(root, tmp_path / "state")
    defs = asyncio.run(Pipeline.list_definitions(spec))
    names = [d.name for d in defs]
    assert len(names) == len(set(names)) == 42
    assert set(names) == WAM_READ_TOOLS | WAM_MUTATING and not WAM_READ_TOOLS & WAM_MUTATING
    assert pins_from_definitions(defs) == load_pins("windows-admin-mcp", "wam")  # the committed pin file


def test_wam_stdout_close_is_eof(tmp_path):
    """Proves only this: when a node.exe server's stdout ends (at process exit, the only way node can end it on
    Windows), the transport sees the EOF and marks the server exited within 2 s. It does not prove that no shim
    is in between; that guard is resolve_node's .exe check (tests/unit/test_wam_launch.py)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not found on PATH")
    assert node.lower().endswith("node.exe")  # the binary itself: no .cmd shim to hold the pipe open
    spec = ServerSpec(name="mute", impl="test", executable=node, argv=("-e", MUTE_NODE), package="t", commit=None,
                      launch=(), call_timeout_s=30)

    async def body() -> float:
        t = McpTransport()
        try:
            await asyncio.wait_for(t.open([spec]), 10)
            start = time.monotonic()
            while not t.exited("mute"):
                assert time.monotonic() - start < 2, "the closed stdout was not seen as EOF within 2 s"
                await asyncio.sleep(0.05)
            return time.monotonic() - start
        finally:
            await t.close()

    assert asyncio.run(body()) < 2
