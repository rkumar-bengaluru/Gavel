import dataclasses

import pytest

from gavel.target.base import (
    ERROR_CODES,
    Captured,
    ReadResult,
    TargetError,
    check_env,
    check_timeout,
)


def test_error_codes_are_fixed():
    assert ERROR_CODES == {"not_found", "permission_denied", "is_directory", "not_a_directory", "symlink_refused",
                           "no_space", "io_error", "cwd_missing", "cwd_outside_roots", "bad_arg"}


def test_target_error_rejects_unknown_code():
    with pytest.raises(ValueError):
        TargetError("nope", "x")


def test_results_are_frozen():
    with pytest.raises(dataclasses.FrozenInstanceError):
        ReadResult(b"", 0, False).size = 1


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, 0, 1801])
def test_check_timeout_refuses(bad):
    with pytest.raises(TargetError) as e:
        check_timeout(bad)
    assert e.value.code == "bad_arg"


def test_check_timeout_rounds_up():
    assert (check_timeout(0.2), check_timeout(120), check_timeout(1800)) == (1, 120, 1800)


def test_check_env_refuses_bad_names():
    with pytest.raises(TargetError):
        check_env({"a-b": "x"})
    assert check_env({"LANG": "C"}) == {"LANG": "C"}


def test_captured_omitted():
    assert Captured(b"a" * 10, b"b" * 10, 100).omitted == 80
