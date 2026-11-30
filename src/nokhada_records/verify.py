"""Check a records root: manifests parse, listed files exist (and hash), orphans are reported."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from nokhada_records.model import MANIFEST_NAME, Manifest
from nokhada_records.store.local import LOCK_NAME, LocalStore

ORPHAN_MIN_AGE_S = 3600.0


@dataclass
class Problem:
    record: str
    message: str


@dataclass
class VerifyReport:
    checked: int = 0
    problems: list[Problem] = field(default_factory=list)
    orphans: list[str] = field(default_factory=list)       # directories without a manifest
    removed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems and not self.orphans

    def lines(self) -> list[str]:
        out = [f"{self.checked} record(s) checked, {len(self.problems)} problem(s), {len(self.orphans)} orphan dir(s)"]
        out += [f"  {p.record}: {p.message}" for p in self.problems]
        out += [f"  orphan: {o}" for o in self.orphans]
        out += [f"  removed: {r}" for r in self.removed]
        return out


def verify(root: "str | Path", *, qpu: Optional[str] = None, hashes: bool = True, gc: bool = False) -> VerifyReport:
    store = LocalStore(root, create=False)
    report = VerifyReport()
    for key in store.records(qpu):
        report.checked += 1
        try:
            manifest = Manifest.from_json(store.read_bytes(f"{key}/{MANIFEST_NAME}").decode("utf-8"))
        except Exception as exc:
            report.problems.append(Problem(key, f"manifest unreadable: {exc}"))
            continue
        if not key.endswith(manifest.id) and f"/{manifest.id}-" not in key:
            report.problems.append(Problem(key, f"folder does not match manifest id {manifest.id}"))
        for f in manifest.files:
            fkey = f"{key}/{f.path}"
            if not store.exists(fkey):
                report.problems.append(Problem(key, f"missing file {f.path}"))
                continue
            if hashes and f.sha256:
                h = hashlib.sha256()
                with store.open_read(fkey) as fp:
                    for chunk in iter(lambda: fp.read(1 << 20), b""):
                        h.update(chunk)
                if h.hexdigest() != f.sha256:
                    report.problems.append(Problem(key, f"hash mismatch {f.path}"))
            for alt in f.alt.values():
                if not store.exists(f"{key}/{alt}"):
                    report.problems.append(Problem(key, f"missing alternate {alt}"))
    _scan_orphans(store, report, qpu, gc)
    return report


def _scan_orphans(store: LocalStore, report: VerifyReport, qpu: Optional[str], gc: bool) -> None:
    root = store.root
    if not root.exists():
        return
    qpus = [root / qpu] if qpu else [d for d in root.iterdir() if d.is_dir()]
    now = time.time()
    for qdir in qpus:
        if not qdir.is_dir():
            continue
        for day in (d for d in qdir.iterdir() if d.is_dir()):
            for rec in (d for d in day.iterdir() if d.is_dir()):
                if (rec / MANIFEST_NAME).is_file():
                    continue
                rel = f"{qdir.name}/{day.name}/{rec.name}"
                report.orphans.append(rel)
                locked = (rec / LOCK_NAME).exists() and now - (rec / LOCK_NAME).stat().st_mtime < ORPHAN_MIN_AGE_S
                if gc and not locked and now - rec.stat().st_mtime > ORPHAN_MIN_AGE_S:
                    store.remove_record(rel)
                    report.removed.append(rel)
