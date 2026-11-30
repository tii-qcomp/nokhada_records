import json
from typing import Any

import httpx
import pytest

from nokhada_records.dashboard import DashboardError, DashboardSync, points_from_updates
from nokhada_records.model import ParameterUpdate
from nokhada_records.writer import save


class FakeDashboard:
    """An httpx MockTransport standing in for the dashboard; records every request."""

    def __init__(self, *, fail_first: int = 0, status: int = 200, catalog=None):
        self.requests: list[tuple[str, str, dict | None]] = []
        self.auth_headers: list[str | None] = []
        self.fail_first = fail_first
        self.status = status
        self.catalog = catalog if catalog is not None else [{"canonical_name": "qoi.t1", "unit": "s"}]
        self.known: set[tuple[str, str]] = set()
        self.state: dict[tuple[str, str], Any] = {}             # (element, canonical) -> value served by /latest
        self.queries: list[dict] = []
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        self.auth_headers.append(request.headers.get("authorization"))
        self.queries.append(dict(request.url.params))
        if self.fail_first > 0:
            self.fail_first -= 1
            return httpx.Response(503, json={"detail": "busy"})
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": "nope"})
        if request.url.path == "/api/v1/telemetry/parameters":
            return httpx.Response(200, json={"parameters": self.catalog})
        if request.url.path == "/api/v1/experiments/":
            key = (body["qpu_id"], body["experiment_id"])
            created = key not in self.known
            self.known.add(key)
            return httpx.Response(200, json={"created": created, **{k: body[k] for k in ("qpu_id", "experiment_id")}})
        if request.url.path == "/api/v1/telemetry/":
            return httpx.Response(200, json={"accepted": len(body["points"]), "changed": len(body["points"])})
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path.startswith("/api/v1/telemetry/") and request.url.path.endswith("/latest"):
            want = request.url.params.get("element")
            rows = [{"element_id": e, "parameter": p, "value": v, "unit": None, "confidence": None,
                     "time_tag": "2026-02-28T09:00:00Z", "experiment_id": "earlier"}
                    for (e, p), v in self.state.items() if not want or e in want.split(",")]
            return httpx.Response(200, json={"parameters": rows, "count": len(rows)})
        return httpx.Response(404, json={"detail": "Not Found"})


@pytest.fixture
def fake():
    return FakeDashboard()


def test_register_and_push(store, record, dash_cfg, fake):
    saved = save(record, store, tz="UTC")
    with DashboardSync(dash_cfg, transport=fake.transport) as sync:
        res = sync.register(saved)
        assert res["created"] is True
        n = sync.push_updates(saved, record.updates)
    assert n == 1
    reg = next(b for m, p, b in fake.requests if p == "/api/v1/experiments/")
    assert reg["qpu_id"] == "qpu_test" and reg["experiment_id"] == saved.id
    assert reg["location"] == {"path": saved.key, "root": str(store.root)}
    assert reg["summary"]["parameters"] == ["qoi.t1"] and reg["summary"]["n_figures"] == 1
    tel = next(b for m, p, b in fake.requests if p == "/api/v1/telemetry/")
    assert tel["experiment_id"] == saved.id and tel["qpu_id"] == "qpu_test"
    assert tel["time_tag"] == "2026-03-01T10:16:02.500Z"                    # finished_at
    assert tel["points"] == [{"parameter_name": "qoi.t1", "value": 14.1e-6, "element_id": "q0"}]
    assert fake.auth_headers and all(h == "Bearer qpumcp_test_token_0000" for h in fake.auth_headers)


def test_passthrough_and_point_shape():
    ups = [ParameterUpdate(element_id="q0", parameter_name="qoi.t1", value=1e-5, unit="s", confidence=0.9),
           ParameterUpdate(element_id="q1", parameter_name=None, native_name="native.x", value=3)]
    assert points_from_updates(ups) == [{"parameter_name": "qoi.t1", "value": 1e-5, "element_id": "q0", "confidence": 0.9, "_unit": "s"}]
    assert [p["parameter_name"] for p in points_from_updates(ups, passthrough=True)] == ["qoi.t1", "native.x"]


def test_retries_then_succeeds_and_4xx_raises(store, record, dash_cfg):
    fake = FakeDashboard(fail_first=2)
    saved = save(record, store, tz="UTC")
    import nokhada_records.dashboard as dmod
    old = dmod._RETRY_DELAYS
    dmod._RETRY_DELAYS = (0, 0, 0)
    try:
        with DashboardSync(dash_cfg, transport=fake.transport) as sync:
            assert sync.register(saved)["created"] is True
        bad = FakeDashboard(status=422)
        with DashboardSync(dash_cfg, transport=bad.transport) as sync:
            with pytest.raises(DashboardError) as exc:
                sync.register(saved)
            assert exc.value.status == 422 and "nope" in str(exc.value)
    finally:
        dmod._RETRY_DELAYS = old
    assert sum(1 for m, p, b in fake.requests if p == "/api/v1/experiments/") == 3


def test_unit_mismatch_only_warns(store, record, dash_cfg, caplog):
    fake = FakeDashboard(catalog=[{"canonical_name": "qoi.t1", "unit": "us"}])
    saved = save(record, store, tz="UTC")
    with DashboardSync(dash_cfg, transport=fake.transport) as sync, caplog.at_level("WARNING", logger="nokhada_records.dashboard"):
        assert sync.push_updates(saved, record.updates) == 1
    assert any("differs" in r.message for r in caplog.records)
    tel = next(b for m, p, b in fake.requests if p == "/api/v1/telemetry/")
    assert "_unit" not in tel["points"][0]


def test_requires_url_and_token(cfg):
    with pytest.raises(DashboardError):
        DashboardSync(cfg)
