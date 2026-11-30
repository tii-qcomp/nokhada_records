"""Build a synthetic Quantify experiment container (TII NAS layout) for the adapter tests."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from tests.conftest import png_bytes

TUID = "20261124-102158-104-96912b"
NAME = "T1 experiment q0"


def ufloat(nominal: float, std: float) -> dict:
    return {"__dtype__": "UFloat", "nominal_value": nominal, "std_dev": std}


def make_container(datadir: Path, *, qpu: str = "qpu191", tuid: str = TUID, name: str = NAME, with_dataset: bool = True,
                   second_analysis: bool = True) -> Path:
    container = datadir / qpu / tuid[:8] / f"{tuid}-{name}"
    container.mkdir(parents=True, exist_ok=True)
    if with_dataset:
        _write_dataset(container / "dataset.hdf5", tuid, name)
    snapshot = {
        "instruments": {
            "cluster0": {"__class__": "qblox_instruments.Cluster", "parameters": {"IDN": {"value": "x"}}, "submodules": {}},
            # as quantify-scheduler writes it: elements/edges are name-list parameters, each element its own instrument
            qpu: {"name": qpu, "label": qpu,
                  "parameters": {"cfg_sched_repetitions": {"value": 1024}, "elements": {"value": ["q0"]}, "edges": {"value": []}},
                  "submodules": {}},
            "q0": {"name": "q0", "label": "q0", "parameters": {},
                   "submodules": {"clock_freqs": {"parameters": {"f01": {"value": 5.1e9}}},
                                  "qoi": {"parameters": {"t1": {"value": 1.4e-5, "unit": "s"}}}}},
        },
        "parameters": {},
    }
    (container / "snapshot.json").write_text(json.dumps(snapshot))
    t1 = container / "analysis_T1Analysis"
    (t1 / "figs_mpl").mkdir(parents=True, exist_ok=True)
    (t1 / "fit_results").mkdir(exist_ok=True)
    (t1 / "quantities_of_interest.json").write_text(json.dumps({
        "fit_success": True, "T1": ufloat(1.4098e-05, 4.84e-07), "fit_msg": "",
        "fit_result": {"exp_decay_func": {"success": True, "message": "ok", "params": {
            "tau": {"name": "tau", "value": 1.4098e-05, "stderr": 4.84e-07, "init_value": 1e-5},
            "amplitude": {"name": "amplitude", "value": 0.98, "stderr": 0.01}}}},
        "offset_matrix": [[1, 0], [0, 1]],
    }))
    (t1 / "fit_results" / "exp_decay_func.txt").write_text('{"__class__": "lmfit.ModelResult"}')
    (t1 / "figs_mpl" / "T1_decay.png").write_bytes(png_bytes())
    (t1 / "figs_mpl" / "T1_decay.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    if with_dataset:
        _write_dataset(t1 / "dataset_processed.hdf5", tuid, name, processed=True)
    if second_analysis:
        basic = container / "analysis_BasicAnalysis"
        (basic / "figs_mpl").mkdir(parents=True, exist_ok=True)
        (basic / "quantities_of_interest.json").write_text("{}")
        (basic / "figs_mpl" / "Line plot x0-y0.png").write_bytes(png_bytes())
        (basic / "figs_mpl" / "Line plot x0-y0.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    return container


def _write_dataset(path: Path, tuid: str, name: str, processed: bool = False) -> None:
    try:
        import xarray as xr
        import h5netcdf  # noqa: F401
    except ImportError:                                      # the writer then copies the bytes as they are
        path.write_bytes(b"\x89HDF\r\n\x1a\n" + b"\x00" * 64)
        return
    x = np.linspace(0, 60e-6, 20)
    y = np.exp(-x / 1.4e-5) * (1 + 0j)
    ds = xr.Dataset({"y0": ("x0", y if not processed else np.abs(y))}, coords={"x0": x},
                    attrs={"tuid": tuid, "name": name, "grid_2d": False, "xlen": 20})
    ds.to_netcdf(path, engine="h5netcdf", invalid_netcdf=True)
