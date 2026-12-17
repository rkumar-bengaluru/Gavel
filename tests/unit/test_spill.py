"""Spill to handle under render policy v3 (M4a C10, §8.1, §8.4): a line- and character-bounded preview plus a handle."""

from __future__ import annotations

import json

import pytest

from gavel.core.events import EventLog
from gavel.core.render import render
from gavel.core.views import MOJIBAKE_LINE, ResultView
from gavel.models.profiles import ModelProfile, load_profile, profile_hash
from gavel.tools.host_mode import ARTIFACT_TOOLS

PROFILE = load_profile("test-frontier")
SHIPPED = ("claude-opus", "openai-compat-local", "qwen3-4b", "qwen3-8b")
HASHES_AT_0FD065C = {
    "claude-opus": "8c7dc54d14447ce9176d298e7b1b0af3fd7f1fe595f5709d5684f16ab285fe20",
    "openai-compat-local": "b1273d2137051eeae5bcb07e56be27279073a0765f240c8639a6dac35aaa30aa",
    "qwen3-4b": "17679db72813da78189a95451788ee8fb16279ba19c3c5a2c309f6a391560564",
    "qwen3-8b": "5381086c85c7456c9ded5ac820f45a7b0f8e9e7d4aaec13430ebf76d83d123e7",
}


def spill_line(lines: int, chars: int, shown: int, handle: str, *, cut: bool = False) -> str:
    """The C10 spill line; when the last shown line was cut, it says so and names the offset that line starts at."""
    note = f" (line {shown} is cut; read it whole from offset {shown - 1})" if cut else ""
    return (f"[Gavel: output is {lines} lines ({chars} characters); the first {shown} are shown above{note}. Handle: "
            f"{handle}. Read more with read_artifact(handle, offset, limit) or search it with "
            "grep_artifact(handle, text).]")


def _log(tmp_path, results, *, step_ids=None, actor="server:s"):
    """input.received, then per result (name, text[, call_id]) one model.response and its tool.result."""
    log = EventLog.create(tmp_path)
    log.append("input.received", {"text": "t"}, actor="harness", on_behalf_of="user")
    blob = log.blobs.put_json({"provider_blocks": None})
    for i, r in enumerate(results):
        name, text = r[0], r[1]
        call_id = r[2] if len(r) > 2 else "call_0"
        step = (step_ids or [f"step-{n + 1}" for n in range(len(results))])[i]
        log.append("model.response", {
            "provider": "ollama", "model": "m", "stop_reason": "tool_use",
            "usage": {"input": 1, "output": 1, "cached_input": 0}, "latency_ms": 1, "text": "",
            "tool_calls": [{"id": call_id, "name": name, "args": {}, "raw_args": None, "parse_error": None}],
        }, actor="model:m", on_behalf_of="user", blobs={"response": blob}, step_id=step)
        log.append("tool.result", {"call_id": call_id, "name": name, "text": text, "is_error": False,
                                   "origin": "dispatched", "purpose": "model_call"},
                   actor=actor, on_behalf_of="user", step_id=step)
    return log


def _tool_messages(log, views=None, profile=PROFILE):
    return [m.text for m in render(log.events, profile, [], log.blobs, views=views).request.messages
            if m.role == "tool"]


def test_long_result_spilled_with_exact_line(tmp_path):
    lines = [f"line {i:03d} " + "x" * 40 for i in range(300)]
    text = "\n".join(lines)
    chars = len(text)
    assert chars > 8000
    [msg] = _tool_messages(_log(tmp_path, [("word_count", text)]))
    assert msg.splitlines()[:20] == lines[:20]
    assert len(msg.splitlines()) == 21
    assert msg.splitlines()[-1] == ("[Gavel: output is 300 lines (" f"{chars}" " characters); the first 20 are shown "
        "above. Handle: art:step-1:call_0. Read more with read_artifact(handle, offset, limit) or search it with "
        "grep_artifact(handle, text).]")


def test_short_result_not_spilled(tmp_path):
    text = "x" * 8000  # ceil(8000 / 4) = 2000 tokens: not above spill_tokens
    assert _tool_messages(_log(tmp_path, [("word_count", text)])) == [text]
    [msg] = _tool_messages(_log(tmp_path / "b", [("word_count", text + "y")]))
    assert msg.endswith("Handle: art:step-1:call_0. Read more with read_artifact(handle, offset, limit) or search "
                        "it with grep_artifact(handle, text).]")


def test_viewed_result_spills_by_lines(tmp_path):
    raw = json.dumps([{"Name": f"svc{i:03d}", "Status": 4, "DisplayName": "A service"} for i in range(300)])
    views = {"services_list": ResultView({"Status": {4: "Running"}}, as_list=True)}
    [msg] = _tool_messages(_log(tmp_path, [("services_list", raw)]), views)
    viewed = json.dumps(json.loads(raw.replace('"Status": 4', '"Status": "Running"')), ensure_ascii=False, indent=2)
    out = msg.splitlines()
    assert out[:20] == viewed.splitlines()[:20]
    assert out[1] == "  {" and out[2].startswith('    "Name"')  # the view's indented layout
    assert out[-1] == spill_line(len(viewed.splitlines()), len(viewed), 20, "art:step-1:call_0")
    assert len(out) == 21


