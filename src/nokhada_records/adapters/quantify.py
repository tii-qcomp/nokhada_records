"""
Quantify adapter: a ``BaseAnalysis`` (quantify-core / the unified ``quantify`` package /
``scqt_tools.ProtocolAnalysis``), a TUID or an experiment container -> ``ExperimentRecord``.

An experiment container is ``<datadir>/<YYYYMMDD>/<TUID>-<name>/``::

    dataset.hdf5                         raw xarray dataset            -> raw/dataset.h5 (recompressed)
    snapshot.json(.bz2|.gz|.xz)          QCoDeS snapshot (~1.6 MB)     -> platform/snapshot.json.gz + platform/device.json
    analysis_<Class>/
        dataset_processed.hdf5           -> processed/<Class>.dataset_processed.h5
        quantities_of_interest.json      -> results rows (UFloat -> value/error; fit params -> kind=fit) + a copy
        fit_results/<fit>.txt            -> processed/<Class>/fit_results/
        figs_mpl/<fig>.png|.svg          -> figures/ (SVG kept as the PNG's alternate)

Quantify records no "parameter updates" itself; they come from the caller::

    publish(analysis, updates=[{"element_id": "q0", "parameter_name": "qoi.t1", "value": 1.4e-5}])
    publish(analysis, connector=quantify_connector)      # nokhada_client Connector: pending_points()
    publish(analysis, before=state_a, after=state_b)     # {(element, "<submodule>.<param>"): value} dicts
    publish(analysis, qoi_updates=True)                  # map the quantities of interest (T1 -> qoi.t1, …)

Options: ``datadir`` (where to find a TUID), ``device`` (a live QuantumDevice: its YAML goes to
platform/device.yaml), ``name``/``qpu`` overrides.
"""

from __future__ import annotations

import bz2
import gzip
import json
import lzma
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from nokhada_records.adapters.base import AdapterContext, as_dir, class_names, has_files, module_prefix, package_versions
from nokhada_records.ids import element_id, is_tuid, tuid_name, tuid_prefix, tuid_to_datetime
from nokhada_records.jsonsafe import jsonsafe
from nokhada_records.mapping import canonicalise
from nokhada_records.model import NativeRef
from nokhada_records.record import ExperimentRecord

DATASET = "dataset.hdf5"
SNAPSHOT = "snapshot.json"
QOI = "quantities_of_interest.json"
PROCESSED = "dataset_processed.hdf5"
_TARGET_SUFFIX = re.compile(r"^(?P<q>.+?)_(?P<el>q\d+(?:_q\d+)?)$")
_TARGET_TOKEN = re.compile(r"\b(q\d+(?:[-_]q\d+)?)\b")
_SKIP_QOI = {"fit_success", "fit_msg", "fit_result"}
_PACKAGES = ("quantify-core", "quantify-scheduler", "quantify", "qblox-scheduler", "scqt_tools")


