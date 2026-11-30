import dataclasses
import json
import math
from datetime import datetime, timezone

import numpy as np
import pytest
from pydantic import BaseModel

from nokhada_records.jsonsafe import TooLargeForJson, dumps, jsonsafe, loads_lenient


class FakeUFloat:
    def __init__(self, n, s):
        self.nominal_value, self.std_dev = n, s


@dataclasses.dataclass
class DC:
    a: int
    b: float


class PM(BaseModel):
    x: int
    y: list[float]


def test_nan_and_inf_become_null():
    assert jsonsafe(float("nan")) is None
    assert jsonsafe(np.float64("inf")) is None
    assert jsonsafe({"a": [1.0, float("nan")]}) == {"a": [1.0, None]}


def test_numpy_scalars_and_arrays():
    assert jsonsafe(np.int64(3)) == 3 and isinstance(jsonsafe(np.int64(3)), int)
    assert jsonsafe(np.bool_(True)) is True
    assert jsonsafe(np.array([1, 2])) == [1, 2]
    rec = np.rec.array([(1, 2.0)], dtype=[("i", "i4"), ("f", "f8")])
    assert jsonsafe(rec) == [{"i": 1, "f": 2.0}]
    with pytest.raises(TooLargeForJson):
        jsonsafe(np.zeros(10_001))


def test_ufloat_both_forms():
    assert jsonsafe(FakeUFloat(1.5, 0.1)) == {"value": 1.5, "error": 0.1}
    assert jsonsafe({"__dtype__": "UFloat", "nominal_value": 2.0, "std_dev": float("nan")}) == {"value": 2.0, "error": None}


def test_complex_datetime_set_dataclass_pydantic():
    assert jsonsafe(1 + 2j) == {"re": 1.0, "im": 2.0}
    assert jsonsafe(datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=timezone.utc)) == "2026-01-02T03:04:05.678Z"
    assert jsonsafe({3, 1, 2}) == [1, 2, 3]
    assert jsonsafe(DC(1, 2.5)) == {"a": 1, "b": 2.5}
    assert jsonsafe(PM(x=1, y=[1.0])) == {"x": 1, "y": [1.0]}
    assert jsonsafe({1: "a"}) == {"1": "a"}


def test_dumps_never_emits_nan():
    text = dumps({"v": math.nan, "w": [math.inf]})
    assert "NaN" not in text and "Infinity" not in text
    assert json.loads(text) == {"v": None, "w": [None]}


def test_loads_lenient_scrubs_nan():
    assert loads_lenient('{"a": NaN, "b": 1}') == {"a": None, "b": 1}
