"""Price returns, and the placing of daily P&L on a shared calendar.

A percentage change divides by the previous price, so it changes sign when the
previous price is negative and is undefined when it is zero. The helper here
divides the price change by the absolute value of the previous price: the sign of
the return is then the sign of the price change, and a zero previous price gives
NaN.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def price_return(price: pd.Series, periods: int = 1) -> pd.Series:
    """Return (p[t] - p[t-periods]) / |p[t-periods]| for every bar t.

    The first ``periods`` values are NaN, and so is every value whose previous
    price is zero. On strictly positive prices the result equals
    ``price.pct_change(periods)``.
    """
    previous = price.shift(periods)
    denominator = previous.abs().replace(0.0, np.nan)
    return (price - previous) / denominator


def align_to_calendar(pnl: pd.Series, calendar: pd.Index) -> pd.Series:
    """Return the daily P&L series ``pnl`` totalled on the dates of ``calendar``.

    A portfolio is kept on the dates all its assets share, but each asset also
    earns P&L on its other trading days. P&L dated s is added to the first
    calendar date on or after s, so it is not lost and the change in summed
    equity between two calendar dates equals the P&L of the later one. P&L
    dated before the first calendar date is left out, because the equity level
    on that date already holds it. P&L after the last calendar date is left out,
    because no calendar date follows it. Missing values count as zero.

    Args:
        pnl: Daily P&L of one asset, indexed by date.
        calendar: Sorted dates of the portfolio.

    Returns:
        P&L indexed by ``calendar``, zero where nothing falls.
    """
    values = pnl.fillna(0.0)
    if len(calendar) == 0:
        return pd.Series(index=calendar, dtype=float, name=pnl.name)
    inside = values[(values.index >= calendar[0]) & (values.index <= calendar[-1])]
    positions = calendar.searchsorted(inside.index, side="left")
    totals = np.bincount(
        positions,
        weights=inside.to_numpy(dtype=float),
        minlength=len(calendar),
    )
    return pd.Series(totals.astype(float), index=calendar, name=pnl.name)
