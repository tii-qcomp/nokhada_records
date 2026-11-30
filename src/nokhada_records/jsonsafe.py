"""
JSON-safe conversion of the values that calibration stacks produce.

``manifest.json``, ``results/results.json`` and ``updates.json`` are read by the
dashboard with a strict JSON parser (Starlette refuses NaN), so everything that
goes into them passes through :func:`jsonsafe` first:

* ``NaN`` / ``inf`` become ``null``;
* ``uncertainties`` values (anything with ``nominal_value`` and ``std_dev``) and
  quantify's ``{"__dtype__": "UFloat", "nominal_value": …, "std_dev": …}`` dicts
  become ``{"value": …, "error": …}``;
* numpy scalars become Python scalars, small arrays become lists, large arrays
  raise (they belong in a data file, not in a manifest);
* complex numbers become ``{"re": …, "im": …}``;
* datetimes become ISO-8601 UTC strings, paths become strings, enums their value,
  pydantic models and dataclasses their field dicts, sets become sorted lists;
* dictionary keys are coerced to ``str``.

Anything else falls back to ``str(obj)``.
"""

from __future__ import annotations

import dataclasses
import enum
import json
import math
import numbers
from datetime import date, datetime
from pathlib import PurePath
from typing import Any

import numpy as np

from nokhada_records.timeutil import isoz

MAX_INLINE_ARRAY = 10_000
"""Largest array (elements) that may be inlined into a JSON document."""


class TooLargeForJson(ValueError):
    """An array too large to inline; store it as a data file instead."""


def _is_ufloat(obj: Any) -> bool:
    return hasattr(obj, "nominal_value") and hasattr(obj, "std_dev") and not isinstance(obj, type)


def _ufloat_dict(nominal: Any, std: Any) -> dict:
    return {"value": jsonsafe(nominal), "error": jsonsafe(std)}


def jsonsafe(obj: Any, *, max_array: int = MAX_INLINE_ARRAY) -> Any:
    """Return a copy of *obj* that ``json.dumps(..., allow_nan=False)`` accepts."""
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, enum.Enum):
        return jsonsafe(obj.value, max_array=max_array)
    if isinstance(obj, (int, np.integer)) and not isinstance(obj, bool):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, (complex, np.complexfloating)):
        c = complex(obj)
        return {"re": jsonsafe(c.real), "im": jsonsafe(c.imag)}
    if isinstance(obj, np.bool_):
        return bool(obj)
    if _is_ufloat(obj):
        return _ufloat_dict(obj.nominal_value, obj.std_dev)
    if isinstance(obj, (datetime, date)):
        return isoz(obj) if isinstance(obj, datetime) else obj.isoformat()
    if isinstance(obj, PurePath):
        return str(obj)
    if isinstance(obj, (bytes, bytearray)):
        return f"<{len(obj)} bytes>"
    if isinstance(obj, np.ndarray):
        if obj.size > max_array:
            raise TooLargeForJson(f"array of {obj.size} elements is too large to inline")
        if obj.dtype.names:                     # structured array -> list of dicts
            return [{n: jsonsafe(row[n], max_array=max_array) for n in obj.dtype.names} for row in obj]
        return jsonsafe(obj.tolist(), max_array=max_array)
    if hasattr(obj, "model_dump") and callable(obj.model_dump):        # pydantic
        return jsonsafe(obj.model_dump(mode="python"), max_array=max_array)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return jsonsafe(dataclasses.asdict(obj), max_array=max_array)
    if isinstance(obj, dict):
        if obj.get("__dtype__") == "UFloat" and "nominal_value" in obj:
            return _ufloat_dict(obj.get("nominal_value"), obj.get("std_dev"))
        return {str(k): jsonsafe(v, max_array=max_array) for k, v in obj.items()}
    if isinstance(obj, (set, frozenset)):
        return sorted((jsonsafe(v, max_array=max_array) for v in obj), key=repr)
    if isinstance(obj, (list, tuple)):
        return [jsonsafe(v, max_array=max_array) for v in obj]
    if isinstance(obj, numbers.Number):
        return jsonsafe(float(obj), max_array=max_array)
    if hasattr(obj, "tolist") and callable(obj.tolist):              # xarray scalars, pandas values
        try:
            return jsonsafe(obj.tolist(), max_array=max_array)
        except Exception:
            pass
    return str(obj)


def dumps(obj: Any, *, indent: int | None = 2) -> str:
    """``json.dumps`` of :func:`jsonsafe` output; never emits NaN."""
    return json.dumps(jsonsafe(obj), indent=indent, allow_nan=False, ensure_ascii=False)


def loads_lenient(text: str) -> Any:
    """Parse JSON that may contain NaN/Infinity (qibocal writes them) and scrub them to null."""
    return jsonsafe(json.loads(text))
