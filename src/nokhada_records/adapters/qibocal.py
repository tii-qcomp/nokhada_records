"""
qibocal (0.2) adapter: one record per task of a run.

A run (``Executor.open(...)`` / ``qq run``) writes::

    <run>/
      meta.json                 backend, platform, start_time/end_time (ISO, UTC), stats per task, versions, author
      history.json              task ids in execution order ("t1-0", ...)
      platform/                 parameters.json + calibration.json before the run
      new_platform/             the same after the run (written when the run closes)
      data/<id>-<iteration>/    action.yml, data.npz, data.json, results.json  (one task)

Inputs accepted: a ``Completed`` (one task), an ``Executor`` or ``History`` (every task), the run
folder, or a task folder.  Plotly figures exist only in memory (``Completed.reports``), so a
``Completed`` that was just executed gives a record with figures, a folder does not.

Parameter updates: the platform files before and after the run are flattened and diffed; each
change is attributed to the last task whose results carry a field of the same name (``t1`` ->
``…single_qubits.0.t1``), else to the last task that updates the platform (attribution ``run``).
With qibocal importable, the updates are instead replayed task by task on a scratch platform
(``CalibrationPlatform.from_datafolder``), which attributes them exactly (``task``).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
import yaml

from nokhada_records.adapters.base import AdapterContext, as_dir, class_names, has_files, module_prefix
from nokhada_records.ids import element_id, gen_record_id
from nokhada_records.jsonsafe import jsonsafe, loads_lenient
from nokhada_records.mapping import canonicalise
from nokhada_records.model import NativeRef
from nokhada_records.record import ExperimentRecord
from nokhada_records.timeutil import parse_iso, to_utc

logger = logging.getLogger("nokhada_records.adapters.qibocal")

META, HISTORY, ACTION = "meta.json", "history.json", "action.yml"
PLATFORM, NEW_PLATFORM = "platform", "new_platform"
PLATFORM_FILES = ("parameters.json", "calibration.json", "kernels.npz")
_SKIP_RESULT_FIELDS = {"pcovs", "pcov", "error_fit_pars", "covariance"}


class QibocalAdapter:
    name = "qibocal"

    # ── sniff ────────────────────────────────────────────────────────────
    def sniff(self, obj: Any, type_name: Optional[str]) -> int:
        if type_name:
            return 100 if type_name.lower() == self.name else 0
        d = as_dir(obj)
        if d is not None:
            if has_files(d, META) and (d / "data").is_dir():
                return 90
            if has_files(d, ACTION) and d.parent.name == "data":
                return 88
            return 0
        if isinstance(obj, (str, Path, bytes)):
            return 0
        if module_prefix(obj) == "qibocal":
            return 90
        if class_names(obj) & {"Completed", "Executor", "History"}:
            return 60
        return 0

    # ── build ────────────────────────────────────────────────────────────
    def build(self, obj: Any, ctx: AdapterContext):
        d = as_dir(obj)
        if d is not None:
            if has_files(d, ACTION) and d.parent.name == "data":
                run = _Run(d.parent.parent, ctx)
                return run.record(d, None)
            run = _Run(d, ctx)
            return run.records()
        if hasattr(obj, "history") and hasattr(obj, "path"):                 # Executor
            run = _Run(Path(obj.path), ctx)
            return [run.record(_task_dir(c, run.path), c) for c in obj.history.values()]
        if hasattr(obj, "values") and callable(obj.values) and not hasattr(obj, "task"):   # History
            completed = list(obj.values())
            if not completed:
                raise ValueError("empty qibocal history")
            run = _Run(_run_dir_of(completed[0]), ctx)
            return [run.record(_task_dir(c, run.path), c) for c in completed]
        if hasattr(obj, "task") and hasattr(obj, "path"):                    # Completed
            run = _Run(_run_dir_of(obj), ctx)
            return run.record(_task_dir(obj, run.path), obj)
        raise ValueError(f"not a qibocal object or folder: {type(obj).__name__}")


def _run_dir_of(completed: Any) -> Path:
    p = getattr(completed, "path", None)
    if not p:
        raise ValueError("this qibocal task has no output folder yet (Completed.path is None)")
    return Path(p).parent.parent


def _task_dir(completed: Any, run: Path) -> Path:
    p = getattr(completed, "path", None)
    if p:
        return Path(p)
    task = getattr(completed, "task", None)
    tid = getattr(task, "id", None) or getattr(getattr(task, "action", None), "id", "task")
    return run / "data" / f"{tid}-0"


class _Run:
    """One qibocal run folder: metadata, platform before/after, attribution of updates."""

    def __init__(self, path: Path, ctx: AdapterContext) -> None:
        self.path = Path(path)
        self.ctx = ctx
        self.meta = _read_json(self.path / META) or {}
        self.order = _read_json(self.path / HISTORY) or []
        self.before = _flatten_platform(self.path / PLATFORM)
        self.after = _flatten_platform(self.path / NEW_PLATFORM)
        self._changes: Optional[dict[str, dict]] = None
        self._start = _meta_time(self.meta, "start_time", "date", "start-time")
        self._end = _meta_time(self.meta, "end_time", "date", "end-time")

    # ── tasks ────────────────────────────────────────────────────────────
    def task_dirs(self) -> list[Path]:
        data = self.path / "data"
        if not data.is_dir():
            return []
        dirs = {p.name: p for p in data.iterdir() if p.is_dir() and (p / ACTION).is_file()}
        ordered = [dirs.pop(tid) for tid in self.order if tid in dirs]
        ordered += sorted(dirs.values(), key=lambda p: p.stat().st_mtime)
        return ordered

    def records(self) -> list[ExperimentRecord]:
        dirs = self.task_dirs()
        if not dirs:
            raise ValueError(f"{self.path} holds no qibocal tasks (data/<id>-<iteration>/action.yml)")
        return [self.record(d, None) for d in dirs]

    def record(self, task_dir: Path, completed: Any) -> ExperimentRecord:
        action = _read_yaml(task_dir / ACTION) or {}
        task_obj = getattr(completed, "task", None)
        action_obj = getattr(task_obj, "action", None)
        task_id = task_dir.name
        name = str(action.get("id") or getattr(action_obj, "id", None) or task_id.rsplit("-", 1)[0])
        operation = str(action.get("operation") or getattr(action_obj, "operation", "") or "")
        targets = action.get("targets") if action else getattr(action_obj, "targets", None)
        if completed is not None and getattr(completed, "_targets", None):
            targets = completed._targets
        parameters = action.get("parameters") if action else getattr(action_obj, "parameters", None)
        started, finished = self._task_times(task_id, task_dir, completed)
        qpu = self.ctx.qpu or self.ctx.config.qpu or _platform_name(self.meta) or ""
        # The id is anchored on the task folder's own files (written once, at acquisition end), so a task
        # published during the session (Completed object) and the run folder published later get the same id.
        anchor = _anchor_time(task_dir)
        record_id = gen_record_id(anchor, f"qibocal|{qpu}|{self.path.name}/{task_id}", self.ctx.tz) if anchor else None
        rec = ExperimentRecord(
            name=name, qpu=qpu, stack="qibocal", id=record_id, started_at=started, finished_at=finished,
            parameters=jsonsafe(parameters or {}), author=self.meta.get("author"),
            tags=list(self.meta.get("tag") or []), stack_versions=_versions(self.meta),
            native=NativeRef(id=f"{self.path.name}/{task_id}", path=str(task_dir),
                             extra={"operation": operation, "run": self.path.name, "backend": self.meta.get("backend"),
                                    "platform": self.meta.get("platform"), "update": bool(action.get("update", True))}),
            description=f"qibocal {operation}" if operation else None,
        )
        rec.adapter = "qibocal"
        rec.extra["provisional"] = not bool(self.after)      # the run is still open: new_platform/ not written yet
        for t in targets or []:
            rec.add_target(t)
        self._status(rec, task_dir, completed)
        self._data(rec, task_dir, completed)
        results = self._results(rec, task_dir, completed)
        self._figures(rec, completed)
        self._platform(rec)
        self._updates(rec, task_id, task_dir, completed, results)
        if self.meta:
            rec.add_file(self.path / META, role="native", name=META)
        if (task_dir / ACTION).is_file():
            rec.add_file(task_dir / ACTION, role="native", name=ACTION)
        return rec

    # ── pieces ───────────────────────────────────────────────────────────
    def _task_times(self, task_id: str, task_dir: Path, completed: Any) -> tuple[Optional[datetime], Optional[datetime]]:
        stats = self.meta.get("stats") or {}
        durations: dict[str, float] = {}
        for tid, st in stats.items():
            if isinstance(st, dict):
                durations[tid] = float(st.get("acquisition") or 0) + float(st.get("fit") or 0)
        if completed is not None:
            durations[task_id] = float(getattr(completed, "data_time", 0) or 0) + float(getattr(completed, "results_time", 0) or 0)
        if self._start is not None and (task_id in durations or self.order):
            offset = 0.0
            for tid in self.order:
                if tid == task_id:
                    break
                offset += durations.get(tid, 0.0)
            start = self._start + timedelta(seconds=offset)
            end = start + timedelta(seconds=durations.get(task_id, 0.0)) if task_id in durations else None
            return start, end
        newest = max((p.stat().st_mtime for p in task_dir.glob("*") if p.is_file()), default=None)
        end = datetime.fromtimestamp(newest).astimezone() if newest else None
        if end is not None and task_id in durations:
            return end - timedelta(seconds=durations[task_id]), end
        return end, end

    def _status(self, rec: ExperimentRecord, task_dir: Path, completed: Any) -> None:
        if completed is not None:
            err = getattr(completed, "error", None)
            if err:
                rec.status, rec.error = "failed", str(err)
            elif getattr(completed, "success", True):
                rec.status = "success"
            else:
                rec.status = "failed"
        else:
            rec.status = "success" if (task_dir / "results.json").is_file() else "unknown"

    def _data(self, rec: ExperimentRecord, task_dir: Path, completed: Any) -> None:
        npz = task_dir / "data.npz"
        arrays: Optional[dict] = None
        if npz.is_file():
            try:
                with np.load(npz, allow_pickle=False) as z:
                    arrays = {_norm_key(k): z[k] for k in z.files}
            except Exception as exc:
                rec.warn(f"data.npz unreadable ({type(exc).__name__}); copied as-is")
                rec.add_dataset(npz, "data")
        elif completed is not None and getattr(completed, "_data", None) is not None:
            data = getattr(completed._data, "data", None)
            if isinstance(data, dict):
                arrays = {_norm_key(json.dumps(k) if not isinstance(k, str) else k): np.asarray(v) for k, v in data.items()}
        if arrays:
            rec.add_dataset(arrays, "data")
        params = task_dir / "data.json"
        if params.is_file():
            rec.add_file(params, role="raw", name="params.json")

    def _results(self, rec: ExperimentRecord, task_dir: Path, completed: Any) -> dict:
        path = task_dir / "results.json"
        raw: dict = {}
        if path.is_file():
            try:
                raw = loads_lenient(path.read_text(encoding="utf-8")) or {}
                rec.add_file(raw, role="processed", name="results.native.json")     # NaN scrubbed to null
            except (OSError, ValueError) as exc:
                rec.warn(f"results.json unreadable: {exc}")
                rec.add_file(path, role="processed", name="results.native.json")
        elif completed is not None and getattr(completed, "_results", None) is not None:
            res = completed._results
            raw = {k: v for k, v in vars(res).items() if not k.startswith("_")} if hasattr(res, "__dict__") else {}
            raw = jsonsafe(raw)
        default_target = rec.targets[0] if len(rec.targets) == 1 else ""
        for field, per_target in raw.items():
            if field in _SKIP_RESULT_FIELDS:
                continue
            if not isinstance(per_target, dict):
                _add_result(rec, default_target, field, per_target)
                continue
            for key, value in per_target.items():
                target = _norm_key(key)
                _add_result(rec, target, field, value)
                rec.add_target(target)
        return raw

    def _figures(self, rec: ExperimentRecord, completed: Any) -> None:
        reports = getattr(completed, "reports", None) if completed is not None else None
        if not reports:
            if completed is None:
                rec.warn("figures are only available when publishing the Completed object of a running qibocal session")
            return
        items = reports.items() if isinstance(reports, dict) else [(None, reports)]
        for target, report in items:
            figs = report[0] if isinstance(report, (tuple, list)) and report else report
            if not isinstance(figs, (list, tuple)):
                figs = [figs]
            tgt = _norm_key(json.dumps(target) if not isinstance(target, str) else target) if target is not None else None
            for i, fig in enumerate(figs):
                if fig is None or not hasattr(fig, "to_json"):
                    continue
                rec.add_figure(fig, f"{tgt}_{i}" if tgt else f"figure_{i}", target=tgt,
                               title=f"{rec.name} {tgt or ''} #{i}".strip())

    def _platform(self, rec: ExperimentRecord) -> None:
        for sub, folder in (("before", self.path / PLATFORM), ("after", self.path / NEW_PLATFORM)):
            if folder.is_dir():
                for fname in PLATFORM_FILES:
                    f = folder / fname
                    if f.is_file():
                        rec.add_platform(f, name=fname, subdir=sub)
        if not self.before and not self.after:
            rec.warn("no platform/ or new_platform/ folder in the run: platform state not recorded")

    # ── updates ──────────────────────────────────────────────────────────
    def _changes_by_task(self) -> dict[str, dict]:
        """``{task_id: {flat path: (before, after)}}`` by replay with qibocal, else by result-field matching."""
        if self._changes is not None:
            return self._changes
        changes = _diff(self.before, self.after)
        by_task: dict[str, dict] = {}
        replayed = self._replay(changes)
        if replayed is not None:
            by_task = replayed
        else:
            dirs = self.task_dirs()
            fields: dict[str, set[str]] = {}
            updating: list[str] = []
            for d in dirs:
                action = _read_yaml(d / ACTION) or {}
                if action.get("update", True):
                    updating.append(d.name)
                res = _read_json(d / "results.json") if (d / "results.json").is_file() else None
                fields[d.name] = set(res.keys()) if isinstance(res, dict) else set()
            for path, (old, new) in changes.items():
                leaf = path.rsplit(".", 1)[-1]
                owner = next((tid for tid in reversed(updating) if leaf in fields.get(tid, ())), None)
                if owner is None:
                    owner = updating[-1] if updating else (dirs[-1].name if dirs else "")
                    by_task.setdefault(owner, {})[path] = (old, new, "run")
                else:
                    by_task.setdefault(owner, {})[path] = (old, new, "task")
        self._changes = by_task
        return by_task

    def _replay(self, changes: dict) -> Optional[dict[str, dict]]:
        """Exact attribution: apply each task's update on a scratch platform loaded from platform/."""
        if not changes or not (self.path / PLATFORM).is_dir():
            return None
        try:
            from qibocal.calibration.platform import CalibrationPlatform
            from qibocal.auto.history import History
        except Exception:
            return None
        try:
            scratch = CalibrationPlatform.from_datafolder(self.path / PLATFORM, str(self.meta.get("platform") or "platform"))
            history = History.load(self.path)
        except Exception as exc:
            logger.debug("qibocal replay unavailable: %s", exc)
            return None
        by_task: dict[str, dict] = {}
        state = _flatten({"parameters": jsonsafe(scratch.parameters.model_dump(mode="json")),
                          "calibration": jsonsafe(scratch.calibration.model_dump(mode="json")) if scratch.calibration else {}})
        for task_id, completed in history.items():
            try:
                if not completed.task.update or completed.bound is None or completed.bound.protocol.update is None:
                    continue
                completed.update_platform(scratch)
            except Exception as exc:
                logger.debug("replay of %s failed: %s", task_id, exc)
                return None
            new_state = _flatten({"parameters": jsonsafe(scratch.parameters.model_dump(mode="json")),
                                  "calibration": jsonsafe(scratch.calibration.model_dump(mode="json")) if scratch.calibration else {}})
            for path, (old, new) in _diff(state, new_state).items():
                by_task.setdefault(str(task_id), {})[path] = (old, new, "task")
            state = new_state
        return by_task

    def _updates(self, rec: ExperimentRecord, task_id: str, task_dir: Path, completed: Any, results: dict) -> None:
        explicit = self.ctx.opt("updates")
        if explicit:
            for u in explicit:
                rec.add_update(u.get("element_id", ""), u.get("parameter_name"), u.get("value"), previous=u.get("previous"),
                               unit=u.get("unit"), confidence=u.get("confidence"), native_name=u.get("native_name"))
            rec.attribution = "explicit"
            return
        mine = self._changes_by_task().get(task_id, {})
        kinds = set()
        for path, (old, new, how) in mine.items():
            kinds.add(how)
            m = canonicalise("qibocal", path)
            value, previous = _scalar(new), _scalar(old)
            element = m.element_id or _element_from_path(path) or ""
            rec.add_update(element, m.canonical, m.convert(value) if m.canonical else value,
                           previous=m.convert(previous) if (m.canonical and previous is not None) else previous,
                           unit=m.unit, native_name=path)
        if mine:
            rec.attribution = "run" if "run" in kinds else "task"
        elif not self.after:
            rec.warn("new_platform/ not written yet (the run is still open): parameter updates unknown")
            rec.attribution = "none"
        else:
            rec.attribution = "none"


