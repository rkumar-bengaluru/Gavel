"""The Task 13 loop test bodies now live in tests/pipeline/test_loop_via_pipeline.py, where they run
over both port implementations (DirectModelCaller/DirectToolRunner and the Pipeline)."""

from __future__ import annotations

from gavel.tools import toy


def test_word_count():
    assert toy.word_count({"text": "a  b c"}) == {"words": 3}
    assert toy.WORD_COUNT.name == "word_count"
    assert toy.WORD_COUNT.input_schema["required"] == ["text"]
