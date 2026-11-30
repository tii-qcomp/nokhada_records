"""
Native parameter names -> the dashboard's canonical names.

The dashboard names calibration parameters by their path in a quantify-scheduler device
export (``qoi.t1``, ``clock_freqs.f01``, ``rxy.amp180``, ``cz_sudden_net_zero.snz_total_duration``;
SI units).  Each stack has its own vocabulary; the tables in this package translate the
names an adapter meets into those canonical names (with the unit scale to apply).  A name
with no row maps to ``None``: the update is kept in the record but not pushed as telemetry
unless the caller asks for pass-through.

Each table row is ``(regex, canonical_template, scale, unit)``; the template may use
named groups of the regex (``{qubit}``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from nokhada_records.ids import element_id


@dataclass(frozen=True)
class Mapped:
    canonical: Optional[str]
    scale: float = 1.0
    unit: Optional[str] = None
    element_id: Optional[str] = None      # when the native name carries the element

    def convert(self, value):
        if self.scale != 1.0 and isinstance(value, (int, float)) and not isinstance(value, bool):
            return value * self.scale
        return value


Row = tuple[str, str, float, Optional[str]]


class NameMap:
    def __init__(self, rows: list[Row]) -> None:
        self._rows = [(re.compile(rx), tmpl, scale, unit) for rx, tmpl, scale, unit in rows]

    def canonicalise(self, native: str) -> Mapped:
        for rx, tmpl, scale, unit in self._rows:
            m = rx.fullmatch(native)
            if m:
                groups = {k: v for k, v in m.groupdict().items() if v is not None}
                elem = element_id(groups["qubit"]) if "qubit" in groups else None
                if "pair" in groups:
                    elem = element_id(groups["pair"])
                return Mapped(tmpl.format(**groups) if "{" in tmpl else tmpl, scale, unit, elem)
        return Mapped(None)


def canonicalise(stack: str, native: str) -> Mapped:
    """Map a native name of *stack* (``quantify``, ``qibocal``, ``quam``) to the dashboard's name."""
    if stack == "quantify":
        from nokhada_records.mapping.quantify import MAP
    elif stack == "qibocal":
        from nokhada_records.mapping.qibocal import MAP
    elif stack in ("quam", "qualibrate"):
        from nokhada_records.mapping.quam import MAP
    else:
        return Mapped(None)
    return MAP.canonicalise(native)
