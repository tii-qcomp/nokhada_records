"""QUAM / Qualibrate names.

A state update is a QUAM reference (``#/qubits/q0/xy/operations/x180/amplitude``); after
:func:`parse_reference` it is the element (``q0``, ``q0_q1``) plus the attribute path
(``xy.operations.x180.amplitude``), which this table maps.  QUAM frequencies are Hz, times
in the superconducting components are seconds (``T1``) or nanoseconds (pulse ``length``).
"""

from __future__ import annotations

import re
from typing import Optional

from nokhada_records.ids import element_id
from nokhada_records.mapping import NameMap, Row

ROWS: list[Row] = [
    (r"(?:xy\.)?(?:RF_frequency|f_01|frequency_01)", "clock_freqs.f01", 1.0, "Hz"),
    (r"(?:xy\.)?f_12", "clock_freqs.f12", 1.0, "Hz"),
    (r"anharmonicity", "qoi.anharmonicity", 1.0, "Hz"),
    (r"resonator\.(?:RF_frequency|frequency|f_res)", "clock_freqs.readout", 1.0, "Hz"),
    (r"xy\.operations\.x180(?:_[A-Za-z0-9]+)?\.amplitude", "rxy.amp180", 1.0, None),
    (r"xy\.operations\.x180(?:_[A-Za-z0-9]+)?\.length", "rxy.duration", 1e-9, "s"),
    (r"xy\.operations\.x180(?:_[A-Za-z0-9]+)?\.alpha", "rxy.motzoi", 1.0, None),
    (r"T1", "qoi.t1", 1.0, "s"),
    (r"T2(?:ramsey|_ramsey|star|_star)?", "qoi.t2", 1.0, "s"),
    (r"T2(?:echo|_echo)", "qoi.t2_echo", 1.0, "s"),
    (r"resonator\.operations\.readout\.length", "measure.pulse_duration", 1e-9, "s"),
    (r"resonator\.operations\.readout\.amplitude", "measure.pulse_amp", 1.0, None),
    (r"(?:resonator\.)?readout_fidelity", "qoi.ssro_fidelity", 1.0, None),
    (r"gates\.(?:CZ|cz)[^.]*\.fidelity", "qoi.cz_fidelity_irb", 1.0, None),
]

MAP = NameMap(ROWS)

_REF = re.compile(r"^#/(?P<kind>qubits|qubit_pairs|couplers)/(?P<name>[^/]+)/(?P<rest>.+)$")


def parse_reference(ref: str) -> Optional[tuple[str, str]]:
    """``#/qubits/q0/xy/operations/x180/amplitude`` -> ``("q0", "xy.operations.x180.amplitude")``;
    ``#/qubit_pairs/q0-q1/gates/CZ/fidelity`` -> ``("q0_q1", "gates.CZ.fidelity")``."""
    m = _REF.match(ref.strip())
    if not m:
        return None
    name = m.group("name")
    element = element_id(name) if m.group("kind") != "qubits" else (name if not name.isdigit() else f"q{name}")
    return element, m.group("rest").replace("/", ".")
