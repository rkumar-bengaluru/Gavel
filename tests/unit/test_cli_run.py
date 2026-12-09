from __future__ import annotations

import json

from conftest import FakeAdapter, make_response

from gavel.cli.main import main
from gavel.core.events import read_events, verify_log
from gavel.models.base import ToolCallReq
from gavel.models.ollama_native import OllamaNative
from gavel.models.profiles import load_profile


class RecordingAdapter:
    """Wraps a real OllamaNative: real build_payload, scripted complete."""

    def __init__(self, profile, script):
        self.profile = profile
        self._real = OllamaNative(profile)
        self.script = list(script)
        self.payloads = []

    def build_payload(self, req):
        return self._real.build_payload(req)

    async def complete(self, req):
        self.payloads.append(self.build_payload(req))
        return self.script.pop(0)


def test_prompt_show_matches_sent(tmp_path, monkeypatch, capsys):
    adapter = RecordingAdapter(load_profile("qwen3-8b"), [make_response("done")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", str(tmp_path), "X"]) == 0
    capsys.readouterr()
    assert main(["prompt", "show", "--profile", "qwen3-8b", "--task", "X"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown == adapter.payloads[0]


def test_run_completed_and_replay_cli(tmp_path, monkeypatch, capsys):
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(load_profile("qwen3-8b"), [make_response(tool_calls=[call]), make_response("two")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", str(tmp_path), "count"]) == 0
    out = capsys.readouterr().out
    assert out.rstrip().endswith("two")
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert str(run_dir) in out
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal (")


def test_interrupt(tmp_path, monkeypatch):
    adapter = FakeAdapter(
        load_profile("qwen3-8b"),
        [
            make_response(
                tool_calls=[
                    ToolCallReq(id="c1", name="word_count", args={"text": "a"}, raw_args=None, parse_error=None)
                ]
            ),
            KeyboardInterrupt(),
        ],
    )
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", str(tmp_path), "task"]) == 130
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    assert events[-1].kind == "run.finished"
    assert events[-1].payload["status"] == "interrupted"
    assert verify_log(run_dir / "events.jsonl").status == "intact"
