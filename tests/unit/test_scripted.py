import pytest

from gavel.models.profiles import load_profile
from gavel.models.scripted import ScriptedAdapter, reply


async def test_the_default_script_probes_then_finishes_and_then_refuses():
    a = ScriptedAdapter(load_profile("test-frontier"))
    first, second = await a.complete(None), await a.complete(None)
    assert first.tool_calls[0].name == "shell" and second.stop_reason == "end_turn" and not second.tool_calls
    with pytest.raises(RuntimeError, match="used up"):
        await a.complete(None)


async def test_a_given_script_is_replied_in_order():
    a = ScriptedAdapter(load_profile("test-frontier"), [reply(text="one"), reply(text="two")])
    assert [(await a.complete(None)).text for _ in range(2)] == ["one", "two"]
