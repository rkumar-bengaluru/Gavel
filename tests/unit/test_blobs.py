import hashlib

import pytest

from gavel.core.blobs import BlobCorrupt, BlobStore
from gavel.core.canon import canonical


def test_put_get_roundtrip(tmp_path):
    store = BlobStore(tmp_path)
    data = b"hello blob"
    h = store.put(data)
    assert h == hashlib.sha256(data).hexdigest()
    assert store.get(h) == data


def test_put_is_idempotent(tmp_path):
    store = BlobStore(tmp_path)
    h1 = store.put(b"same bytes")
    h2 = store.put(b"same bytes")
    assert h1 == h2
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files == [store.path(h1)]


def test_get_detects_corruption(tmp_path):
    store = BlobStore(tmp_path)
    h = store.put(b"original")
    store.path(h).write_bytes(b"tampered")
    with pytest.raises(BlobCorrupt):
        store.get(h)


def test_layout(tmp_path):
    store = BlobStore(tmp_path)
    h = store.put(b"layout")
    p = store.path(h)
    assert p.as_posix().endswith(f"sha256/{h[:2]}/{h}")
    assert p == tmp_path / "sha256" / h[:2] / h


def test_put_json_get_json_roundtrip(tmp_path):
    store = BlobStore(tmp_path)
    obj = {"b": 1, "a": ["é", 2.5]}
    h = store.put_json(obj)
    assert h == hashlib.sha256(canonical(obj)).hexdigest()
    assert store.get(h) == canonical(obj)
    assert store.get_json(h) == obj


def test_get_missing_raises_file_not_found(tmp_path):
    store = BlobStore(tmp_path)
    with pytest.raises(FileNotFoundError):
        store.get("0" * 64)


def test_put_writes_no_temp_files_left_behind(tmp_path):
    store = BlobStore(tmp_path)
    h = store.put(b"clean")
    siblings = list(store.path(h).parent.iterdir())
    assert siblings == [store.path(h)]
