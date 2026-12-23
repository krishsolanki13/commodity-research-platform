"""WTI-Brent spread signal: mean reversion of one crude price against the other.

The spread is WTI minus Brent, one barrel against one barrel. The signal is the
negated rolling z-score of that spread, traded on WTI:

    z > 0  spread above its mean, WTI rich   -> signal negative (short WTI)
    z < 0  spread below its mean, WTI cheap  -> signal positive (long WTI)

The entry rule (src/signal/entry_rules.py) turns the signal into positions.

Gate: ADF on the 1:1 spread (known cointegrating vector). With gate="expanding"
each month is decided on the spread from the default start date to the end of
the month before it. The gate is open for the month when the MacKinnon p-value
is below gate_alpha; while it is closed the signal is 0. A month with fewer
than gate_min_obs observations is closed. gate="none" applies no gate.

LIMITATION: the P&L is one leg. The spread trade is long one crude and short
the other; the Brent leg is not tracked in the backtest.

References:
    Dickey, D. and Fuller, W. (1979). Distribution of the estimators for
    autoregressive time series with a unit root. JASA, 74, 427-431.
    MacKinnon, J. (1994). Approximate asymptotic distribution functions for
    unit-root and cointegration tests. JBES, 12(2), 167-176.
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from statsmodels.tsa.adfvalues import mackinnonp

if TYPE_CHECKING:
    from src.core.config import Config
    from src.research.feature_frame import FeatureFrame

logger = logging.getLogger(__name__)

# Asset identifier of the Brent continuous series.
_BRENT_ASSET = "brent"

GATES = ("expanding", "none")
_TABLE_BLOCK_YEARS = 5


class WTIBrentSpreadSignal:
    """WTI-Brent spread mean-reversion signal.

    Raises ValueError if it is run on an asset other than WTI.

    Args:
        config: Platform Config used to load the two price series.
        lookback: Rolling window for the spread mean and std (trading days).
        threshold: Entry level of |z|. The entry rule applies it, not the signal.
        gate: "expanding" (point-in-time ADF gate) or "none".
        gate_alpha: The gate is open when the p-value is below this.
        gate_min_obs: Spread observations needed before the gate can open.
    """

    def __init__(
        self,
        config: Config,
        lookback: int = 63,
        threshold: float = 1.0,
        gate: str = "expanding",
        gate_alpha: float = 0.05,
        gate_min_obs: int = 252,
    ) -> None:
        if gate not in GATES:
            raise ValueError(f"unknown gate: {gate}")
        self._config = config
        self._lookback = lookback
        self._threshold = threshold
        self._gate = gate
        self._gate_alpha = gate_alpha
        self._gate_min_obs = gate_min_obs
        self.run_facts: dict[str, Any] = {}

    @property
    def name(self) -> str:
        """Strategy identifier used in run_id, MLflow, and catalog."""
        return "wti_brent_spread"

    def generate(self, feature_frame: FeatureFrame) -> pd.Series:
        """Generate the spread z-score signal.

        Args:
            feature_frame: FeatureFrame for WTI. Its index is the run's window.

        Returns:
            The negated z-score, set to 0 in months where the gate is closed.
            All zeros if a price series did not load or the window is too short.
            attrs["adf_table"] holds the descriptive ADF table of the window.

        Raises:
            ValueError: If feature_frame.asset is not "wti".
        """
        from src.data.loader import DataLoader  # noqa: PLC0415

        asset = feature_frame.asset
        dates_index = feature_frame.data.index

        if asset != "wti":
            raise ValueError(
                f"WTIBrentSpreadSignal requires asset='wti', got '{asset}'. "
                "This signal computes the WTI-Brent spread z-score on WTI."
            )

        flat_signal = pd.Series(0.0, index=dates_index, name=self.name)

        # Each leg is the history from the default start date to the last bar of
        # the run, and nothing after it.
        legs: dict[str, pd.DataFrame] = {}
        inputs: dict[str, pd.DataFrame | None] = {}
        for leg in ("wti", _BRENT_ASSET):
            try:
                history = DataLoader(self._config).load(leg)
                legs[leg] = history.loc[: dates_index.max()]
                inputs[f"price_{leg}"] = legs[leg][["close"]]
            except Exception as exc:  # noqa: BLE001
                inputs[f"price_{leg}"] = None
                logger.warning(
                    "WTIBrentSpreadSignal: failed to load %s OHLCV data (%s); "
                    "returning flat signal.",
                    leg,
                    exc,
                )
        if len(legs) < 2:
            self.run_facts = {
                "data_available": False,
                "degradation_reason": "spread_leg_not_available",
                "inputs": inputs,
            }
            return flat_signal
        self.run_facts = {
            "data_available": True,
            "degradation_reason": None,
            "inputs": inputs,
        }

        # Both legs on the run's dates; forward fill covers calendar differences.
        wti_close = legs["wti"]["close"].reindex(dates_index).ffill()
        brent_close = legs[_BRENT_ASSET]["close"].reindex(dates_index).ffill()
        spread = wti_close - brent_close
        adf_table = self._adf_table(spread.dropna())

        valid = int(spread.notna().sum())
        if valid < self._lookback + 10:
            self.run_facts["degradation_reason"] = "spread_window_too_short"
            logger.warning(
                "WTIBrentSpreadSignal: insufficient aligned data "
                "(%d valid dates, need > %d); returning flat signal.",
                valid,
                self._lookback + 10,
            )
            flat_signal.attrs["adf_table"] = adf_table
            return flat_signal

        rolling = spread.rolling(
            window=self._lookback,
            min_periods=max(10, self._lookback // 4),
        )
        # A window with no dispersion has no z-score.
        z_score = (spread - rolling.mean()) / rolling.std(ddof=1).replace(
            0, float("nan")
        )
        signal = -z_score.fillna(0.0)

        if self._gate == "expanding":
            signal = self._apply_gate(signal, legs)

        signal.name = self.name
        signal.attrs["adf_table"] = adf_table
        logger.info(
            "WTIBrentSpreadSignal: bars above +threshold=%d, below -threshold=%d",
            int((signal > self._threshold).sum()),
            int((signal < -self._threshold).sum()),
        )
        return signal

    def _apply_gate(
        self, signal: pd.Series, legs: dict[str, pd.DataFrame]
    ) -> pd.Series:
        """Set the signal to 0 in closed months and state the gate of each month."""
        wti = legs["wti"]["close"]
        brent = legs[_BRENT_ASSET]["close"].reindex(wti.index).ffill()
        status = self._gate_months((wti - brent).dropna(), signal.index)
        self.run_facts["gate_status"] = status

        open_months = status.loc[status["open"], "month"]
        is_open = signal.index.strftime("%Y-%m").isin(open_months)
        if not is_open.any():
            self.run_facts["degradation_reason"] = "adf_gate_closed_all_window"
            logger.warning(
                "WTIBrentSpreadSignal: the ADF gate is closed on every bar of the "
                "window; the signal is 0."
            )
        return signal.where(is_open, 0.0)

    def _gate_months(
        self, history: pd.Series, window: pd.DatetimeIndex
    ) -> pd.DataFrame:
        """One row per month of the window, decided on the months before it.

        Args:
            history: The 1:1 spread from the default start date.
            window: The dates of the run.

        Returns:
            Columns month (YYYY-MM, the month the gate applies to), tau, p, open.
            tau and p are missing where the history is under gate_min_obs.
        """
        history_months = history.index.strftime("%Y-%m")
        rows = []
        for month in window.strftime("%Y-%m").unique():
            tau, p_value = self._adf_if_long_enough(history[history_months < month])
            is_open = p_value is not None and p_value < self._gate_alpha
            rows.append({"month": month, "tau": tau, "p": p_value, "open": is_open})
        frame = pd.DataFrame(rows, columns=["month", "tau", "p", "open"])
        return frame.astype({"tau": "float64", "p": "float64", "open": bool})

    def _adf_table(self, spread: pd.Series) -> list[dict[str, Any]] | None:
        """ADF on the whole window and on five-calendar-year blocks of it.

        Descriptive only: the gate does not read it.
        """
        if spread.empty:
            return None
        years = spread.index.year
        first, last = int(years.min()), int(years.max())
        blocks = [("full window", spread)]
        for start in range(first, last + 1, _TABLE_BLOCK_YEARS):
            end = min(start + _TABLE_BLOCK_YEARS - 1, last)
            part = spread[(years >= start) & (years <= end)]
            blocks.append((f"{start}-{end}", part))

        rows = []
        for label, part in blocks:
            if part.empty:
                continue
            tau, p_value = self._adf_if_long_enough(part)
            rows.append(
                {
                    "label": label,
                    "start": part.index[0].date().isoformat(),
                    "end": part.index[-1].date().isoformat(),
                    "n_obs": len(part),
                    "tau": tau,
                    "p_value": p_value,
                }
            )
        return rows

    def _adf_if_long_enough(
        self, series: pd.Series
    ) -> tuple[float | None, float | None]:
        """Return (tau, p), or (None, None) under gate_min_obs observations."""
        if len(series) < self._gate_min_obs:
            return None, None
        _, tau, p_value = self._adf_test(series)
        return tau, p_value

    @staticmethod
    def _adf_test(
        series: pd.Series,
        max_lags: int = 5,
    ) -> tuple[bool, float, float]:
        """Augmented Dickey-Fuller test for stationarity (numpy-only implementation).

        H0: the series has a unit root.

        Regression of the first difference on a constant, the lagged level and
        lagged differences; the t-statistic of the lagged level is the ADF
        statistic. The p-value is MacKinnon's for a regression with a constant.

        Returns:
            (rejects_at_10_percent, adf_statistic, p_value)
        """
        y = series.dropna().values.astype(float)
        n = len(y)

        if n < 20:
            return False, 0.0, 1.0

        dy = np.diff(y)
        n_diff = len(dy)

        n_lags = min(max_lags, n_diff // 5)
        n_obs = n_diff - n_lags

        if n_obs < 10:
            return False, 0.0, 1.0

        dy_dep = dy[n_lags:]

        x_cols = [y[n_lags:-1]]  # lagged level
        for lag in range(1, n_lags + 1):
            x_cols.append(dy[n_lags - lag : n_diff - lag])  # lagged differences
        x_cols.append(np.ones(n_obs))  # intercept

        x_mat = np.column_stack(x_cols)

        try:
            xtx_inv = np.linalg.inv(x_mat.T @ x_mat)
        except np.linalg.LinAlgError:
            return False, 0.0, 1.0

        beta = xtx_inv @ (x_mat.T @ dy_dep)
        residuals = dy_dep - x_mat @ beta
        sigma2 = float(np.sum(residuals**2) / (n_obs - x_mat.shape[1]))

        se_beta = math.sqrt(sigma2 * float(xtx_inv[0, 0]))
        if se_beta <= 0:
            return False, 0.0, 1.0

        adf_stat = float(beta[0] / se_beta)
        pval = _mackinnon_p_value(adf_stat)

        return pval < 0.10, adf_stat, pval


def _mackinnon_p_value(adf_stat: float) -> float:
    """MacKinnon p-value of an ADF statistic, constant and one series."""
    return float(mackinnonp(adf_stat, regression="c", N=1))
