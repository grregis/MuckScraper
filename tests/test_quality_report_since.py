"""quality_report's --since parsing (2026-12-20): any ISO form becomes naive
UTC, so it compares with the database's naive UTC columns."""
from datetime import datetime

from news_fetcher.quality_report import _parse_iso


def test_naive_time_is_kept_as_utc():
    assert _parse_iso("2026-12-16T20:30:00") == datetime(2026, 12, 16, 20, 30)


def test_utc_offset_is_dropped():
    assert _parse_iso("2026-12-17T01:30:00+00:00") == datetime(2026, 12, 17, 1, 30)
    assert _parse_iso("2026-12-17T01:30:00Z") == datetime(2026, 12, 17, 1, 30)


def test_eastern_offset_is_converted():
    assert _parse_iso("2026-12-16T20:30:00-05:00") == datetime(2026, 12, 17, 1, 30)
    assert _parse_iso("2026-12-16T20:30:00-05:00").tzinfo is None


def test_bad_or_empty_value():
    assert _parse_iso("") is None
    assert _parse_iso(None) is None
    assert _parse_iso("yesterday") is None
