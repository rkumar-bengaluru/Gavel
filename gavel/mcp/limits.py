"""SDK-free helpers of the MCP client side, moved out of dispatch.py to keep it small (no behaviour change).

Nothing here executes a tool, starts a process or holds a session: dispatch.py re-imports every name.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import anyio

from gavel.intercept.contract import TransportResult

if TYPE_CHECKING:
    from gavel.tools.manifest import ToolKey, ToolManifest


def call_deadline_s(manifest: ToolManifest, spec_timeout_s: float) -> float:
    """A tool call's deadline (5.8: WAM has no execFile timeout): the server's call timeout, cut to the settle
    deadline plus a 10 s margin when the manifest declares settle. Nothing else computes it."""
    if manifest.settle is None:
        return spec_timeout_s
    return min(spec_timeout_s, manifest.settle.deadline_s + 10)


class ServerError(Exception):
    """A server could not be opened or listed (it exited, timed out or answered with an error)."""


def _protocol_error(text: str) -> TransportResult:
    return TransportResult(text, True, {}, "protocol_error")


def _leaf(exc: BaseException | None) -> BaseException | None:
    """The first real error inside the SDK's (possibly nested) task-group ExceptionGroups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


@asynccontextmanager
async def _watched(
    streams: Any, on_eof: Callable[[str], None], server: str
) -> AsyncIterator[tuple[Any, Any]]:
    """The supervisor's watch on a session's receive loop: every message the server sends passes through a
    relay, and when its read stream ends (EOF on stdout, whether or not the process lives) the server is
    marked exited at once. The session then sees the end too, and fails every call in flight.

    on_eof also fires when the relay ends any other way: a normal close and a cancellation (close()) both mark
    the server exited. An exception the relay does not catch tears down this task group and with it the
    supervisor, which marks every server exited (fail closed). Only a real EOF reaches the relay: on Windows the
    venv python.exe launcher keeps its own copy of the child's stdout, so a child behind it that closes stdout
    gives no EOF (carryover, M4)."""
    async with streams as (read, write):
        send, relayed = anyio.create_memory_object_stream[Any](0)

        async def relay() -> None:
            async with send:
                try:
                    async for item in read:
                        await send.send(item)
                except (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream):
                    pass  # either end closed under the relay: the stream has ended all the same
                finally:
                    on_eof(server)

        async with anyio.create_task_group() as tg:
            tg.start_soon(relay)
            try:
                yield relayed, write
            finally:
                tg.cancel_scope.cancel()


def _harness_read_allowed(
    key: ToolKey, manifest: ToolManifest | None, pin_status: str, args: dict, reason: str
) -> bool:
    """Owner decision 2: the manifest's harness_read field is the whole allowlist."""
    if manifest is None or manifest.harness_read is None:
        return False
    at, patterns = manifest.harness_read.at, manifest.harness_read.args
    if (
        (manifest.server, manifest.tool) != key
        or manifest.risk != "read"
        or manifest.model_visible is not False
        or pin_status != "ok"
        or reason != at
        or set(args) != set(patterns)
    ):
        return False
    # ASCII semantics: a pattern's \w, \d and case folding never admit a non-ASCII name (Task 7 review).
    return all(isinstance(v, str) and re.fullmatch(patterns[k], v, re.ASCII) is not None for k, v in args.items())


def _errlog() -> Any:
    """Where a server's stderr goes, chosen at launch (the SDK's default is sys.stderr as it was at import): this
    process's stderr if it is a real file, else the original one, else nowhere. A stand-in without a file
    descriptor (pytest's capsys) cannot be handed to a child process."""
    for stream in (sys.stderr, sys.__stderr__):
        try:
            if stream is not None and stream.fileno() >= 0:
                return stream
        except (AttributeError, OSError, ValueError):  # io.UnsupportedOperation is both OSError and ValueError
            continue
    return subprocess.DEVNULL
