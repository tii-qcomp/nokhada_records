"""Adapter discovery: the built-in adapters plus ``nokhada_records.adapters`` entry points."""

from __future__ import annotations

import importlib
import logging
from importlib.metadata import entry_points
from typing import Any, Iterator, Optional

from nokhada_records.adapters.base import Adapter

logger = logging.getLogger("nokhada_records.registry")

BUILTIN = (
    "nokhada_records.adapters.quantify:ADAPTER",
    "nokhada_records.adapters.qibocal:ADAPTER",
    "nokhada_records.adapters.qualibrate:ADAPTER",
)
ENTRY_GROUP = "nokhada_records.adapters"


class NoAdapter(LookupError):
    pass


def _load(ref: str) -> Optional[Adapter]:
    module, _, attr = ref.partition(":")
    try:
        mod = importlib.import_module(module)
        return getattr(mod, attr)
    except (ImportError, AttributeError) as exc:
        logger.debug("adapter %s unavailable: %s", ref, exc)
        return None


def iter_adapters() -> Iterator[Adapter]:
    seen: set[str] = set()
    for ref in BUILTIN:
        ad = _load(ref)
        if ad is not None and ad.name not in seen:
            seen.add(ad.name)
            yield ad
    try:
        eps = entry_points(group=ENTRY_GROUP)
    except TypeError:                                    # pragma: no cover - python < 3.10 API
        eps = entry_points().get(ENTRY_GROUP, [])        # type: ignore[union-attr]
    for ep in eps:
        try:
            ad = ep.load()
        except Exception as exc:
            logger.debug("entry point %s failed: %s", ep.name, exc)
            continue
        if getattr(ad, "name", None) and ad.name not in seen:
            seen.add(ad.name)
            yield ad


def adapters() -> dict[str, Adapter]:
    return {ad.name: ad for ad in iter_adapters()}


def find_adapter(obj: Any, name: Optional[str] = None) -> Adapter:
    """The adapter for *obj*: by *name* when given, else the best sniff score."""
    found = adapters()
    if name:
        ad = found.get(name.lower())
        if ad is None:
            raise NoAdapter(f"no adapter named {name!r} (available: {', '.join(sorted(found)) or 'none'})")
        return ad
    best: Optional[Adapter] = None
    best_score = 0
    for ad in found.values():
        try:
            score = int(ad.sniff(obj, None))
        except Exception as exc:
            logger.debug("sniff %s failed: %s", ad.name, exc)
            continue
        if score > best_score:
            best, best_score = ad, score
    if best is None:
        raise NoAdapter(f"no adapter recognises {type(obj).__name__} {str(obj)[:80]!r}; "
                        "pass type=... or build an ExperimentRecord directly")
    return best
