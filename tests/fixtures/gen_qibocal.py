"""Build a synthetic qibocal 0.2 run folder (two tasks: rabi then t1) for the adapter tests."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np

PARAMETERS = {
    "settings": {"nshots": 1024, "relaxation_time": 100000},
    "configs": {"0/drive": {"kind": "iq", "frequency": 5.1e9}, "0/probe": {"kind": "iq", "frequency": 7.0e9}},
    "native_gates": {
        "single_qubit": {"0": {"RX": [["0/drive", {"kind": "pulse", "duration": 40.0, "amplitude": 0.3,
                                                     "envelope": {"kind": "gaussian", "rel_sigma": 0.2}, "relative_phase": 0.0}]],
                               "MZ": [["0/acquisition", {"kind": "acquisition", "duration": 2000.0}]]}},
        "two_qubit": {},
    },
}
CALIBRATION = {
    "single_qubits": {"0": {"resonator": {"bare_frequency": None, "dressed_frequency": 7.0e9, "depletion_time": None},
                            "qubit": {"frequency_01": 5.1e9, "frequency_12": None, "anharmonicity": -2.0e8},
                            "readout": {"fidelity": None, "effective_temperature": None},
                            "t1": [13900.0, 400.0], "t2": None, "t2_spin_echo": None, "rb_fidelity": None}},
    "two_qubits": {}, "couplers": {},
}


def write_run(parent: Path, *, run_name: str = "2026-06-01-001-tester", with_new_platform: bool = True,
              with_history: bool = True) -> Path:
    run = parent / run_name
    (run / "data").mkdir(parents=True, exist_ok=True)
    meta = {
        "backend": "qibolab", "platform": "qpu_fixture", "start_time": "2026-06-01 12:00:00+00:00",
        "end_time": "2026-06-01 12:05:00+00:00", "stats": {"rabi-0": {"acquisition": 10.0, "fit": 0.5},
                                                           "t1-0": {"acquisition": 20.0, "fit": 1.0}},
        "versions": {"qibo": "0.2.21", "numpy": "2.3.5", "qibolab": "0.2.19", "qibocal": "0.2.8"},
        "author": "tester", "tag": ["nightly"], "targets": [0], "date": "2026-06-01", "start-time": "12:00:00", "end-time": "12:05:00",
    }
    (run / "meta.json").write_text(json.dumps(meta))
    if with_history:
        (run / "history.json").write_text(json.dumps(["rabi-0", "t1-0"]))
    (run / "platform").mkdir(exist_ok=True)
    (run / "platform" / "parameters.json").write_text(json.dumps(PARAMETERS, indent=2))
    (run / "platform" / "calibration.json").write_text(json.dumps(CALIBRATION, indent=2))
    if with_new_platform:
        p2, c2 = copy.deepcopy(PARAMETERS), copy.deepcopy(CALIBRATION)
        p2["native_gates"]["single_qubit"]["0"]["RX"][0][1]["amplitude"] = 0.31
        c2["single_qubits"]["0"]["t1"] = [14100.0, 480.0]
        c2["single_qubits"]["0"]["qubit"]["frequency_01"] = 5.1234e9
        (run / "new_platform").mkdir(exist_ok=True)
        (run / "new_platform" / "parameters.json").write_text(json.dumps(p2, indent=2))
        (run / "new_platform" / "calibration.json").write_text(json.dumps(c2, indent=2))

    rabi = run / "data" / "rabi-0"
    rabi.mkdir(exist_ok=True)
    (rabi / "action.yml").write_text("id: rabi\noperation: rabi_amplitude\nparameters:\n  min_amp: 0.0\n  max_amp: 1.0\n  step_amp: 0.02\n"
                                     "  nshots: 1024\ntargets:\n- 0\nupdate: true\n")
    arr = np.rec.array([(0.1 * i, 0.5 + 0.4 * np.cos(i / 3)) for i in range(10)], dtype=[("amp", "f8"), ("prob", "f8")])
    np.savez(rabi / "data.npz", **{json.dumps(0): arr})
    (rabi / "data.json").write_text(json.dumps({"\"nshots\"": 1024}))
    (rabi / "results.json").write_text(json.dumps({"amplitude": {"0": 0.31}, "length": {"0": 40.0},
                                                  "fitted_parameters": {"0": [0.5, 0.4, 3.1, 0.0]}, "chi2": {"0": [0.9, 0.1]}}))
    t1 = run / "data" / "t1-0"
    t1.mkdir(exist_ok=True)
    (t1 / "action.yml").write_text("id: t1\noperation: t1\nparameters:\n  delay_before_readout_start: 16\n  delay_before_readout_end: 100000\n"
                                   "  delay_before_readout_step: 1000\ntargets:\n- 0\nupdate: true\n")
    arr = np.rec.array([(1000.0 * i, np.exp(-i / 14.1), 0.01) for i in range(20)], dtype=[("wait", "f8"), ("prob", "f8"), ("error", "f8")])
    np.savez(t1 / "data.npz", **{json.dumps(0): arr})
    (t1 / "data.json").write_text(json.dumps({}))
    (t1 / "results.json").write_text('{"t1": {"0": [14100.0, 480.0]}, "fitted_parameters": {"0": [1.0, 0.0, 14100.0]}, '
                                     '"pcovs": {"0": [[1, 0, 0], [0, 1, 0], [0, 0, 1]]}, "chi2": {"0": [1.2, NaN]}}')
    return run
