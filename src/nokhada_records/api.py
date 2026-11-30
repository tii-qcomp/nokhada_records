"""``publish`` and ``load``: the public entry points."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional, Union

from nokhada_records import writer
from nokhada_records.adapters.base import AdapterContext
from nokhada_records.config import Config, load_config
from nokhada_records.dashboard import DashboardError, DashboardSync
from nokhada_records.model import MANIFEST_NAME, ParameterUpdate
from nokhada_records.record import ExperimentRecord
from nokhada_records.registry import find_adapter
from nokhada_records.store.base import Store
from nokhada_records.store.local import LocalStore
from nokhada_records.writer import OnExist, SavedRecord

logger = logging.getLogger("nokhada_records")

Published = Union[SavedRecord, list[SavedRecord]]


def to_records(obj: Any, type: Optional[str] = None, *, ctx: Optional[AdapterContext] = None, **adapter_opts: Any
               ) -> list[ExperimentRecord]:
    """Records for *obj*: itself when it is one, a list of them, else whatever its adapter builds."""
    if isinstance(obj, ExperimentRecord):
        return [obj]
    if isinstance(obj, (list, tuple)) and obj and all(isinstance(o, ExperimentRecord) for o in obj):
        return list(obj)
    if isinstance(obj, (str, Path)) and (Path(obj) / MANIFEST_NAME).is_file():
        raise ValueError(f"{obj} already is a record; use load() / `nokhada-records register`")
    ctx = ctx or AdapterContext(config=load_config())
    ctx.opts.update(adapter_opts)
    adapter = find_adapter(obj, type)
    built = adapter.build(obj, ctx)
    records = built if isinstance(built, list) else [built]
    for rec in records:
        rec.adapter = rec.adapter or adapter.name
        if not rec.qpu and ctx.qpu:
            rec.qpu = ctx.qpu
    return records


def publish(obj: Any, type: Optional[str] = None, *, qpu: Optional[str] = None, root: Optional[str] = None,
            push: bool = True, register: bool = True, on_exist: OnExist = "skip", passthrough: bool = False,
            force_push: bool = False, dry_run: bool = False, strict: bool = False, tz: Optional[str] = None,
            config: Optional[Config] = None, store: Optional[Store] = None, **adapter_opts: Any) -> Published:
    """
    Publish an experiment: write the common record, register it at the dashboard and push the
    parameter updates it made as telemetry (``experiment_id`` = the record id).

    *obj* is an :class:`ExperimentRecord`, a stack object (qibocal ``Completed``, Qualibrate node,
    Quantify analysis / TUID) or the folder a stack wrote.  Returns one ``SavedRecord`` (a list when
    *obj* holds several experiments).  Updates whose stack did not record the previous value get the
    dashboard's value as of the experiment start before the record is written.  Dashboard failures
    become warnings on the result unless *strict*; the record itself is always written first.
    """
    cfg = config or load_config(root=root, qpu=qpu, tz=tz)
    ctx = AdapterContext(config=cfg, qpu=qpu or cfg.qpu, tz=cfg.tz, opts=dict(adapter_opts))
    records = to_records(obj, type, ctx=ctx)
    for rec in records:
        if qpu:
            rec.qpu = qpu
        elif not rec.qpu and cfg.qpu:
            rec.qpu = cfg.qpu
    the_store = store or LocalStore(cfg.require_root())

    out: list[SavedRecord] = []
    sync: Optional[DashboardSync] = None
    online = not dry_run and (register or push) and cfg.dashboard_configured
    try:
        for rec in records:
            notes: list[str] = []
            if online:
                if sync is None:
                    sync = DashboardSync(cfg)
                _complete(sync, rec, notes)            # previous values the stack did not record
            saved = writer.save(rec, the_store, on_exist=on_exist, tz=cfg.tz, dry_run=dry_run)
            saved.warnings.extend(notes)
            if not dry_run and (register or push):
                if not cfg.dashboard_configured:
                    _warn(saved, "dashboard not configured: record neither registered nor pushed "
                                 "(nokhada-records configure --dashboard ... --token ... --qpu ...)", strict)
                else:
                    assert sync is not None
                    _sync(sync, saved, rec.updates, register=register, push=push, passthrough=passthrough,
                          force_push=force_push, strict=strict)
            out.append(saved)
    finally:
        if sync is not None:
            sync.close()
    return out[0] if len(out) == 1 and not isinstance(obj, (list, tuple)) else out


def sync_record(saved: SavedRecord, updates: Optional[list[ParameterUpdate]] = None, *, config: Optional[Config] = None,
                register: bool = True, push: bool = True, passthrough: bool = False, force_push: bool = True,
                strict: bool = False) -> SavedRecord:
    """Register and/or push an already written record (``nokhada-records register`` / ``push``)."""
    cfg = config or load_config()
    if not cfg.dashboard_configured:
        raise DashboardError("dashboard not configured (nokhada-records configure --dashboard ... --token ...)")
    with DashboardSync(cfg) as sync:
        _sync(sync, saved, updates if updates is not None else saved.updates(), register=register, push=push,
              passthrough=passthrough, force_push=force_push, strict=strict)
    return saved


def _sync(sync: DashboardSync, saved: SavedRecord, updates: list[ParameterUpdate], *, register: bool, push: bool,
          passthrough: bool, force_push: bool, strict: bool) -> None:
    if register:
        try:
            sync.register(saved)
            saved.registered = True
        except DashboardError as exc:
            _warn(saved, f"registration failed: {exc}", strict)
    if push:
        if not (saved.created or force_push):
            logger.info("record %s already existed: telemetry not pushed again (force_push to re-send)", saved.id)
            return
        try:
            saved.pushed = sync.push_updates(saved, updates, passthrough=passthrough)
        except DashboardError as exc:
            _warn(saved, f"telemetry push failed: {exc}", strict)


def _complete(sync: DashboardSync, rec: ExperimentRecord, notes: list[str]) -> None:
    """Fill the ``previous`` of updates the stack did not record from the dashboard (best effort)."""
    try:
        filled = sync.fill_previous(rec)
    except DashboardError as exc:
        notes.append(f"previous values not looked up: {exc}")
        return
    if filled:
        logger.info("%s: previous value of %s taken from the dashboard", rec.name, ", ".join(filled))


def _warn(saved: SavedRecord, message: str, strict: bool) -> None:
    if strict:
        raise DashboardError(message)
    logger.warning("%s: %s", saved.id, message)
    saved.warnings.append(message)


def load(ref: Any, *, root: Optional[str] = None, qpu: Optional[str] = None, config: Optional[Config] = None
         ) -> SavedRecord:
    """
    Read a committed record: *ref* is its directory, a key relative to the root, a
    ``{"root":..., "path":...}`` location, or a record id (then *qpu* and the configured root are used).
    """
    if isinstance(ref, dict):
        return writer.load(ref["path"], root=ref.get("root") or root)
    text = str(ref)
    p = Path(text)
    if (p / MANIFEST_NAME).is_file():
        return writer.load(p, root=root)
    cfg = config or load_config(root=root, qpu=qpu)
    the_root = cfg.require_root()
    if "/" in text.replace("\\", "/"):
        return writer.load(text.replace("\\", "/"), root=the_root)
    store = LocalStore(the_root, create=False)
    the_qpu = qpu or cfg.qpu
    if not the_qpu:
        raise ValueError("loading by id needs the QPU (qpu=... or NOKHADA_QPU)")
    key = store.locate(the_qpu, text)
    if key is None:
        raise FileNotFoundError(f"no record {text} for {the_qpu} under {the_root}")
    return writer.load(key, root=the_root)
