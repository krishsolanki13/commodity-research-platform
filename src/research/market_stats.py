"""Statistics of one price series, as the market screens show them.

Every figure is computed from the full daily series. The API thins prices for
drawing only, and no statistic is taken from a thinned series. Returns divide by
the absolute previous price (src.core.returns.price_return), so they also hold
through a price below zero.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from src.core.returns import price_return

WEEK, MONTH, YEAR = 5, 21, 252  # bars
VOLATILITY_WINDOW = 63
SPARKLINE_BARS = 20
DEFAULT_BINS = 40
_TAIL = 0.005  # share of the returns in each of the two open end bins


@dataclass(frozen=True)
class ReturnDistribution:
    """Histogram of the daily price returns of one market.

    counts[i] returns lie between edges[i] and edges[i + 1]. The bins have one
    width except the first and the last, which reach to the smallest and to the
    largest return, so that a few extreme days do not squeeze all others into one
    bin. The counts add up to n.
    """

    n: int
    edges: list[float]
    counts: list[int]
    mean: float | None
    median: float | None


def daily_returns(close: pd.Series) -> pd.Series:
    """Daily price returns. A missing close keeps the last one."""
    return price_return(close.ffill())


def period_return(close: pd.Series, bars: int) -> float | None:
    """Price return over the last ``bars`` bars, None with too few of them."""
    if len(close) == 0:
        return None
    value = float(price_return(close.ffill(), bars).iloc[-1])
    return None if math.isnan(value) else value


def realized_volatility(close: pd.Series) -> float | None:
    """Annualized standard deviation of the last 63 daily returns."""
    returns = daily_returns(close).iloc[-VOLATILITY_WINDOW:].dropna()
    return float(returns.std() * math.sqrt(252)) if len(returns) > 1 else None


def return_distribution(
    close: pd.Series, bins: int = DEFAULT_BINS
) -> ReturnDistribution:
    """Histogram, mean and median of the daily price returns.

    Args:
        close: Full daily close series.
        bins: Number of bins of equal width between the two end bins.
    """
    returns = daily_returns(close).dropna().to_numpy(dtype=float)
    if returns.size == 0:
        return ReturnDistribution(0, [], [], None, None)
    smallest, largest = float(returns.min()), float(returns.max())
    low, high = (float(q) for q in np.quantile(returns, [_TAIL, 1.0 - _TAIL]))
    if low == high:
        low, high = smallest, largest
    if low == high:
        edges = np.array([low, high])
    else:
        edges = np.linspace(low, high, bins + 1)
        if smallest < low:
            edges = np.insert(edges, 0, smallest)
        if largest > high:
            edges = np.append(edges, largest)
    counts, edges = np.histogram(returns, bins=edges)
    return ReturnDistribution(
        n=int(returns.size),
        edges=[float(edge) for edge in edges],
        counts=[int(count) for count in counts],
        mean=float(returns.mean()),
        median=float(np.median(returns)),
    )


def cumulative_return(close: pd.Series) -> pd.Series:
    """Return since the first price of the series, on the dates of the series.

    Zero on the first bar. NaN on every bar when the first price is zero.
    """
    known = close.dropna()
    if len(known) == 0:
        return close.astype(float)
    base = float(known.iloc[0])
    return (close - base) / abs(base) if base != 0.0 else close * float("nan")
