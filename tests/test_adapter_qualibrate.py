from datetime import datetime, timezone


from nokhada_records import publish
from nokhada_records.adapters.base import AdapterContext
from nokhada_records.adapters.qualibrate import ADAPTER
from nokhada_records.mapping.quam import parse_reference
from nokhada_records.registry import find_adapter
from tests.fixtures.gen_qualibrate import write_node


def ctx(cfg, **opts):
    return AdapterContext(config=cfg, qpu=None, tz="UTC", opts=opts)


class Outcome:
    def __init__(self, value):
        self.value = value


class FakeParams:
    def model_dump(self, mode="json"):
        return {"num_shots": 2000, "qubits": ["q0"]}


class FakeNode:
    """Stands in for qualibrate.QualibrationNode after run (in memory, not saved)."""

    def __init__(self, results=None, state_updates=None, saved_folder=None):
        self.name = "16_iq_blobs"
        self.description = "IQ blobs"
        self.parameters = FakeParams()
        self.results = results if results is not None else {"fit_results": {"q0": {"readout_fidelity": 0.93, "ge_threshold": 0.002, "success": True}}}
        self.outcomes = {"q0": Outcome("successful")}
        self.state_updates = state_updates if state_updates is not None else {
            "#/qubits/q0/resonator/operations/readout/threshold": {"key": "#/qubits/q0/resonator/operations/readout/threshold",
                                                                   "attr": "threshold", "old": 0.001, "new": 0.002},
            "#/qubits/q0/T1": {"old": 1.0e-5, "new": 1.2e-5},
            "#/qubits/q0/xy/operations/x180/amplitude": {"old": 0.1, "new": 0.12},
            "#/qubit_pairs/q0-q1/gates/CZ/fidelity": {"old": None, "new": 0.97},
        }
        self.run_start = datetime(2026, 5, 13, 11, 27, 40, tzinfo=timezone.utc)
        self.snapshot_idx = 7
        self.machine = None
        self.storage_manager = None
        if saved_folder is not None:
            class DH:
                path = saved_folder

            class SM:
                data_handler = DH()

            self.storage_manager = SM()


FakeNode.__module__ = "qualibrate.core.qualibration_node"


def test_parse_reference_and_sniff(tmp_path, cfg):
    assert parse_reference("#/qubits/q0/xy/operations/x180/amplitude") == ("q0", "xy.operations.x180.amplitude")
    assert parse_reference("#/qubit_pairs/q0-q1/gates/CZ/fidelity") == ("q0_q1", "gates.CZ.fidelity")
    assert parse_reference("#/qubits/3/T1") == ("q3", "T1") and parse_reference("#/octaves/o1/x") is None
    node = write_node(tmp_path / "data")
    assert ADAPTER.sniff(node, None) == 90 and ADAPTER.sniff(node.parent, None) == 0
    assert ADAPTER.sniff(FakeNode(), None) == 90 and ADAPTER.sniff(object(), None) == 0
    assert find_adapter(node).name == "qualibrate"


