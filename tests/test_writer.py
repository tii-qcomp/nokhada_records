import gzip
import json

import numpy as np
import pytest

from nokhada_records.model import Manifest
from nokhada_records.record import ExperimentRecord
from nokhada_records.writer import RecordExists, WriteError, load, save
from tests.conftest import T0, T1, make_record, png_bytes


def test_save_writes_the_documented_layout(store, record):
    saved = save(record, store, tz="UTC")
    assert saved.action == "created" and saved.created
    assert saved.key.startswith("qpu_test/20260301/") and saved.key.endswith("-T1_experiment_q0")
    assert saved.id == saved.key.split("/")[-1].rsplit("-T1_experiment_q0", 1)[0]
    d = saved.path
    assert (d / "manifest.json").is_file()
    m = Manifest.from_json((d / "manifest.json").read_text())
    assert m.id == saved.id and m.qpu == "qpu_test" and m.targets == ["q0"] and m.status == "success"
    assert m.started_at == T0 and m.finished_at == T1 and m.duration_s == pytest.approx(32.377)
    assert m.location.path == saved.key and m.location.root == str(store.root)
    paths = {f.path: f for f in m.files}
    assert "raw/dataset.npz" in paths and paths["raw/dataset.npz"].role == "raw"
    assert paths["figures/t1_q0.png"].role == "figure" and paths["figures/t1_q0.png"].target == "q0"
    assert paths["figures/t1_q0.png"].media_type == "image/png" and paths["figures/t1_q0.png"].title == "T1 decay"
    assert "platform/device.json" in paths and paths["platform/device.json"].role == "platform"
    assert m.results.n_rows == 2 and m.updates.n == 2 and m.updates.attribution == "explicit"
    assert all(f.sha256 and f.size > 0 for f in m.files)
    with np.load(d / "raw" / "dataset.npz") as npz:
        assert list(npz.files) == ["delay", "prob"] and npz["prob"][1] == 0.5
    assert (d / "figures" / "t1_q0.png").read_bytes() == png_bytes()
    assert json.loads((d / "platform" / "device.json").read_text())["elements"]["q0"]["qoi"]["t1"] == 14.1e-6
    results = json.loads((d / "results" / "results.json").read_text())
    assert results["columns"][:2] == ["element_id", "quantity"] and results["rows"][0]["quantity"] == "t1"
    assert (d / "results" / "results.csv").read_text().splitlines()[0] == "element_id,quantity,value,error,unit,kind"
    updates = json.loads((d / "updates.json").read_text())
    assert updates[0]["parameter_name"] == "qoi.t1" and updates[1]["parameter_name"] is None


def test_on_exist_modes(store, record):
    first = save(record, store, tz="UTC")
    again = save(make_record(), store, tz="UTC")
    assert again.action == "skipped" and again.id == first.id and not again.created
    with pytest.raises(RecordExists):
        save(make_record(), store, tz="UTC", on_exist="error")
    renamed = make_record(name="T1 renamed")                  # same id (same stack/qpu/name anchor? no: name is the anchor)
    assert save(renamed, store, tz="UTC").id != first.id      # a different name is a different experiment
    updated = save(make_record(status="failed"), store, tz="UTC", on_exist="update")
    assert updated.action == "updated" and updated.id == first.id and updated.manifest.status == "failed"
    assert not (updated.path / ".lock").exists()


def test_dry_run_writes_nothing(store, record):
    saved = save(record, store, tz="UTC", dry_run=True)
    assert saved.action == "dry-run" and not saved.created
    assert not store.root.exists() or not list(store.root.rglob("manifest.json"))
    assert {f.path for f in saved.manifest.files} >= {"raw/dataset.npz", "figures/t1_q0.png", "platform/device.json"}


def test_given_tuid_is_used_verbatim_and_bad_ids_rejected(store):
    rec = make_record()
    rec.id = "20261124-102158-104-96912b"
    saved = save(rec, store, tz="UTC")
    assert saved.id == "20261124-102158-104-96912b"
    assert saved.key == "qpu_test/20260301/20261124-102158-104-96912b-T1_experiment_q0"
    bad = make_record()
    bad.id = "no spaces/allowed"
    with pytest.raises(WriteError):
        save(bad, store, tz="UTC")
    with pytest.raises(WriteError):
        save(ExperimentRecord(name="x", qpu=""), store)


def test_load_round_trip(store, record):
    saved = save(record, store, tz="UTC")
    loaded = load(saved.path)
    assert loaded.manifest == saved.manifest and loaded.key == saved.key and loaded.action == "skipped"
    by_key = load(saved.key, root=store.root)
    assert by_key.manifest.id == saved.id
    assert [u.parameter_name for u in by_key.updates()] == ["qoi.t1", None]
    assert by_key.summary()["parameters"] == ["qoi.t1"]
    with pytest.raises(FileNotFoundError):
        load("qpu_test/20260301/nothing", root=store.root)


