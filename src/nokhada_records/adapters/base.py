"""Adapters turn a stack's native object (or folder) into an :class:`~nokhada_records.record.ExperimentRecord`.

An adapter never imports its stack at module load; it sniffs by module prefix,
class names or folder contents and imports lazily inside ``build``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol, Union, runtime_checkable

from nokhada_records.config import Config
from nokhada_records.record import ExperimentRecord

Built = Union[ExperimentRecord, list[ExperimentRecord]]


@dataclass
class AdapterContext:
    config: Config
    qpu: Optional[str] = None
    tz: Optional[str] = None
    opts: dict[str, Any] = field(default_factory=dict)

    def opt(self, name: str, default: Any = None) -> Any:
        return self.opts.get(name, default)


@runtime_checkable
class Adapter(Protocol):
    name: str

    def sniff(self, obj: Any, type_name: Optional[str]) -> int:
        """0 = not mine; higher wins.  Must not import the stack."""

    def build(self, obj: Any, ctx: AdapterContext) -> Built:
        """Build one record (or one per sub-experiment)."""


# ── sniffing helpers ─────────────────────────────────────────────────────────

def module_prefix(obj: Any) -> str:
    return (type(obj).__module__ or "").split(".")[0]


def class_names(obj: Any) -> set[str]:
    return {c.__name__ for c in type(obj).__mro__}


def as_dir(obj: Any) -> Optional[Path]:
    if isinstance(obj, Path) or (isinstance(obj, str) and ("/" in obj or "\\" in obj or Path(obj).exists())):
        p = Path(obj)
        return p if p.is_dir() else None
    return None


def has_files(folder: Path, *names: str) -> bool:
    return all((folder / n).exists() for n in names)


def package_versions(*names: str) -> dict[str, str]:
    """Installed versions of the given distributions (missing ones are left out)."""
    from importlib.metadata import PackageNotFoundError, version
    out = {}
    for name in names:
        try:
            out[name] = version(name)
        except PackageNotFoundError:
            continue
    return out
