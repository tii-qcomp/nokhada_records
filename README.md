# Nokhada Records

When working with different stacks for Quantum Computing, you will end up with a vast array of 
data stored in many different formats and st4rctures. Nokhada records is a low weigth package that offers
one common **experiment record** for QPU calibration experiments, whatever stack ran them.
`publish()` writes the record under the lab's records root, registers it with the calibration
dashboard (when available) and pushes the parameters the experiment updated as telemetry. The record id becomes the
dashboards' `experiment_id`, so every calibration value can be traced back to the experiment that
produced it.

The package ships with adapters for common experiment records including [Qibocal](https://github.com/qiboteam/qibocal), Quantify
and Qualibrate.

## 1. Setup

```
pip install -e ".[data,mpl,plotly]"      # data: xarray+h5netcdf+h5py (compressed netCDF); mpl/plotly: figure objects
```

Tell `nokhada_records` where records go and how to reach the dashboard. The token is a **write-capable
personal token** issued by a dashboard admin (Settings › API and MCP access › API) for your QPU:

```
nokhada-records configure --root "\\shared_nas\characterization\0_quantum_data\05_records" \
                      --dashboard https://caldash:8765 --token qpumcp_... --qpu qpu191 --tz Asia/Dubai [--save-token]
nokhada-records config                         # shows the resolved settings and where each one came from
```

Without `--save-token` the token is read from the environment (`NOKHADA_TOKEN`). Every setting can
be overridden by an environment variable: `NOKHADA_RECORDS_ROOT`, `NOKHADA_RECORDS_TZ` (zone of naive timestamps
such as TUIDs), `NOKHADA_URL`, `NOKHADA_TOKEN`, `NOKHADA_QPU`, `NOKHADA_VERIFY=0`.
Without a dashboard configuration records are still written; registration and the telemetry push become
warnings on the returned record (`strict=True` raises instead).

## 2. A generic experiment (no adapter)

Any script, notebook or stack builds an `ExperimentRecord` directly and publishes it:

```python
from datetime import datetime, timezone
import numpy as np
from nokhada_records import ExperimentRecord, publish

t0 = datetime.now(timezone.utc)
delays = np.linspace(0, 60e-6, 25)
prob = np.exp(-delays / 14.1e-6)                          # ... acquire and fit ...

rec = ExperimentRecord(
    name="T1 experiment q0", qpu="qpu191", stack="my_stack",   # qpu: the dashboard's QPU name or id
    started_at=t0, finished_at=datetime.now(timezone.utc),
    targets=["q0"], status="success", author="jvillegas",
    parameters={"delays_s": delays.tolist(), "shots": 2048},   # the experiment's inputs
)
rec.add_dataset({"delay_s": delays, "prob": prob}, "dataset")   # xarray.Dataset, {name: ndarray} or a .h5/.npz file
rec.add_figure(fig, "t1_decay", target="q0", title="T1 decay")  # matplotlib / plotly figure, PNG bytes or an image file
rec.add_result("q0", "t1", 14.1e-6, error=5e-7, unit="s")      # the results table
rec.add_result("q0", "fit.amplitude", 0.98, kind="fit")
rec.add_update("q0", "qoi.t1", 14.1e-6, previous=13.9e-6, unit="s")   # a parameter the experiment changed
rec.add_platform("parameters.json")                             # platform / device description at the time

receipt = publish(rec)
print(receipt.id, receipt.key, receipt.action, receipt.registered, receipt.pushed, receipt.warnings)
# 20260301-101530-123-ab12cd  qpu191/20260301/20260301-101530-123-ab12cd-T1_experiment_q0  created  True  1  []
```

What happened: the record was written to `<root>/qpu191/20260301/<id>-T1_experiment_q0/`, registered at
the dashboard (`POST /api/v1/experiments/`), and the one update with a dashboard parameter name
(`qoi.t1`) was pushed as telemetry with `experiment_id = receipt.id`. In the console, q0's T1 now carries
a chip that opens this record.

Parameter names in `add_update` are the dashboard's canonical names (`qoi.t1`, `clock_freqs.f01`,
`rxy.amp180`, `measure.pulse_amp`, `cz_sudden_net_zero.snz_total_duration`, …, SI units). An update
with `parameter_name=None` (keep `native_name=`) stays in the record and is pushed only with
`passthrough=True`. An update without `previous=` gets the dashboard's value as of the experiment start
before the record is written (one `GET .../latest`), so `updates.json` shows before and after even when
the stack does not keep the old value.