class QuantifyAdapter:
    name = "quantify"

    # ── sniff ────────────────────────────────────────────────────────────
    def sniff(self, obj: Any, type_name: Optional[str]) -> int:
        if type_name:
            return 100 if type_name.lower() == self.name else 0
        if isinstance(obj, str) and is_tuid(obj.strip()):
            return 80
        d = as_dir(obj)
        if d is not None:
            if tuid_prefix(d.name) and (has_files(d, DATASET) or has_files(d, SNAPSHOT) or any(d.glob("analysis_*"))):
                return 90
            if d.name.startswith("analysis_") and tuid_prefix(d.parent.name):
                return 85
            return 0
        if isinstance(obj, (str, Path, bytes)):
            return 0
        names = class_names(obj)
        if "BaseAnalysis" in names or "ProtocolAnalysis" in names:
            return 90
        if module_prefix(obj) in ("quantify", "quantify_core", "scqt_tools") and hasattr(obj, "tuid"):
            return 70
        return 0

    # ── build ────────────────────────────────────────────────────────────
    def build(self, obj: Any, ctx: AdapterContext) -> ExperimentRecord:
        container, analysis = self._resolve(obj, ctx)
        tuid = tuid_prefix(container.name) or (str(getattr(analysis, "tuid", "")) if analysis is not None else "")
        if not is_tuid(tuid):
            raise ValueError(f"{container} is not a Quantify experiment container (no TUID in its name)")
        name = ctx.opt("name") or tuid_name(container.name) or getattr(analysis, "name", None) or "quantify experiment"
        rec = ExperimentRecord(name=str(name), qpu=ctx.qpu or ctx.config.qpu or _qpu_from_path(container) or "",
                               stack="quantify", id=tuid, started_at=tuid_to_datetime(tuid, ctx.tz),
                               finished_at=_newest_mtime(container), stack_versions=package_versions(*_PACKAGES),
                               native=NativeRef(id=tuid, path=str(container), extra={}))
        rec.adapter = self.name
        for tok in _TARGET_TOKEN.findall(str(name)):
            rec.add_target(tok.replace("-", "_"))

        self._datasets(rec, container)
        analyses = sorted(p for p in container.glob("analysis_*") if p.is_dir())
        rec.native.extra["analyses"] = [a.name[len("analysis_"):] for a in analyses]
        for adir in analyses:
            self._analysis(rec, adir, multi=len(analyses) > 1)
        self._platform(rec, container, ctx)
        self._updates(rec, ctx)
        if not rec.datasets and not rec.results and not rec.figures:
            rec.warn("empty container: no dataset, analysis results or figures found")
        return rec

    # ── resolution ───────────────────────────────────────────────────────
    def _resolve(self, obj: Any, ctx: AdapterContext) -> tuple[Path, Any]:
        d = as_dir(obj)
        if d is not None:
            if d.name.startswith("analysis_") and tuid_prefix(d.parent.name):
                return d.parent, None
            return d, None
        if isinstance(obj, str):
            return self._locate(obj.strip(), ctx), None
        analysis = obj
        tuid = str(getattr(analysis, "tuid", "") or "")
        adir = getattr(analysis, "analysis_dir", None)
        if adir:
            p = Path(str(adir))
            if tuid_prefix(p.parent.name):
                return p.parent, analysis
        if not is_tuid(tuid):
            raise ValueError("the analysis object has no TUID; pass the experiment folder instead")
        return self._locate(tuid, ctx), analysis

    def _locate(self, tuid: str, ctx: AdapterContext) -> Path:
        datadir = ctx.opt("datadir") or _quantify_datadir()
        if not datadir:
            raise ValueError(f"cannot locate TUID {tuid}: pass datadir=... (quantify's data directory)")
        root = Path(datadir)
        # quantify's own layout <datadir>/<day>/<TUID>-name and the TII NAS layout <datadir>/<qpu>/<day>/<TUID>-name
        days = [root / tuid[:8]] + sorted(p for p in root.glob(f"*/{tuid[:8]}") if p.is_dir()) if root.is_dir() else []
        for day in days:
            if day.is_dir():
                for cand in sorted(day.iterdir()):
                    if cand.is_dir() and cand.name.startswith(tuid):
                        return cand
        raise FileNotFoundError(f"no experiment container for {tuid} under {datadir}")

    # ── content ──────────────────────────────────────────────────────────
    def _datasets(self, rec: ExperimentRecord, container: Path) -> None:
        ds = container / DATASET
        if ds.is_file():
            rec.add_dataset(ds, "dataset", role="raw")
            attrs = _dataset_attrs(ds)
            if attrs:
                rec.parameters.update({k: v for k, v in attrs.items() if k not in ("tuid",)})
                for key in ("name", "experiment_name"):
                    if not rec.name and attrs.get(key):
                        rec.name = str(attrs[key])

    def _analysis(self, rec: ExperimentRecord, adir: Path, *, multi: bool) -> None:
        cls = adir.name[len("analysis_"):]
        processed = adir / PROCESSED
        if processed.is_file():
            rec.add_dataset(processed, f"{cls}.dataset_processed" if multi else "dataset_processed", role="processed",
                            title=f"{cls} processed dataset")
        fits = adir / "fit_results"
        if fits.is_dir():
            for f in sorted(fits.iterdir()):
                if f.is_file():
                    rec.add_file(f, role="processed", subdir=f"{cls}/fit_results", name=f.name)
        qoi_path = adir / QOI
        if qoi_path.is_file():
            try:
                qoi = json.loads(qoi_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                rec.warn(f"{adir.name}/{QOI} unreadable: {exc}")
                qoi = {}
            if qoi:
                rec.add_file(qoi_path, role="processed", subdir=cls, name=QOI)
                self._qoi_rows(rec, qoi, cls)
        figs = adir / "figs_mpl"
        if figs.is_dir():
            pngs = {p.stem: p for p in figs.glob("*.png")}
            svgs = {p.stem: p for p in figs.glob("*.svg")}
            for stem in sorted(set(pngs) | set(svgs)):
                src = pngs.get(stem) or svgs[stem]
                target = _target_of(stem, rec)
                fig_name = f"{cls}_{stem}" if multi else stem
                rec.add_figure(src, fig_name, target=target, title=f"{stem} ({cls})" if multi else stem)

    def _qoi_rows(self, rec: ExperimentRecord, qoi: dict, cls: str) -> None:
        if qoi.get("fit_success") is False and rec.status == "unknown":
            rec.status = "failed"
            rec.error = rec.error or str(qoi.get("fit_msg") or "fit failed")
        elif qoi.get("fit_success") is True and rec.status == "unknown":
            rec.status = "success"
        default_target = rec.targets[0] if len(rec.targets) == 1 else ""
        for key, value in qoi.items():
            if key in _SKIP_QOI:
                continue
            quantity, target = _split_target(key)
            target = target or default_target
            if isinstance(value, dict) and value.get("__dtype__") == "UFloat":
                rec.add_result(target, quantity, _num(value.get("nominal_value")), error=_num(value.get("std_dev")))
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                rec.add_result(target, quantity, _num(value))
            elif isinstance(value, str) and len(value) < 200:
                rec.add_result(target, quantity, value, kind="result")
            # arrays / matrices stay in the copied quantities_of_interest.json
            if target:
                rec.add_target(target)
        fit_result = qoi.get("fit_result")
        if isinstance(fit_result, dict):
            for model, res in fit_result.items():
                params = (res or {}).get("params") if isinstance(res, dict) else None
                if not isinstance(params, dict):
                    continue
                m_name, m_target = _split_target(model)
                for pname, p in params.items():
                    if isinstance(p, dict) and "value" in p:
                        rec.add_result(m_target or default_target, f"{m_name}.{pname}", _num(p.get("value")),
                                       error=_num(p.get("stderr")), kind="fit")

    def _platform(self, rec: ExperimentRecord, container: Path, ctx: AdapterContext) -> None:
        snap = _find_snapshot(container)
        if snap is not None:
            rec.add_platform(snap, name="snapshot.json" if snap.suffix == ".json" else snap.name, gzip=snap.suffix == ".json")
            device = _device_subtree(snap)
            if device is not None:
                rec.add_platform(device, name="device.json")
        dev = ctx.opt("device")
        if dev is not None:
            data = _device_yaml(dev)
            if data is not None:
                rec.add_platform(data, name="device.yaml")
            else:
                rec.warn("device: could not export the QuantumDevice to YAML")

    def _updates(self, rec: ExperimentRecord, ctx: AdapterContext) -> None:
        explicit = ctx.opt("updates")
        if explicit:
            for u in explicit:
                _add_update(rec, u)
            rec.attribution = "explicit"
            return
        connector = ctx.opt("connector")
        if connector is not None and hasattr(connector, "pending_points"):
            for p in connector.pending_points():
                _add_update(rec, p)
            rec.attribution = "connector"
            return
        before, after = ctx.opt("before"), ctx.opt("after")
        if isinstance(after, dict):
            before = before or {}
            for key, value in after.items():
                if key in before and before[key] == value:
                    continue
                elem, pname = key if isinstance(key, tuple) else ("", str(key))
                rec.add_update(elem, str(pname), value, previous=before.get(key))
            rec.attribution = "diff"
            return
        if ctx.opt("qoi_updates"):
            for row in rec.results:
                if row.kind != "qoi":
                    continue
                m = canonicalise("quantify", row.quantity)
                if m.canonical:
                    rec.add_update(row.element_id, m.canonical, m.convert(row.value), unit=m.unit or row.unit,
                                   native_name=row.quantity)
            rec.attribution = "task" if rec.updates else "none"
            return
        rec.warn("no parameter updates: Quantify records none; pass updates=, connector=, before=/after= or qoi_updates=True")


# ── helpers ──────────────────────────────────────────────────────────────────

def _num(v: Any) -> Any:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return f


def _split_target(key: str) -> tuple[str, str]:
    m = _TARGET_SUFFIX.match(key)
    if m:
        return m.group("q"), element_id(m.group("el"))
    return key, ""


def _target_of(stem: str, rec: ExperimentRecord) -> Optional[str]:
    _, target = _split_target(stem)
    if target:
        return target
    return rec.targets[0] if len(rec.targets) == 1 else None


def _newest_mtime(container: Path) -> Optional[datetime]:
    newest = 0.0
    for p in container.rglob("*"):
        try:
            if p.is_file():
                newest = max(newest, p.stat().st_mtime)
        except OSError:
            continue
    return datetime.fromtimestamp(newest, tz=timezone.utc) if newest else None


def _qpu_from_path(container: Path) -> Optional[str]:
    """``<datadir>/<qpu>/<YYYYMMDD>/<TUID>-name`` (TII layout): the folder above the day folder."""
    day = container.parent
    if re.fullmatch(r"\d{8}", day.name) and day.parent.name and not re.fullmatch(r"\d{8}", day.parent.name):
        cand = day.parent.name
        if cand.lower() not in ("quantify-data", "data", "experiments", "01_experiments"):
            return cand
    return None


def _quantify_datadir() -> Optional[str]:
    for mod in ("quantify.data.handling", "quantify_core.data.handling"):
        try:
            handling = __import__(mod, fromlist=["get_datadir"])
            return str(handling.get_datadir())
        except Exception:
            continue
    return os.environ.get("QUANTIFY_DATADIR")


def _find_snapshot(container: Path) -> Optional[Path]:
    for name in (SNAPSHOT, SNAPSHOT + ".bz2", SNAPSHOT + ".gz", SNAPSHOT + ".xz"):
        p = container / name
        if p.is_file():
            return p
    return None


def _read_snapshot(path: Path) -> Optional[dict]:
    opener = {".bz2": bz2.open, ".gz": gzip.open, ".xz": lzma.open}.get(path.suffix, open)
    try:
        with opener(path, "rb") as fp:                        # type: ignore[operator]
            return json.loads(fp.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def _device_subtree(path: Path) -> Optional[dict]:
    """
    The QuantumDevice of a QCoDeS snapshot with its elements and edges, without the instruments.

    quantify-scheduler's ``QuantumDevice`` lists its elements and edges as parameters (name lists);
    each element / edge is its own instrument at the top level of the snapshot, so the compact
    platform description is the device instrument plus those instruments.
    """
    snap = _read_snapshot(path)
    if not isinstance(snap, dict):
        return None
    instruments = snap.get("instruments") or {}
    for name, inst in instruments.items():
        if not isinstance(inst, dict):
            continue
        cls = str(inst.get("__class__", ""))
        params = inst.get("parameters") or {}
        subs = inst.get("submodules") or {}
        if not ("QuantumDevice" in cls or {"elements", "edges"} <= set(params) or {"elements", "edges"} <= set(subs)):
            continue
        device: dict[str, Any] = {"name": name, "device": inst, "elements": {}, "edges": {}}
        for kind in ("elements", "edges"):
            listed = params.get(kind)
            names = listed.get("value") if isinstance(listed, dict) else listed
            if isinstance(names, (list, tuple)):
                for el in names:
                    if isinstance(el, str) and isinstance(instruments.get(el), dict):
                        device[kind][el] = instruments[el]
            elif isinstance(subs.get(kind), dict):
                device[kind] = subs[kind]
        return jsonsafe(device)
    return None


def _device_yaml(device: Any) -> Optional[bytes]:
    tmp = Path(tempfile.mkdtemp(prefix="nokhada_records_dev_"))
    try:
        if hasattr(device, "to_yaml_file"):
            out = device.to_yaml_file(str(tmp))
            p = Path(str(out)) if out else next(iter(tmp.glob("*.yaml")), None)
            return p.read_bytes() if p and p.is_file() else None
        if hasattr(device, "to_yaml"):
            text = device.to_yaml()
            return text.encode("utf-8") if isinstance(text, str) else text
    except Exception:
        return None
    finally:
        for p in tmp.glob("*"):
            p.unlink(missing_ok=True)
        tmp.rmdir()
    return None


def _dataset_attrs(path: Path) -> dict:
    try:
        import xarray as xr
    except ImportError:
        return {}
    for engine in ("h5netcdf", "netcdf4", None):
        try:
            with xr.open_dataset(path, engine=engine) as ds:
                return jsonsafe(dict(ds.attrs))
        except Exception:
            continue
    return {}


def _add_update(rec: ExperimentRecord, u: Any) -> None:
    if isinstance(u, dict):
        rec.add_update(u.get("element_id", ""), u.get("parameter_name"), u.get("value"), previous=u.get("previous"),
                       unit=u.get("unit"), confidence=u.get("confidence"), native_name=u.get("native_name"))
    else:                                                      # nokhada_client.TelemetryPoint or similar
        rec.add_update(getattr(u, "element_id", ""), getattr(u, "parameter_name", None), getattr(u, "value", None),
                       confidence=getattr(u, "confidence", None))


ADAPTER = QuantifyAdapter()
