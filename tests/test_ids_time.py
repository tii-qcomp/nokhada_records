from datetime import datetime, timezone

from nokhada_records.ids import element_id, gen_record_id, is_tuid, slug, tuid_name, tuid_prefix, tuid_to_datetime
from nokhada_records.timeutil import isoz, local_day, parse_iso, to_utc

TUID = "20261124-102158-104-96912b"
FOLDER = TUID + "-T1 experiment q0"


def test_tuid_detection_and_parts():
    assert is_tuid(TUID) and not is_tuid(TUID + "x") and not is_tuid(42)
    assert tuid_prefix(FOLDER) == TUID
    assert tuid_name(FOLDER) == "T1 experiment q0"
    assert tuid_prefix("random folder") is None
    assert tuid_name(TUID) == ""


def test_tuid_to_datetime_uses_lab_zone():
    dt = tuid_to_datetime(TUID, tz="UTC")
    assert dt == datetime(2026, 11, 24, 10, 21, 58, 104000, tzinfo=timezone.utc)
    rome = tuid_to_datetime(TUID, tz="Europe/Rome")
    assert to_utc(rome).hour == 9                       # CET in November


def test_gen_record_id_is_deterministic_and_tuid_shaped():
    t = datetime(2026, 3, 1, 10, 15, 30, 123000, tzinfo=timezone.utc)
    a = gen_record_id(t, "qibocal|qpu1|run/t1-0", tz="UTC")
    b = gen_record_id(t, "qibocal|qpu1|run/t1-0", tz="UTC")
    c = gen_record_id(t, "qibocal|qpu1|run/t1-1", tz="UTC")
    assert a == b and a != c and is_tuid(a)
    assert a.startswith("20260301-101530-123-")


def test_slug_and_element_id():
    assert slug("T1 experiment q0") == "T1_experiment_q0"
    assert slug("  ../weird name!! ") == "weird_name"
    assert slug("", default="record") == "record"
    assert len(slug("x" * 100)) <= 48
    assert element_id(0) == "q0" and element_id("q0") == "q0"
    assert element_id((0, 1)) == "q0_q1" and element_id("0-1") == "q0_q1" and element_id([2, 3]) == "q2_q3"
    assert element_id("f0") == "f0"


def test_time_helpers():
    naive = datetime(2026, 7, 1, 12, 0, 0)
    assert to_utc(naive, tz="Europe/Rome").hour == 10
    assert isoz(datetime(2026, 1, 2, 3, 4, 5, 678900, tzinfo=timezone.utc)) == "2026-01-02T03:04:05.678Z"
    assert parse_iso("2026-01-02T03:04:05.678Z") == datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=timezone.utc)
    late = datetime(2026, 3, 1, 23, 30, tzinfo=timezone.utc)
    assert local_day(late, tz="UTC") == "20260301"
    assert local_day(late, tz="Asia/Dubai") == "20260302"     # the lab's day, not UTC's
