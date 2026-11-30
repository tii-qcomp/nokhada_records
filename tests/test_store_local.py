import gzip
import os
import time

import pytest

from nokhada_records.store.local import RecordLocked, StoreError


def test_keys_are_confined(store):
    with pytest.raises(StoreError):
        store.path("../x")
    with pytest.raises(StoreError):
        store.path("a/../../x")
    with pytest.raises(StoreError):
        store.path("/abs/x")
    assert store.path("q/20260301/x").name == "x"


def test_write_variants_and_gzip(store, tmp_path):
    assert store.write_from("a/b.bin", b"\x00\x01") == 2
    assert store.read_bytes("a/b.bin") == b"\x00\x01"
    store.write_from("a/t.txt", "hello")                       # text content
    assert store.read_bytes("a/t.txt") == b"hello"
    src = tmp_path / "src.json"
    src.write_text('{"k": 1}')
    store.write_from("a/c.json", src)                         # a path
    assert store.read_bytes("a/c.json") == b'{"k": 1}'
    store.write_from("a/c.json.gz", src, gzip=True)
    assert gzip.decompress(store.read_bytes("a/c.json.gz")) == b'{"k": 1}'
    assert sorted(store.list("a")) == ["a/b.bin", "a/c.json", "a/c.json.gz", "a/t.txt"]
    assert not list(store.path("a").glob("*.tmp"))


def test_commit_is_the_last_step_and_locate_finds_it(store):
    prefix = "qpu1/20260301/20260301-101530-123-abcdef-t1"
    with store.lock(prefix):
        store.write_from(prefix + "/raw/x.npz", b"x")
        assert store.locate("qpu1", "20260301-101530-123-abcdef") is None      # no manifest yet
        store.commit(prefix, '{"id": "20260301-101530-123-abcdef"}')
    assert store.exists(prefix + "/manifest.json")
    assert store.locate("qpu1", "20260301-101530-123-abcdef") == prefix
    assert not store.exists(prefix + "/.lock")
    assert list(store.records("qpu1")) == [prefix]
    assert store.locate("qpu1", "nope") is None and store.locate("other", "x") is None


def test_lock_is_exclusive_and_stale_locks_break(store):
    prefix = "qpu1/20260301/rec"
    with store.lock(prefix), pytest.raises(RecordLocked), store.lock(prefix):
        pass
    lock = store.path(prefix) / ".lock"
    lock.write_text("stale")
    old = time.time() - 3600
    os.utime(lock, (old, old))
    with store.lock(prefix):                                   # stale lock was broken
        assert lock.exists()
    assert not lock.exists()


def test_remove_prefix_keeps_lock(store):
    prefix = "qpu1/20260301/rec"
    store.write_from(prefix + "/a/b.txt", b"1")
    store.write_from(prefix + "/c.txt", b"2")
    (store.path(prefix) / ".lock").write_text("x")
    store.remove_prefix(prefix)
    assert sorted(p.name for p in store.path(prefix).iterdir()) == [".lock"]
    store.remove_record(prefix)
    assert not store.path(prefix).exists()
