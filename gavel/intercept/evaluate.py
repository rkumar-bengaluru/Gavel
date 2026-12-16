"""One gate evaluation (design 4.4): run the interceptor under its timeout and fail closed.

Moved verbatim out of gates.py (M6 D2). It holds no ticket key and no Dispatcher and logs nothing: the caller
(GateChainMixin._evaluate) logs through self.append.
"""

from __future__ import annotations

import asyncio
import time
import traceback
from dataclasses import dataclass

from gavel.intercept.contract import SEVERITY, Deny, InterceptContext, Interceptor, Verdict


@dataclass(frozen=True, slots=True)
class Evaluation:
    verdict: Verdict | None
    latency_ms: int
    traceback: str | None
    host_error: bool


def _outer_cancelled() -> bool:
    """True if the current task is being cancelled from outside (not raised by the callee)."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


async def run_one(i: Interceptor, ctx: InterceptContext, timeout: float) -> Evaluation:
    start = time.perf_counter()
    tb: str | None = None
    host_error = False
    try:
        verdict = await asyncio.wait_for(i.evaluate(ctx), timeout)  # type: ignore[attr-defined]
    except TimeoutError as exc:
        if time.perf_counter() - start >= timeout - 0.01:
            verdict = Deny("host_error:timeout")
        else:  # the gate raised its own TimeoutError
            verdict = Deny(f"host_error:{type(exc).__name__}")
            tb = traceback.format_exc()
        host_error = True
    except asyncio.CancelledError:
        if _outer_cancelled():
            raise
        verdict = Deny("host_error:CancelledError")
        tb = traceback.format_exc()
        host_error = True
    except Exception as exc:  # noqa: BLE001 - fail closed
        verdict = Deny(f"host_error:{type(exc).__name__}")
        tb = traceback.format_exc()
        host_error = True
    elapsed = time.perf_counter() - start
    if not host_error:
        if verdict is not None and type(verdict) not in SEVERITY:
            verdict = Deny("host_error:invalid_verdict")
        elif elapsed >= timeout:  # overran: a late verdict is never honoured
            verdict = Deny("host_error:timeout")
    return Evaluation(verdict, int(elapsed * 1000), tb, host_error)
