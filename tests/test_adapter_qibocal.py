import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from nokhada_records import publish
from nokhada_records.adapters.base import AdapterContext
from nokhada_records.adapters.qibocal import ADAPTER, _norm_key
from nokhada_records.registry import find_adapter
from tests.fixtures.gen_qibocal import write_run


def ctx(cfg, **opts):
    return AdapterContext(config=cfg, qpu=None, tz="UTC", opts=opts)


@pytest.fixture
def run(tmp_path):
    return write_run(tmp_path / "qibocal_runs")


class FakeAction:
    def __init__(self, id, operation, targets, parameters, update=True):
        self.id, self.operation, self.targets, self.parameters, self.update = id, operation, targets, parameters, update


class FakeTask:
    def __init__(self, action):
        self.action = action
        self.id = action.id


class FakeCompleted:
    """Stands in for qibocal.auto.task.Completed after Executor.__call__ (files written, figures in memory)."""

    def __init__(self, path: Path, figs=None):
        self.task = FakeTask(FakeAction("t1", "t1", [0], {"delay_before_readout_step": 1000}))
        self.path = path
        self.data_time, self.results_time = 20.0, 1.0
        self.reports = {0: (figs or [], "<table/>")}
        self.error, self.success = None, True
        self._targets = [0]
        self._data = self._results = None


FakeCompleted.__module__ = "qibocal.auto.task"


def test_norm_key_and_sniff(run, cfg):
    assert _norm_key("0") == "q0" and _norm_key('"q0"') == "q0" and _norm_key("[0, 1]") == "q0_q1" and _norm_key("q3") == "q3"
    assert ADAPTER.sniff(run, None) == 90 and ADAPTER.sniff(run / "data" / "t1-0", None) == 88
    assert ADAPTER.sniff(run / "platform", None) == 0 and ADAPTER.sniff(object(), None) == 0
    assert ADAPTER.sniff(FakeCompleted(run / "data" / "t1-0"), None) == 90
    assert find_adapter(run).name == "qibocal"


def test_run_folder_gives_one_record_per_task(run, cfg):
    records = ADAPTER.build(run, ctx(cfg))
    assert [r.name for r in records] == ["rabi", "t1"] and all(r.stack == "qibocal" for r in records)
    rabi, t1 = records
    assert rabi.qpu == "qpu_test" and rabi.native.extra["operation"] == "rabi_amplitude" and rabi.targets == ["q0"]
    assert rabi.started_at == datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    assert t1.started_at == datetime(2026, 6, 1, 12, 0, 10, 500000, tzinfo=timezone.utc)      # after rabi's 10.5 s
    assert t1.finished_at == datetime(2026, 6, 1, 12, 0, 31, 500000, tzinfo=timezone.utc)
    assert t1.author == "tester" and t1.tags == ["nightly"] and t1.stack_versions["qibocal"] == "0.2.8"
    assert t1.parameters["delay_before_readout_step"] == 1000 and t1.status == "success"
    assert t1.native.id == f"{run.name}/t1-0" and t1.native.path == str(run / "data" / "t1-0")
    # raw data re-keyed, params and native results kept
    ds = t1.datasets[0]
    assert ds.name == "data" and list(ds.obj) == ["q0"] and ds.obj["q0"].dtype.names == ("wait", "prob", "error")
    assert {f.name for f in t1.files} >= {"params.json", "results.native.json", "parameters.json", "calibration.json", "meta.json", "action.yml"}
    rows = {(r.element_id, r.quantity): r for r in t1.results}
    assert rows[("q0", "t1")].value == 14100.0 and rows[("q0", "t1")].error == 480.0 and rows[("q0", "t1")].kind == "qoi"
    assert rows[("q0", "chi2")].value == 1.2 and rows[("q0", "chi2")].error is None and rows[("q0", "chi2")].kind == "fit"
    assert rows[("q0", "fitted_parameters.p2")].value == 14100.0 and ("q0", "pcovs") not in rows
    assert any("figures are only available" in w for w in t1.warnings) and t1.figures == []


def test_updates_are_attributed_by_result_fields(run, cfg):
    rabi, t1 = ADAPTER.build(run, ctx(cfg))
    assert rabi.attribution == "task" and t1.attribution == "run"      # f01 changed but no task has a 'frequency_01' result
    r = {u.parameter_name: u for u in rabi.updates}
    assert set(r) == {"rxy.amp180"} and r["rxy.amp180"].value == 0.31 and r["rxy.amp180"].previous == 0.3 and r["rxy.amp180"].element_id == "q0"
    t = {u.parameter_name: u for u in t1.updates}
    assert t["qoi.t1"].value == pytest.approx(14.1e-6) and t["qoi.t1"].previous == pytest.approx(13.9e-6) and t["qoi.t1"].unit == "s"
    assert t["clock_freqs.f01"].value == 5.1234e9 and t["clock_freqs.f01"].native_name == "calibration.single_qubits.0.qubit.frequency_01"
    assert all(u.element_id == "q0" for u in t1.updates)


def test_task_folder_completed_object_and_missing_new_platform(tmp_path, cfg):
    run = write_run(tmp_path / "r", with_new_platform=False)
    rec = ADAPTER.build(run / "data" / "t1-0", ctx(cfg))
    assert rec.name == "t1" and rec.updates == [] and any("new_platform" in w for w in rec.warnings)
    run2 = write_run(tmp_path / "r2")
    plotly = pytest.importorskip("plotly.graph_objects")
    fig = plotly.Figure(data=[plotly.Scatter(x=[0, 1], y=[1, 0])])
    completed = FakeCompleted(run2 / "data" / "t1-0", figs=[fig])
    rec = ADAPTER.build(completed, ctx(cfg))
    assert rec.name == "t1" and rec.status == "success" and rec.figures[0].name == "q0_0" and rec.figures[0].target == "q0"
    assert rec.started_at == datetime(2026, 6, 1, 12, 0, 10, 500000, tzinfo=timezone.utc)
    assert {u.parameter_name for u in rec.updates} == {"qoi.t1", "clock_freqs.f01"}


def test_publish_run_end_to_end(run, cfg):
    saved = publish(run, config=cfg, push=False, register=False)
    assert isinstance(saved, list) and [s.manifest.name for s in saved] == ["rabi", "t1"]
    assert len({s.id for s in saved}) == 2 and all(s.action == "created" for s in saved)
    t1 = saved[1]
    assert t1.key.startswith("qpu_test/20260601/") and t1.key.endswith("-t1")
    paths = {f.path for f in t1.manifest.files}
    assert {"raw/data.npz", "raw/params.json", "processed/results.native.json", "platform/before/parameters.json",
            "platform/after/calibration.json", "native/meta.json", "native/action.yml", "updates.json"} <= paths
    with np.load(t1.path / "raw" / "data.npz") as z:
        assert z.files == ["q0"]
    native = json.loads((t1.path / "processed" / "results.native.json").read_text())
    assert native["chi2"]["0"][1] is None                                   # NaN scrubbed
    assert t1.manifest.updates.attribution == "run" and t1.manifest.results.n_rows >= 3
    again = publish(run, config=cfg, push=False, register=False)
    assert [s.action for s in again] == ["skipped", "skipped"] and [s.id for s in again] == [s.id for s in saved]
