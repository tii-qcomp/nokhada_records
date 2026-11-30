"""
nokhada_records: one common record for QPU calibration experiments.

    from nokhada_records import ExperimentRecord, publish

    rec = ExperimentRecord(name="T1", qpu="qpu191", stack="my_stack", targets=["q0"])
    rec.add_dataset(ds, "dataset")
    rec.add_figure(fig, "t1_q0", target="q0")
    rec.add_result("q0", "t1", 14.1e-6, error=5e-7, unit="s")
    rec.add_update("q0", "qoi.t1", 14.1e-6, previous=13.9e-6, unit="s")
    receipt = publish(rec)        # written under the records root, registered, telemetry pushed

``publish`` also accepts the native objects / folders of Quantify, qibocal and
Qualibrate through adapters.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("nokhada-records")
except PackageNotFoundError:                 # pragma: no cover - running from a checkout
    __version__ = "0.1.0"

from nokhada_records.api import load, publish, sync_record, to_records
from nokhada_records.config import Config, configure, load_config
from nokhada_records.model import Manifest, NativeRef, ParameterUpdate, ResultRow
from nokhada_records.record import ExperimentRecord
from nokhada_records.store.base import Store
from nokhada_records.store.local import LocalStore
from nokhada_records.writer import SavedRecord

__all__ = [
    "__version__", "publish", "load", "sync_record", "to_records", "ExperimentRecord", "SavedRecord", "Manifest",
    "NativeRef", "ParameterUpdate", "ResultRow", "Config", "configure", "load_config", "Store", "LocalStore",
]
