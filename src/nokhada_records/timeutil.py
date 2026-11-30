"""Time handling: everything stored is UTC ISO-8601 with a ``Z`` suffix.

Calibration stacks hand us naive local timestamps (Quantify TUIDs, qibocal
``meta.json``), aware ones (Qualibrate) or nothing.  :func:`to_utc` attaches the
lab's zone to naive values (``NOKHADA_RECORDS_TZ``, else the machine's local zone)
and converts to UTC; :func:`local_day` gives the ``YYYYMMDD`` folder name in the
lab's zone, so a record's day folder matches the TUID's date prefix.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone, tzinfo
from typing import Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:                      # pragma: no cover - python < 3.9
    ZoneInfo = None                      # type: ignore[assignment,misc]


def lab_zone(name: Optional[str] = None) -> tzinfo:
    """The zone naive timestamps are interpreted in: *name*, ``NOKHADA_RECORDS_TZ``, else the local zone."""
    name = name or os.environ.get("NOKHADA_RECORDS_TZ")
    if name and ZoneInfo is not None:
        if name.upper() == "UTC":
            return timezone.utc
        return ZoneInfo(name)
    local = datetime.now().astimezone().tzinfo
    return local or timezone.utc


def to_utc(dt: Optional[datetime], tz: Optional[str] = None) -> Optional[datetime]:
    """Aware UTC datetime for *dt*; naive values are taken to be in :func:`lab_zone`."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=lab_zone(tz))
    return dt.astimezone(timezone.utc)


def to_lab(dt: datetime, tz: Optional[str] = None) -> datetime:
    """Aware datetime in the lab's zone (naive input is assumed to be lab time already)."""
    zone = lab_zone(tz)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=zone)
    return dt.astimezone(zone)


def local_day(dt: datetime, tz: Optional[str] = None) -> str:
    """``YYYYMMDD`` of *dt* in the lab's zone."""
    return to_lab(dt, tz).strftime("%Y%m%d")


def isoz(dt: datetime) -> str:
    """``2026-03-01T10:15:30.123Z`` (milliseconds, UTC)."""
    u = to_utc(dt)
    assert u is not None
    return u.strftime("%Y-%m-%dT%H:%M:%S.") + f"{u.microsecond // 1000:03d}Z"


def parse_iso(text: str) -> datetime:
    """Parse ISO-8601 including a trailing ``Z``; naive results are returned as given."""
    t = text.strip()
    if t.endswith("Z") or t.endswith("z"):
        t = t[:-1] + "+00:00"
    return datetime.fromisoformat(t)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