Useful knobs: `publish(rec, dry_run=True)` lists what would be written; `push=False` / `register=False`
only write; `on_exist="update"` rewrites an existing record (ids are deterministic, so re-publishing the
same experiment is otherwise a no-op); `qpu=` overrides the configured QPU. The same works without
Python: `nokhada-records publish - < record.json` reads the record fields (with `results` and `updates` as
row dicts) from stdin, and `nokhada-records register <dir>` / `push <dir>` re-send an existing record.

## 3. qibocal

`publish()` accepts the native objects of **qibocal 0.2** (verified with the 0.2.7 release): a
`Completed` task, the `Executor`, its `History`, a run folder or a task folder (`data/<id>-<n>/`).
One record is made per task.

```python
from qibocal.auto.execute import Executor
from qibocal.protocols import rabi_amplitude, t1
from nokhada_records import publish

with Executor.open(path, platform="qpu191", targets=[0], update=True) as e:
    e(rabi_amplitude(min_amp=0.0, max_amp=1.0, step_amp=0.02))
    done = e(t1(delay_before_readout_start=16, delay_before_readout_end=20000, delay_before_readout_step=1000))
    publish(done)        # provisional record: raw data, results and the plotly figures (which exist only in memory)
publish(e)               # after the session: new_platform/ exists, every task gets its parameter updates;
                         # provisional records are finalised in place (same id, figures kept, telemetry pushed)
```

```
nokhada-records publish /path/to/run            # a finished run folder: one record per task (no figures: qibocal writes none)
nokhada-records publish /path/to/run/data/t1-0  # one task
```

What is extracted: `action.yml` (name, operation, parameters, targets), `data.npz` re-keyed by element
(`q0`, `q0_q1`) and recompressed, `data.json`, `results.json` as a results table (`[value, error]` pairs
become value/error rows) plus the native copy, `platform/` and `new_platform/` (`parameters.json`,
`calibration.json`) and `meta.json`. Updates come from the diff of the platform before and after the run,
attributed to the task whose results carry the field (replayed exactly through qibocal's own update
functions when qibocal is importable); times are nanoseconds in qibocal and are converted to seconds.

## 4. Quantify

Inputs: a `BaseAnalysis` / `scqt_tools.ProtocolAnalysis` object, a TUID (resolved through quantify's
configured data directory or `datadir=`), the experiment container `<TUID>-<name>/` or one of its
`analysis_*/` folders. One record per TUID, merging every analysis.

```python
from nokhada_records import publish

analysis = T1Analysis(tuid=tuid).run()
publish(analysis, qoi_updates=True)                           # T1 -> qoi.t1 from quantities_of_interest.json
publish("20261124-102158-104-96912b", datadir=r"\\nas\...\01_experiments\qpu191")
publish(r"\\nas\...\01_experiments\qpu191\20261124\20261124-102158-104-96912b-T1 experiment q0", device=quantum_device)
```

Quantify records no parameter updates itself, so say where they come from:

| option | updates |
|---|---|
| `qoi_updates=True` | quantities of interest mapped by name (`T1` → `qoi.t1`, `T2_echo` → `qoi.t2_echo`, `F_assignment_raw` → `qoi.ssro_fidelity`, …) |
| `updates=[{"element_id": "q0", "parameter_name": "qoi.t1", "value": 1.41e-5, "previous": 1.39e-5}]` | given explicitly (dicts or `nokhada_client` points) |
| `connector=quantify_connector` | the pending points of a `nokhada_client` connector (`QuantifyConnector.pending_points()`) |
| `before=state_a, after=state_b` | the diff of two `{(element, "<submodule>.<param>"): value}` dicts |