# ── helpers ──────────────────────────────────────────────────────────────────

def _read_json(path: Path) -> Any:
    try:
        return loads_lenient(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _anchor_time(task_dir: Path) -> Optional[datetime]:
    """When the task folder appeared: the mtime of action.yml (else data.npz), written once at acquisition end."""
    for name in (ACTION, "data.npz", "data.json"):
        p = task_dir / name
        if p.is_file():
            try:
                return datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
            except OSError:
                continue
    return None


def _read_yaml(path: Path) -> Optional[dict]:
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) else None


def _meta_time(meta: dict, iso_key: str, date_key: str, time_key: str) -> Optional[datetime]:
    raw = meta.get(iso_key)
    if isinstance(raw, str) and raw:
        try:
            return to_utc(parse_iso(raw))
        except ValueError:
            pass
    date, clock = meta.get(date_key), meta.get(time_key)
    if isinstance(date, str) and isinstance(clock, str):
        try:
            return to_utc(datetime.fromisoformat(f"{date}T{clock}"))
        except ValueError:
            return None
    return None


def _platform_name(meta: dict) -> Optional[str]:
    p = meta.get("platform")
    if not p:
        return None
    return Path(str(p)).name


def _versions(meta: dict) -> dict[str, str]:
    v = meta.get("versions")
    return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else {}


