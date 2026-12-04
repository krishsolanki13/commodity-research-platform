"""Shared helpers for the acquisition scripts (BE-15)."""

from __future__ import annotations

import argparse
import datetime

import pandas as pd


def parse_end_date(value: str) -> datetime.date:
    """argparse type for --end: a YYYY-MM-DD date, used as an exclusive upper bound."""
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"invalid date {value!r}; expected YYYY-MM-DD"
        ) from exc


def drop_on_or_after(df: pd.DataFrame, end: datetime.date) -> tuple[pd.DataFrame, int]:
    """Drop rows whose index date is on or after ``end`` (``end`` is exclusive).

    The date is the calendar date part of the index. A tz-aware index keeps the
    wall-clock date of its own time zone (it is not converted to UTC). The
    result may be empty; the columns are preserved. Returns the filtered frame
    and the number of rows dropped.
    """
    index = pd.DatetimeIndex(df.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    keep = index.normalize() < pd.Timestamp(end)
    kept = df.loc[keep]
    return kept, int(len(df) - len(kept))
