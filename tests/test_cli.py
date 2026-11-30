import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run(*args: str, env: dict, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", "-m", "nokhada_records.cli", *args], input=stdin, capture_output=True,
                          text=True, env=env, cwd=str(ROOT))


@pytest.fixture
def env(tmp_path):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("NOKHADA_", "NOKHADA_RECORDS_"))}
    e["NOKHADA_RECORDS_CONFIG"] = str(tmp_path / "config.toml")
    e["PYTHONPATH"] = str(ROOT / "src")
    e["PYTHONIOENCODING"] = "utf-8"
    return e


def test_configure_config_publish_show_verify_schema(tmp_path, env):
    root = tmp_path / "records"
    r = run("configure", "--root", str(root), "--qpu", "qpu_cli", "--tz", "UTC", "--dashboard", "http://d", "--token", "qpumcp_x", env=env)
    assert r.returncode == 0, r.stderr
    assert "token not saved" in r.stderr
    r = run("config", env=env)
    assert r.returncode == 0 and "qpu_cli" in r.stdout and "qpumcp_x" not in r.stdout

    record = {"name": "T1 from stdin", "qpu": "qpu_cli", "stack": "cli_test", "targets": ["q0"],
              "started_at": "2026-03-01T10:15:30.123Z", "status": "success",
              "results": [{"element_id": "q0", "quantity": "t1", "value": 1.2e-5, "unit": "s"}],
              "updates": [{"element_id": "q0", "parameter_name": "qoi.t1", "value": 1.2e-5}]}
    r = run("publish", "-", "--no-push", "--no-register", env=env, stdin=json.dumps(record))
    assert r.returncode == 0, r.stderr
    assert "created" in r.stdout and "qpu_cli/20260301/" in r.stdout
    key = r.stdout.split("-> ")[1].split()[0]
    record_dir = root / Path(*key.split("/"))
    assert (record_dir / "manifest.json").is_file() and (record_dir / "updates.json").is_file()

    r = run("show", str(record_dir), env=env)
    assert r.returncode == 0 and "T1 from stdin" in r.stdout
    r = run("show", key, "--json", env=env)
    assert r.returncode == 0 and json.loads(r.stdout)["stack"] == "cli_test"
    r = run("verify", env=env)
    assert r.returncode == 0 and "1 record(s) checked, 0 problem(s)" in r.stdout
    r = run("publish", "-", "--no-push", "--no-register", env=env, stdin=json.dumps(record))
    assert r.returncode == 0 and "skipped" in r.stdout
    r = run("schema", env=env)
    assert r.returncode == 0 and json.loads(r.stdout)["title"].startswith("nokhada_records")
    r = run("sniff", str(record_dir), env=env)
    assert r.returncode == 0


def test_errors_exit_2(tmp_path, env):
    r = run("show", str(tmp_path / "missing"), "--root", str(tmp_path), env=env)
    assert r.returncode == 2 and "error:" in r.stderr