def test_build_from_folder(tmp_path, cfg):
    node = write_node(tmp_path / "data")
    rec = ADAPTER.build(node, ctx(cfg))
    assert rec.name == "16_iq_blobs" and rec.stack == "qualibrate" and rec.qpu == "qpu_test" and rec.targets == ["q0"]
    assert rec.status == "success" and rec.description.startswith("Measure IQ blobs")
    assert rec.started_at.isoformat() == "2026-05-13T11:27:40.123000+04:00" and rec.finished_at.isoformat().startswith("2026-05-13T11:28:25.456")
    assert rec.parameters == {"num_shots": 2000, "qubits": ["q0"], "reset_type": "thermal"}
    assert rec.native.id == "#2" and rec.native.extra["parents"] == [1] and rec.native.extra["project"] == "TII-1Q"
    rows = {(r.element_id, r.quantity): r.value for r in rec.results}
    assert rows[("q0", "readout_fidelity")] == 0.931 and rows[("q0", "ge_threshold")] == 0.002 and ("q0", "confusion_matrix") not in rows
    assert sorted(f.name for f in rec.figures) == ["histograms", "iq_blobs"] and all(f.target == "q0" for f in rec.figures)
    assert [(d.name, d.role) for d in rec.datasets] == [("ds_raw", "raw"), ("ds_fit", "processed")]
    assert {(f.name, f.subdir) for f in rec.files if f.role == "platform"} == {("state.json", "after"), ("wiring.json", "after")}
    assert rec.updates == [] and rec.attribution == "none" and any("state_updates" in w for w in rec.warnings)
    assert ADAPTER.build(write_node(tmp_path / "data", idx=3, outcome="failed"), ctx(cfg)).status == "failed"
    assert ADAPTER.build(write_node(tmp_path / "data", idx=4, with_fit=False), ctx(cfg)).datasets[0].name == "ds_raw"


def test_updates_from_memory_and_from_parent_state(tmp_path, cfg):
    rec = ADAPTER.build(FakeNode(), ctx(cfg))
    assert rec.native.extra["in_memory"] and rec.attribution == "explicit" and rec.native.id == "#7"
    ups = {u.native_name: u for u in rec.updates}
    thr = ups["#/qubits/q0/resonator/operations/readout/threshold"]
    assert thr.element_id == "q0" and thr.parameter_name is None and thr.value == 0.002 and thr.previous == 0.001
    assert ups["#/qubits/q0/T1"].parameter_name == "qoi.t1" and ups["#/qubits/q0/T1"].value == 1.2e-5 and ups["#/qubits/q0/T1"].unit == "s"
    assert ups["#/qubits/q0/xy/operations/x180/amplitude"].parameter_name == "rxy.amp180"
    cz = ups["#/qubit_pairs/q0-q1/gates/CZ/fidelity"]
    assert cz.element_id == "q0_q1" and cz.parameter_name == "qoi.cz_fidelity_irb" and cz.previous is None
    assert [u.parameter_name for u in rec.mapped_updates()] == ["qoi.t1", "rxy.amp180", "qoi.cz_fidelity_irb"]
    assert rec.results[0].quantity == "readout_fidelity"

    # saved node object: the folder is used, the in-memory state_updates give the updates
    folder = write_node(tmp_path / "data", idx=2)
    rec2 = ADAPTER.build(FakeNode(saved_folder=folder), ctx(cfg))
    assert rec2.native.path == str(folder) and len(rec2.updates) == 4 and rec2.figures

    # folder only, compared with the parent node's state
    write_node(tmp_path / "data", idx=1, name="15_readout", hms="110000", prev_threshold=0.001)
    rec3 = ADAPTER.build(folder, ctx(cfg, diff_prev_state=True))
    assert rec3.attribution == "diff"
    assert [(u.native_name, u.previous, u.value) for u in rec3.updates] == [("#/qubits/q0/resonator/operations/readout/threshold", 0.001, 0.002)]


def test_publish_node_end_to_end(tmp_path, cfg):
    node = write_node(tmp_path / "data")
    saved = publish(node, config=cfg, push=False, register=False)
    assert saved.action == "created" and saved.key.startswith("qpu_test/20260513/") and saved.key.endswith("-16_iq_blobs")
    paths = {f.path for f in saved.manifest.files}
    assert {"raw/ds_raw.h5", "processed/ds_fit.h5", "figures/iq_blobs.png", "figures/histograms.png", "platform/after/state.json",
            "platform/after/wiring.json", "native/node.json", "results/results.json"} <= paths
    assert saved.manifest.updates is None and saved.manifest.status == "success"
    mem = publish(FakeNode(), config=cfg, push=False, register=False)
    assert mem.manifest.updates.n == 4 and mem.manifest.updates.attribution == "explicit" and mem.id != saved.id
