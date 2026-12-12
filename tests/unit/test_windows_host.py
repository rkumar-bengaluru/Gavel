"""gavel.windows.host.is_elevated (M4a C3): unknown counts as elevated."""

from __future__ import annotations

from gavel.windows import host


def _raise():
    raise OSError("shell32 unavailable")


def test_is_elevated_fails_closed(monkeypatch):
    monkeypatch.setattr(host, "_is_user_an_admin", _raise)
    assert host.is_elevated() is True


def test_is_elevated_reads_the_call(monkeypatch):
    monkeypatch.setattr(host, "_is_user_an_admin", lambda: 0)
    assert host.is_elevated() is False
    monkeypatch.setattr(host, "_is_user_an_admin", lambda: 1)
    assert host.is_elevated() is True
