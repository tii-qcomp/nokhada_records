"""
Configuration: the records root and the dashboard connection.

Precedence: explicit arguments > environment > ``~/.nokhada_records/config.toml``
(or the file named by ``NOKHADA_RECORDS_CONFIG``).

Environment variables
---------------------
``NOKHADA_RECORDS_ROOT``      records root (UNC path or directory); default on Windows is the NAS share
``NOKHADA_RECORDS_TZ``        zone of naive timestamps (``Europe/Rome``); default: the machine's zone
``NOKHADA_URL``     dashboard base URL (shared with the nokhada-client SDK)
``NOKHADA_TOKEN``   write-capable personal token (``qpumcp_…``), issued by a dashboard admin
``NOKHADA_QPU``     the QPU the records belong to (dashboard name or id)
``NOKHADA_VERIFY``  ``0`` disables TLS verification (self-signed dashboards)

``nokhada-records configure …`` writes the file; the token is written only with
``--save-token`` (file permissions are tightened where the OS supports it).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

try:
    import tomllib
except ImportError:                                # pragma: no cover - python 3.10
    import tomli as tomllib                        # type: ignore[no-redef]

DEFAULT_WINDOWS_ROOT = r"\\192.168.128.40\characterization\0_quantum_data\05_records"
CONFIG_ENV = "NOKHADA_RECORDS_CONFIG"
DEFAULT_CONFIG_PATH = Path.home() / ".nokhada_records" / "config.toml"

_ENV = {
    "root": "NOKHADA_RECORDS_ROOT",
    "tz": "NOKHADA_RECORDS_TZ",
    "dashboard_url": "NOKHADA_URL",
    "token": "NOKHADA_TOKEN",
    "qpu": "NOKHADA_QPU",
    "verify_tls": "NOKHADA_VERIFY",
}


@dataclass
class Config:
    root: Optional[str] = None
    tz: Optional[str] = None
    dashboard_url: Optional[str] = None
    token: Optional[str] = None
    qpu: Optional[str] = None
    verify_tls: bool = True
    timeout_s: float = 20.0
    source: dict[str, str] = field(default_factory=dict)   # field -> where it came from (for `nokhada-records config`)

    @property
    def dashboard_configured(self) -> bool:
        return bool(self.dashboard_url and self.token)

    def require_root(self) -> Path:
        if not self.root:
            raise ConfigError("No records root configured: run `nokhada-records configure --root <path>` "
                              "or set NOKHADA_RECORDS_ROOT.")
        return Path(self.root)

    def masked(self) -> dict[str, Any]:
        out = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "source"}
        if out.get("token"):
            t = out["token"]
            out["token"] = t[:10] + "..." + t[-4:] if len(t) > 16 else "..."
        return out


class ConfigError(RuntimeError):
    pass


def config_path() -> Path:
    return Path(os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG_PATH)


def _read_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as fp:
        data = tomllib.load(fp)
    flat: dict[str, Any] = {}
    flat.update({k: v for k, v in data.items() if not isinstance(v, dict)})
    dash = data.get("dashboard") or {}
    for k, v in dash.items():
        flat["dashboard_url" if k == "url" else k] = v
    return flat


def load_config(**overrides: Any) -> Config:
    """Merge file, environment and explicit *overrides* (``None`` values are ignored)."""
    cfg = Config()
    src: dict[str, str] = {}
    path = config_path()
    for k, v in _read_file(path).items():
        if k in {f.name for f in fields(Config)} and v is not None and v != "":
            setattr(cfg, k, v)
            src[k] = str(path)
    for name, env in _ENV.items():
        raw = os.environ.get(env)
        if raw is None or raw == "":
            continue
        if name == "verify_tls":
            cfg.verify_tls = raw.strip().lower() not in {"0", "false", "no", "off"}
        else:
            setattr(cfg, name, raw)
        src[name] = env
    for k, v in overrides.items():
        if v is None:
            continue
        if not hasattr(cfg, k):
            raise TypeError(f"unknown config option {k!r}")
        setattr(cfg, k, v)
        src[k] = "argument"
    if not cfg.root and sys.platform == "win32":
        cfg.root = DEFAULT_WINDOWS_ROOT
        src["root"] = "default"
    cfg.source = src
    if cfg.root:
        cfg.root = str(cfg.root)
    return cfg


def _toml_str(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    text = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def configure(*, root: Optional[str] = None, dashboard_url: Optional[str] = None, token: Optional[str] = None,
              qpu: Optional[str] = None, tz: Optional[str] = None, verify_tls: Optional[bool] = None,
              save_token: bool = False, path: Optional[Path] = None) -> Path:
    """Merge the given settings into the config file and return its path."""
    path = Path(path or config_path())
    current = _read_file(path)
    new = dict(current)
    for k, v in {"root": root, "tz": tz, "dashboard_url": dashboard_url, "qpu": qpu, "verify_tls": verify_tls}.items():
        if v is not None:
            new[k] = v
    if token is not None:
        if save_token:
            new["token"] = token
        else:
            new.pop("token", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    top = {k: v for k, v in new.items() if k in ("root", "tz")}
    dash = {("url" if k == "dashboard_url" else k): v for k, v in new.items()
            if k in ("dashboard_url", "token", "qpu", "verify_tls")}
    lines = ["# nokhada_records configuration (written by `nokhada-records configure`)"]
    lines += [f"{k} = {_toml_str(v)}" for k, v in top.items()]
    if dash:
        lines += ["", "[dashboard]"] + [f"{k} = {_toml_str(v)}" for k, v in dash.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:                                    # pragma: no cover - windows ACLs
        pass
    return path
