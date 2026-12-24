"""RiskEngine: portfolio and per-asset risk analytics.

Computes historical Value at Risk (VaR), Expected Shortfall (CVaR), its
out-of-sample backtest, contributions to P&L volatility and notional exposure
from MultiAssetBacktestResult.

Methodology: historical simulation (src.risk.historical_var). No parametric
(normal) distribution assumption.

Architecture: Layer 6 (Risk Analytics) — Phase 3.
Stateless: each compute() call is independent.

See Architecture Section 5 (Layer 6) and ADR-003.
"""

from __future__ import annotations

import logging
import math
from datetime import date

import numpy as np
import pandas as pd

from src.core.returns import align_to_calendar
from src.core.types import (
    CorrelationReport,
    MultiAssetBacktestResult,
    RiskReport,
    VarBacktest,
)
from src.risk.historical_var import (
    MIN_ACTIVE_DAYS,
    MIN_WINDOW_OBS,
    historical_var_es,
    not_applicable,
    var_backtest,
)

CTR_METHOD = "euler_covariance"


def _share(amount: float, base: float) -> float:
    """amount / base, NaN when the base is not positive or the amount is NaN."""
    if not base > 0 or math.isnan(amount):
        return float("nan")
    return amount / base


class RiskEngine:
    """Computes risk metrics from MultiAssetBacktestResult.

    Stateless — each compute() call is independent. Holds no per-call
    state. The lookback_days parameter is passed per call to allow
    researchers to explore different risk windows interactively.

    Usage:
        engine = RiskEngine()
        risk = engine.compute(multi_result)
        print(f"Portfolio VaR 99%: ${risk.portfolio_var_99:,.0f}")
        print(f"Portfolio ES  99%: ${risk.portfolio_es_99:,.0f}")
        print(f"VaR as % of capital: {risk.portfolio_var_99_pct:.4%}")
        print(f"Diversification benefit: {risk.portfolio_diversification_benefit:.2f}x")
    """

    def __init__(self) -> None:
        """Initialise RiskEngine (stateless — no configuration held)."""
        self._logger = logging.getLogger(__name__)

    def compute(
        self,
        multi_result: MultiAssetBacktestResult,
        lookback_days: int = 252,
        corr_report: CorrelationReport | None = None,
    ) -> RiskReport:
        """Compute portfolio and per-asset risk metrics.

        VaR, ES, asset VaR, diversification and contributions use the last
        lookback_days dates of the portfolio P&L. The backtest rolls a window
        of the same length over the whole series. Asset P&L is placed on the
        portfolio's dates with align_to_calendar.

        Args:
            multi_result: MultiAssetBacktestResult from MultiAssetRunner.run().
                Requires: asset_results, portfolio_pnl_series.
            lookback_days: Window for historical simulation.
                Default 252 (~1 trading year). Must be >= 20.
            corr_report: Accepted so that existing callers keep working. It is
                not used: contributions come from the asset P&L of the window.

        Returns:
            RiskReport. Individual figures are NaN if there is not enough data.

        Raises:
            ValueError: If asset_results is empty.
            ValueError: If lookback_days < 20.
        """
        if not multi_result.asset_results:
            raise ValueError(
                "RiskEngine.compute(): no asset results in MultiAssetBacktestResult."
            )
        if lookback_days < MIN_WINDOW_OBS:
            raise ValueError(
                f"RiskEngine.compute(): lookback_days={lookback_days} must be >= 20."
            )

        # Initial capital from first asset's BacktestResult metadata
        first_result = next(iter(multi_result.asset_results.values()))
        initial_capital_per_asset = float(first_result.metadata.initial_capital_usd)
        initial_capital_total = initial_capital_per_asset * len(multi_result.assets)

        # ── Portfolio-level VaR and ES ────────────────────────────────────
        port_pnl = multi_result.portfolio_pnl_series.dropna()
        window_dates = port_pnl.index[-lookback_days:]
        as_of_date = window_dates[-1].date() if len(window_dates) else None

        var_95 = self._compute_var(port_pnl, 0.95, lookback_days)
        var_99 = self._compute_var(port_pnl, 0.99, lookback_days)
        es_95 = self._compute_es(port_pnl, 0.95, lookback_days)
        es_99 = self._compute_es(port_pnl, 0.99, lookback_days)

        # -- Per-asset P&L on the portfolio's dates, and VaR ---------------
        asset_pnl = {
            asset: align_to_calendar(result.pnl_series, port_pnl.index)
            for asset, result in multi_result.asset_results.items()
        }
        asset_var_95 = {
            asset: self._compute_var(pnl, 0.95, lookback_days)
            for asset, pnl in asset_pnl.items()
        }
        asset_var_99 = {
            asset: self._compute_var(pnl, 0.99, lookback_days)
            for asset, pnl in asset_pnl.items()
        }
        window = pd.DataFrame(asset_pnl, index=port_pnl.index).loc[window_dates]
        idle = [asset for asset in window.columns if not (window[asset] != 0).any()]

        # ── Notional exposure ─────────────────────────────────────────────
        avg_gross: dict[str, float] = {}
        avg_net: dict[str, float] = {}
        gross_by_date = pd.Series(0.0, index=window_dates)

        for asset, bt_result in multi_result.asset_results.items():
            gross, net = self._compute_notional_exposure(bt_result.positions)
            avg_gross[asset] = gross
            avg_net[asset] = net
            if bt_result.positions is not None and len(bt_result.positions):
                held = bt_result.positions.reindex(window_dates).fillna(0.0)
                gross_by_date = gross_by_date + held.abs()

        total_avg_gross = sum(v for v in avg_gross.values() if not math.isnan(v))
        total_avg_net = sum(v for v in avg_net.values() if not math.isnan(v))
        window_gross = (
            float(gross_by_date.mean()) if len(gross_by_date) else float("nan")
        )

        # -- Diversification -----------------------------------------------
        diversification_excluded = [
            asset
            for asset in window.columns
            if asset in idle or math.isnan(asset_var_99[asset])
        ]
        ratio = self._compute_diversification(
            asset_pnl, asset_var_99, diversification_excluded, lookback_days
        )

        # -- Backtest ------------------------------------------------------
        portfolio_backtest = var_backtest(port_pnl, window=lookback_days)
        asset_backtests = {
            asset: self._asset_backtest(pnl, lookback_days)
            for asset, pnl in asset_pnl.items()
        }

        # -- Contribution to P&L volatility --------------------------------
        contribution_usd, contribution_pct, pnl_vol = (
            self._compute_contribution_to_risk(window.drop(columns=idle))
        )

        self._logger.info(
            "RiskEngine: %s — VaR99=%.0f (%.2f%% of capital), "
            "ES99=%.0f, gross_notional=%.0f, contribution_pct=%s",
            multi_result.run_id,
            var_99,
            _share(var_99, initial_capital_total) * 100,
            es_99,
            total_avg_gross,
            {k: f"{v:.2%}" for k, v in contribution_pct.items()},
        )

        return RiskReport(
            strategy_name=multi_result.strategy_name,
            run_id=multi_result.run_id,
            assets=multi_result.assets,
            computation_date=date.today(),
            lookback_days=lookback_days,
            initial_capital_total=initial_capital_total,
            portfolio_var_95=var_95,
            portfolio_var_99=var_99,
            portfolio_var_95_pct=_share(var_95, initial_capital_total),
            portfolio_var_99_pct=_share(var_99, initial_capital_total),
            portfolio_es_95=es_95,
            portfolio_es_99=es_99,
            asset_var_95=asset_var_95,
            asset_var_99=asset_var_99,
            avg_gross_notional_by_asset=avg_gross,
            avg_net_notional_by_asset=avg_net,
            total_avg_gross_notional=total_avg_gross,
            total_avg_net_notional=total_avg_net,
            as_of_date=as_of_date,
            n_obs=len(window_dates),
            portfolio_es_95_pct=_share(es_95, initial_capital_total),
            portfolio_es_99_pct=_share(es_99, initial_capital_total),
            avg_gross_notional_window=window_gross,
            portfolio_var_95_pct_gross=_share(var_95, window_gross),
            portfolio_var_99_pct_gross=_share(var_99, window_gross),
            portfolio_es_95_pct_gross=_share(es_95, window_gross),
            portfolio_es_99_pct_gross=_share(es_99, window_gross),
            diversification_ratio=ratio,
            diversification_excluded=diversification_excluded,
            var_backtest=portfolio_backtest,
            asset_var_backtest=asset_backtests,
            asset_contribution_to_vol_usd=contribution_usd,
            asset_contribution_to_vol_pct=contribution_pct,
            portfolio_pnl_vol_usd=pnl_vol,
            ctr_method=CTR_METHOD,
            ctr_excluded=idle,
        )

    def _compute_var(
        self,
        pnl_series: pd.Series,
        confidence: float,
        lookback_days: int,
    ) -> float:
        """Historical VaR of the last lookback_days values of a P&L series.

        Args:
            pnl_series: Daily P&L in USD; losses are negative.
            confidence: Level such as 0.95 or 0.99.
            lookback_days: Length of the window.

        Returns:
            Positive loss magnitude; NaN with fewer than 20 observations.
        """
        clean = pnl_series.dropna()
        if len(clean) < MIN_WINDOW_OBS:
            return float("nan")
        recent = clean.iloc[-lookback_days:].to_numpy(dtype=float)
        return historical_var_es(recent, confidence)[0]

    def _compute_es(
        self,
        pnl_series: pd.Series,
        confidence: float,
        lookback_days: int,
    ) -> float:
        """Expected Shortfall of the last lookback_days values of a P&L series.

        Args:
            pnl_series: Daily P&L in USD; losses are negative.
            confidence: Level such as 0.95 or 0.99.
            lookback_days: Length of the window.

        Returns:
            Positive loss magnitude, at least the VaR of the same window; NaN
            with fewer than 20 observations.
        """
        clean = pnl_series.dropna()
        if len(clean) < MIN_WINDOW_OBS:
            return float("nan")
        recent = clean.iloc[-lookback_days:].to_numpy(dtype=float)
        return historical_var_es(recent, confidence)[1]

    def _compute_diversification(
        self,
        asset_pnl: dict[str, pd.Series],
        asset_var_99: dict[str, float],
        excluded: list[str],
        lookback_days: int,
    ) -> float:
        """Sum of asset VaR99 over the VaR99 of the same assets' summed P&L.

        Args:
            asset_pnl: P&L of each asset on the portfolio's dates.
            asset_var_99: VaR99 of each asset over the window.
            excluded: Assets left out of the numerator and the denominator.
            lookback_days: Length of the window.

        Returns:
            The ratio; NaN when no asset is left or the denominator is zero.
        """
        kept = [asset for asset in asset_pnl if asset not in excluded]
        if not kept:
            return float("nan")
        together = sum((asset_pnl[asset] for asset in kept[1:]), asset_pnl[kept[0]])
        combined = self._compute_var(together, 0.99, lookback_days)
        return _share(sum(asset_var_99[asset] for asset in kept), combined)

    def _asset_backtest(self, pnl: pd.Series, lookback_days: int) -> VarBacktest:
        """Backtest one asset, if its last window has enough days with P&L."""
        active = int((pnl.iloc[-lookback_days:] != 0).sum())
        if active < MIN_ACTIVE_DAYS:
            return not_applicable(
                lookback_days,
                f"{active} days with P&L in the last {lookback_days}; "
                f"{MIN_ACTIVE_DAYS} are needed",
            )
        return var_backtest(pnl, window=lookback_days)

    def _compute_notional_exposure(
        self,
        positions: pd.Series,
    ) -> tuple[float, float]:
        """Compute average gross and net notional exposure.

        Exposure is averaged over active trading days only (positions != 0),
        representing the typical exposure when the strategy is in a trade.
        Returns (0.0, 0.0) if the strategy never entered a position.

        Args:
            positions: USD notional position series from BacktestResult.
                Positive = long, negative = short, zero = flat.

        Returns:
            (avg_gross_notional, avg_net_notional) over active days.
            Both are USD amounts. Gross is non-negative. Net may be signed.
        """
        if positions is None or len(positions) == 0:
            return 0.0, 0.0

        active = positions[positions != 0]

        if len(active) == 0:
            return 0.0, 0.0

        avg_gross = float(active.abs().mean())
        avg_net = float(active.mean())

        return avg_gross, avg_net

    def _compute_contribution_to_risk(
        self,
        window: pd.DataFrame,
    ) -> tuple[dict[str, float], dict[str, float], float]:
        """Euler decomposition of the daily P&L volatility of the window.

        With cov the covariance matrix (ddof=1) of the assets' daily P&L and 1
        a vector of ones, sigma_p = sqrt(1' cov 1) is the volatility of their
        sum and CTR_i = (cov 1)_i / sigma_p, so the CTR_i sum to sigma_p.

        Args:
            window: Daily P&L in USD, one column per asset that has P&L.

        Returns:
            (CTR in USD, CTR / sigma_p, sigma_p). Empty dicts and NaN when
            sigma_p is zero or there are fewer than 2 observations.
        """
        nothing: tuple[dict[str, float], dict[str, float], float] = (
            {},
            {},
            float("nan"),
        )
        if window.shape[1] == 0 or len(window) < 2:
            return nothing
        cov = np.atleast_2d(np.cov(window.to_numpy(dtype=float).T, ddof=1))
        marginal = cov.sum(axis=1)
        variance = float(marginal.sum())
        # A perfect hedge leaves rounding noise, not a volatility to decompose.
        if not variance > 1e-12 * float(np.trace(cov)):
            return nothing
        sigma = math.sqrt(variance)
        usd = {
            str(asset): float(value) / sigma
            for asset, value in zip(window.columns, marginal, strict=True)
        }
        pct = {asset: value / sigma for asset, value in usd.items()}
        return usd, pct, sigma
