"""Historical-simulation VaR and ES, and the out-of-sample backtest of that VaR.

One estimator serves the headline figures, the per-asset figures and the
backtest, so the number that is tested is the number that is reported.

The quantile uses the Weibull plotting position, p(n + 1): for n values drawn
from one distribution, the chance that the next value falls below the estimate
is then p on average, when p(n + 1) is at least 1.

For a confidence level c and a window of n daily P&L values:

    q     = Weibull quantile of the window at 1 - c
    VaR_c = max(-q, 0)
    ES_c  = max(-mean(values <= q), 0), or VaR_c when no value is that low

VaR and ES are positive loss magnitudes. ES is never below VaR.

The backtest estimates the VaR of day t from the days t - window to t - 1
only, and counts day t as an exception when its P&L is below minus that VaR.
Three likelihood-ratio tests are reported:

    Kupiec (1995)          exception frequency, chi-squared with 1 degree
    Christoffersen (1998)  independence of consecutive exceptions, 1 degree
    Conditional coverage   the sum of the two, 2 degrees

A test that does not reject is weak evidence that a rolling VaR is right: the
estimate follows the data it is tested on, so the Kupiec test rejects a correct
model far less often than its 5% level on long samples.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

from src.core.types import VarBacktest, VarBacktestLevel

MIN_WINDOW_OBS = 20
MIN_EVALUATED_DAYS = 30
MIN_ACTIVE_DAYS = 20
TRAFFIC_LIGHT_DAYS = 250


def historical_var_es(
    window_values: np.ndarray, confidence: float
) -> tuple[float, float]:
    """Return (VaR, ES) of one window of daily P&L values.

    Args:
        window_values: Daily P&L values without NaN; losses are negative.
        confidence: Level such as 0.95 or 0.99.

    Returns:
        Positive loss magnitudes, both NaN for an empty window.
    """
    values = np.asarray(window_values, dtype=float)
    if values.size == 0:
        return float("nan"), float("nan")
    quantile = float(np.quantile(values, 1.0 - confidence, method="weibull"))
    var = max(-quantile, 0.0)
    tail = values[values <= quantile]
    es = var if tail.size == 0 else max(-float(tail.mean()), 0.0)
    return var, es


def rolling_var(pnl: pd.Series, window: int, confidence: float) -> pd.Series:
    """Return the VaR of each day, estimated from the ``window`` days before it.

    Args:
        pnl: Daily P&L, oldest first. NaN values are dropped first.
        window: Number of earlier days used for each estimate.
        confidence: Level such as 0.99.

    Returns:
        One positive loss magnitude per day that has a full window before it,
        indexed by that day. Empty when no day has one.
    """
    clean = pnl.dropna()
    if len(clean) <= window:
        return pd.Series(index=clean.index[:0], dtype=float)
    history = sliding_window_view(clean.to_numpy(dtype=float), window)[:-1]
    quantiles = np.quantile(history, 1.0 - confidence, axis=1, method="weibull")
    return pd.Series(np.maximum(-quantiles, 0.0), index=clean.index[window:])


def _count_log(count: int, probability: float) -> float:
    """count * ln(probability), taking 0 ln 0 as 0."""
    return count * math.log(probability) if count > 0 else 0.0


def _chi2_sf_1(statistic: float) -> float:
    """P-value of a chi-squared statistic with 1 degree of freedom."""
    return math.erfc(math.sqrt(statistic / 2.0))


def _chi2_sf_2(statistic: float) -> float:
    """P-value of a chi-squared statistic with 2 degrees of freedom."""
    return math.exp(-statistic / 2.0)


def kupiec_test(exceptions: int, n: int, probability: float) -> tuple[float, float]:
    """Kupiec proportion-of-failures test.

    Args:
        exceptions: Number of exception days.
        n: Number of days tested, at least 1.
        probability: Expected exception rate, 1 - confidence.

    Returns:
        The likelihood-ratio statistic, never negative, and its p-value.
    """
    observed = exceptions / n
    null = _count_log(n - exceptions, 1.0 - probability) + _count_log(
        exceptions, probability
    )
    fitted = _count_log(n - exceptions, 1.0 - observed) + _count_log(
        exceptions, observed
    )
    statistic = max(-2.0 * (null - fitted), 0.0)
    return statistic, _chi2_sf_1(statistic)


def christoffersen_test(exceptions: np.ndarray) -> tuple[float, float]:
    """Christoffersen independence test of a sequence of exception flags.

    The counts are of transitions from one day to the next, so a sequence of n
    days gives n - 1 of them. A sequence without exceptions gives 0, p = 1.

    Args:
        exceptions: Boolean or 0/1 flags, oldest first.

    Returns:
        The likelihood-ratio statistic, never negative, and its p-value.
    """
    flags = np.asarray(exceptions, dtype=bool)
    before, after = flags[:-1], flags[1:]
    n00 = int(np.sum(~before & ~after))
    n01 = int(np.sum(~before & after))
    n10 = int(np.sum(before & ~after))
    n11 = int(np.sum(before & after))
    total = n00 + n01 + n10 + n11
    if total == 0:
        return 0.0, 1.0
    pooled = (n01 + n11) / total
    after_quiet = n01 / (n00 + n01) if n00 + n01 else 0.0
    after_exception = n11 / (n10 + n11) if n10 + n11 else 0.0
    null = _count_log(n00 + n10, 1.0 - pooled) + _count_log(n01 + n11, pooled)
    fitted = (
        _count_log(n00, 1.0 - after_quiet)
        + _count_log(n01, after_quiet)
        + _count_log(n10, 1.0 - after_exception)
        + _count_log(n11, after_exception)
    )
    statistic = max(-2.0 * (null - fitted), 0.0)
    return statistic, _chi2_sf_1(statistic)


def _traffic_light(exceptions: int) -> str:
    """Basel zone for the exceptions of 250 days of 99% VaR."""
    if exceptions <= 4:
        return "green"
    return "yellow" if exceptions <= 9 else "red"


def not_applicable(window: int, reason: str) -> VarBacktest:
    """A backtest result that states why there is nothing to report."""
    return VarBacktest(status="not_applicable", reason=reason, window=window)


def var_backtest(
    pnl: pd.Series,
    window: int = 252,
    levels: tuple[float, ...] = (0.95, 0.99),
) -> VarBacktest:
    """Out-of-sample backtest of historical-simulation VaR.

    Args:
        pnl: Daily P&L, oldest first. NaN values are dropped first.
        window: Number of earlier days used for each day's VaR.
        levels: Confidence levels to test.

    Returns:
        VarBacktest with one block per level, keyed "95", "99" and so on. The
        traffic light is filled on the 99% block, from the last 250 tested
        days, and left empty when fewer were tested.
    """
    clean = pnl.dropna()
    evaluated = max(len(clean) - window, 0)
    if evaluated < MIN_EVALUATED_DAYS:
        return not_applicable(
            window,
            f"{evaluated} days have {window} days of P&L before them; "
            f"{MIN_EVALUATED_DAYS} are needed",
        )

    realised = clean.to_numpy(dtype=float)[window:]
    blocks: dict[str, VarBacktestLevel] = {}
    for confidence in levels:
        probability = 1.0 - confidence
        var = rolling_var(clean, window, confidence).to_numpy()
        flags = realised < -var
        count = int(flags.sum())
        lr_uc, p_uc = kupiec_test(count, evaluated, probability)
        lr_ind, p_ind = christoffersen_test(flags)
        block = VarBacktestLevel(
            n=evaluated,
            exceptions=count,
            expected=evaluated * probability,
            kupiec_lr=lr_uc,
            kupiec_p=p_uc,
            christoffersen_lr=lr_ind,
            christoffersen_p=p_ind,
            cc_lr=lr_uc + lr_ind,
            cc_p=_chi2_sf_2(lr_uc + lr_ind),
        )
        name = str(round(confidence * 100))
        if name == "99" and evaluated >= TRAFFIC_LIGHT_DAYS:
            recent = int(flags[-TRAFFIC_LIGHT_DAYS:].sum())
            block.traffic_light = _traffic_light(recent)
            block.traffic_light_exceptions = recent
        blocks[name] = block

    return VarBacktest(status="ok", reason=None, window=window, levels=blocks)
