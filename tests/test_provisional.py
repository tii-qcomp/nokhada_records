"""Provisional records (published while the run was open) are finalised by the complete record, keeping their figures."""

from nokhada_records.adapters.base import AdapterContext
from nokhada_records.adapters.qibocal import ADAPTER
from nokhada_records.writer import save
from tests.conftest import make_record, png_bytes
from tests.fixtures.gen_qibocal import write_run
from tests.test_adapter_qibocal import FakeCompleted


def test_provisional_record_is_replaced_and_keeps_its_figures(store):
    provisional = make_record()
    provisional.extra["provisional"] = True
    provisional.updates.clear()
    first = save(provisional, store, tz="UTC")
    assert first.action == "created" and first.manifest.extra["provisional"] is True and first.manifest.updates is None
    assert first.manifest.files_by_role("figure")[0].path == "figures/t1_q0.png"

    final = make_record()                      # same experiment, now with updates but no figures (as a qibocal folder gives)
    final.figures.clear()
    second = save(final, store, tz="UTC")      # default on_exist="skip" still finalises a provisional record
    assert second.action == "updated" and second.id == first.id and not second.manifest.extra.get("provisional")
    assert second.manifest.updates.n == 2
    figs = second.manifest.files_by_role("figure")
    assert [f.path for f in figs] == ["figures/t1_q0.png"] and (second.path / "figures" / "t1_q0.png").read_bytes() == png_bytes()
    third = save(make_record(), store, tz="UTC")
    assert third.action == "skipped"           # a final record is not touched again

    # a provisional record never replaces a final one
    again = make_record()
    again.extra["provisional"] = True
    assert save(again, store, tz="UTC").action == "skipped"


def test_qibocal_ids_match_between_session_object_and_run_folder(tmp_path, cfg):
    run = write_run(tmp_path / "r", with_new_platform=False)         # the run is still open
    ctx = AdapterContext(config=cfg, qpu=None, tz="UTC", opts={})
    live = ADAPTER.build(FakeCompleted(run / "data" / "t1-0"), ctx)
    assert live.extra["provisional"] is True and live.id and live.updates == []
    (run / "new_platform").mkdir()
    for name in ("parameters.json", "calibration.json"):
        (run / "new_platform" / name).write_text((run / "platform" / name).read_text())
    later = ADAPTER.build(run / "data" / "t1-0", ctx)                 # the run closed: new_platform/ exists
    assert later.id == live.id and later.extra["provisional"] is False
    assert later.started_at == live.started_at
