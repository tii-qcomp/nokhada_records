"""
``ExperimentRecord``: the stack-neutral experiment, built in memory and written by
:mod:`nokhada_records.writer`.

Any stack can build one directly, no adapter needed::

    rec = ExperimentRecord(name="T1", qpu="qpu191", stack="my_stack", started_at=t0, targets=["q0"])
    rec.add_dataset(ds, "dataset")                       # xarray.Dataset, {name: ndarray} or a file
    rec.add_figure(fig, "t1_q0", target="q0")            # matplotlib / plotly figure or an image file
    rec.add_result("q0", "t1", 14.1e-6, error=5e-7, unit="s")
    rec.add_update("q0", "qoi.t1", 14.1e-6, previous=13.9e-6, unit="s")
    rec.add_platform(device_json_path)
    receipt = publish(rec)

Artifacts stay lazy (a path, bytes or an object plus the knowledge of how to
write it) until ``save``; nothing is read or rendered before then.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from dataclasses import fields as dataclasses_fields
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional

from nokhada_records.ids import element_id as _element_id, slug
from nokhada_records.jsonsafe import jsonsafe
from nokhada_records.model import Attribution, Manifest, NativeRef, ParameterUpdate, ResultKind, ResultRow, Status
from nokhada_records.timeutil import parse_iso, to_utc

DatasetRole = Literal["raw", "processed"]
FileRole = Literal["platform", "native", "other", "processed", "raw"]


@dataclass
class DatasetArtifact:
    """An array container: ``xarray.Dataset``/``DataArray``, ``{name: ndarray}`` or a file path."""
    name: str
    obj: Any
    role: DatasetRole = "raw"
    title: Optional[str] = None


@dataclass
class FigureArtifact:
    """A matplotlib figure, a plotly figure, image bytes (PNG) or an image/plotly-json file path."""
    name: str
    obj: Any
    target: Optional[str] = None
    title: Optional[str] = None


@dataclass
class FileArtifact:
    """Any other file: a path to copy, bytes, a str, or a JSON-able dict."""
    name: str
    src: Any
    role: FileRole = "other"
    subdir: Optional[str] = None            # e.g. "before" / "after" under platform/
    gzip: Optional[bool] = None             # None = automatic (large text files)
    title: Optional[str] = None
    target: Optional[str] = None


@dataclass
class ExperimentRecord:
    """One calibration experiment, independent of the stack that ran it."""

    name: str
    qpu: str
    stack: str = "generic"
    id: Optional[str] = None                  # a Quantify TUID when the stack has one; assigned at save otherwise
    started_at: Optional[datetime] = None     # naive values are lab time (NOKHADA_RECORDS_TZ / local zone)
    finished_at: Optional[datetime] = None
    targets: list[str] = field(default_factory=list)
    status: Status = "unknown"
    description: Optional[str] = None
    author: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    parameters: dict[str, Any] = field(default_factory=dict)
    native: Optional[NativeRef] = None
    stack_versions: dict[str, str] = field(default_factory=dict)
    adapter: Optional[str] = None
    error: Optional[str] = None
    warnings: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)
    attribution: Attribution = "none"         # how `updates` were obtained

    datasets: list[DatasetArtifact] = field(default_factory=list)
    figures: list[FigureArtifact] = field(default_factory=list)
    files: list[FileArtifact] = field(default_factory=list)
    results: list[ResultRow] = field(default_factory=list)
    updates: list[ParameterUpdate] = field(default_factory=list)

    # ── building ─────────────────────────────────────────────────────────
    def add_dataset(self, obj: Any, name: str = "dataset", *, role: DatasetRole = "raw",
                    title: Optional[str] = None) -> "ExperimentRecord":
        self.datasets.append(DatasetArtifact(name=name, obj=obj, role=role, title=title))
        return self

    def add_figure(self, fig_or_path: Any, name: str, *, target: Optional[str] = None,
                   title: Optional[str] = None) -> "ExperimentRecord":
        self.figures.append(FigureArtifact(name=name, obj=fig_or_path, target=_norm_target(target), title=title))
        return self

    def add_result(self, element_id: Optional[str], quantity: str, value: Any, *, error: Optional[float] = None,
                   unit: Optional[str] = None, kind: ResultKind = "qoi") -> "ExperimentRecord":
        self.results.append(ResultRow(element_id=_norm_target(element_id) or "", quantity=quantity, value=value,
                                      error=error, unit=unit, kind=kind))
        return self

    def add_update(self, element_id: Optional[str], parameter_name: Optional[str], value: Any, *,
                   previous: Any = None, unit: Optional[str] = None, confidence: Optional[float] = None,
                   native_name: Optional[str] = None) -> "ExperimentRecord":
        self.updates.append(ParameterUpdate(element_id=_norm_target(element_id) or "", parameter_name=parameter_name,
                                            native_name=native_name, value=value, previous=previous, unit=unit,
                                            confidence=confidence))
        if self.attribution == "none":
            self.attribution = "explicit"
        return self

    def add_platform(self, src: Any, *, name: Optional[str] = None, subdir: Optional[str] = None,
                     gzip: Optional[bool] = None) -> "ExperimentRecord":
        """A platform / device description: a file to copy, a dict (written as JSON) or text."""
        self.files.append(FileArtifact(name=name or _default_name(src, "platform.json"), src=src, role="platform",
                                       subdir=subdir, gzip=gzip))
        return self

    def add_file(self, src: Any, *, role: FileRole = "other", name: Optional[str] = None,
                 subdir: Optional[str] = None, gzip: Optional[bool] = None, title: Optional[str] = None,
                 target: Optional[str] = None) -> "ExperimentRecord":
        self.files.append(FileArtifact(name=name or _default_name(src, "file"), src=src, role=role, subdir=subdir,
                                       gzip=gzip, title=title, target=_norm_target(target)))
        return self

    def add_target(self, *targets: Any) -> "ExperimentRecord":
        for t in targets:
            e = _norm_target(t)
            if e and e not in self.targets:
                self.targets.append(e)
        return self

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    # ── construction from plain data ─────────────────────────────────────
    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExperimentRecord":
        """A record from JSON-like data (``results``/``updates`` rows as dicts, ISO timestamps as strings)."""
        d = dict(data)
        results = [ResultRow.model_validate(r) if isinstance(r, dict) else r for r in d.pop("results", None) or []]
        updates = [ParameterUpdate.model_validate(u) if isinstance(u, dict) else u for u in d.pop("updates", None) or []]
        native = d.pop("native", None)
        if isinstance(native, dict):
            native = NativeRef.model_validate(native)
        for key in ("started_at", "finished_at"):
            if isinstance(d.get(key), str):
                d[key] = parse_iso(d[key])
        known = {f.name for f in dataclasses_fields(cls)} - {"datasets", "figures", "files"}   # artifacts cannot come from JSON
        manifest_only = {"location", "created_at", "persisted_by", "duration_s", "schema_version"}
        extra = {k: v for k, v in d.items() if k not in known and k not in manifest_only}
        rec = cls(**{k: v for k, v in d.items() if k in known}, native=native, results=results, updates=updates)
        rec.extra.update(extra)
        if updates and rec.attribution == "none":
            rec.attribution = "explicit"
        return rec

    # ── derived ──────────────────────────────────────────────────────────
    @property
    def slug(self) -> str:
        return slug(self.name)

    def mapped_updates(self) -> list[ParameterUpdate]:
        """Updates that name a dashboard parameter (the ones pushed as telemetry)."""
        return [u for u in self.updates if u.parameter_name]

    def infer_targets(self) -> list[str]:
        """Targets from the results/updates/figures when none were given."""
        if self.targets:
            return self.targets
        seen: list[str] = []
        for coll in (self.results, self.updates):
            for row in coll:
                if row.element_id and row.element_id not in seen:
                    seen.append(row.element_id)
        for fig in self.figures:
            if fig.target and fig.target not in seen:
                seen.append(fig.target)
        return seen

    def duration_s(self) -> Optional[float]:
        if self.started_at and self.finished_at:
            return max(0.0, (to_utc(self.finished_at) - to_utc(self.started_at)).total_seconds())
        return None

    def to_manifest(self, *, record_id: str, location=None, files=None, created_at=None,
                    persisted_by: Optional[str] = None) -> Manifest:
        """The manifest for this record (artifacts are described by the writer through *files*)."""
        return Manifest(
            id=record_id, stack=self.stack, stack_versions=dict(self.stack_versions), adapter=self.adapter,
            name=self.name, description=self.description, qpu=self.qpu, targets=list(self.infer_targets()),
            status=self.status, error=self.error, started_at=self.started_at, finished_at=self.finished_at,
            duration_s=self.duration_s(), author=self.author, tags=list(self.tags),
            parameters=jsonsafe(self.parameters), native=self.native, location=location, files=list(files or []),
            warnings=list(self.warnings), created_at=created_at, persisted_by=persisted_by,
            extra=jsonsafe(self.extra),
        )


def _norm_target(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    return _element_id(value)


def _default_name(src: Any, fallback: str) -> str:
    if isinstance(src, (str, Path)):
        p = Path(src)
        if p.suffix or p.name:
            return p.name
    return fallback