def test_large_text_platform_files_are_gzipped(store, tmp_path):
    big = tmp_path / "snapshot.json"
    big.write_text(json.dumps({"instruments": {f"i{i}": {"v": i} for i in range(40000)}}))
    rec = make_record()
    rec.files.clear()
    rec.add_platform(big)
    saved = save(rec, store, tz="UTC")
    entry = next(f for f in saved.manifest.files if f.role == "platform")
    assert entry.path == "platform/snapshot.json.gz" and entry.media_type == "application/gzip"
    assert json.loads(gzip.decompress((saved.path / "platform" / "snapshot.json.gz").read_bytes()))["instruments"]["i7"]["v"] == 7


def test_file_figures_pair_png_and_svg(store, tmp_path):
    (tmp_path / "fig.png").write_bytes(png_bytes())
    (tmp_path / "fig.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    rec = make_record()
    rec.figures.clear()
    rec.add_figure(tmp_path / "fig.png", "Line plot x0-y0", target=0)
    saved = save(rec, store, tz="UTC")
    fig = saved.manifest.files_by_role("figure")[0]
    assert fig.path == "figures/Line_plot_x0-y0.png" and fig.alt == {"svg": "figures/Line_plot_x0-y0.svg"} and fig.target == "q0"
    assert (saved.path / "figures" / "Line_plot_x0-y0.svg").is_file()


def test_npz_file_is_recompressed_and_rekeyed_names_kept(store, tmp_path):
    src = tmp_path / "data.npz"
    np.savez(src, **{'"q0"': np.arange(5), "x": np.ones(2)})
    rec = make_record()
    rec.datasets.clear()
    rec.add_dataset(src, "data")
    saved = save(rec, store, tz="UTC")
    with np.load(saved.path / "raw" / "data.npz") as npz:
        assert set(npz.files) == {'"q0"', "x"}


def test_xarray_dataset_is_written_as_compressed_netcdf(store):
    xr = pytest.importorskip("xarray")
    pytest.importorskip("h5netcdf")
    ds = xr.Dataset({"y0": ("x0", np.linspace(0, 1, 50) + 1j)}, coords={"x0": np.arange(50)},
                    attrs={"tuid": "20260301-101530-123-abcdef", "flag": np.bool_(True), "none": None})
    rec = make_record()
    rec.datasets.clear()
    rec.add_dataset(ds, "dataset")
    rec.add_dataset(ds, "processed", role="processed")
    saved = save(rec, store, tz="UTC")
    entry = next(f for f in saved.manifest.files if f.path == "raw/dataset.h5")
    assert entry.media_type == "application/x-hdf5" and entry.role == "raw"
    assert next(f for f in saved.manifest.files if f.path == "processed/processed.h5").role == "processed"
    with xr.open_dataset(saved.path / "raw" / "dataset.h5", engine="h5netcdf") as back:
        assert back.attrs["tuid"] == "20260301-101530-123-abcdef" and back.attrs["flag"] in (True, 1)
        assert np.allclose(back["y0"].values, ds["y0"].values)


def test_matplotlib_and_plotly_figures(store):
    rec = make_record()
    rec.figures.clear()
    expected = set()
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots()
        ax.plot([0, 1], [1, 0])
        rec.add_figure(fig, "mpl fig", target="q1")
        expected.add("figures/mpl_fig.png")
    except ImportError:
        pass
    try:
        import plotly.graph_objects as go
        rec.add_figure(go.Figure(data=[go.Scatter(x=[0, 1], y=[1, 0])]), "plotly fig", target="q2")
        expected.add("figures/plotly_fig")
    except ImportError:
        pass
    if not expected:
        pytest.skip("neither matplotlib nor plotly installed")
    saved = save(rec, store, tz="UTC")
    figs = {f.path: f for f in saved.manifest.files_by_role("figure")}
    if "figures/mpl_fig.png" in expected:
        assert figs["figures/mpl_fig.png"].alt.get("svg") == "figures/mpl_fig.svg"
    if "figures/plotly_fig" in expected:
        plotly_entry = next(f for p, f in figs.items() if p.startswith("figures/plotly_fig"))
        if plotly_entry.path.endswith(".png"):
            assert plotly_entry.alt["plotly"] == "figures/plotly_fig.plotly.json"
        else:
            assert plotly_entry.path == "figures/plotly_fig.plotly.json"
            assert plotly_entry.media_type == "application/vnd.plotly.v1+json"
            body = json.loads((saved.path / "figures" / "plotly_fig.plotly.json").read_text())
            assert body["data"][0]["type"] == "scatter"
