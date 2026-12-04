"""Offline tests for the BE-15 --end cut (scripts/_acquire_utils.py). No network."""

from __future__ import annotations

import argparse
import datetime
import importlib.util
from pathlib import Path

import pandas as pd
import pytest

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "_acquire_utils.py"
_spec = importlib.util.spec_from_file_location("_acquire_utils", _PATH)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
drop_on_or_after = _mod.drop_on_or_after
parse_end_date = _mod.parse_end_date


def _frame(tz: str | None) -> pd.DataFrame:
    """Four daily rows: 2026-12-01 .. 2026-12-04."""
    index = pd.date_range("2026-12-01", periods=4, freq="D", tz=tz)
    return pd.DataFrame(
        {"Close": [1.0, 2.0, 3.0, 4.0], "Volume": [10, 20, 30, 40]}, index=index
    )


def test_tz_naive_index() -> None:
    kept, dropped = drop_on_or_after(_frame(None), datetime.date(2026, 12, 4))
    assert dropped == 1
    assert len(kept) == 3
    assert kept.index.max().date() == datetime.date(2026, 12, 3)


def test_tz_aware_utc_index() -> None:
    kept, dropped = drop_on_or_after(_frame("UTC"), datetime.date(2026, 12, 4))
    assert dropped == 1
    assert len(kept) == 3
    assert kept.index.max().date() == datetime.date(2026, 12, 3)


def test_end_after_last_row_drops_nothing() -> None:
    frame = _frame(None)
    kept, dropped = drop_on_or_after(frame, datetime.date(2026, 12, 5))
    assert dropped == 0
    assert len(kept) == 4
    pd.testing.assert_frame_equal(kept, frame)


def test_end_on_a_rows_date_drops_that_row_and_later() -> None:
    kept, dropped = drop_on_or_after(_frame(None), datetime.date(2026, 12, 3))
    assert dropped == 2
    assert len(kept) == 2
    assert kept.index.max().date() == datetime.date(2026, 12, 2)


def test_end_before_first_row_returns_empty_frame() -> None:
    frame = _frame(None)
    kept, dropped = drop_on_or_after(frame, datetime.date(2026, 11, 30))
    assert dropped == 4
    assert kept.empty
    assert list(kept.columns) == ["Close", "Volume"]


def test_tz_aware_uses_the_indexs_own_calendar_date() -> None:
    # 23:30 New York on 3 Dec is 04:30 UTC on 4 Dec. The row belongs to 3 Dec.
    index = pd.DatetimeIndex(["2026-12-03 23:30"], tz="America/New_York")
    frame = pd.DataFrame({"Close": [1.0]}, index=index)
    kept, dropped = drop_on_or_after(frame, datetime.date(2026, 12, 4))
    assert dropped == 0
    assert len(kept) == 1


def test_parse_end_date() -> None:
    assert parse_end_date("2026-12-04") == datetime.date(2026, 12, 4)
    with pytest.raises(argparse.ArgumentTypeError):
        parse_end_date("04/12/2026")
