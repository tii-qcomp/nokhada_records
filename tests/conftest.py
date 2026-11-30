"""Shared fixtures: an isolated configuration, a scratch records root and a sample record."""

from __future__ import annotations

import struct
import zlib
from datetime import datetime, timezone

import numpy as np
import pytest

from nokhada_records.config import Config
from nokhada_records.record import ExperimentRecord
from nokhada_records.store.local import LocalStore

T0 = datetime(2026, 3, 1, 10, 15, 30, 123000, tzinfo=timezone.utc)
T1 = datetime(2026, 3, 1, 10, 16, 2, 500000, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """No real config file, no dashboard env, no records root from the environment."""
    monkeypatch.setenv("NOKHADA_RECORDS_CONFIG", str(tmp_path / "config.toml"))
    for var in ("NOKHADA_RECORDS_ROOT", "NOKHADA_RECORDS_TZ", "NOKHADA_URL", "NOKHADA_TOKEN",
                "NOKHADA_QPU", "NOKHADA_VERIFY"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "records"


@pytest.fixture
def store(root):
    return LocalStore(root)


@pytest.fixture
def cfg(root):
    return Config(root=str(root), tz="UTC", qpu="qpu_test")


@pytest.fixture
def dash_cfg(root):
    return Config(root=str(root), tz="UTC", qpu="qpu_test", dashboard_url="http://dash.test", token="qpumcp_test_token_0000")


def png_bytes(width: int = 2, height: int = 2) -> bytes:
    """A valid tiny RGB PNG without any imaging dependency."""
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def make_record(**overrides) -> ExperimentRecord:
    rec = ExperimentRecord(name="T1 experiment q0", qpu="qpu_test", stack="unit_test", started_at=T0, finished_at=T1,
                           targets=["q0"], status="success", parameters={"delays_ns": [0, 100, 200], "shots": 1024},
                           author="tester", tags=["coherence"])
    for k, v in overrides.items():
        setattr(rec, k, v)
    rec.add_dataset({"delay": np.arange(3) * 1e-7, "prob": np.array([1.0, 0.5, 0.25])}, "dataset")
    rec.add_figure(png_bytes(), "t1_q0", target="q0", title="T1 decay")
    rec.add_result("q0", "t1", 14.1e-6, error=5e-7, unit="s")
    rec.add_result("q0", "fit.amplitude", 0.98, kind="fit")
    rec.add_update("q0", "qoi.t1", 14.1e-6, previous=13.9e-6, unit="s", native_name="T1")
    rec.add_update("q0", None, 42, native_name="weird.native.param")
    rec.add_platform({"elements": {"q0": {"qoi": {"t1": 14.1e-6}}}}, name="device.json")
    return rec


@pytest.fixture
def record():
    return make_record()
