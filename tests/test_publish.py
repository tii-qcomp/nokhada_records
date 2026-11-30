import pytest

import nokhada_records.api as api
from nokhada_records import load, publish
from nokhada_records.dashboard import DashboardError, DashboardSync
from nokhada_records.registry import NoAdapter
from tests.conftest import make_record
from tests.test_dashboard import FakeDashboard


@pytest.fixture
def fake(monkeypatch):
    fake = FakeDashboard()
    monkeypatch.setattr(api, "DashboardSync", lambda cfg: DashboardSync(cfg, transport=fake.transport))
    return fake


def test_publish_writes_registers_and_pushes_once(dash_cfg, fake):
    saved = publish(make_record(), config=dash_cfg)
    assert saved.action == "created" and saved.registered and saved.pushed == 1 and not saved.warnings
    again = publish(make_record(), config=dash_cfg)
    assert again.action == "skipped" and again.registered and again.pushed == 0
    forced = publish(make_record(), config=dash_cfg, force_push=True)
    assert forced.pushed == 1
    paths = [p for _, p, _ in fake.requests]
    assert paths.count("/api/v1/experiments/") == 3 and paths.count("/api/v1/telemetry/") == 2
    assert load(saved.path).manifest.id == saved.id
    assert load(saved.id, root=dash_cfg.root, qpu="qpu_test").key == saved.key


def test_without_dashboard_the_record_is_still_written(cfg):
    saved = publish(make_record(), config=cfg)
    assert saved.action == "created" and not saved.registered and saved.pushed == 0
    assert any("not configured" in w for w in saved.warnings)
    assert (saved.path / "manifest.json").is_file()
    assert publish(make_record(), config=cfg, push=False, register=False, on_exist="update").warnings == []


def test_dashboard_failures_warn_unless_strict(dash_cfg, monkeypatch):
    broken = FakeDashboard(status=500)
    import nokhada_records.dashboard as dmod
    monkeypatch.setattr(dmod, "_RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(api, "DashboardSync", lambda cfg: DashboardSync(cfg, transport=broken.transport))
    saved = publish(make_record(), config=dash_cfg)
    assert saved.action == "created" and not saved.registered and saved.pushed == 0
    assert len(saved.warnings) == 2 and "registration failed" in saved.warnings[0] and "push failed" in saved.warnings[1]
    with pytest.raises(DashboardError):
        publish(make_record(name="other"), config=dash_cfg, strict=True)


def test_qpu_from_config_and_override(cfg, fake, dash_cfg):
    rec = make_record()
    rec.qpu = ""
    saved = publish(rec, config=dash_cfg)
    assert saved.manifest.qpu == "qpu_test"
    saved2 = publish(make_record(), config=dash_cfg, qpu="qpu_other")
    assert saved2.manifest.qpu == "qpu_other" and saved2.key.startswith("qpu_other/")


def test_dry_run_and_list_input(cfg):
    out = publish([make_record(), make_record(name="second")], config=cfg, dry_run=True)
    assert isinstance(out, list) and [s.action for s in out] == ["dry-run", "dry-run"]
    assert not list(__import__("pathlib").Path(cfg.root).rglob("manifest.json")) if __import__("pathlib").Path(cfg.root).exists() else True


def test_unknown_objects_and_existing_records_are_rejected(cfg, tmp_path):
    with pytest.raises(NoAdapter):
        publish(object(), config=cfg)
    saved = publish(make_record(), config=cfg, push=False, register=False)
    with pytest.raises(ValueError):
        publish(saved.path, config=cfg)


def test_sync_record_reregisters_and_pushes_from_disk(cfg, dash_cfg, fake):
    saved = publish(make_record(), config=cfg, push=False, register=False)
    assert not saved.registered
    api.sync_record(saved, config=dash_cfg)
    assert saved.registered and saved.pushed == 1
    tel = next(b for _, p, b in fake.requests if p == "/api/v1/telemetry/")
    assert tel["points"][0]["parameter_name"] == "qoi.t1"


def test_missing_previous_is_taken_from_the_dashboard(dash_cfg, fake):
    fake.catalog.append({"canonical_name": "clock_freqs.f01", "aliases": ["f01"], "unit": "Hz"})
    fake.state = {("q0", "qoi.t1"): 1.39e-5, ("q0", "clock_freqs.f01"): 5.01e9, ("q1", "qoi.t1"): 2e-5}
    rec = make_record()
    rec.updates = []
    rec.add_update("q0", "qoi.t1", 14.1e-6, unit="s")                 # no previous: looked up
    rec.add_update("q0", "f01", 5.02e9)                               # an alias: resolved through the catalog
    rec.add_update("q0", "qoi.t2", 3e-5, previous=2.9e-5)             # given: kept
    rec.add_update("q1", "rxy.amp180", 0.3)                           # unknown to the dashboard: stays empty
    rec.add_update("q1", None, 42, native_name="weird")               # unmapped: untouched
    saved = publish(rec, config=dash_cfg)
    assert [u.previous for u in saved.updates()] == [1.39e-5, 5.01e9, 2.9e-5, None, None]
    assert not saved.warnings and saved.pushed == 4
    (method, path, _), query = next((r, q) for r, q in zip(fake.requests, fake.queries) if r[1].endswith("/latest"))
    assert method == "GET" and path == "/api/v1/telemetry/qpu_test/latest"
    assert query == {"element": "q0,q1", "as_of": "2026-03-01T10:15:30.123Z"}       # the state before the experiment
    seen = len(fake.requests)
    offline = make_record(name="offline")
    offline.updates = []
    offline.add_update("q0", "qoi.t1", 1e-5)
    publish(offline, config=dash_cfg, push=False, register=False)                   # offline: never asks
    assert len(fake.requests) == seen


def test_previous_lookup_failure_is_only_a_warning(dash_cfg, monkeypatch):
    broken = FakeDashboard(status=500)
    import nokhada_records.dashboard as dmod
    monkeypatch.setattr(dmod, "_RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(api, "DashboardSync", lambda cfg: DashboardSync(cfg, transport=broken.transport))
    rec = make_record()
    rec.updates = []
    rec.add_update("q0", "qoi.t1", 14.1e-6)
    saved = publish(rec, config=dash_cfg)
    assert saved.action == "created" and saved.updates()[0].previous is None
    assert [w.split(":")[0] for w in saved.warnings] == ["previous values not looked up", "registration failed",
                                                        "telemetry push failed"]
