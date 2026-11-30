"""Record ids and file-system-safe names.

A record id is TUID-shaped (``YYYYmmDD-HHMMSS-fff-xxxxxx``, the Quantify
convention) so ids sort chronologically and are valid in URLs and folder names.
A Quantify TUID is used verbatim; every other stack gets
:func:`gen_record_id` from its start time and a deterministic suffix, so
publishing the same experiment twice yields the same id.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Optional

from nokhada_records.timeutil import lab_zone, to_lab, utcnow

TUID_RE = re.compile(r"^(\d{8})-(\d{6})-(\d{3})-([0-9A-Za-z]{6})$")
"""``20261124-102158-104-96912b``; the folder of a Quantify experiment is ``<TUID>-<name>``."""

_SLUG_BAD = re.compile(r"[^A-Za-z0-9._-]+")


def is_tuid(text: object) -> bool:
    return isinstance(text, str) and TUID_RE.match(text) is not None


def tuid_prefix(folder_name: str) -> Optional[str]:
    """The TUID at the start of a Quantify experiment folder name, if any."""
    m = re.match(r"^(\d{8}-\d{6}-\d{3}-[0-9A-Za-z]{6})(?:-(.*))?$", folder_name)
    return m.group(1) if m else None


def tuid_name(folder_name: str) -> str:
    """The free-text part after the TUID of a Quantify folder name (``""`` when absent)."""
    m = re.match(r"^\d{8}-\d{6}-\d{3}-[0-9A-Za-z]{6}(?:-(.*))?$", folder_name)
    return (m.group(1) or "") if m else folder_name


def tuid_to_datetime(tuid: str, tz: Optional[str] = None) -> datetime:
    """The (lab-zone aware) time encoded in a TUID / record id."""
    m = TUID_RE.match(tuid)
    if not m:
        raise ValueError(f"not a TUID: {tuid!r}")
    naive = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(microsecond=int(m.group(3)) * 1000)
    return naive.replace(tzinfo=lab_zone(tz))


def gen_record_id(started_at: Optional[datetime], key: str, tz: Optional[str] = None) -> str:
    """``YYYYmmDD-HHMMSS-fff-xxxxxx`` from the start time (lab zone) and ``sha1(key)[:6]``."""
    started = to_lab(started_at or utcnow(), tz)
    suffix = hashlib.sha1(key.encode("utf-8")).hexdigest()[:6]
    return f"{started:%Y%m%d-%H%M%S}-{started.microsecond // 1000:03d}-{suffix}"


def slug(name: str, max_len: int = 48, default: str = "record") -> str:
    """A folder/URL-safe version of *name*: ``[A-Za-z0-9._-]`` only, runs collapsed to ``_``."""
    text = _SLUG_BAD.sub("_", (name or "").strip()).strip("._-")
    text = re.sub(r"_+", "_", text)
    if len(text) > max_len:
        text = text[:max_len].rstrip("._-")
    return text or default


def element_id(key: object) -> str:
    """Normalise an element reference: ``0`` -> ``q0``; ``"q0"`` stays; ``(0, 1)`` / ``"0-1"`` -> ``q0_q1``."""
    if isinstance(key, (tuple, list)):
        return "_".join(element_id(k) for k in key)
    text = str(key).strip()
    if "-" in text and not text.startswith("-"):
        parts = [p for p in text.split("-") if p]
        if len(parts) > 1:
            return "_".join(element_id(p) for p in parts)
    return f"q{text}" if text.isdigit() else text
