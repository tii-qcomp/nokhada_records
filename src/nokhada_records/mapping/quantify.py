"""Quantify names.

Device parameters are already canonical (``<submodule>.<parameter>`` of a
``BasicTransmonElement`` / edge: ``qoi.t1``, ``clock_freqs.f01``, ``rxy.amp180``, …).  This table
covers the *quantities of interest* that quantify analyses write
(``analysis_<Class>/quantities_of_interest.json``) when a caller asks for QOI-derived updates
(``publish(obj, qoi_updates=True)``): only unambiguous, SI-valued ones.
"""

from nokhada_records.mapping import NameMap, Row

ROWS: list[Row] = [
    (r"(?:qoi\.)?(?P<name>t1|t2|t2_echo|single_qubit_fidelity_isolated|single_qubit_fidelity_simultaneous|ssro_fidelity|anharmonicity)",
     "qoi.{name}", 1.0, None),
    (r"clock_freqs\.(?P<name>f01|f12|readout)", "clock_freqs.{name}", 1.0, "Hz"),
    (r"rxy\.(?P<name>amp180|motzoi|duration)", "rxy.{name}", 1.0, None),
    (r"measure\.(?P<name>pulse_amp|pulse_duration|integration_time|acq_delay)", "measure.{name}", 1.0, None),
    (r"reset\.(?P<name>duration)", "reset.{name}", 1.0, "s"),
    # quantities of interest of the standard analyses (element suffix already stripped)
    (r"T1", "qoi.t1", 1.0, "s"),
    (r"T2(?:_star|\*|_ramsey)?", "qoi.t2", 1.0, "s"),
    (r"T2_?echo", "qoi.t2_echo", 1.0, "s"),
    (r"F_assignment_raw", "qoi.ssro_fidelity", 1.0, None),
    (r"(?:qubit_)?frequency_01|f01", "clock_freqs.f01", 1.0, "Hz"),
    (r"readout_frequency|f_readout", "clock_freqs.readout", 1.0, "Hz"),
]

MAP = NameMap(ROWS)
