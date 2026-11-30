"""qibocal / qibolab 0.2 names.

Native names are the dotted paths of the flattened platform files qibocal dumps
(``platform/`` before the run, ``new_platform/`` after):

* ``parameters.json`` -> ``parameters.configs.<channel>.frequency``,
  ``parameters.native_gates.single_qubit.<q>.RX.0.1.amplitude`` (the pulse of the RX gate), …
* ``calibration.json`` -> ``calibration.single_qubits.<q>.t1`` (``[value, error]`` in ns),
  ``calibration.single_qubits.<q>.qubit.frequency_01`` (Hz), ``….readout.fidelity``, …

Times in qibocal are nanoseconds; the dashboard wants seconds (scale 1e-9).
"""

from nokhada_records.mapping import NameMap, Row

Q = r"(?P<qubit>[^.]+)"
PAIR = r"(?P<pair>[^.]+)"

ROWS: list[Row] = [
    # calibration.json
    (rf"calibration\.single_qubits\.{Q}\.t1", "qoi.t1", 1e-9, "s"),
    (rf"calibration\.single_qubits\.{Q}\.t2", "qoi.t2", 1e-9, "s"),
    (rf"calibration\.single_qubits\.{Q}\.t2_spin_echo", "qoi.t2_echo", 1e-9, "s"),
    (rf"calibration\.single_qubits\.{Q}\.readout\.fidelity", "qoi.ssro_fidelity", 1.0, None),
    (rf"calibration\.single_qubits\.{Q}\.rb_fidelity", "qoi.single_qubit_fidelity_isolated", 1.0, None),
    (rf"calibration\.single_qubits\.{Q}\.qubit\.frequency_01", "clock_freqs.f01", 1.0, "Hz"),
    (rf"calibration\.single_qubits\.{Q}\.qubit\.frequency_12", "clock_freqs.f12", 1.0, "Hz"),
    (rf"calibration\.single_qubits\.{Q}\.qubit\.anharmonicity", "qoi.anharmonicity", 1.0, "Hz"),
    (rf"calibration\.single_qubits\.{Q}\.resonator\.dressed_frequency", "clock_freqs.readout", 1.0, "Hz"),
    (rf"calibration\.single_qubits\.{Q}\.resonator\.bare_frequency", "qoi.resonator_bare_frequency", 1.0, "Hz"),
    (rf"calibration\.single_qubits\.{Q}\.readout\.effective_temperature", "qoi.effective_temperature", 1.0, "K"),
    (rf"calibration\.two_qubits\.{PAIR}\.rb_fidelity", "qoi.cz_fidelity_irb", 1.0, None),
    (rf"calibration\.two_qubits\.{PAIR}\.cz_fidelity", "qoi.cz_fidelity_gst", 1.0, None),
    # parameters.json: the RX native gate's pulse and the channel configs
    (rf"parameters\.native_gates\.single_qubit\.{Q}\.RX\.0\.1\.amplitude", "rxy.amp180", 1.0, None),
    (rf"parameters\.native_gates\.single_qubit\.{Q}\.RX\.0\.1\.duration", "rxy.duration", 1e-9, "s"),
    (rf"parameters\.native_gates\.single_qubit\.{Q}\.MZ\.0\.1\.probe\.amplitude", "measure.pulse_amp", 1.0, None),
    (rf"parameters\.native_gates\.single_qubit\.{Q}\.MZ\.0\.1\.probe\.duration", "measure.pulse_duration", 1e-9, "s"),
    (rf"parameters\.configs\.{Q}/drive\.frequency", "clock_freqs.f01", 1.0, "Hz"),
    (rf"parameters\.configs\.{Q}/probe\.frequency", "clock_freqs.readout", 1.0, "Hz"),
]

MAP = NameMap(ROWS)
