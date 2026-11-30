import os
import time

from nokhada_records.verify import verify
from nokhada_records.writer import save


def test_verify_reports_problems_and_orphans(store, record):
    saved = save(record, store, tz="UTC")
    assert verify(store.root).ok
    (saved.path / "figures" / "t1_q0.png").write_bytes(b"corrupt")
    (saved.path / "raw" / "dataset.npz").unlink()
    orphan = store.root / "qpu_test" / "20260301" / "20260301-000000-000-abcdef-orphan"
    orphan.mkdir(parents=True)
    report = verify(store.root)
    msgs = sorted(p.message for p in report.problems)
    assert msgs == ["hash mismatch figures/t1_q0.png", "missing file raw/dataset.npz"]
    assert report.orphans == ["qpu_test/20260301/20260301-000000-000-abcdef-orphan"]
    assert not report.ok and report.checked == 1
    assert verify(store.root, hashes=False).problems[0].message == "missing file raw/dataset.npz"


def test_gc_removes_only_old_unlocked_orphans(store, record):
    save(record, store, tz="UTC")
    fresh = store.root / "qpu_test" / "20260301" / "20260301-000000-000-aaaaaa-fresh"
    old = store.root / "qpu_test" / "20260301" / "20260301-000000-000-bbbbbb-old"
    fresh.mkdir(parents=True)
    old.mkdir(parents=True)
    stamp = time.time() - 7200
    os.utime(old, (stamp, stamp))
    report = verify(store.root, gc=True)
    assert report.removed == ["qpu_test/20260301/20260301-000000-000-bbbbbb-old"]
    assert not old.exists() and fresh.exists()
