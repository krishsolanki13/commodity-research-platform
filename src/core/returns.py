"""Price returns that stay defined through non-positive prices.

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
