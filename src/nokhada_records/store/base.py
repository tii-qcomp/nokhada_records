"""The storage protocol.  Records are prefixes (``<qpu>/<YYYYMMDD>/<id>-<slug>``) holding files.

Only :class:`~nokhada_records.store.local.LocalStore` exists today (a directory or a
NAS share).  A future object-store or data-management backend implements the
same protocol; nothing above this layer knows the difference.
"""

from __future__ import annotations

import os
from contextlib import AbstractContextManager
from typing import BinaryIO, Iterator, Optional, Protocol, Union, runtime_checkable

Source = Union[bytes, str, os.PathLike, BinaryIO]       # bytes / text content, a file to copy, or a stream


@runtime_checkable
class Store(Protocol):
    id: str

    def describe(self) -> dict:
        """``{"type": ..., "root": ...}`` for manifests and diagnostics."""

    def exists(self, key: str) -> bool: ...

    def open_read(self, key: str) -> BinaryIO: ...

    def read_bytes(self, key: str) -> bytes: ...

    def write_from(self, key: str, src: Source, *, gzip: bool = False) -> int:
        """Write *src* (bytes or str content, a path-like file or a binary stream) to *key*; returns bytes written."""

    def list(self, prefix: str = "") -> Iterator[str]:
        """Keys under *prefix* (files only, POSIX, relative to the root)."""

    def remove_prefix(self, prefix: str, *, keep: tuple[str, ...] = ()) -> None:
        """Delete everything under *prefix* except the relative names in *keep*."""

    def lock(self, prefix: str) -> AbstractContextManager:
        """Exclusive writer lock on a record prefix."""

    def commit(self, prefix: str, manifest_json: str) -> None:
        """Atomically write ``<prefix>/manifest.json``; the record exists only after this."""

    def locate(self, qpu: str, record_id: str) -> Optional[str]:
        """The prefix of a committed record by id (``None`` when absent)."""


def join(*parts: str) -> str:
    """POSIX join of relative key parts."""
    return "/".join(p.strip("/") for p in parts if p and p.strip("/"))