def test_single_line_result_spill_is_char_bounded(tmp_path):
    text = "é" * 40_000
    [msg] = _tool_messages(_log(tmp_path, [("word_count", text)]))
    preview, last = msg.rsplit("\n", 1)
    assert len(preview) <= 8000 and preview.endswith("…") and preview[:-1] == "é" * (len(preview) - 1)
    assert last == spill_line(1, 40_000, 1, "art:step-1:call_0", cut=True)


def test_preview_char_budget_counts_every_line(tmp_path):
    lines = ["y" * 1000] * 30
    [msg] = _tool_messages(_log(tmp_path, [("word_count", "\n".join(lines))]))
    preview, last = msg.rsplit("\n", 1)
    assert len(preview) <= 8000 and preview.endswith("…")
    shown = preview.split("\n")
    assert shown[:-1] == lines[:len(shown) - 1] and len(shown) == 8
    assert last == spill_line(30, 30 * 1000 + 29, 8, "art:step-1:call_0", cut=True)


def test_artifact_tool_results_never_spilled(tmp_path):
    text = "\n".join("z" * 70 for _ in range(200))
    assert ARTIFACT_TOOLS == {"read_artifact", "grep_artifact"}
    for name in sorted(ARTIFACT_TOOLS):
        assert _tool_messages(_log(tmp_path / name, [(name, text)], actor="server:gavel")) == [text]
        # Only server gavel's answer is exempt: a same-named tool of another server spills like any other.
        [other] = _tool_messages(_log(tmp_path / f"{name}-other", [(name, text)]))
        assert other.splitlines()[-1].startswith("[Gavel: output is 200 lines")


def test_spill_thresholds_come_from_the_profile(tmp_path):
    profile = PROFILE.model_copy(update={"spill_tokens": 10, "preview_lines": 2})
    text = "\n".join(f"row {i}" for i in range(20))
    [msg] = _tool_messages(_log(tmp_path, [("word_count", text)]), profile=profile)
    assert msg.splitlines() == ["row 0", "row 1", spill_line(20, len(text), 2, "art:step-1:call_0")]


def test_mojibake_line_follows_the_spill_line(tmp_path):
    text = "SpÃ¶oler\n" + "\n".join("w" * 60 for _ in range(300))
    [msg] = _tool_messages(_log(tmp_path, [("word_count", text)]))
    out = msg.splitlines()
    assert out[-1] == MOJIBAKE_LINE and out[-2].startswith("[Gavel: output is 301 lines")


def test_handles_distinguish_steps_with_same_call_id(tmp_path):
    big = "\n".join("q" * 60 for _ in range(300))
    msgs = _tool_messages(_log(tmp_path, [("word_count", big, "call_0"), ("word_count", big, "call_0")]))
    assert [m.splitlines()[-1].split("Handle: ")[1].split(".")[0] for m in msgs] == [
        "art:step-1:call_0", "art:step-2:call_0"]


def test_profile_hashes_unchanged():
    assert {n: profile_hash(load_profile(n)) for n in SHIPPED} == HASHES_AT_0FD065C


def test_profile_spill_fields_optional_and_hashed_when_set():
    p = load_profile("test-frontier")
    assert p.spill_tokens is None and p.preview_lines is None
    set_ = p.model_copy(update={"spill_tokens": 1800})
    assert profile_hash(set_) != profile_hash(p)
    with pytest.raises(ValueError):
        ModelProfile(**{**p.model_dump(), "spill_tokens": 0})
    with pytest.raises(ValueError):
        ModelProfile(**{**p.model_dump(), "preview_lines": 0})


def test_spill_and_read_artifact_split_lines_the_same_way(tmp_path):
    from gavel.tools.artifacts import artifact_tools

    text = "\r\n".join("r" * 60 for _ in range(200)) + "\n\x0bmid\x0cline\n"  # CRLF, a trailing newline, \v and \f
    log = _log(tmp_path, [("word_count", text)])
    [msg] = _tool_messages(log)
    n = len(text.split("\n"))
    assert msg.splitlines()[-1].startswith(f"[Gavel: output is {n} lines")
    read = artifact_tools(lambda: log.events, {})["read_artifact"]
    assert read({"handle": "art:step-1:call_0", "offset": n - 2}).text == (
        f"lines {n - 1}-{n} of {n}:\n\x0bmid\x0cline\n")


def test_cut_spill_names_the_offset_that_gives_the_cut_line_whole(tmp_path):
    from gavel.tools.artifacts import artifact_tools

    lines = [f"{i:02d}" + "y" * 998 for i in range(30)]
    log = _log(tmp_path, [("word_count", "\n".join(lines))])
    [msg] = _tool_messages(log)
    *preview, last = msg.split("\n")
    assert preview[-1].endswith("…") and f"read it whole from offset {len(preview) - 1})" in last
    read = artifact_tools(lambda: log.events, {})["read_artifact"]
    got = read({"handle": "art:step-1:call_0", "offset": len(preview) - 1, "limit": 1}).text
    assert got.split("\n")[1] == lines[len(preview) - 1]


def test_uncut_spill_line_is_unchanged(tmp_path):
    lines = [f"row {i}" for i in range(20)]
    text = "\n".join(lines) + "\n" + "z" * 9000
    [msg] = _tool_messages(_log(tmp_path, [("word_count", text)]))
    assert msg.split("\n")[-1] == spill_line(21, len(text), 20, "art:step-1:call_0")
