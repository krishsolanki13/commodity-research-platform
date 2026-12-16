"""Statistical inference for Sharpe ratio estimation.

All functions take daily returns. Sharpe ratios are annualised by sqrt(F)
with F = 252. The standard error is the non-normality-adjusted standard error
(Mertens 2002); assumes no serial correlation.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import pandas as pd


def sharpe_se(returns: pd.Series, annual_factor: float = 252.0) -> float:
    """Compute the non-normality-adjusted standard error (Mertens 2002).

    Assumes no serial correlation. Uses the per-period Sharpe inside the
    bracket, then scales by sqrt(annual_factor):

        sr_p = mean / std(ddof=1)
        g3 = skewness, g4 = raw kurtosis (excess + 3)
        bracket = 1 - g3*sr_p + (g4 - 1)/4 * sr_p**2
        se_p = sqrt(bracket / (T - 1))
        return sqrt(annual_factor) * se_p

    Args:
        returns: Daily P&L return series (not annualised).
        annual_factor: Annualisation factor (252 for daily returns).

    Returns:
        Standard error of the annualised Sharpe ratio.
        Returns NaN when T < 4, std <= 0, or bracket <= 0.
    """
    clean = returns.dropna()
    T = len(clean)  # noqa: N806
    if T < 4:
        return float("nan")

    mean_r = float(clean.mean())
    std_r = float(clean.std(ddof=1))
    if std_r <= 0:
        return float("nan")

    sr_p = mean_r / std_r
    g3 = float(clean.skew())
    g4 = float(clean.kurtosis()) + 3.0
    bracket = 1.0 - g3 * sr_p + (g4 - 1.0) / 4.0 * sr_p**2
    if bracket <= 0:
        return float("nan")

    se_p = math.sqrt(bracket / (T - 1))
    return float(math.sqrt(annual_factor) * se_p)


def probabilistic_sharpe_ratio(
    returns: pd.Series,
    sr_benchmark: float = 0.0,
    annual_factor: float = 252.0,
) -> float:
    """Compute the Probabilistic Sharpe Ratio (PSR).

    sr_benchmark is in annualised Sharpe units. The test uses the per-period
    form z = (sr_p - sr_benchmark / sqrt(annual_factor)) / se_p.

    Args:
        returns: Daily return series.
        sr_benchmark: Benchmark Sharpe ratio in annualised units. Default 0.
        annual_factor: Annualisation factor.

    Returns:
        PSR as a probability in [0, 1]. Returns NaN under the same
        conditions as sharpe_se.
    """
    clean = returns.dropna()
    T = len(clean)  # noqa: N806
    if T < 4:
        return float("nan")

    mean_r = float(clean.mean())
    std_r = float(clean.std(ddof=1))
    if std_r <= 0:
        return float("nan")

    sr_p = mean_r / std_r
    g3 = float(clean.skew())
    g4 = float(clean.kurtosis()) + 3.0
    bracket = 1.0 - g3 * sr_p + (g4 - 1.0) / 4.0 * sr_p**2
    if bracket <= 0:
        return float("nan")

    se_p = math.sqrt(bracket / (T - 1))
    if se_p <= 0:
        return float("nan")

    z = (sr_p - sr_benchmark / math.sqrt(annual_factor)) / se_p
    return float(_norm_cdf(z))


def expected_max_z(n_trials: int) -> float:
    """Expected maximum of n_trials standard normal draws.

    (1 - g) * ppf(1 - 1/N) + g * ppf(1 - 1/(N*e)) with
    g = 0.5772156649015328. Returns 0.0 when n_trials <= 1.
    """
    if n_trials <= 1:
        return 0.0

    gamma_em = 0.5772156649015328
    p1 = 1.0 - 1.0 / n_trials
    p2 = 1.0 - 1.0 / (n_trials * math.e)
    z1 = _norm_ppf(p1)
    z2 = _norm_ppf(p2)
    return float((1.0 - gamma_em) * z1 + gamma_em * z2)


def expected_max_sharpe(n_trials: int, annual_factor: float = 252.0) -> float:  # noqa: ARG001
    """Compatibility name: returns expected_max_z(n_trials), unscaled.

    Kept for existing callers. The value is the expected maximum of
    n_trials standard normals and is not multiplied by annual_factor.
    """
    return expected_max_z(n_trials)


@dataclass(frozen=True)
class DSRResult:
    """Result of a deflated Sharpe ratio calculation."""

    dsr: float
    sr_benchmark: float
    trial_sharpe_std: float | None
    n_trials: int
    method: str
    sharpe_se: float


def dsr_result(
    returns: pd.Series,
    n_trials: int,
    annual_factor: float = 252.0,
    trial_sharpe_std: float | None = None,
) -> DSRResult:
    """Compute the Deflated Sharpe Ratio with method and benchmark metadata.

    When trial_sharpe_std is given, method is \"trial_dispersion\" and that
    value is used as sigma. Otherwise sigma is sharpe_se(returns) and method
    is \"null_approx\". sr_benchmark = sigma * expected_max_z(n_trials).
    """
    se = sharpe_se(returns, annual_factor)
    if trial_sharpe_std is not None:
        sigma = float(trial_sharpe_std)
        method = "trial_dispersion"
    else:
        sigma = se
        method = "null_approx"

    if sigma != sigma:  # NaN
        sr_bench = float("nan")
        dsr = float("nan")
    else:
        sr_bench = sigma * expected_max_z(n_trials)
        dsr = probabilistic_sharpe_ratio(
            returns, sr_benchmark=sr_bench, annual_factor=annual_factor
        )

    return DSRResult(
        dsr=dsr,
        sr_benchmark=sr_bench,
        trial_sharpe_std=trial_sharpe_std,
        n_trials=n_trials,
        method=method,
        sharpe_se=se,
    )


def deflated_sharpe_ratio(
    returns: pd.Series,
    n_trials: int,
    annual_factor: float = 252.0,
    trial_sharpe_std: float | None = None,
) -> float:
    """Return dsr_result(...).dsr. Old two-argument calls keep working."""
    return dsr_result(
        returns,
        n_trials,
        annual_factor=annual_factor,
        trial_sharpe_std=trial_sharpe_std,
    ).dsr


def participation_ratio(eigenvalues: Sequence[float]) -> float:
    """(sum of values)**2 / (sum of squares), after clipping tiny negatives.

    Values in [-1e-9, 0] are clipped to 0.0. An empty sequence or a value
    below -1e-9 raises ValueError.
    """
    if len(eigenvalues) == 0:
        raise ValueError("eigenvalues must be non-empty")
    cleaned: list[float] = []
    for raw in eigenvalues:
        value = float(raw)
        if value < -1e-9:
            raise ValueError(f"eigenvalue below -1e-9: {value}")
        if -1e-9 <= value <= 0.0:
            cleaned.append(0.0)
        else:
            cleaned.append(value)
    total = sum(cleaned)
    sq = sum(v * v for v in cleaned)
    if sq == 0.0:
        return 0.0
    return float(total * total / sq)


def effective_trials(eigenvalues: Sequence[float]) -> int:
    """max(1, ceil(participation_ratio(eigenvalues) - 1e-9))."""
    return max(1, math.ceil(participation_ratio(eigenvalues) - 1e-9))


# ── Normal distribution utilities ─────────────────────────────────────────────


def _norm_cdf(z: float) -> float:
    """Standard normal CDF using erfc."""
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF (quantile function).

    Acklam's rational approximation. Maximum absolute error of about 2.9e-9.
    Verified: _norm_ppf(0.975) ≈ 1.96 (within 0.001).
    """
    if p <= 0.0:
        return float("-inf")
    if p >= 1.0:
        return float("inf")

    a = [
        0.0,
        -3.969683028665376e1,
        2.209460984245205e2,
        -2.759285104469687e2,
        1.383577518672690e2,
        -3.066479806614716e1,
        2.506628277459239,
    ]
    b = [
        0.0,
        -5.447609879822406e1,
        1.615858368580409e2,
        -1.556989798598866e2,
        6.680131188771972e1,
        -1.328068155288572e1,
    ]
    c = [
        -7.784894002430293e-3,
        -3.223964580411365e-1,
        -2.400758277161838,
        -2.549732539343734,
        4.374664141464968,
        2.938163982698783,
    ]
    d = [
        7.784695709041462e-3,
        3.224671290700398e-1,
        2.445134137142996,
        3.754408661907416,
    ]

    p_low = 0.02425
    p_high = 1.0 - p_low

    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        x = (  # noqa: N806
            (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )
    elif p <= p_high:
        q = p - 0.5
        r = q * q
        x = (  # noqa: N806
            (((((a[1] * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * r + a[6])
            * q
            / (((((b[1] * r + b[2]) * r + b[3]) * r + b[4]) * r + b[5]) * r + 1.0)
        )
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        x = (  # noqa: N806
            -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )

    return float(x)
