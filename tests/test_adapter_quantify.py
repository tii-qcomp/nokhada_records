import gzip
import json
from pathlib import Path

import pytest

from nokhada_records import publish, to_records
from nokhada_records.adapters.base import AdapterContext
from nokhada_records.adapters.quantify import ADAPTER
from nokhada_records.config import Config
from nokhada_records.registry import find_adapter
from tests.fixtures.gen_quantify import NAME, TUID, make_container


class FakeAnalysis:
    """Stands in for a quantify BaseAnalysis: a tuid and the analysis directory."""

    def __init__(self, container: Path):
        self.tuid = TUID
        self.name = "T1Analysis"
        self.analysis_dir = str(container / "analysis_T1Analysis")


FakeAnalysis.__module__ = "quantify_core.analysis.base_analysis"


class FakeBaseAnalysis:
    pass


class FakeProtocolAnalysis(FakeBaseAnalysis):
    def __init__(self, container):
        self.tuid = TUID
        self.analysis_dir = str(container / "analysis_T1Analysis")


FakeBaseAnalysis.__name__ = "BaseAnalysis"


@pytest.fixture
def datadir(tmp_path):
    return tmp_path / "01_experiments"


@pytest.fixture
def container(datadir):
    return make_container(datadir)


def ctx(cfg, **opts):
    return AdapterContext(config=cfg, qpu=None, tz="UTC", opts=opts)


def test_sniff(container, cfg):
    assert ADAPTER.sniff(container, None) == 90
    assert ADAPTER.sniff(str(container), None) == 90
    assert ADAPTER.sniff(container / "analysis_T1Analysis", None) == 85
    assert ADAPTER.sniff(TUID, None) == 80
    assert ADAPTER.sniff(container.parent, None) == 0                 # the day folder
    assert ADAPTER.sniff(FakeAnalysis(container), None) == 70
    assert ADAPTER.sniff(FakeProtocolAnalysis(container), None) == 90
    assert ADAPTER.sniff(object(), None) == 0
    assert ADAPTER.sniff("random text", None) == 0
    assert find_adapter(container).name == "quantify"


def test_build_from_container(container, cfg):
    rec = ADAPTER.build(container, ctx(cfg))
    assert rec.id == TUID and rec.name == NAME and rec.stack == "quantify" and rec.qpu == "qpu_test"   # configured QPU
    assert ADAPTER.build(container, ctx(Config(root=cfg.root, tz="UTC"))).qpu == "qpu191"             # else the NAS layout's folder
    assert rec.targets == ["q0"] and rec.status == "success"
    assert rec.started_at.isoformat().startswith("2026-11-24T10:21:58.104")
    assert rec.finished_at is not None and rec.native.id == TUID and rec.native.extra["analyses"] == ["BasicAnalysis", "T1Analysis"]
    rows = {(r.element_id, r.quantity, r.kind): r for r in rec.results}
    assert rows[("q0", "T1", "qoi")].value == pytest.approx(1.4098e-05) and rows[("q0", "T1", "qoi")].error == pytest.approx(4.84e-07)
    assert rows[("q0", "exp_decay_func.tau", "fit")].error == pytest.approx(4.84e-07)
    assert ("q0", "offset_matrix", "qoi") not in rows                           # matrices stay in the copied QOI file
    names = sorted(f.name for f in rec.figures)
    assert names == ["BasicAnalysis_Line plot x0-y0", "T1Analysis_T1_decay"]
    assert all(f.target == "q0" for f in rec.figures)
    assert [d.name for d in rec.datasets] == ["dataset", "T1Analysis.dataset_processed"]
    assert rec.parameters.get("xlen") == 20 and "tuid" not in rec.parameters
    platform = {f.name: f for f in rec.files if f.role == "platform"}
    assert set(platform) == {"snapshot.json", "device.json"}
    device = platform["device.json"].src
    assert device["name"] == "qpu191" and list(device["elements"]) == ["q0"] and device["edges"] == {}
    assert device["elements"]["q0"]["submodules"]["qoi"]["parameters"]["t1"]["value"] == 1.4e-5
    assert "cluster0" not in json.dumps(device)                            # instruments stay out of the device description
    assert any("no parameter updates" in w for w in rec.warnings) and rec.updates == []


