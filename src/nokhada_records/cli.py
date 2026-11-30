"""``nokhada-records``: publish experiments, inspect and verify records, configure the dashboard link."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Optional

from nokhada_records import __version__
from nokhada_records.config import ConfigError, configure, load_config
from nokhada_records.jsonsafe import dumps
from nokhada_records.model import json_schema


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--root", help="records root (default: configured / NOKHADA_RECORDS_ROOT)")
    p.add_argument("--qpu", help="QPU name or id on the dashboard (default: configured / NOKHADA_QPU)")
    p.add_argument("-v", "--verbose", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="nokhada-records", description=__doc__)
    ap.add_argument("--version", action="version", version=f"nokhada-records {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("configure", help="write ~/.nokhada_records/config.toml")
    p.add_argument("--root", help="records root, e.g. \\\\192.168.128.40\\characterization\\0_quantum_data\\05_records")
    p.add_argument("--dashboard", help="dashboard base URL, e.g. https://caldash.lab:8765")
    p.add_argument("--token", help="write-capable personal token (qpumcp_...)")
    p.add_argument("--save-token", action="store_true", help="store the token in the config file (else use NOKHADA_TOKEN)")
    p.add_argument("--qpu", help="default QPU name or id")
    p.add_argument("--tz", help="zone of naive timestamps, e.g. Europe/Rome (default: machine zone)")
    p.add_argument("--no-verify-tls", action="store_true", help="accept self-signed dashboard certificates")
    p.add_argument("-v", "--verbose", action="store_true")

    p = sub.add_parser("publish", help="publish an experiment folder / TUID (or '-' for a JSON record on stdin)")
    p.add_argument("source", help="experiment folder, Quantify TUID, or - (stdin JSON)")
    p.add_argument("--type", help="adapter name: quantify | qibocal | qualibrate (default: detect)")
    p.add_argument("--no-push", action="store_true", help="do not push parameter updates as telemetry")
    p.add_argument("--no-register", action="store_true", help="do not register the record at the dashboard")
    p.add_argument("--on-exist", choices=("skip", "update", "error"), default="skip")
    p.add_argument("--force-push", action="store_true", help="push telemetry even when the record already existed")
    p.add_argument("--passthrough", action="store_true", help="also push updates whose names are not mapped")
    p.add_argument("--dry-run", action="store_true", help="show what would be written; write nothing")
    p.add_argument("--strict", action="store_true", help="fail on dashboard errors instead of warning")
    p.add_argument("--opt", action="append", default=[], metavar="KEY=VALUE", help="adapter option (repeatable)")
    _add_common(p)

    p = sub.add_parser("show", help="print a record's manifest summary")
    p.add_argument("ref", help="record directory, key (qpu/day/folder) or id (with --qpu)")
    p.add_argument("--json", action="store_true", help="print the full manifest JSON")
    _add_common(p)

    p = sub.add_parser("verify", help="check manifests, files and hashes under the root")
    p.add_argument("--no-hash", action="store_true")
    p.add_argument("--gc", action="store_true", help="remove orphan record directories older than an hour")
    _add_common(p)

    p = sub.add_parser("register", help="(re-)register a written record at the dashboard")
    p.add_argument("ref")
    p.add_argument("--push", action="store_true", help="also push its updates")
    _add_common(p)

    p = sub.add_parser("push", help="push a written record's parameter updates as telemetry")
    p.add_argument("ref")
    p.add_argument("--passthrough", action="store_true")
    _add_common(p)

    p = sub.add_parser("sniff", help="which adapter would handle a folder")
    p.add_argument("source")
    _add_common(p)

    p = sub.add_parser("config", help="print the resolved configuration")
    p.add_argument("-v", "--verbose", action="store_true")

    p = sub.add_parser("schema", help="print the JSON Schema of manifest.json")
    return ap


def _opts(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs:
        k, _, v = pair.partition("=")
        if not k:
            continue
        try:
            out[k] = json.loads(v)
        except ValueError:
            out[k] = v
    return out


def _print_saved(saved: Any) -> None:
    m = saved.manifest
    print(f"{saved.action:8} {saved.id}  {m.name}  [{m.stack}]  -> {saved.key}")
    print(f"         qpu={m.qpu} targets={','.join(m.targets) or '-'} status={m.status} files={len(m.files)} "
          f"results={m.results.n_rows if m.results else 0} updates={m.updates.n if m.updates else 0}")
    if saved.action == "dry-run":
        for f in m.files:
            print(f"         would write {f.path}")
    print(f"         registered={saved.registered} pushed={saved.pushed}")
    for w in (saved.warnings or []) + list(m.warnings):
        print(f"         warning: {w}", file=sys.stderr)


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if getattr(args, "verbose", False) else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        return _dispatch(args)
    except (ConfigError, FileNotFoundError, ValueError, LookupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "configure":
        path = configure(root=args.root, dashboard_url=args.dashboard, token=args.token, qpu=args.qpu, tz=args.tz,
                         verify_tls=False if args.no_verify_tls else None, save_token=args.save_token)
        print(f"written {path}")
        if args.token and not args.save_token:
            print("token not saved: export NOKHADA_TOKEN or pass --save-token", file=sys.stderr)
        return 0

    if args.cmd == "config":
        cfg = load_config()
        for k, v in cfg.masked().items():
            print(f"{k:14} = {v!r}   ({cfg.source.get(k, 'default')})")
        return 0

    if args.cmd == "schema":
        print(dumps(json_schema()))
        return 0

    from nokhada_records import api

    if args.cmd == "publish":
        source: Any = args.source
        if source == "-":
            from nokhada_records.record import ExperimentRecord
            source = ExperimentRecord.from_dict(json.loads(sys.stdin.read()))
        elif Path(source).exists():
            source = Path(source)
        result = api.publish(source, args.type, qpu=args.qpu, root=args.root, push=not args.no_push,
                             register=not args.no_register, on_exist=args.on_exist, passthrough=args.passthrough,
                             force_push=args.force_push, dry_run=args.dry_run, strict=args.strict, **_opts(args.opt))
        for saved in (result if isinstance(result, list) else [result]):
            _print_saved(saved)
        return 0

    if args.cmd == "show":
        saved = api.load(args.ref, root=args.root, qpu=args.qpu)
        if args.json:
            print(saved.manifest.to_json())
        else:
            _print_saved(saved)
        return 0

    if args.cmd == "verify":
        from nokhada_records.verify import verify
        cfg = load_config(root=args.root)
        report = verify(cfg.require_root(), qpu=args.qpu, hashes=not args.no_hash, gc=args.gc)
        print("\n".join(report.lines()))
        return 0 if report.ok else 1

    if args.cmd in ("register", "push"):
        saved = api.load(args.ref, root=args.root, qpu=args.qpu)
        api.sync_record(saved, register=args.cmd == "register", push=(args.cmd == "push") or args.push,
                        passthrough=getattr(args, "passthrough", False), force_push=True, strict=True)
        _print_saved(saved)
        return 0

    if args.cmd == "sniff":
        from nokhada_records.registry import adapters
        source = Path(args.source) if Path(args.source).exists() else args.source
        scores = {name: ad.sniff(source, None) for name, ad in adapters().items()}
        for name, score in sorted(scores.items(), key=lambda kv: -kv[1]):
            print(f"{name:12} {score}")
        if not scores:
            print("no adapters installed")
        return 0

    return 2


if __name__ == "__main__":                                        # pragma: no cover
    sys.exit(main())
