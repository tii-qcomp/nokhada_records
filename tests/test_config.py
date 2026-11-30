import sys

import pytest

from nokhada_records.config import DEFAULT_WINDOWS_ROOT, ConfigError, config_path, configure, load_config


def test_configure_writes_file_and_load_reads_it(tmp_path):
    path = configure(root=str(tmp_path / "r"), dashboard_url="http://d", token="qpumcp_secret_xyz", qpu="qpu1",
                     tz="Europe/Rome")
    assert path == config_path()
    text = path.read_text()
    assert "qpumcp_secret_xyz" not in text                   # token not saved without save_token
    cfg = load_config()
    assert cfg.root == str(tmp_path / "r") and cfg.dashboard_url == "http://d" and cfg.qpu == "qpu1" and cfg.tz == "Europe/Rome"
    assert cfg.token is None and not cfg.dashboard_configured
    configure(token="qpumcp_secret_xyz", save_token=True)
    cfg = load_config()
    assert cfg.token == "qpumcp_secret_xyz" and cfg.dashboard_configured
    assert "qpumcp_secret_xyz" not in str(cfg.masked())


def test_precedence_env_over_file_and_args_over_env(tmp_path, monkeypatch):
    configure(root=str(tmp_path / "file_root"), qpu="from_file")
    monkeypatch.setenv("NOKHADA_RECORDS_ROOT", str(tmp_path / "env_root"))
    monkeypatch.setenv("NOKHADA_VERIFY", "0")
    cfg = load_config()
    assert cfg.root == str(tmp_path / "env_root") and cfg.qpu == "from_file" and cfg.verify_tls is False
    cfg = load_config(root=str(tmp_path / "arg_root"), qpu=None)
    assert cfg.root == str(tmp_path / "arg_root") and cfg.source["root"] == "argument" and cfg.qpu == "from_file"


def test_default_root_and_require_root():
    cfg = load_config()
    if sys.platform == "win32":
        assert cfg.root == DEFAULT_WINDOWS_ROOT and cfg.source["root"] == "default"
    else:
        assert cfg.root is None
        with pytest.raises(ConfigError):
            cfg.require_root()


def test_unknown_override_rejected():
    with pytest.raises(TypeError):
        load_config(bogus=1)
