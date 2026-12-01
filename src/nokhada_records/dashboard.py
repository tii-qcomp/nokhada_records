"""
Talk to Nokhada, the QPU Resource Management dashboard: register a record and push its parameter updates.

Two REST calls, both authenticated with a write-capable personal token
(``Authorization: Bearer qpumcp_...``), the same token the telemetry SDK uses:

* ``POST /api/v1/experiments/``  registers the record (``{qpu_id, experiment_id, location, summary}``);
* ``POST /api/v1/telemetry/``    pushes the updates as telemetry points, with the record id as
  ``experiment_id`` and ``time_tag`` = the experiment's end time (so a repeated push is a no-op).

One read, ``GET /api/v1/telemetry/{qpu}/latest`` as of the experiment start, fills the ``previous``
value of the updates whose stack did not record it.

Transient failures (connection errors, 5xx, 429) are retried three times.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any, Iterable, Optional
from urllib.parse import quote

import httpx

from nokhada_records import __version__
from nokhada_records.config import Config
from nokhada_records.jsonsafe import jsonsafe
from nokhada_records.model import ParameterUpdate
from nokhada_records.timeutil import isoz, to_utc

logger = logging.getLogger("nokhada_records.dashboard")

TELEMETRY = "/api/v1/telemetry/"
EXPERIMENTS = "/api/v1/experiments/"
PARAMETERS = "/api/v1/telemetry/parameters"
LATEST = "/api/v1/telemetry/{qpu}/latest"
BATCH = 500
_RETRY_DELAYS = (0.5, 1.5, 4.0)
_NORM_RE = re.compile(r"[^a-z0-9.]+")           # the dashboard's alias normalisation (T1 == t_1 == t1)


class DashboardError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None, detail: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail


class DashboardSync:
    """One dashboard connection (``with DashboardSync(cfg) as sync:``)."""

    def __init__(self, cfg: Config, *, transport: Optional[httpx.BaseTransport] = None) -> None:
        if not cfg.dashboard_url or not cfg.token:
            raise DashboardError("dashboard URL and token are required (nokhada-records configure --dashboard ... --token ...)")
        self.cfg = cfg
        self.base_url = cfg.dashboard_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, timeout=cfg.timeout_s, verify=cfg.verify_tls,
                                    transport=transport,
                                    headers={"Authorization": f"Bearer {cfg.token}",
                                             "User-Agent": f"nokhada-records/{__version__}", "Accept": "application/json"})
        self._catalog: Optional[dict] = None

    # ── plumbing ─────────────────────────────────────────────────────────
    def _request(self, method: str, path: str, *, json: Any = None, params: Optional[dict] = None) -> Any:
        last: Optional[Exception] = None
        for delay in (*_RETRY_DELAYS, None):
            try:
                res = self._client.request(method, path, json=json, params=params)
            except httpx.TransportError as exc:
                last = DashboardError(f"{method} {path}: {exc}", None)
            else:
                if res.status_code in (429,) or res.status_code >= 500:
                    last = DashboardError(f"{method} {path}: HTTP {res.status_code}", res.status_code, _detail(res))
                elif res.status_code >= 400:
                    raise DashboardError(f"{method} {path}: HTTP {res.status_code}: {_detail_text(res)}",
                                         res.status_code, _detail(res))
                else:
                    if res.status_code == 204 or not res.content:
                        return None
                    return res.json()
            if delay is None:
                break
            time.sleep(delay)
        assert last is not None
        raise last

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "DashboardSync":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ── calls ────────────────────────────────────────────────────────────
    def catalog(self) -> dict[str, dict]:
        """``{canonical_name: entry}`` of the dashboard's parameter dictionary (cached)."""
        if self._catalog is None:
            data = self._request("GET", PARAMETERS) or {}
            params = data.get("parameters") if isinstance(data, dict) else data
            self._catalog = {p["canonical_name"]: p for p in (params or []) if isinstance(p, dict) and p.get("canonical_name")}
        return self._catalog

    def latest(self, qpu: str, *, elements: Optional[Iterable[str]] = None, as_of: Optional[datetime] = None
               ) -> dict[tuple[str, str], dict]:
        """``{(element_id, canonical_name): row}`` of the QPU's state as of *as_of* (default: now)."""
        params: dict[str, str] = {}
        ids = list(elements) if elements is not None else []
        if ids and all(ids):                           # a chip-level ("") update needs the whole state
            params["element"] = ",".join(sorted(set(ids)))
        if as_of is not None:
            params["as_of"] = isoz(to_utc(as_of, self.cfg.tz))
        data = self._request("GET", LATEST.format(qpu=quote(str(qpu), safe="")), params=params) or {}
        rows = data.get("parameters") if isinstance(data, dict) else None
        return {(r.get("element_id") or "", r["parameter"]): r
                for r in (rows or []) if isinstance(r, dict) and r.get("parameter")}

    def fill_previous(self, record: Any) -> list[str]:
        """
        Give the mapped updates of *record* (an :class:`~nokhada_records.record.ExperimentRecord`) that carry
        no ``previous`` the dashboard's value as of the experiment start, so a value this very experiment
        pushed is never taken.  Returns ``"<element> <parameter>"`` of the updates filled.
        """
        todo = [u for u in record.updates if u.parameter_name and u.previous is None]
        if not todo or not record.qpu:
            return []
        state = self.latest(record.qpu, elements=[u.element_id or "" for u in todo], as_of=record.started_at)
        names = {_norm(alias): entry["canonical_name"] for entry in self.catalog().values()
                 for alias in (entry["canonical_name"], *(entry.get("aliases") or []))}
        filled: list[str] = []
        for u in todo:
            canonical = names.get(_norm(u.parameter_name), u.parameter_name)
            row = state.get((u.element_id or "", canonical))
            if row is not None and row.get("value") is not None:
                u.previous = row["value"]
                filled.append(f"{u.element_id or 'chip'} {canonical}")
        return filled

    def register(self, saved: Any, *, summary: Optional[dict] = None) -> dict:
        """Register *saved* (a :class:`~nokhada_records.writer.SavedRecord`); returns the server's answer."""
        body = {
            "qpu_id": saved.manifest.qpu,
            "experiment_id": saved.id,
            "location": {"path": saved.key, "root": saved.root},
            "summary": jsonsafe(summary if summary is not None else saved.summary()),
        }
        res = self._request("POST", EXPERIMENTS, json=body) or {}
        logger.info("registered %s (%s)", saved.id, "created" if res.get("created", True) else "already known")
        return res

    def push_updates(self, saved: Any, updates: Iterable[ParameterUpdate], *, passthrough: bool = False,
                     time_tag: Optional[Any] = None) -> int:
        """Push the mapped updates of *saved* as telemetry; returns the number of points accepted."""
        when = time_tag or saved.manifest.finished_at or saved.manifest.started_at
        points = points_from_updates(updates, passthrough=passthrough)
        if not points:
            return 0
        self._check_units(points)
        accepted = 0
        tag = isoz(to_utc(when)) if when is not None else None
        for i in range(0, len(points), BATCH):
            body: dict[str, Any] = {"qpu_id": saved.manifest.qpu, "experiment_id": saved.id, "points": points[i:i + BATCH]}
            if tag:
                body["time_tag"] = tag
            res = self._request("POST", TELEMETRY, json=body) or {}
            accepted += int(res.get("accepted", len(body["points"])))
        logger.info("pushed %d point(s) for %s", accepted, saved.id)
        return accepted

    def _check_units(self, points: list[dict]) -> None:
        """Warn when a point's unit differs from the dashboard's; the private ``_unit`` key never leaves."""
        try:
            catalog = self.catalog()
        except DashboardError:
            catalog = {}
        for p in points:
            unit, entry = p.pop("_unit", None), catalog.get(p["parameter_name"])
            if entry and unit and entry.get("unit") and entry["unit"] != unit:
                logger.warning("%s: unit %r differs from the dashboard's %r", p["parameter_name"], unit, entry["unit"])


def _norm(name: str) -> str:
    return _NORM_RE.sub("", str(name).strip().lower())


def points_from_updates(updates: Iterable[ParameterUpdate], *, passthrough: bool = False) -> list[dict]:
    """Telemetry points for the updates that name a dashboard parameter (or any, with *passthrough*)."""
    out: list[dict] = []
    for u in updates:
        name = u.parameter_name or (u.native_name if passthrough else None)
        if not name:
            continue
        point: dict[str, Any] = {"parameter_name": name, "value": jsonsafe(u.value), "element_id": u.element_id or ""}
        if u.confidence is not None:
            point["confidence"] = u.confidence
        if u.unit:
            point["_unit"] = u.unit
        out.append(point)
    return out


def _detail(res: httpx.Response) -> Any:
    try:
        body = res.json()
    except ValueError:
        return res.text[:500]
    return body.get("detail", body) if isinstance(body, dict) else body


def _detail_text(res: httpx.Response) -> str:
    d = _detail(res)
    if isinstance(d, dict):
        return str(d.get("detail") or d)
    return str(d)[:500]
