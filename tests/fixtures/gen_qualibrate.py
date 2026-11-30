"""Build a synthetic Qualibrate node folder (qualang_tools DataHandler layout) for the adapter tests."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from tests.conftest import png_bytes

STATE = {
    "__class__": "quam_libs.components.QuAM",
    "qubits": {"q0": {"__class__": "quam_libs.components.Transmon", "id": "q0", "T1": 1.2e-5, "f_01": 5.1234e9,
                      "xy": {"operations": {"x180": {"amplitude": 0.12, "length": 40}}},
                      "resonator": {"operations": {"readout": {"threshold": 0.002, "length": 1000}}}}},
}


def write_node(storage: Path, *, project: str = "TII-1Q", idx: int = 2, name: str = "16_iq_blobs", hms: str = "112825",
               parents: list[int] | None = None, with_fit: bool = True, outcome: str = "successful",
               prev_threshold: float | None = None) -> Path:
    day = storage / project / "2026-05-13"
    node = day / f"#{idx}_{name}_{hms}"
    node.mkdir(parents=True, exist_ok=True)
    (node / "node.json").write_text(json.dumps({
        "created_at": "2026-05-13T11:28:25+04:00",
        "metadata": {"description": "Measure IQ blobs and update the readout threshold", "run_start": "2026-05-13T11:27:40.123+04:00",
                     "run_end": "2026-05-13T11:28:25.456+04:00", "type_of_execution": "node", "status": "finished", "name": name,
                     "data_path": f"2026-05-13/#{idx}_{name}_{hms}"},
        "data": {"parameters": {"model": {"num_shots": 2000, "qubits": ["q0"], "reset_type": "thermal"},
                                "schema": {"title": "Parameters", "type": "object"}},
                 "outcomes": {"q0": outcome}, "quam": "./quam_state"},
        "id": idx, "parents": parents if parents is not None else [idx - 1] if idx > 1 else [],
    }, indent=2))
    data = {"ds_raw": "./ds_raw.h5", "figures": {"iq_blobs": "./figures.iq_blobs.png", "histograms": "./figures.histograms.png"}}
    if with_fit:
        data["ds_fit"] = "./ds_fit.h5"
        data["fit_results"] = {"q0": {"iw_angle": 0.31, "ge_threshold": 0.002, "rus_threshold": 0.0015, "readout_fidelity": 0.931,
                                      "confusion_matrix": [[0.95, 0.05], [0.09, 0.91]], "success": True}}
    (node / "data.json").write_text(json.dumps(data))
    _write_h5(node / "ds_raw.h5")
    if with_fit:
        _write_h5(node / "ds_fit.h5")
    (node / "figures.iq_blobs.png").write_bytes(png_bytes())
    (node / "figures.histograms.png").write_bytes(png_bytes())
    (node / "quam_state").mkdir(exist_ok=True)
    state = json.loads(json.dumps(STATE))
    if prev_threshold is not None:
        state["qubits"]["q0"]["resonator"]["operations"]["readout"]["threshold"] = prev_threshold
    (node / "quam_state" / "state.json").write_text(json.dumps(state, indent=2))
    (node / "quam_state" / "wiring.json").write_text(json.dumps({"wiring": {"qubits": {"q0": {"rr": "#/ports/mw_outputs/con1/1/1"}}}}))
    return node


def _write_h5(path: Path) -> None:
    try:
        import xarray as xr
        import h5netcdf  # noqa: F401
    except ImportError:
        path.write_bytes(b"\x89HDF\r\n\x1a\n" + b"\x00" * 64)
        return
    ds = xr.Dataset({"I": ("shot", np.random.default_rng(0).normal(0, 1, 50)), "Q": ("shot", np.random.default_rng(1).normal(0, 1, 50))},
                    coords={"shot": np.arange(50)}, attrs={"qubit": "q0"})
    ds.to_netcdf(path, engine="h5netcdf")
