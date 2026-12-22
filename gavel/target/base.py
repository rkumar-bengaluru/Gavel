"""The Target protocol, result types and shared argument checks."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal, Protocol

ERROR_CODES = frozenset({"not_found", "permission_denied", "is_directory", "not_a_directory", "symlink_refused",
                         "no_space", "io_error", "cwd_missing", "cwd_outside_roots", "bad_arg",
                         "sandbox_denied"})

KEEP_BYTES = 16 * 1024  # head and tail each; the one source of this value
MAX_TIMEOUT_S = 1800
EDIT_MAX_BYTES = 10 * 1024 * 1024

_ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*\Z")  # the plan's ^[A-Z_][A-Z0-9_]*$


class TargetError(Exception):
    def __init__(self, code: str, detail: str):
        if code not in ERROR_CODES:
            raise ValueError(f"unknown target error code: {code!r}")
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class TargetGone(Exception):
    """The target itself is unreachable (container removed, connection lost); always a server exit."""


@dataclass(frozen=True)
class Captured:
    head: bytes
    tail: bytes  # empty when total <= 2 * KEEP_BYTES (then head is the whole stream)
    total: int

    @property
    def omitted(self) -> int:
        return self.total - len(self.head) - len(self.tail)


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: Captured
    stderr: Captured
    timed_out: bool
    duration_s: float


@dataclass(frozen=True)
class ReadResult:
    content: bytes
    size: int
    truncated: bool  # more than max_bytes were actually read; never derived from size


@dataclass(frozen=True)
class WriteResult:
    created: bool
    metadata_dropped: tuple[str, ...]


class Target(Protocol):
    kind: Literal["local", "docker", "ssh", "harbor"]
    identity: dict
    home: str
    scratch: str

    async def exec(self, argv: list[str], *, cwd: str, timeout_s: float, stdin: bytes | None = None,
                   env: dict[str, str] | None = None, keep_bytes: int = KEEP_BYTES) -> ExecResult:
        """keep_bytes is head and tail each; a stream of at most 2 * keep_bytes comes back whole in head."""
        ...

    async def read_bytes(self, path: str, *, max_bytes: int) -> ReadResult: ...

    async def write_bytes(self, path: str, data: bytes) -> WriteResult: ...


def check_timeout(timeout_s: float) -> int:
    """Whole seconds, rounded up; bad_arg for nan, inf, <= 0 or > MAX_TIMEOUT_S."""
    if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool) or not math.isfinite(timeout_s) \
            or not 0 < timeout_s <= MAX_TIMEOUT_S:
        raise TargetError("bad_arg", f"timeout_s must be a number in (0, {MAX_TIMEOUT_S}], got {timeout_s!r}")
    return math.ceil(timeout_s)


def check_env(env: dict | None) -> dict:
    env = dict(env or {})
    for name, value in env.items():
        if not isinstance(name, str) or not _ENV_NAME.match(name) or not isinstance(value, str):
            raise TargetError("bad_arg", f"bad environment variable: {name!r}")
    return env
