import os

os.environ["PYTHONUTF8"] = "1"


def wait_until(pred, timeout: float, interval: float = 0.05) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(interval)
    raise TimeoutError("condition not met in time")


def line_count(path) -> int:
    try:
        return open(path, "rb").read().count(b"\n")
    except OSError:
        return 0


def make_response(text="", tool_calls=(), stop_reason=None, model="fake-model"):
    from gavel.models.base import ModelResponse, Usage

    return ModelResponse(
        text=text,
        tool_calls=tuple(tool_calls),
        usage=Usage(input=10, output=5),
        latency_ms=1,
        provider_request_id=None,
        stop_reason=stop_reason or ("tool_use" if tool_calls else "end_turn"),
        model=model,
        provider_blocks=None,
        raw={},
    )


class FakeAdapter:
    """Scripted ModelAdapter: items are ModelResponse (returned) or BaseException (raised)."""

    def __init__(self, profile, script):
        self.profile = profile
        self.script = list(script)
        self.requests = []

    def build_payload(self, req) -> dict:
        return {"fake": True, "request": req.model_dump(mode="json")}

    async def complete(self, req):
        self.requests.append(req)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class ScriptedApprovalPort:
    """ApprovalPort that replays scripted decisions and records the cards it received."""

    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.cards = []

    async def request(self, card):
        self.cards.append(card)
        return self.decisions.pop(0)


class RecordingTransport:
    """ToolTransport that records every call it receives; it serves any tool name."""

    def __init__(self):
        self.calls = []

    async def call(self, server, name, args):
        self.calls.append((server, name, args))
        return {"ok": name, "n": len(self.calls)}