def _norm_key(key: str) -> str:
    """qibocal serialises dict keys with ``json.dumps``: ``'0'`` -> q0, ``'"q0"'`` -> q0, ``'[0, 1]'`` -> q0_q1."""
    try:
        loaded = json.loads(key)
    except (TypeError, ValueError):
        return element_id(key)
    return element_id(loaded)


def _add_result(rec: ExperimentRecord, target: str, field: str, value: Any) -> None:
    if value is None:
        return
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        rec.add_result(target, field, float(value))
    elif isinstance(value, list) and len(value) == 2 and all(isinstance(v, (int, float)) or v is None for v in value):
        rec.add_result(target, field, value[0], error=value[1], kind="fit" if field.startswith(("chi", "fit")) else "qoi")
    elif isinstance(value, dict) and all(isinstance(v, (int, float, type(None))) for v in value.values()):
        for sub, v in value.items():
            if v is not None:
                rec.add_result(target, f"{field}.{sub}", float(v), kind="fit")
    elif isinstance(value, list) and 0 < len(value) <= 12 and all(isinstance(v, (int, float)) for v in value):
        for i, v in enumerate(value):
            rec.add_result(target, f"{field}.p{i}", float(v), kind="fit")
    # anything larger stays in results.native.json


def _flatten(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list) and obj and any(isinstance(v, (dict, list)) for v in obj) and not _is_measure(obj):
        for i, v in enumerate(obj):                       # qibolab native gates: [["0/drive", {pulse}], ...]
            out.update(_flatten(v, f"{prefix}.{i}" if prefix else str(i)))
    else:
        out[prefix] = obj
    return out


def _is_measure(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(isinstance(v, (int, float)) or v is None for v in value)


def _flatten_platform(folder: Path) -> dict[str, Any]:
    if not folder.is_dir():
        return {}
    out: dict[str, Any] = {}
    for fname, prefix in (("parameters.json", "parameters"), ("calibration.json", "calibration")):
        data = _read_json(folder / fname) if (folder / fname).is_file() else None
        if isinstance(data, dict):
            out.update(_flatten(data, prefix))
    return out


def _diff(before: dict, after: dict) -> dict[str, tuple[Any, Any]]:
    return {k: (before.get(k), v) for k, v in after.items() if k not in before or before[k] != v}


def _scalar(v: Any) -> Any:
    return v[0] if _is_measure(v) else v


def _element_from_path(path: str) -> Optional[str]:
    parts = path.split(".")
    for i, p in enumerate(parts[:-1]):
        if p in ("single_qubits", "single_qubit", "two_qubits", "two_qubit", "couplers"):
            return element_id(parts[i + 1])
        if p == "configs" and i + 1 < len(parts):
            return element_id(parts[i + 1].split("/")[0])
    return None


ADAPTER = QibocalAdapter()
