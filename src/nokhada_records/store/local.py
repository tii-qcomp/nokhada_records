"""
A records root on a local disk or a NAS share (UNC path or mounted directory).

Write rules that keep a shared, non-transactional file system honest:

* a record is **complete only when** ``manifest.json`` exists; the manifest is
  written last through a temporary file and ``os.replace`` (atomic on NTFS, ext4
  and SMB);
* directories are never renamed (SMB and antivirus scanners make that fail);
* a ``.lock`` file (``O_EXCL``) guards a record while it is written; stale locks
  (older than 10 minutes) are broken;
* transient ``PermissionError`` / sharing violations (Windows errors 5 and 32)
  are retried with back-off.
"""

from __future__ import annotations

import contextlib
import gzip as gzip_mod
import os
import shutil
import sys
import time
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Iterator, Optional

from nokhada_records.model import MANIFEST_NAME
from nokhada_records.store.base import Source, join

LOCK_NAME = ".lock"
STALE_LOCK_S = 600.0
_RETRY_DELAYS = (0.1, 0.3, 1.0, 3.0)
_TRANSIENT_WINERR = {5, 32, 33}


class StoreError(RuntimeError):
    pass


class RecordLocked(StoreError):
    pass


def _retry(fn, *args, **kwargs):
    last: Optional[BaseException] = None
    for delay in (*_RETRY_DELAYS, None):
        try:
            return fn(*args, **kwargs)
        except PermissionError as exc:
            last = exc
        except OSError as exc:
            if getattr(exc, "winerror", None) in _TRANSIENT_WINERR:
                last = exc
            else:
                raise
        if delay is None:
            break
        time.sleep(delay)
    assert last is not None
    raise last


def _long(path: Path) -> Path:
    """Windows long-path prefix for deep trees (ignored elsewhere)."""
    if sys.platform != "win32":
        return path
    text = str(path)
    if text.startswith("\\\\?\\") or len(text) < 240:
        return path
    if text.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + text[2:])
    return Path("\\\\?\\" + text)


class LocalStore:
    """``LocalStore(root)``: keys are POSIX paths relative to *root*."""

    def __init__(self, root: "str | os.PathLike[str]", id: str = "local", create: bool = True) -> None:
        self.id = id
        self.root = Path(root)
        if create:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StoreError(f"records root {self.root} is not reachable: {exc}") from exc
        self._root_resolved = self.root.resolve()

    # ── paths ────────────────────────────────────────────────────────────
    def path(self, key: str) -> Path:
        """Absolute path of *key*, confined to the root (``..`` and absolute keys are refused)."""
        posix = PurePosixPath(key.replace("\\", "/"))
        if posix.is_absolute() or any(p in ("..", "") for p in posix.parts if p != "/"):
            raise StoreError(f"invalid key {key!r}")
        candidate = (self.root / Path(*posix.parts)) if posix.parts else self.root
        try:
            candidate.resolve().relative_to(self._root_resolved)
        except ValueError as exc:
            raise StoreError(f"key {key!r} escapes the records root") from exc
        return _long(candidate)

    def describe(self) -> dict:
        return {"type": "local", "root": str(self.root)}

    # ── reading ──────────────────────────────────────────────────────────
    def exists(self, key: str) -> bool:
        return self.path(key).exists()

    def open_read(self, key: str) -> BinaryIO:
        return open(self.path(key), "rb")

    def read_bytes(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def list(self, prefix: str = "") -> Iterator[str]:
        base = self.path(prefix) if prefix else self.root
        if base.exists():
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    yield join(prefix, p.relative_to(base).as_posix())

    # ── writing ──────────────────────────────────────────────────────────
    def write_from(self, key: str, src: Source, *, gzip: bool = False) -> int:
        target = self.path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")

        def _write() -> int:
            with (gzip_mod.open(tmp, "wb", compresslevel=6) if gzip else open(tmp, "wb")) as out:
                if isinstance(src, (bytes, bytearray)):
                    out.write(src)
                elif isinstance(src, str):                          # text content (a file to copy is a Path)
                    out.write(src.encode("utf-8"))
                elif isinstance(src, os.PathLike):
                    with open(src, "rb") as inp:
                        shutil.copyfileobj(inp, out, 1 << 20)
                elif hasattr(src, "read"):
                    shutil.copyfileobj(src, out, 1 << 20)
                else:
                    raise TypeError(f"cannot write {type(src).__name__} to the store")
            os.replace(tmp, target)
            return target.stat().st_size

        try:
            return _retry(_write)
        finally:
            with contextlib.suppress(OSError):
                if tmp.exists():
                    tmp.unlink()

    def remove_prefix(self, prefix: str, *, keep: tuple[str, ...] = (LOCK_NAME,)) -> None:
        base = self.path(prefix)
        if not base.exists():
            return
        for child in list(base.iterdir()):
            if child.name in keep:
                continue
            if child.is_dir():
                _retry(shutil.rmtree, child)
            else:
                _retry(child.unlink)

    def remove_record(self, prefix: str) -> None:
        base = self.path(prefix)
        if base.exists():
            _retry(shutil.rmtree, base)

    @contextlib.contextmanager
    def lock(self, prefix: str):
        base = self.path(prefix)
        base.mkdir(parents=True, exist_ok=True)
        lock = base / LOCK_NAME
        fd = None
        for attempt in range(3):
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                try:
                    age = time.time() - lock.stat().st_mtime
                except OSError:
                    continue
                if age > STALE_LOCK_S:
                    with contextlib.suppress(OSError):
                        lock.unlink()
                    continue
                raise RecordLocked(f"{prefix} is being written by another process (lock age {age:.0f} s)")
        if fd is None:
            raise RecordLocked(f"could not lock {prefix}")
        try:
            os.write(fd, f"{os.getpid()} {time.time():.0f}\n".encode())
            os.close(fd)
            yield
        finally:
            with contextlib.suppress(OSError):
                lock.unlink()

    def commit(self, prefix: str, manifest_json: str) -> None:
        self.write_from(join(prefix, MANIFEST_NAME), manifest_json.encode("utf-8"))

    # ── lookup ───────────────────────────────────────────────────────────
    def locate(self, qpu: str, record_id: str) -> Optional[str]:
        """``<qpu>/<day>/<id>-<slug>`` of a committed record, searching the qpu's day folders."""
        qdir = self.root / qpu
        if not qdir.is_dir():
            return None
        day_hint = record_id[:8]
        days = sorted((d for d in qdir.iterdir() if d.is_dir()), key=lambda d: (d.name != day_hint, d.name), reverse=False)
        for day in days:
            for rec in day.iterdir():
                if rec.is_dir() and (rec.name == record_id or rec.name.startswith(record_id + "-")):
                    if (rec / MANIFEST_NAME).is_file():
                        return f"{qpu}/{day.name}/{rec.name}"
        return None

    def records(self, qpu: Optional[str] = None) -> Iterator[str]:
        """Prefixes of every committed record (optionally one QPU), newest day first."""
        qpus = [self.root / qpu] if qpu else [d for d in self.root.iterdir() if d.is_dir()] if self.root.exists() else []
        for qdir in qpus:
            if not qdir.is_dir():
                continue
            for day in sorted((d for d in qdir.iterdir() if d.is_dir()), key=lambda d: d.name, reverse=True):
                for rec in sorted(day.iterdir(), key=lambda d: d.name, reverse=True):
                    if rec.is_dir() and (rec / MANIFEST_NAME).is_file():
                        yield f"{qdir.name}/{day.name}/{rec.name}"