What is extracted: `dataset.hdf5` → `raw/dataset.h5` (recompressed), each `analysis_<Class>/`
(`dataset_processed.hdf5`, `quantities_of_interest.json` as results rows with UFloat value/error and fit
parameters, `fit_results/`, `figs_mpl/*.png` with their `.svg`), `snapshot.json` gzipped plus a compact
`platform/device.json` (the QuantumDevice and its elements), and `device.yaml` when a live
`QuantumDevice` is passed as `device=`. The TUID is the record id.

## 5. Qualibrate

Inputs: a `QualibrationNode` (saved or not) or a node folder `#<idx>_<name>_<HHMMSS>/`. One record per node.

```python
from nokhada_records import publish

node = QualibrationNode(name="16_iq_blobs", parameters=parameters)
# ... run, then node.save() ...
publish(node)                                                  # updates from node.state_updates
```

```
nokhada-records publish "D:\qualibration_graphs\data\TII-1Q\2026-05-13\#1_16_iq_blobs_112825" --opt diff_prev_state=true
```

What is extracted: `node.json` (name, description, run start/end, parameters, outcomes → targets and
status), `data.json` (`fit_results` per target as results rows, figure references), `ds_raw.h5` and
`ds_fit.h5` (recompressed), `figures.<name>.png`, and `quam_state/` (`state.json`, `wiring.json`) as the
platform after the node. Qualibrate keeps `state_updates` in memory only, so a node **object** gives
exact updates (`#/qubits/q0/T1` → `q0 qoi.t1`, `…/xy/operations/x180/amplitude` → `rxy.amp180`, …);
a folder gives none unless `diff_prev_state=True` compares its state with the parent node's.

## Record layout

```
<root>/<qpu>/<YYYYMMDD>/<record_id>-<slug>/
  manifest.json        schema v1 (written last: a record exists only once it does)
  raw/                 datasets, compressed (netCDF4/zlib .h5, .npz)
  processed/           fits and derived datasets, native result files
  results/results.json {"columns": [...], "rows": [{element_id, quantity, value, error, unit, kind}]}  + results.csv
  figures/             <name>.png (+ .svg) | <name>.plotly.json (+ .png when kaleido is installed)
  platform/            platform / device description at the time of the experiment (before/ and after/ for qibocal)
  updates.json         the parameter updates the experiment made (dashboard names when mapped)
  native/              small native metadata files (meta.json, action.yml, node.json)
```

The record id is the Quantify TUID when there is one, otherwise a TUID-shaped id derived from the
experiment's time (`YYYYmmDD-HHMMSS-fff-xxxxxx`, deterministic). The name mapping tables live in
`nokhada_records/mapping/`; the full format is in `docs/record_format.md` (`nokhada-records schema` prints the JSON Schema).

## CLI

```
nokhada-records configure --root R --dashboard URL --token T --qpu Q [--tz ZONE] [--save-token] [--no-verify-tls]
nokhada-records publish <folder|TUID|-> [--type quantify|qibocal|qualibrate] [--qpu Q] [--root R] [--dry-run]
                    [--no-push] [--no-register] [--on-exist skip|update|error] [--force-push] [--passthrough]
                    [--strict] [--opt key=value ...]
nokhada-records show <dir|key|id>      nokhada-records verify [--gc]      nokhada-records register <dir> [--push]
nokhada-records push <dir>             nokhada-records sniff <folder>     nokhada-records config      nokhada-records schema
```

## Development

```
pip install -e ".[test,mpl,plotly]"
pytest                      # runs without any calibration stack installed (synthetic folders and stand-in objects)
```
