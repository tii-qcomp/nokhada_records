"""
Write an :class:`~nokhada_records.record.ExperimentRecord` into a store.

Layout of a record (``<root>/<qpu>/<YYYYMMDD>/<id>-<slug>/``)::

    manifest.json          written last; the record exists only once it does
    raw/                   datasets: <name>.h5 (netCDF4, zlib) | <name>.npz (compressed) | copied files
    processed/             same formats
    results/results.json   {"columns": [...], "rows": [...]}   + results.csv
    figures/               <name>.png (+ <name>.svg alt) | <name>.plotly.json (+ .png when kaleido is present)
    platform/              platform / device descriptions (large JSON/YAML gzipped)
    updates.json           the parameter updates the experiment made
    native/                optional copies of small native metadata files
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import mimetypes
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping, Optional

import numpy as np

from nokhada_records import __version__
from nokhada_records.ids import gen_record_id, is_tuid, slug
from nokhada_records.jsonsafe import dumps as json_dumps, jsonsafe
from nokhada_records.model import (
    MANIFEST_NAME,
    RESULTS_CSV,
    RESULTS_JSON,
    UPDATES_JSON,
    FileEntry,
    Location,
    Manifest,
    ParameterUpdate,
    ResultsInfo,
    UpdatesInfo,
)
from nokhada_records.record import DatasetArtifact, ExperimentRecord, FigureArtifact, FileArtifact
from nokhada_records.store.base import Store, join
from nokhada_records.store.local import LOCK_NAME, LocalStore
from nokhada_records.timeutil import local_day, utcnow

logger = logging.getLogger("nokhada_records.writer")

PERSISTED_BY = f"nokhada_records {__version__}"
GZIP_THRESHOLD = 256 * 1024
TEXT_SUFFIXES = {".json", ".yaml", ".yml", ".txt", ".csv", ".md", ".toml", ".xml"}
MEDIA = {
    ".png": "image/png", ".svg": "image/svg+xml", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".pdf": "application/pdf",
    ".json": "application/json", ".plotly.json": "application/vnd.plotly.v1+json", ".yaml": "application/yaml",
    ".yml": "application/yaml", ".h5": "application/x-hdf5", ".hdf5": "application/x-hdf5", ".nc": "application/x-netcdf",
    ".npz": "application/vnd.numpy.npz", ".npy": "application/vnd.numpy.npy", ".csv": "text/csv", ".txt": "text/plain",
    ".gz": "application/gzip", ".html": "text/html", ".toml": "application/toml", ".md": "text/markdown",
}
OnExist = Literal["skip", "update", "error"]
Action = Literal["created", "updated", "skipped", "dry-run"]


class RecordExists(FileExistsError):
    pass


class WriteError(RuntimeError):
    pass


@dataclass
class SavedRecord:
    """What ``publish`` / ``save`` return (the receipt): the manifest plus where it went and what happened."""
    id: str
    key: str                       # prefix relative to the root (POSIX)
    root: str
    manifest: Manifest
    action: Action
    registered: bool = False
    pushed: int = 0
    warnings: list[str] = field(default_factory=list)
    store: Optional[Store] = None

    @property
    def created(self) -> bool:
        return self.action in ("created", "updated")

    @property
    def path(self) -> Path:
        if isinstance(self.store, LocalStore):
            return self.store.path(self.key)
        return Path(self.root) / Path(*self.key.split("/"))

    def read_json(self, rel: str) -> Any:
        raw = self.store.read_bytes(join(self.key, rel)) if self.store is not None else (self.path / rel).read_bytes()
        return jsonsafe(json.loads(raw.decode("utf-8")))

    def updates(self) -> list[ParameterUpdate]:
        if not self.manifest.updates:
            return []
        try:
            return [ParameterUpdate.model_validate(u) for u in self.read_json(self.manifest.updates.path)]
        except (OSError, ValueError):
            return []

    def summary(self) -> dict:
        m = self.manifest
        return {
            "name": m.name, "stack": m.stack, "status": m.status, "targets": m.targets,
            "n_figures": len(m.files_by_role("figure")), "n_updates": m.updates.n if m.updates else 0,
            "parameters": sorted({u.parameter_name for u in self.updates() if u.parameter_name}),
            "started_at": m.model_dump(mode="json").get("started_at"),
        }


# ── public entry point ───────────────────────────────────────────────────────

def save(record: ExperimentRecord, store: Store, *, on_exist: OnExist = "skip", tz: Optional[str] = None,
         dry_run: bool = False) -> SavedRecord:
    """Write *record* into *store*; returns the saved record (``action`` says what happened)."""
    if not record.name or not str(record.name).strip():
        raise WriteError("a record needs a name")
    if not record.qpu or not str(record.qpu).strip():
        raise WriteError("a record needs the QPU it belongs to (record.qpu, --qpu or NOKHADA_QPU)")
    if record.started_at is None:
        record.started_at = utcnow()
    record_id = _record_id(record, tz)
    qpu_dir = slug(record.qpu, max_len=64)
    key = f"{qpu_dir}/{local_day(record.started_at, tz)}/{record_id}-{record.slug}"
    root = store.describe().get("root", "")

    existing = key if store.exists(join(key, MANIFEST_NAME)) else store.locate(qpu_dir, record_id)
    carried: list[FileEntry] = []                          # figures kept from a provisional record being finalised
    keep_dirs: tuple[str, ...] = (LOCK_NAME,)
    if existing is not None and not dry_run:
        if on_exist == "error":
            raise RecordExists(f"record {record_id} already exists at {existing}")
        current = Manifest.from_json(store.read_bytes(join(existing, MANIFEST_NAME)).decode("utf-8"))
        # a record published while its run was still open (no parameter updates yet) is provisional:
        # the complete record of the same experiment replaces it even with on_exist="skip"
        finalising = bool(current.extra.get("provisional")) and not record.extra.get("provisional")
        if on_exist == "skip" and not finalising:
            logger.info("record %s exists at %s: kept", record_id, existing)
            return SavedRecord(id=record_id, key=existing, root=root, manifest=current, action="skipped", store=store)
        key = existing                                     # update in place, whatever the slug was
        if not record.figures and current.files_by_role("figure"):
            carried = current.files_by_role("figure")     # e.g. qibocal figures exist only in memory
            keep_dirs = (LOCK_NAME, "figures")
            record.warnings = [w for w in record.warnings if "figure" not in w.lower()]   # they are kept after all

    if dry_run:
        files = _plan(record)
        manifest = record.to_manifest(record_id=record_id, location=Location(root=root, path=key), files=files,
                                      created_at=utcnow(), persisted_by=PERSISTED_BY)
        _attach_tables(manifest, record)
        return SavedRecord(id=record_id, key=key, root=root, manifest=manifest, action="dry-run", store=store)

    with store.lock(key):
        if existing is not None:
            store.remove_prefix(key, keep=keep_dirs)
        files: list[FileEntry] = list(carried)
        warnings: list[str] = []
        for ds in record.datasets:
            files.extend(_write_dataset(store, key, ds, warnings))
        for fig in record.figures:
            entry = _write_figure(store, key, fig, warnings)
            if entry is not None:
                files.append(entry)
        for fa in record.files:
            files.append(_write_file(store, key, fa))
        if record.results:
            files.extend(_write_results(store, key, record))
        if record.updates:
            files.append(_write_updates(store, key, record))
        for w in warnings:
            record.warn(w)
        manifest = record.to_manifest(record_id=record_id, location=Location(root=root, path=key), files=files,
                                      created_at=utcnow(), persisted_by=PERSISTED_BY)
        _attach_tables(manifest, record)
        text = manifest.to_json()
        store.commit(key, text)
        manifest = Manifest.from_json(text)            # exactly what is on disk (millisecond timestamps)
    action: Action = "updated" if existing is not None else "created"
    logger.info("record %s %s at %s (%d files)", record_id, action, key, len(files))
    return SavedRecord(id=record_id, key=key, root=root, manifest=manifest, action=action, store=store,
                       warnings=list(warnings))


def load(path_or_key: "str | os.PathLike[str]", *, root: "str | os.PathLike[str] | None" = None) -> SavedRecord:
    """Read a committed record from its directory, or from a key (``<qpu>/<day>/<folder>``) relative to *root*."""
    p = Path(path_or_key)
    if (p / MANIFEST_NAME).is_file():
        record_dir = p.resolve()
        root = Path(root).resolve() if root is not None else record_dir.parents[2]   # <root>/<qpu>/<day>/<record>
        key = record_dir.relative_to(root).as_posix()
    elif root is None:
        raise FileNotFoundError(f"{p} holds no {MANIFEST_NAME} and no root was given")
    else:
        key = p.as_posix().strip("/")
    store = LocalStore(root, create=False)
    if not store.exists(join(key, MANIFEST_NAME)):
        raise FileNotFoundError(f"no record at {key} under {root}")
    manifest = Manifest.from_json(store.read_bytes(join(key, MANIFEST_NAME)).decode("utf-8"))
    return SavedRecord(id=manifest.id, key=key, root=str(store.root), manifest=manifest, action="skipped", store=store)


# ── ids ──────────────────────────────────────────────────────────────────────

def _record_id(record: ExperimentRecord, tz: Optional[str]) -> str:
    if record.id:
        rid = str(record.id).strip()
        if is_tuid(rid):
            return rid
        safe = slug(rid, max_len=80, default="")
        if safe != rid:
            raise WriteError(f"record id {rid!r} is not file-system safe (use [A-Za-z0-9._-])")
        return rid
    native = record.native
    anchor = (native.id if native and native.id else None) or (native.path if native and native.path else None) or record.name
    return gen_record_id(record.started_at, f"{record.stack}|{record.qpu}|{anchor}", tz)


# ── helpers ──────────────────────────────────────────────────────────────────

def media_type(name: str) -> str:
    low = name.lower()
    if low.endswith(".plotly.json"):
        return MEDIA[".plotly.json"]
    for suffix, mt in MEDIA.items():
        if low.endswith(suffix):
            return mt
    guess, _ = mimetypes.guess_type(name)
    return guess or "application/octet-stream"


def _entry(store: Store, prefix: str, rel: str, role: str, *, title: Optional[str] = None,
           target: Optional[str] = None, alt: Optional[dict[str, str]] = None) -> FileEntry:
    """Describe a written file: size and sha256 in one pass."""
    h, size = hashlib.sha256(), 0
    with store.open_read(join(prefix, rel)) as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            h.update(chunk)
            size += len(chunk)
    return FileEntry(path=rel, role=role, media_type=media_type(rel), size=size, sha256=h.hexdigest(),
                     title=title, target=target, alt=dict(alt or {}))


def _write_bytes(store: Store, prefix: str, rel: str, data: bytes, *, gzip: bool = False) -> str:
    rel_out = rel + ".gz" if gzip else rel
    store.write_from(join(prefix, rel_out), data, gzip=gzip)
    return rel_out


def _write_path(store: Store, prefix: str, rel: str, src: Path, *, gzip: bool = False) -> str:
    rel_out = rel + ".gz" if gzip else rel
    store.write_from(join(prefix, rel_out), src, gzip=gzip)
    return rel_out


def _tmpfile(suffix: str) -> Path:
    fd, name = tempfile.mkstemp(prefix="nokhada_records_", suffix=suffix)
    os.close(fd)
    return Path(name)


# ── datasets ─────────────────────────────────────────────────────────────────

def _xarray():
    try:
        import xarray as xr
        return xr
    except ImportError:
        return None


def _netcdf_engine() -> Optional[str]:
    """``h5netcdf`` (needs h5py) or ``netcdf4``; None when no writer is installed."""
    for mods, engine in ((("h5netcdf", "h5py"), "h5netcdf"), (("netCDF4",), "netcdf4")):
        try:
            for mod in mods:
                __import__(mod)
            return engine
        except ImportError:
            continue
    return None


def _clean_attrs(ds: Any) -> None:
    """netCDF cannot store numpy bools / None attrs: coerce in place."""
    def clean(attrs: dict) -> None:
        for k, v in list(attrs.items()):
            if isinstance(v, np.bool_):
                attrs[k] = bool(v)
            elif isinstance(v, np.generic):
                attrs[k] = v.item()
            elif v is None:
                attrs[k] = ""
            elif isinstance(v, (dict, list, tuple)) and not isinstance(v, np.ndarray):
                attrs[k] = json_dumps(v, indent=None)
    clean(ds.attrs)
    for name in list(getattr(ds, "variables", {})):
        clean(ds[name].attrs)


def _to_netcdf_bytes(ds: Any, warnings: list[str]) -> Optional[bytes]:
    engine = _netcdf_engine()
    if engine is None:
        warnings.append("xarray dataset written uncompressed: install h5netcdf (`pip install nokhada-records[data]`)")
        return None
    if hasattr(ds, "to_dataset") and not hasattr(ds, "data_vars"):
        ds = ds.to_dataset(name=getattr(ds, "name", None) or "data")
    ds = ds.copy()
    _clean_attrs(ds)
    encoding = {v: {"zlib": True, "complevel": 4} for v in ds.data_vars if ds[v].size > 1}
    tmp = _tmpfile(".h5")
    try:
        kwargs: dict[str, Any] = {"engine": engine, "encoding": encoding}
        if engine == "h5netcdf":
            kwargs["invalid_netcdf"] = True
        ds.to_netcdf(tmp, **kwargs)
        return tmp.read_bytes()
    finally:
        tmp.unlink(missing_ok=True)


def _recompress_file(src: Path, warnings: list[str]) -> Optional[bytes]:
    """Re-encode an existing netCDF/HDF5 file with zlib; None = copy the original instead."""
    xr = _xarray()
    if xr is None or _netcdf_engine() is None:
        return None
    try:
        with xr.open_dataset(src, engine=_netcdf_engine()) as ds:
            loaded = ds.load()
        return _to_netcdf_bytes(loaded, warnings)
    except Exception as exc:
        warnings.append(f"{src.name}: copied as-is ({type(exc).__name__}: {exc})")
        return None


def _npz_bytes(arrays: Mapping[str, Any]) -> bytes:
    buf = io.BytesIO()
    np.savez_compressed(buf, **{str(k): np.asarray(v) for k, v in arrays.items()})
    return buf.getvalue()


def _write_dataset(store: Store, prefix: str, art: DatasetArtifact, warnings: list[str]) -> list[FileEntry]:
    sub = "raw" if art.role == "raw" else "processed"
    name = slug(art.name, default="dataset")
    obj = art.obj
    entries: list[FileEntry] = []
    if isinstance(obj, (str, Path)):
        src = Path(obj)
        if not src.is_file():
            raise WriteError(f"dataset file {src} does not exist")
        low = src.name.lower()
        if low.endswith((".hdf5", ".h5", ".nc")):
            data = _recompress_file(src, warnings)
            rel = f"{sub}/{name}.h5"
            if data is not None:
                _write_bytes(store, prefix, rel, data)
            else:
                _write_path(store, prefix, rel, src)
        elif low.endswith(".npz"):
            with np.load(src, allow_pickle=False) as npz:
                arrays = {k: npz[k] for k in npz.files}
            rel = f"{sub}/{name}.npz"
            _write_bytes(store, prefix, rel, _npz_bytes(arrays))
        elif low.endswith(".npy"):
            rel = f"{sub}/{name}.npz"
            _write_bytes(store, prefix, rel, _npz_bytes({name: np.load(src, allow_pickle=False)}))
        else:
            rel = f"{sub}/{name}{src.suffix.lower()}"
            gz = src.stat().st_size > GZIP_THRESHOLD and src.suffix.lower() in TEXT_SUFFIXES
            rel = _write_path(store, prefix, rel, src, gzip=gz)
        entries.append(_entry(store, prefix, rel, art.role, title=art.title))
        return entries
    if hasattr(obj, "to_netcdf"):
        data = _to_netcdf_bytes(obj, warnings)
        if data is None:                                          # no netCDF engine: fall back to npz of the variables
            arrays = {str(v): np.asarray(obj[v].values) for v in getattr(obj, "variables", [])}
            rel = f"{sub}/{name}.npz"
            _write_bytes(store, prefix, rel, _npz_bytes(arrays))
        else:
            rel = f"{sub}/{name}.h5"
            _write_bytes(store, prefix, rel, data)
        entries.append(_entry(store, prefix, rel, art.role, title=art.title))
        return entries
    if isinstance(obj, np.ndarray):
        obj = {name: obj}
    if isinstance(obj, Mapping):
        rel = f"{sub}/{name}.npz"
        _write_bytes(store, prefix, rel, _npz_bytes(obj))
        entries.append(_entry(store, prefix, rel, art.role, title=art.title))
        return entries
    raise WriteError(f"cannot store dataset {art.name!r} of type {type(obj).__name__}")


# ── figures ──────────────────────────────────────────────────────────────────

def _is_mpl(obj: Any) -> bool:
    return hasattr(obj, "savefig") and callable(obj.savefig)


def _is_plotly(obj: Any) -> bool:
    return hasattr(obj, "to_plotly_json") and hasattr(obj, "to_json")


def _kaleido_png(fig: Any, warnings: list[str]) -> Optional[bytes]:
    try:
        import kaleido  # noqa: F401
    except ImportError:
        return None
    try:
        return fig.to_image(format="png", scale=2)
    except Exception as exc:
        warnings.append(f"plotly PNG export failed ({type(exc).__name__}); JSON only")
        return None


def _write_figure(store: Store, prefix: str, art: FigureArtifact, warnings: list[str]) -> Optional[FileEntry]:
    name = slug(art.name, default="figure")
    obj = art.obj
    alt: dict[str, str] = {}
    if isinstance(obj, (str, Path)):
        src = Path(obj)
        if not src.is_file():
            raise WriteError(f"figure file {src} does not exist")
        low = src.name.lower()
        if low.endswith(".plotly.json") or low.endswith(".json"):
            rel = _write_path(store, prefix, f"figures/{name}.plotly.json", src)
            return _entry(store, prefix, rel, "figure", title=art.title, target=art.target)
        suffix = src.suffix.lower()
        rel = _write_path(store, prefix, f"figures/{name}{suffix}", src)
        if suffix == ".png":
            sib = src.with_suffix(".svg")
            if sib.is_file():
                alt["svg"] = _write_path(store, prefix, f"figures/{name}.svg", sib)
        elif suffix == ".svg":
            sib = src.with_suffix(".png")
            if sib.is_file():                                      # prefer the PNG as primary
                png_rel = _write_path(store, prefix, f"figures/{name}.png", sib)
                alt["svg"] = rel
                rel = png_rel
        return _entry(store, prefix, rel, "figure", title=art.title, target=art.target, alt=alt)
    if isinstance(obj, (bytes, bytearray)):
        rel = _write_bytes(store, prefix, f"figures/{name}.png", bytes(obj))
        return _entry(store, prefix, rel, "figure", title=art.title, target=art.target)
    if _is_mpl(obj):
        png, svg = io.BytesIO(), io.BytesIO()
        obj.savefig(png, format="png", dpi=150, bbox_inches="tight")
        rel = _write_bytes(store, prefix, f"figures/{name}.png", png.getvalue())
        try:
            obj.savefig(svg, format="svg", bbox_inches="tight")
            alt["svg"] = _write_bytes(store, prefix, f"figures/{name}.svg", svg.getvalue())
        except Exception as exc:
            warnings.append(f"figure {name}: SVG export failed ({type(exc).__name__})")
        return _entry(store, prefix, rel, "figure", title=art.title, target=art.target, alt=alt)
    if _is_plotly(obj):
        json_rel = _write_bytes(store, prefix, f"figures/{name}.plotly.json", obj.to_json().encode("utf-8"))
        png = _kaleido_png(obj, warnings)
        if png is not None:
            rel = _write_bytes(store, prefix, f"figures/{name}.png", png)
            alt["plotly"] = json_rel
            return _entry(store, prefix, rel, "figure", title=art.title, target=art.target, alt=alt)
        return _entry(store, prefix, json_rel, "figure", title=art.title, target=art.target)
    raise WriteError(f"cannot store figure {art.name!r} of type {type(obj).__name__}")


# ── other files ──────────────────────────────────────────────────────────────

_FILE_DIRS = {"platform": "platform", "native": "native", "raw": "raw", "processed": "processed", "other": "files"}


def _write_file(store: Store, prefix: str, art: FileArtifact) -> FileEntry:
    base = _FILE_DIRS.get(art.role, "files")
    safe = slug(art.name, max_len=120, default="file")
    rel = join(base, art.subdir or "", safe)
    src = art.src
    if isinstance(src, (str, Path)) and Path(src).is_file():
        p = Path(src)
        gz = art.gzip if art.gzip is not None else (p.stat().st_size > GZIP_THRESHOLD and p.suffix.lower() in TEXT_SUFFIXES)
        rel = _write_path(store, prefix, rel, p, gzip=gz)
    else:
        if isinstance(src, (bytes, bytearray)):
            data = bytes(src)
        elif isinstance(src, str):
            data = src.encode("utf-8")
        elif isinstance(src, (Mapping, list, tuple)):
            data = json_dumps(src).encode("utf-8")
            if not safe.lower().endswith((".json", ".json.gz")):
                rel += ".json"
        elif hasattr(src, "read"):
            data = src.read()
            if isinstance(data, str):
                data = data.encode("utf-8")
        else:
            raise WriteError(f"cannot store file {art.name!r} of type {type(src).__name__}")
        gz = art.gzip if art.gzip is not None else len(data) > GZIP_THRESHOLD
        rel = _write_bytes(store, prefix, rel, data, gzip=gz)
    return _entry(store, prefix, rel, art.role, title=art.title, target=art.target)


# ── tables ───────────────────────────────────────────────────────────────────

RESULT_COLUMNS = ["element_id", "quantity", "value", "error", "unit", "kind"]


def _write_results(store: Store, prefix: str, record: ExperimentRecord) -> list[FileEntry]:
    rows = [r.model_dump() for r in record.results]
    _write_bytes(store, prefix, RESULTS_JSON, json_dumps({"columns": RESULT_COLUMNS, "rows": rows}).encode("utf-8"))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(RESULT_COLUMNS)
    for r in rows:
        w.writerow([_csv_cell(jsonsafe(r.get(c))) for c in RESULT_COLUMNS])
    _write_bytes(store, prefix, RESULTS_CSV, buf.getvalue().encode("utf-8"))
    return [_entry(store, prefix, RESULTS_JSON, "results"), _entry(store, prefix, RESULTS_CSV, "results")]


def _csv_cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json_dumps(v, indent=None)
    return str(v)


def _write_updates(store: Store, prefix: str, record: ExperimentRecord) -> FileEntry:
    rows = [u.model_dump() for u in record.updates]
    _write_bytes(store, prefix, UPDATES_JSON, json_dumps(rows).encode("utf-8"))
    return _entry(store, prefix, UPDATES_JSON, "updates")


def _attach_tables(manifest: Manifest, record: ExperimentRecord) -> None:
    if record.results:
        manifest.results = ResultsInfo(path=RESULTS_JSON, n_rows=len(record.results))
    if record.updates:
        manifest.updates = UpdatesInfo(path=UPDATES_JSON, n=len(record.updates),
                                       attribution=record.attribution if record.attribution != "none" else "explicit")


def _plan(record: ExperimentRecord) -> list[FileEntry]:
    """The files a dry run would write (names only; sizes unknown)."""
    out: list[FileEntry] = []
    for ds in record.datasets:
        sub = "raw" if ds.role == "raw" else "processed"
        ext = ".npz" if isinstance(ds.obj, (Mapping, np.ndarray)) else ".h5"
        if isinstance(ds.obj, (str, Path)):
            low = str(ds.obj).lower()
            ext = ".npz" if low.endswith((".npz", ".npy")) else ".h5" if low.endswith((".h5", ".hdf5", ".nc")) else Path(low).suffix
        out.append(FileEntry(path=f"{sub}/{slug(ds.name, default='dataset')}{ext}", role=ds.role, media_type=media_type(ext)))
    for fig in record.figures:
        ext = ".plotly.json" if _is_plotly(fig.obj) else ".png"
        if isinstance(fig.obj, (str, Path)):
            ext = Path(str(fig.obj)).suffix.lower() or ".png"
        out.append(FileEntry(path=f"figures/{slug(fig.name, default='figure')}{ext}", role="figure", media_type=media_type(ext),
                             target=fig.target, title=fig.title))
    for fa in record.files:
        out.append(FileEntry(path=join(_FILE_DIRS.get(fa.role, "files"), fa.subdir or "", slug(fa.name, max_len=120)), role=fa.role,
                             media_type=media_type(fa.name)))
    return out


__all__ = ["SavedRecord", "save", "load", "media_type", "RecordExists", "WriteError", "PERSISTED_BY"]