def test_build_from_tuid_analysis_dir_and_object(container, datadir, cfg):
    assert ADAPTER.build(TUID, ctx(cfg, datadir=str(datadir))).id == TUID
    assert ADAPTER.build(container / "analysis_T1Analysis", ctx(cfg)).id == TUID
    assert ADAPTER.build(FakeAnalysis(container), ctx(cfg)).native.path == str(container)
    with pytest.raises(FileNotFoundError):
        ADAPTER.build("20200101-000000-000-aaaaaa", ctx(cfg, datadir=str(datadir)))
    with pytest.raises(ValueError):
        ADAPTER.build(TUID, ctx(Config(root=str(datadir), tz="UTC")))      # no datadir anywhere


def test_updates_from_the_caller(container, cfg):
    explicit = ADAPTER.build(container, ctx(cfg, updates=[{"element_id": "q0", "parameter_name": "qoi.t1", "value": 1.41e-5, "previous": 1.39e-5}]))
    assert explicit.attribution == "explicit" and explicit.updates[0].parameter_name == "qoi.t1"

    class Point:
        parameter_name, value, element_id, confidence = "rxy.amp180", 0.31, "q0", None

    class FakeConnector:
        def pending_points(self):
            return [Point()]

    conn = ADAPTER.build(container, ctx(cfg, connector=FakeConnector()))
    assert conn.attribution == "connector" and conn.updates[0].parameter_name == "rxy.amp180"
    diff = ADAPTER.build(container, ctx(cfg, before={("q0", "qoi.t1"): 1.39e-5, ("q0", "rxy.amp180"): 0.3},
                                        after={("q0", "qoi.t1"): 1.41e-5, ("q0", "rxy.amp180"): 0.3}))
    assert diff.attribution == "diff" and [(u.element_id, u.parameter_name, u.previous) for u in diff.updates] == [("q0", "qoi.t1", 1.39e-5)]
    qoi = ADAPTER.build(container, ctx(cfg, qoi_updates=True))
    assert qoi.attribution == "task" and [(u.parameter_name, u.native_name) for u in qoi.updates] == [("qoi.t1", "T1")]
    assert qoi.updates[0].unit == "s"


def test_publish_quantify_container_end_to_end(container, cfg):
    saved = publish(container, config=cfg, qpu="qpu191", push=False, register=False, qoi_updates=True)
    assert saved.action == "created" and saved.id == TUID
    assert saved.key == f"qpu191/20261124/{TUID}-T1_experiment_q0"
    paths = {f.path: f for f in saved.manifest.files}
    assert "platform/snapshot.json.gz" in paths and paths["platform/snapshot.json.gz"].media_type == "application/gzip"
    assert json.loads(gzip.decompress((saved.path / "platform" / "snapshot.json.gz").read_bytes()))["instruments"]["qpu191"]["name"] == "qpu191"
    assert "platform/device.json" in paths
    fig = paths["figures/T1Analysis_T1_decay.png"]
    assert fig.alt == {"svg": "figures/T1Analysis_T1_decay.svg"} and fig.target == "q0"
    assert "processed/T1Analysis/fit_results/exp_decay_func.txt" in paths
    assert "processed/T1Analysis/quantities_of_interest.json" in paths
    assert paths["raw/dataset.h5"].role == "raw"
    assert saved.manifest.results.n_rows == 3 and saved.manifest.updates.n == 1
    assert saved.manifest.updates.attribution == "task"
    assert [r.name for r in to_records(container, ctx=ctx(cfg))] == [NAME]
