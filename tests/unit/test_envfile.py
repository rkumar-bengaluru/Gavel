from __future__ import annotations

import os

from scenario.envfile import load_env_file


def test_setdefault_only_and_silent(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GAVEL_T_NEW", raising=False)
    monkeypatch.setenv("GAVEL_T_KEEP", "shell")
    f = tmp_path / ".env"
    f.write_text("# c\nGAVEL_T_NEW='v1'\nexport GAVEL_T_X=\"v2\"\nGAVEL_T_KEEP=file\nnoequals\n", encoding="utf-8")
    try:
        assert load_env_file(f) is None
        assert os.environ["GAVEL_T_NEW"] == "v1" and os.environ["GAVEL_T_X"] == "v2"
        assert os.environ["GAVEL_T_KEEP"] == "shell"
        out = capsys.readouterr()
        assert out.out == "" and out.err == ""
    finally:
        os.environ.pop("GAVEL_T_NEW", None)
        os.environ.pop("GAVEL_T_X", None)


def test_missing_file_is_noop(tmp_path):
    load_env_file(tmp_path / "nope.env")
