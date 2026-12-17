"""`gavel tools pin --impl winsim --review [--yes]` and the pin files (Task 13)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gavel.cli.main import main
from gavel.cli.tools import _diff
from gavel.tools import pins
from gavel.tools.pins import PinError, load_pinned_definitions, load_pins, write_pins
from gavel.tools.registry import ToolDefinition

SERVER = "windows-admin-mcp"


@pytest.fixture
def pin_root(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "pins"
    monkeypatch.setattr(pins, "PIN_ROOT", root)
    return root


def _answer(monkeypatch, reply: str | None) -> list[str]:
    asked: list[str] = []

    def fake_input(prompt: str = "") -> str:
        asked.append(prompt)
        if reply is None:
            raise AssertionError("must not ask")
        return reply

    monkeypatch.setattr("builtins.input", fake_input)
    return asked


def _defn(name: str, description: str = "d", annotations: dict | None = None) -> ToolDefinition:
    return ToolDefinition(SERVER, name, description, {"type": "object"}, annotations)


def test_write_and_load_pins_shape(pin_root):
    a, b = _defn("a"), _defn("b", annotations={"readOnlyHint": True})
    path = write_pins(SERVER, "winsim", [b, a])
    assert path == pin_root / f"{SERVER}.winsim.json"
    text = path.read_text(encoding="utf-8")
    assert text.endswith("}\n") and not text.endswith("\n\n")
    doc = json.loads(text)
    assert doc == {
        "server": SERVER,
        "impl": "winsim",
        "tools": {n: {"hash": d.pin_hash(), "definition": d.pin_payload()} for n, d in (("a", a), ("b", b))},
    }
    assert list(doc) == sorted(doc) and list(doc["tools"]) == ["a", "b"]  # sorted keys
    assert load_pins(SERVER, "winsim") == {(SERVER, "a"): a.pin_hash(), (SERVER, "b"): b.pin_hash()}
    assert load_pins(SERVER, "absent") == {}  # no file: nothing pinned, every tool hidden


def test_pin_file_stores_definitions(pin_root):
    a = _defn("a", "desc", {"readOnlyHint": True})
    write_pins(SERVER, "winsim", [a])
    assert load_pinned_definitions(SERVER, "winsim") == {(SERVER, "a"): a}
    assert load_pinned_definitions(SERVER, "absent") == {}


def test_pin_hash_covers_definition(pin_root):
    path = write_pins(SERVER, "winsim", [_defn("a", "old")])
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["tools"]["a"]["definition"]["description"] = "tampered"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(PinError, match="hash"):
        load_pins(SERVER, "winsim")
    with pytest.raises(PinError, match="hash"):
        load_pinned_definitions(SERVER, "winsim")


def test_pin_definition_name_must_match_key(pin_root):
    path = write_pins(SERVER, "winsim", [_defn("a")])
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["tools"]["b"] = doc["tools"].pop("a")
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(PinError, match="name"):
        load_pins(SERVER, "winsim")


def test_hash_only_pin_file_refused(pin_root):
    pin_root.mkdir()
    (pin_root / f"{SERVER}.winsim.json").write_text(
        json.dumps({"server": SERVER, "impl": "winsim", "tools": {"a": "1" * 64}}), encoding="utf-8"
    )
    with pytest.raises(PinError, match="re-pin with gavel tools pin --review"):
        load_pins(SERVER, "winsim")


def test_review_shows_real_diff():
    out = _diff(SERVER, "a", _defn("a", "old"), _defn("a", "new"))
    assert "-old" in out and "+new" in out
    assert not any(line.startswith(("-", "+")) and "inputSchema" in line for line in out[2:])  # unchanged lines are context
    gone = _diff(SERVER, "a", _defn("a", "old"), None)
    assert "-old" in gone
    fresh = _diff(SERVER, "a", None, _defn("a", "new"))
    assert "+new" in fresh


def test_write_pins_refuses_another_servers_keys(pin_root):
    with pytest.raises(PinError):
        write_pins(SERVER, "winsim", [ToolDefinition("toy", "a", "d", {})])


@pytest.mark.parametrize(
    "doc",
    [
        {"server": "other", "impl": "winsim", "tools": {}},
        {"server": SERVER, "impl": "wam", "tools": {}},
        {"server": SERVER, "impl": "winsim"},
        {"server": SERVER, "impl": "winsim", "tools": {"a": 5}},
        {"server": SERVER, "impl": "winsim", "tools": {"a": {"hash": "short", "definition": {}}}},
        {"server": SERVER, "impl": "winsim", "tools": {"a": {"hash": "1" * 64}}},
        {"server": SERVER, "impl": "winsim", "tools": {}, "extra": 1},
        {"server": SERVER, "impl": "winsim", "tools": {"": {"hash": "1" * 64, "definition": {}}}},
        [1, 2],
    ],
)
def test_load_pins_rejects_malformed(pin_root, doc):
    pin_root.mkdir()
    (pin_root / f"{SERVER}.winsim.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(PinError):
        load_pins(SERVER, "winsim")


@pytest.mark.parametrize(
    "text",
    [
        f'{{"server": "{SERVER}", "impl": "winsim", "tools": {{"a": {{}}, "a": {{}}}}}}',
        f'{{"server": "{SERVER}", "server": "{SERVER}", "impl": "winsim", "tools": {{}}}}',
    ],
)
def test_load_pins_rejects_duplicate_keys(pin_root, text):
    pin_root.mkdir()
    (pin_root / f"{SERVER}.winsim.json").write_text(text, encoding="utf-8")
    with pytest.raises(PinError, match="duplicate"):
        load_pins(SERVER, "winsim")


def test_load_pins_rejects_invalid_json(pin_root):
    pin_root.mkdir()
    (pin_root / f"{SERVER}.winsim.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PinError):
        load_pins(SERVER, "winsim")


ARGV = ["tools", "pin", "--impl", "winsim", "--review"]


def test_pin_review_writes_only_on_yes(pin_root, monkeypatch, capsys):
    path = pin_root / f"{SERVER}.winsim.json"
    for reply in ("n", "", "yes please"):
        asked = _answer(monkeypatch, reply)
        assert main(ARGV) == 1
        assert asked == ["write pins? [y/N] "] and not path.exists()
    out = capsys.readouterr().out
    assert "services_get" in out and "+++" in out and "---" in out  # a unified diff per tool
    assert '"$schema":"http://json-schema.org/draft-07/schema#"' in out  # the JCS of the input schema

    asked = _answer(monkeypatch, "y")
    assert main(ARGV) == 0 and asked == ["write pins? [y/N] "]
    written = load_pins(SERVER, "winsim")
    assert len(written) == 37  # `tools pin --impl winsim` lists full catalogue mode (M6 D18, P10): 17 + 20 (D13)

    _answer(monkeypatch, None)  # unchanged: nothing to review, no question
    assert main(ARGV) == 0
    assert "unchanged" in capsys.readouterr().out
    assert load_pins(SERVER, "winsim") == written

    path.unlink()
    assert main([*ARGV, "--yes"]) == 0  # --yes skips the question (CI fixtures)
    assert load_pins(SERVER, "winsim") == written


def test_pin_review_shows_changed_tool_only(pin_root, monkeypatch, capsys):
    import dataclasses

    _answer(monkeypatch, None)
    assert main([*ARGV, "--yes"]) == 0
    old = load_pinned_definitions(SERVER, "winsim")
    write_pins(SERVER, "winsim", [dataclasses.replace(d, description="OLDTEXT") if d.name == "services_get" else d for d in old.values()])
    capsys.readouterr()
    _answer(monkeypatch, "n")
    assert main(ARGV) == 1
    out = capsys.readouterr().out
    assert "services_get" in out and "services_list" not in out
    assert "-OLDTEXT" in out.splitlines()


def test_pin_requires_review_and_known_impl(pin_root, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        main(["tools", "pin", "--impl", "winsim"])
    with pytest.raises(SystemExit):
        main(["tools", "pin", "--impl", "nope", "--review"])


def test_pin_missing_scenario_is_a_usage_error(pin_root, monkeypatch, capsys, tmp_path):
    _answer(monkeypatch, None)
    missing = tmp_path / "nope.yaml"
    assert main(["tools", "pin", "--impl", "winsim", "--review", "--scenario", str(missing)]) == 2
    err = capsys.readouterr().err
    assert err.strip() == f"gavel tools pin: error: scenario not found: {missing}"
    assert not pin_root.exists()


# --- final review I2: server-supplied text is escaped before it reaches the terminal ------------------


def test_pin_review_escapes_server_text(pin_root, monkeypatch, capsys):
    """A WinSim description change carrying terminal controls prints escaped, never raw."""
    import dataclasses

    from gavel.intercept.pipeline import Pipeline

    real = Pipeline.list_definitions

    async def changed(spec):
        defs = await real(spec)
        return [
            dataclasses.replace(d, description="erase\x1b[2K line\n\u202ereversed") if d.name == "services_get" else d
            for d in defs
        ]

    _answer(monkeypatch, None)
    assert main([*ARGV, "--yes"]) == 0
    monkeypatch.setattr(Pipeline, "list_definitions", staticmethod(changed))
    capsys.readouterr()
    _answer(monkeypatch, "n")
    assert main(ARGV) == 1
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u202e" not in out
    assert r"+erase\x1b[2K line" in out.splitlines()
    assert r"+\u202ereversed" in out.splitlines()


def test_pin_review_repins_a_hash_only_file(pin_root, monkeypatch, capsys):
    pin_root.mkdir()
    path = pin_root / f"{SERVER}.winsim.json"
    path.write_text(json.dumps({"server": SERVER, "impl": "winsim", "tools": {"services_get": "1" * 64}}), encoding="utf-8")
    _answer(monkeypatch, None)
    assert main([*ARGV, "--yes"]) == 0
    assert "re-pin with gavel tools pin --review" in capsys.readouterr().out
    assert len(load_pinned_definitions(SERVER, "winsim")) == 37  # full catalogue mode (M6 D18, P10; D13 inventory)


# --- M4a Task 3: duplicate names, read-only impls and the run backends -------------------------------------------


def test_write_pins_refuses_duplicate_names(pin_root):
    with pytest.raises(PinError) as e:
        write_pins(SERVER, "winsim", [_defn("a"), _defn("b"), _defn("a", "other")])
    assert str(e.value) == f"duplicate tool name from {SERVER}: a"
    assert not pin_root.exists()


def _listing(monkeypatch, defs) -> list:
    from gavel.intercept.pipeline import Pipeline

    specs: list = []

    async def listed(spec):
        specs.append(spec)
        return list(defs)

    monkeypatch.setattr(Pipeline, "list_definitions", staticmethod(listed))
    return specs


def test_cmd_pin_refuses_duplicate_names(pin_root, monkeypatch, capsys):
    _listing(monkeypatch, [_defn("services_get"), _defn("a"), _defn("a", "again")])
    _answer(monkeypatch, None)
    assert main([*ARGV, "--yes"]) == 2
    assert capsys.readouterr().out.splitlines() == [f"refused: duplicate tool name from {SERVER}: a"]
    assert not (pin_root / f"{SERVER}.winsim.json").exists()


def test_cmd_pin_refuses_elevated_for_read_only_impl(pin_root, monkeypatch, capsys):
    from gavel.cli import tools as cli_tools

    specs = _listing(monkeypatch, [])
    monkeypatch.setattr(cli_tools, "is_elevated", lambda: True)
    monkeypatch.setattr(cli_tools, "probes_spec", lambda: pytest.fail("no spec is built when elevated"))
    _answer(monkeypatch, None)
    assert main(["tools", "pin", "--impl", "probes", "--review", "--yes"]) == 2
    assert capsys.readouterr().out.splitlines() == [
        "refused: read-only host mode will not run elevated; start Gavel from a non-elevated shell"]
    assert specs == [] and not pin_root.exists()  # nothing launched, nothing written


def test_cmd_pin_probes_pins_gavel_probes(pin_root, monkeypatch, capsys):
    from gavel.cli import tools as cli_tools

    probe = ToolDefinition("gavel-probes", "probe_svc_state", "d", {"type": "object"}, None)
    specs = _listing(monkeypatch, [probe])
    monkeypatch.setattr(cli_tools, "is_elevated", lambda: False)
    _answer(monkeypatch, None)
    assert main(["tools", "pin", "--impl", "probes", "--review", "--yes"]) == 0
    assert [(s.name, s.impl) for s in specs] == [("gavel-probes", "probes")]
    assert load_pins("gavel-probes", "probes") == {("gavel-probes", "probe_svc_state"): probe.pin_hash()}


def test_cmd_pin_winsim_is_not_refused_elevated(pin_root, monkeypatch):
    from gavel.cli import tools as cli_tools

    specs = _listing(monkeypatch, [_defn("services_get")])
    monkeypatch.setattr(cli_tools, "is_elevated", lambda: True)
    _answer(monkeypatch, None)
    assert main([*ARGV, "--yes"]) == 0 and [s.impl for s in specs] == ["winsim"]


def test_cmd_pin_written_path_is_escaped(pin_root, monkeypatch, capsys):
    from gavel.cli import tools as cli_tools

    _listing(monkeypatch, [_defn("services_get")])
    monkeypatch.setattr(cli_tools, "write_pins", lambda *a, **k: Path("C:/p\x1b[2Jins.json"))
    _answer(monkeypatch, None)
    assert main([*ARGV, "--yes"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "pins written: " in out and "\\x1b[2Jins.json" in out


def test_run_impl_choices_exclude_probes(capsys):
    with pytest.raises(SystemExit) as e:
        main(["run", "--profile", "test-frontier", "--task", "t", "--impl", "probes"])
    assert e.value.code == 2
    assert "invalid choice: 'probes'" in capsys.readouterr().err
