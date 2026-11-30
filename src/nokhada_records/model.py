"""
The on-disk contract: ``manifest.json`` (schema version 1) and its sub-documents.

The dashboard (and any other consumer) reads only these models.  Every field a
consumer relies on is here; ``extra`` and ``model_config.extra="allow"`` leave
room for stack-specific additions without breaking readers.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from nokhada_records.timeutil import isoz, parse_iso

SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.json"
RESULTS_JSON = "results/results.json"
RESULTS_CSV = "results/results.csv"
UPDATES_JSON = "updates.json"

Role = Literal["raw", "processed", "figure", "platform", "results", "updates", "native", "other"]
Status = Literal["success", "failed", "partial", "unknown"]
ResultKind = Literal["qoi", "fit", "result"]
Attribution = Literal["explicit", "connector", "diff", "task", "run", "none"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class NativeRef(_Model):
    """Where the stack's own files live (informational; the record is self-contained)."""
    id: Optional[str] = None            # TUID, "<run>/<task>", "#12", ...
    path: Optional[str] = None          # native folder, as seen by the machine that published
    extra: dict[str, Any] = Field(default_factory=dict)


class Location(_Model):
    """Where the record is: ``path`` is POSIX and relative to the records root."""
    root: Optional[str] = None          # the root the writer used (informational)
    path: str


class FileEntry(_Model):
    path: str                           # relative to the record directory, POSIX
    role: Role = "other"
    media_type: str = "application/octet-stream"
    size: int = 0
    sha256: Optional[str] = None
    title: Optional[str] = None
    target: Optional[str] = None        # element the artifact is about (q0, q0_q1)
    alt: dict[str, str] = Field(default_factory=dict)   # {"svg": "figures/x.svg", "plotly": "figures/x.plotly.json"}


class ResultRow(_Model):
    element_id: str = ""                # "" = chip level
    quantity: str
    value: Any = None
    error: Optional[float] = None
    unit: Optional[str] = None
    kind: ResultKind = "qoi"


class ParameterUpdate(_Model):
    element_id: str = ""
    parameter_name: Optional[str] = None    # dashboard canonical name (qoi.t1); None = not mapped
    native_name: Optional[str] = None       # the stack's own name for it
    value: Any = None
    previous: Any = None
    unit: Optional[str] = None
    confidence: Optional[float] = Field(default=None, ge=0, le=1)


class ResultsInfo(_Model):
    path: str = RESULTS_JSON
    n_rows: int = 0


class UpdatesInfo(_Model):
    path: str = UPDATES_JSON
    n: int = 0
    attribution: Attribution = "none"


class Manifest(_Model):
    schema_version: int = SCHEMA_VERSION
    id: str
    stack: str = "generic"
    stack_versions: dict[str, str] = Field(default_factory=dict)
    adapter: Optional[str] = None
    name: str
    description: Optional[str] = None
    qpu: str
    targets: list[str] = Field(default_factory=list)
    status: Status = "unknown"
    error: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    duration_s: Optional[float] = None
    author: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)
    native: Optional[NativeRef] = None
    location: Optional[Location] = None
    files: list[FileEntry] = Field(default_factory=list)
    results: Optional[ResultsInfo] = None
    updates: Optional[UpdatesInfo] = None
    warnings: list[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None
    persisted_by: Optional[str] = None
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("started_at", "finished_at", "created_at", mode="before")
    @classmethod
    def _parse_dt(cls, v: Any) -> Any:
        if isinstance(v, str):
            return parse_iso(v)
        return v

    @field_serializer("started_at", "finished_at", "created_at")
    def _ser_dt(self, v: Optional[datetime]) -> Optional[str]:
        return isoz(v) if v is not None else None

    # ── convenience ──────────────────────────────────────────────────────
    def files_by_role(self, role: Role) -> list[FileEntry]:
        return [f for f in self.files if f.role == role]

    def to_json(self) -> str:
        return self.model_dump_json(indent=2, exclude_none=False)

    @classmethod
    def from_json(cls, text: str) -> "Manifest":
        return cls.model_validate_json(text)


def json_schema() -> dict:
    """The JSON Schema of ``manifest.json`` (what ``nokhada-records schema`` prints)."""
    schema = Manifest.model_json_schema()
    schema["$id"] = f"https://tii.ae/nokhada_records/experiment_record.v{SCHEMA_VERSION}.json"
    schema["title"] = "nokhada_records experiment record manifest"
    return schema
