"""
Qualibrate adapter: a ``QualibrationNode`` or its saved folder -> one record.

A saved node (``node.save()``, qualang_tools DataHandler) is::

    <storage>/<project>/<YYYY-MM-DD>/#<idx>_<name>_<HHMMSS>/
      node.json          created_at, metadata{name, description, run_start, run_end, status, data_path},
                         data{parameters{model, schema}, outcomes, quam}, id, parents
      data.json          node.results after the processors: ds_raw/ds_fit -> "./ds_raw.h5", figures -> "./figures.<name>.png",
                         fit_results {target: {...}}
      ds_raw.h5 ds_fit.h5 figures.<name>.png
      quam_state/state.json + wiring.json     the machine after the node ran

Parameter updates: Qualibrate keeps ``node.state_updates`` (``{"#/qubits/q0/T1": {"old": …, "new": …}}``)
in memory only, so a node object gives exact updates; a folder gives none unless
``diff_prev_state=True`` compares ``quam_state`` with the parent node's.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from nokhada_records.adapters.base import AdapterContext, as_dir, class_names, has_files, module_prefix, package_versions
from nokhada_records.ids import element_id
from nokhada_records.jsonsafe import jsonsafe, loads_lenient
from nokhada_records.mapping import canonicalise
from nokhada_records.mapping.quam import parse_reference
from nokhada_records.model import NativeRef
from nokhada_records.record import ExperimentRecord
from nokhada_records.timeutil import parse_iso

NODE, DATA = "node.json", "data.json"
_FOLDER = re.compile(r"^#(?P<idx>\d+)_(?P<name>.+)_(?P<hms>\d{6})$")


class QualibrateAdapter:
    name = "qualibrate"

    def sniff(self, obj: Any, type_name: Optional[str]) -> int:
        if type_name:
            return 100 if type_name.lower() == self.name else 0
        d = as_dir(obj)
        if d is not None:
            return 90 if has_files(d, NODE) else 0
        if isinstance(obj, (str, Path, bytes)):
            return 0
        if module_prefix(obj) == "qualibrate":
            return 90
        names = class_names(obj)
        if "QualibrationNode" in names:
            return 85
        return 0

    def build(self, obj: Any, ctx: AdapterContext) -> ExperimentRecord:
        d = as_dir(obj)
        if d is not None:
            return _from_folder(d, None, ctx)
        folder = _saved_folder(obj)
        if folder is not None and (folder / NODE).is_file():
            return _from_folder(folder, obj, ctx)
        return _from_memory(obj, ctx)


def _saved_folder(node: Any) -> Optional[Path]:
    sm = getattr(node, "storage_manager", None)
    dh = getattr(sm, "data_handler", None)
    p = getattr(dh, "path", None)
    if p:
        return Path(str(p))
    p = getattr(node, "data_path", None) or getattr(node, "_data_path", None)
    return Path(str(p)) if p else None


def _base(name: str, qpu: str) -> ExperimentRecord:
    return ExperimentRecord(name=name, qpu=qpu, stack="qualibrate", adapter="qualibrate")


def _from_folder(folder: Path, node: Any, ctx: AdapterContext) -> ExperimentRecord:
    info = loads_lenient((folder / NODE).read_text(encoding="utf-8")) or {}
    meta = info.get("metadata") or {}
    data = info.get("data") or {}
    m = _FOLDER.match(folder.name)
    name = str(meta.get("name") or (m.group("name") if m else folder.name))
    idx = info.get("id") if info.get("id") is not None else (int(m.group("idx")) if m else None)
    project = folder.parent.parent.name if folder.parent.parent.name else None
    qpu = ctx.qpu or ctx.config.qpu or project or ""
    rec = _base(name, qpu)
    rec.description = meta.get("description") or None
    rec.started_at = _dt(meta.get("run_start")) or _dt(info.get("created_at"))
    rec.finished_at = _dt(meta.get("run_end"))
    params = data.get("parameters") or {}
    rec.parameters = jsonsafe(params.get("model") if isinstance(params, dict) and "model" in params else params)
    outcomes = data.get("outcomes") or {}
    for target in outcomes:
        rec.add_target(target)
    rec.status = _status(outcomes, meta.get("status"), node)
    rec.native = NativeRef(id=f"#{idx}" if idx is not None else folder.name, path=str(folder),
                           extra={"id": idx, "parents": info.get("parents"), "project": project,
                                  "type_of_execution": meta.get("type_of_execution"), "outcomes": outcomes})
    rec.stack_versions = _versions()
    rec.add_file(folder / NODE, role="native", name=NODE)

    results = loads_lenient((folder / DATA).read_text(encoding="utf-8")) if (folder / DATA).is_file() else {}
    for key, value in (results or {}).items():
        if key == "fit_results" and isinstance(value, dict):
            _fit_rows(rec, value)
        elif key == "figures" and isinstance(value, dict):
            for fname, ref in value.items():
                p = _ref_path(folder, ref)
                if p is not None and p.is_file():
                    rec.add_figure(p, fname, target=_target_in(fname, rec), title=fname.replace("_", " "))
        elif isinstance(value, str) and value.startswith("./"):
            p = _ref_path(folder, value)
            if p is not None and p.is_file() and p.suffix.lower() in (".h5", ".hdf5", ".nc", ".npz"):
                rec.add_dataset(p, key, role="processed" if "fit" in key else "raw")
        elif isinstance(value, (int, float, str)) and not isinstance(value, bool) and key not in ("quam",):
            rec.add_result("", key, value, kind="result")
    for p in sorted(folder.glob("figures.*.png")):
        if not any(Path(str(f.obj)) == p for f in rec.figures if isinstance(f.obj, (str, Path))):
            fname = p.name[len("figures."):-len(".png")]
            rec.add_figure(p, fname, target=_target_in(fname, rec), title=fname.replace("_", " "))
    for ds in ("ds_raw", "ds_fit"):
        p = folder / f"{ds}.h5"
        if p.is_file() and not any(d.name == ds for d in rec.datasets):
            rec.add_dataset(p, ds, role="raw" if ds == "ds_raw" else "processed")
    state_dir = folder / "quam_state"
    if state_dir.is_dir():
        for f in sorted(state_dir.glob("*.json")):
            rec.add_platform(f, name=f.name, subdir="after")
    elif (folder / "quam_state.json").is_file():
        rec.add_platform(folder / "quam_state.json", name="state.json", subdir="after")
    _updates(rec, node, folder, ctx)
    return rec


def _from_memory(node: Any, ctx: AdapterContext) -> ExperimentRecord:
    name = str(getattr(node, "name", "") or "qualibrate node")
    qpu = ctx.qpu or ctx.config.qpu or ""
    rec = _base(name, qpu)
    rec.description = getattr(node, "description", None) or None
    rec.started_at = _dt(getattr(node, "run_start", None)) or datetime.now().astimezone()
    rec.finished_at = datetime.now().astimezone()
    params = getattr(node, "parameters", None)
    if params is not None:
        rec.parameters = jsonsafe(params.model_dump(mode="json") if hasattr(params, "model_dump") else params)
    outcomes = {str(k): (getattr(v, "value", v)) for k, v in (getattr(node, "outcomes", None) or {}).items()}
    for t in outcomes:
        rec.add_target(t)
    rec.status = _status(outcomes, None, node)
    idx = getattr(node, "snapshot_idx", None)
    rec.native = NativeRef(id=f"#{idx}" if idx is not None else None, path=None, extra={"outcomes": outcomes, "in_memory": True})
    rec.stack_versions = _versions()
    results = getattr(node, "results", None) or {}
    for key, value in results.items():
        if key == "fit_results" and isinstance(value, dict):
            _fit_rows(rec, jsonsafe(value))
        elif key == "figures" and isinstance(value, dict):
            for fname, fig in value.items():
                rec.add_figure(fig, fname, target=_target_in(fname, rec), title=fname.replace("_", " "))
        elif hasattr(value, "to_netcdf"):
            rec.add_dataset(value, key, role="processed" if "fit" in key else "raw")
        elif isinstance(value, (int, float, str)) and not isinstance(value, bool):
            rec.add_result("", key, value, kind="result")
    machine = getattr(node, "machine", None)
    if machine is not None and hasattr(machine, "to_dict"):
        try:
            rec.add_platform(jsonsafe(machine.to_dict()), name="state.json", subdir="after")
        except Exception as exc:
            rec.warn(f"machine.to_dict() failed: {type(exc).__name__}")
    _updates(rec, node, None, ctx)
    if not results:
        rec.warn("the node has no results yet")
    return rec


# ── pieces ───────────────────────────────────────────────────────────────────

def _fit_rows(rec: ExperimentRecord, fit_results: dict) -> None:
    for target, fields in fit_results.items():
        tgt = element_id(target)
        rec.add_target(tgt)
        if not isinstance(fields, dict):
            continue
        for key, value in _flat(fields).items():
            if key == "success":
                continue
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                rec.add_result(tgt, key, float(value))
        if fields.get("success") is False:
            rec.status = "partial" if rec.status == "success" else rec.status


def _flat(d: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(_flat(v, key))
        else:
            out[key] = v
    return out


def _status(outcomes: dict, status: Optional[str], node: Any) -> str:
    err = getattr(node, "error", None) if node is not None else None
    if err:
        return "failed"
    values = [str(v).lower() for v in outcomes.values()]
    if values:
        good = sum(1 for v in values if v.startswith("success"))
        return "success" if good == len(values) else "failed" if good == 0 else "partial"
    if status == "finished":
        return "success"
    return "unknown"


def _updates(rec: ExperimentRecord, node: Any, folder: Optional[Path], ctx: AdapterContext) -> None:
    explicit = ctx.opt("updates")
    if explicit:
        for u in explicit:
            rec.add_update(u.get("element_id", ""), u.get("parameter_name"), u.get("value"), previous=u.get("previous"),
                           unit=u.get("unit"), confidence=u.get("confidence"), native_name=u.get("native_name"))
        rec.attribution = "explicit"
        return
    raw = getattr(node, "state_updates", None) if node is not None else None
    if isinstance(raw, dict) and raw:
        for ref, info in raw.items():
            old, new = (info.get("old"), info.get("new")) if isinstance(info, dict) else (None, info)
            _add_ref_update(rec, str(info.get("key", ref)) if isinstance(info, dict) else str(ref), old, new)
        rec.attribution = "explicit"
        return
    if folder is not None and ctx.opt("diff_prev_state"):
        prev = _parent_state(folder)
        cur = _state(folder)
        if prev is not None and cur is not None:
            for ref, (old, new) in _diff_state(prev, cur).items():
                _add_ref_update(rec, ref, old, new)
            rec.attribution = "diff" if rec.updates else "none"
            return
    rec.attribution = "none"
    rec.warn("no parameter updates: Qualibrate keeps state_updates in memory only (publish the node object, "
             "or pass diff_prev_state=True to compare with the parent node's quam_state)")


def _add_ref_update(rec: ExperimentRecord, ref: str, old: Any, new: Any) -> None:
    parsed = parse_reference(ref)
    if parsed is None:
        rec.add_update("", None, jsonsafe(new), previous=jsonsafe(old), native_name=ref)
        return
    element, attr = parsed
    m = canonicalise("quam", attr)
    rec.add_update(element, m.canonical, m.convert(new) if m.canonical else jsonsafe(new),
                   previous=m.convert(old) if (m.canonical and old is not None) else jsonsafe(old), unit=m.unit, native_name=ref)


def _state(folder: Path) -> Optional[dict]:
    for p in (folder / "quam_state" / "state.json", folder / "quam_state.json"):
        if p.is_file():
            return loads_lenient(p.read_text(encoding="utf-8"))
    return None


def _parent_state(folder: Path) -> Optional[dict]:
    info = loads_lenient((folder / NODE).read_text(encoding="utf-8")) or {}
    parents = info.get("parents") or []
    if not parents:
        return None
    want = f"#{parents[0]}_"
    for day in sorted(folder.parent.parent.iterdir(), reverse=True):
        if not day.is_dir():
            continue
        for cand in day.iterdir():
            if cand.is_dir() and cand.name.startswith(want):
                return _state(cand)
    return None


def _diff_state(prev: dict, cur: dict) -> dict[str, tuple[Any, Any]]:
    a, b = _flat_refs(prev), _flat_refs(cur)
    return {k: (a.get(k), v) for k, v in b.items() if a.get(k) != v and isinstance(v, (int, float, str, bool, type(None)))}


def _flat_refs(state: dict, prefix: str = "#") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in state.items():
        if k == "__class__":
            continue
        key = f"{prefix}/{k}"
        if isinstance(v, dict):
            out.update(_flat_refs(v, key))
        else:
            out[key] = v
    return out


def _ref_path(folder: Path, ref: Any) -> Optional[Path]:
    if not isinstance(ref, str):
        return None
    text = ref.split("#", 1)[0]
    return folder / text[2:] if text.startswith("./") else folder / text


def _target_in(name: str, rec: ExperimentRecord) -> Optional[str]:
    m = re.search(r"(?:^|[_.-])(q\d+(?:[-_]q\d+)?)(?:$|[_.-])", name)
    if m:
        return element_id(m.group(1).replace("-", "_"))
    return rec.targets[0] if len(rec.targets) == 1 else None


def _dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            return parse_iso(value)
        except ValueError:
            return None
    return None


def _versions() -> dict[str, str]:
    return package_versions("qualibrate", "quam", "qualang-tools", "qualibration-libs")


ADAPTER = QualibrateAdapter()
