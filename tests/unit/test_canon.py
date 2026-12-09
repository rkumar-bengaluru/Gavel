import pytest

from gavel.core.canon import canonical, sha256_bytes, sha256_hex
from gavel.core.ulid import new_ulid


def test_key_order_and_number_form():
    assert canonical({"b": 1, "a": [1.0, "é"]}) == '{"a":[1,"é"],"b":1}'.encode()


def test_large_float():
    assert canonical(1e21) == b"1e+21"


def test_rejects_nan():
    with pytest.raises(ValueError):
        canonical(float("nan"))


def test_hash_is_order_independent():
    assert sha256_hex({"x": 1, "y": 2}) == sha256_hex({"y": 2, "x": 1})


def test_sha256_bytes_matches_hashlib_and_is_lowercase_hex():
    import hashlib

    digest = sha256_bytes(b"abc")
    assert digest == hashlib.sha256(b"abc").hexdigest()
    assert digest == digest.lower() and len(digest) == 64


def test_sha256_hex_is_hash_of_canonical_bytes():
    assert sha256_hex({"a": 1}) == sha256_bytes(canonical({"a": 1}))


def test_ulid_shape_and_monotonic():
    a, b = new_ulid(), new_ulid()
    assert len(a) == 26 and a < b and set(a) <= set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")


def test_ulid_monotonic_within_same_millisecond(monkeypatch):
    import gavel.core.ulid as ulid_mod

    monkeypatch.setattr(ulid_mod.time, "time_ns", lambda: 1_700_000_000_000_000_000)
    ids = [new_ulid() for _ in range(1000)]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
