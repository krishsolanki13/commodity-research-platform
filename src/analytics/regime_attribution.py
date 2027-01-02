"""Regime-conditional performance attribution for commodity strategy backtests.

Conditions strategy P&L on futures term structure regime (CONTANGO /
BACKWARDATION / FLAT) at each trading day, using TermStructureAnalyzer
snapshots from individual contract data.

The analysis is computed on-demand for any completed BacktestResult — no
pre-computation or caching in run artifacts is required.

ADR-001: continuous OHLCV (P&L source) and contract data (regime source)
are never mixed within a single computation. Each is consumed separately.
"""

from __future__ import annotations

import datetime
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from src.core.types import (
        PortfolioRegimeAttributionReport,
        RegimeAttributionReport,
    )

logger = logging.getLogger(__name__)

# Minimum trading days per regime for meaningful statistics
_MIN_REGIME_DAYS = 20

# Coverage bucket of the dates without a valid chain. It has no metrics.
INSUFFICIENT = "insufficient"


@dataclass
class _TradeProxy:
    entry_date: object
    net_pnl: float


@dataclass
class _RunProxy:
    run_id: str
    asset: str
    strategy_name: str
    pnl_series: pd.Series | None
    equity_curve: pd.Series | None
    trades: list  # list of _TradeProxy objects


def _convert_trades(trades_raw: pd.DataFrame | list | None) -> list:
    """Convert a trades DataFrame or list into _TradeProxy objects."""
    import pandas as _pd  # noqa: PLC0415

    if trades_raw is None:
        return []
    if isinstance(trades_raw, _pd.DataFrame):
        if trades_raw.empty:
            return []
        return [
            _TradeProxy(
                entry_date=row.get("entry_date"),
                net_pnl=float(row.get("net_pnl", 0.0)),
            )
            for row in trades_raw.to_dict("records")
        ]
    return list(trades_raw)


def _make_run_proxy(run_data: dict, run_id: str, asset: str) -> _RunProxy:
    """Construct a _RunProxy from load_run() dict output."""
    params = run_data.get("params", {})
    return _RunProxy(
        run_id=run_id,
        asset=asset,
        strategy_name=params.get("strategy_name", params.get("strategy", "unknown")),
        pnl_series=run_data.get("pnl_series"),
        equity_curve=run_data.get("equity_curve"),
        trades=_convert_trades(run_data.get("trades")),
    )


class RegimeAttributionEngine:
    """Computes regime-conditional performance metrics for a backtest result.

    Usage:
        engine = RegimeAttributionEngine(config)
        report = engine.compute(
            backtest_result=result,
            asset='gold',
            n_contracts=4,
        )
    """

    def __init__(self, config: object) -> None:
        self._config = config

    def compute(
        self,
        backtest_result: object,
        asset: str,
        n_contracts: int = 4,
    ) -> RegimeAttributionReport:
        """Compute regime-conditional attribution for a BacktestResult.

        Loads the regime time series from individual contract data
        (FuturesCurveBuilder + TermStructureAnalyzer), aligns it with
        the backtest's daily P&L series, and computes conditional metrics
        per regime.

        Args:
            backtest_result: BacktestResult from VectorizedBacktester.run().
            asset: Asset identifier (e.g. 'gold'). Used to load contract data.
            n_contracts: Number of contracts for curve construction.

        Returns:
            RegimeAttributionReport with per-regime metrics.
            Returns a report with empty regime_metrics if contract data
            is unavailable for the asset.
        """
        pnl_series = getattr(backtest_result, "pnl_series", None)
        labels: pd.Series | None = None
        if pnl_series is not None and len(pnl_series) > 0:
            labels = self.regime_labels(asset, pnl_series.index, n_contracts)
        return self._report(backtest_result, asset, n_contracts, labels)

    def regime_labels(
        self, asset: str, days: pd.Index, n_contracts: int
    ) -> pd.Series | None:
        """Return the regime of each day, or None without contract data.

        A day without a valid chain has no regime: it is labelled insufficient,
        never flat.
        """
        from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
        from src.commodity.term_structure import TermStructureAnalyzer  # noqa: PLC0415

        builder = FuturesCurveBuilder(self._config)  # type: ignore[arg-type]
        if asset not in builder.available_assets():
            logger.warning("RegimeAttributionEngine: no contract data for '%s'", asset)
            return None
        dates = [day.date() for day in days]
        curves = builder.build_historical_curves(
            asset=asset, dates=dates, n_contracts=n_contracts
        )
        # ADR-001: do not pass continuous closes into regime classification
        snapshots = TermStructureAnalyzer().analyze_series(
            curves=[curve for curve in curves if curve.has_valid_chain]
        )
        regimes = {snap.observation_date: str(snap.regime) for snap in snapshots}
        return pd.Series([regimes.get(day, INSUFFICIENT) for day in dates], index=days)

    def _report(
        self,
        backtest_result: object,
        asset: str,
        n_contracts: int,
        labels: pd.Series | None,
    ) -> RegimeAttributionReport:
        """Compute the report of one run from the regime of each of its days."""
        from src.core.provenance import capture  # noqa: PLC0415
        from src.core.types import (  # noqa: PLC0415
            RegimeAttributionReport,
            RegimeMetrics,
        )

        _prov = capture()
        run_id = getattr(backtest_result, "run_id", "unknown")
        logger.info(
            "RegimeAttributionEngine: computing for run_id=%s, asset=%s", run_id, asset
        )
        pnl_series = getattr(backtest_result, "pnl_series", None)
        total_days = 0 if pnl_series is None else len(pnl_series)
        report = RegimeAttributionReport(
            run_id=run_id,
            asset=asset,
            strategy_name=getattr(backtest_result, "strategy_name", "unknown"),
            n_contracts=n_contracts,
            computation_date=datetime.date.today(),
            total_days_in_run=total_days,
            git_sha=_prov["git_sha"],
            dirty_flag=_prov["dirty_flag"],
            package_versions=_prov["package_versions"],
        )
        if labels is None or pnl_series is None or total_days == 0:
            return report

        trades = getattr(backtest_result, "trades", []) or []
        equity_curve = getattr(backtest_result, "equity_curve", None)
        capital = (
            float(equity_curve.iloc[0])
            if equity_curve is not None and len(equity_curve) > 0
            else 1.0
        )

        for regime in self._get_regime_values():
            days = labels == regime
            n_days = int(days.sum())
            coverage = n_days / total_days
            report.regime_coverage[regime] = coverage
            n_trades, win_rate = 0, float("nan")
            if n_days >= _MIN_REGIME_DAYS:
                # Trades that entered during this regime
                n_trades, win_rate = self._compute_trade_stats(
                    trades=trades, regime_series=labels, regime_str=regime
                )
            sharpe, total_return, max_drawdown = self._metrics_of_days(
                pnl_series[days], capital
            )
            report.regime_metrics[regime] = RegimeMetrics(
                regime=regime,
                n_days=n_days,
                coverage=coverage,
                sharpe=sharpe,
                total_return=total_return,
                max_drawdown=max_drawdown,
                n_trades=n_trades,
                win_rate=win_rate,
            )

        n_with_regime = int((labels != INSUFFICIENT).sum())
        report.regime_coverage[INSUFFICIENT] = (total_days - n_with_regime) / total_days
        report.dominant_regime = max(
            report.regime_coverage, key=lambda key: report.regime_coverage[key]
        )
        report.total_days_with_regime = n_with_regime
        return report

    def _metrics_of_days(
        self, pnl: pd.Series, capital: float
    ) -> tuple[float, float, float]:
        """Sharpe ratio, return and drawdown of the P&L of the days of one regime.

        The days are taken one after another, as if the days between them had no
        P&L: the drawdown is the one of ``capital`` plus the running sum of this
        P&L alone, and no result of another regime is in it. NaN for all three
        with fewer than 20 days or without capital.
        """
        if len(pnl) < _MIN_REGIME_DAYS or capital <= 0:
            return float("nan"), float("nan"), float("nan")
        equity = np.concatenate([[0.0], pnl.fillna(0.0).cumsum().to_numpy()]) + capital
        peak = np.maximum.accumulate(equity)
        return (
            self._compute_sharpe(pnl / capital),
            float(pnl.sum() / capital),
            float(((equity - peak) / peak).min()),
        )

    @staticmethod
    def _mean_coverage(
        per_asset: dict[str, RegimeAttributionReport], order: list[str]
    ) -> dict[str, float]:
        """Mean share of days of each regime over the assets, in this order.

        The days without a valid chain count under their own key, so a portfolio
        whose regimes are mostly unknown says so. An asset without contract data
        has no valid chain on any of its days. Empty when no asset has a day.
        """
        shares: list[dict[str, float]] = []
        for report in per_asset.values():
            if report.regime_coverage:
                shares.append(report.regime_coverage)
            elif report.total_days_in_run > 0:
                shares.append({INSUFFICIENT: 1.0})
        if not shares:
            return {}
        return {
            key: sum(share.get(key, 0.0) for share in shares) / len(shares)
            for key in order
        }

    @staticmethod
    def _dominant_regime(
        per_asset: dict[str, RegimeAttributionReport], order: list[str]
    ) -> str:
        """The coverage key with the largest mean share of days over the assets.

        A tie goes to the first key in ``order``. Empty when no asset has a day.
        """
        shares = RegimeAttributionEngine._mean_coverage(per_asset, order)
        return max(order, key=lambda key: shares[key]) if shares else ""

    def _get_regime_values(self) -> list[str]:
        """Return the canonical set of regime strings.

        Uses str(TermStructureRegime.X) which equals "X" for str,Enum.
        Task 0a confirms the actual enum values — adjust if needed.
        """
        try:
            from src.core.types import TermStructureRegime  # noqa: PLC0415

            return [str(r) for r in TermStructureRegime]
        except Exception:  # noqa: BLE001
            # Fallback to known values from Phase 2
            return ["contango", "backwardation", "flat"]

    def _compute_sharpe(self, returns: pd.Series) -> float:
        """Compute annualized Sharpe from daily return series.
        Uses sqrt(252) annualization. Returns NaN for < 2 non-NaN values.
        """
        clean = returns.dropna()
        if len(clean) < 2:
            return float("nan")
        std = float(clean.std(ddof=1))
        if std <= 0:
            return float("nan")
        return float(clean.mean() / std * math.sqrt(252))

    def _compute_trade_stats(
        self,
        trades: list,
        regime_series: pd.Series,
        regime_str: str,
    ) -> tuple[int, float]:
        """Count trades entering in this regime and compute win rate.

        A trade 'enters' in a regime when its entry date falls in a bar
        labeled with that regime. Win rate = profitable trades / total trades.
        Returns (0, NaN) if no trades entered in this regime.
        """
        if not trades:
            return 0, float("nan")

        regime_dates = set(
            d.date() if hasattr(d, "date") else d
            for d, label in zip(regime_series.index, regime_series, strict=True)
            if label == regime_str
        )

        regime_trades = []
        for trade in trades:
            entry_date = getattr(trade, "entry_date", None)
            if entry_date is None:
                continue
            if hasattr(entry_date, "date"):
                entry_date = entry_date.date()
            if entry_date in regime_dates:
                regime_trades.append(trade)

        if not regime_trades:
            return 0, float("nan")

        wins = sum(1 for t in regime_trades if getattr(t, "net_pnl", 0) > 0)
        win_rate = wins / len(regime_trades)
        return len(regime_trades), win_rate

    def compute_portfolio(
        self,
        portfolio_run_id: str,
        n_contracts: int = 4,
    ) -> PortfolioRegimeAttributionReport:
        """Regime attribution of a portfolio run.

        Every asset has a regime of its own on a day. The P&L of a regime on a
        day is the P&L of the assets that are in it on that day, so the results
        of the regimes and of the days without one add up to the P&L of the
        portfolio. Each asset's P&L is placed on the days of the portfolio, as in
        the portfolio itself. n_days counts the portfolio days on which at least
        one asset is in the regime.
        """
        import json as _json  # noqa: PLC0415
        from pathlib import Path as _Path  # noqa: PLC0415

        from src.backtesting.run_manager import RunManager  # noqa: PLC0415
        from src.core.provenance import capture  # noqa: PLC0415
        from src.core.returns import align_to_calendar  # noqa: PLC0415
        from src.core.types import (  # noqa: PLC0415
            PortfolioRegimeAttributionReport,
            RegimeMetrics,
        )

        _prov = capture()
        runs_dir = _Path(self._config.paths["runs"])  # type: ignore[attr-defined]
        summary_path = runs_dir / portfolio_run_id / "portfolio_summary.json"
        if not summary_path.exists():
            raise ValueError(
                f"Portfolio summary not found for '{portfolio_run_id}'. "
                "Run portfolio analysis first."
            )

        summary = _json.loads(summary_path.read_text(encoding="utf-8"))
        asset_run_ids: dict[str, str] = summary.get("asset_run_ids", {})

        if not asset_run_ids:
            raise ValueError(
                f"No asset_run_ids in portfolio summary for '{portfolio_run_id}'. "
                "Re-run portfolio analysis to generate per-asset run IDs."
            )

        from concurrent.futures import ThreadPoolExecutor, as_completed  # noqa: PLC0415

        def _compute_one(
            asset: str, asset_run_id: str
        ) -> tuple[RegimeAttributionReport, _RunProxy, pd.Series | None]:
            # Each thread gets its own RunManager — avoids any shared state
            _manager = RunManager(self._config)  # type: ignore[arg-type]
            proxy = _make_run_proxy(
                _manager.load_run(asset_run_id), asset_run_id, asset
            )
            labels = None
            if proxy.pnl_series is not None and len(proxy.pnl_series) > 0:
                labels = self.regime_labels(asset, proxy.pnl_series.index, n_contracts)
            return self._report(proxy, asset, n_contracts, labels), proxy, labels

        done: dict[
            str, tuple[RegimeAttributionReport, _RunProxy, pd.Series | None]
        ] = {}
        n_workers = min(6, len(asset_run_ids))
        with ThreadPoolExecutor(max_workers=n_workers) as executor:
            futures = {
                executor.submit(_compute_one, asset, run_id): asset
                for asset, run_id in asset_run_ids.items()
            }
            for future in as_completed(futures):
                asset_name = futures[future]
                try:
                    done[asset_name] = future.result()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Portfolio regime: skipping '%s' — %s", asset_name, exc
                    )

        logger.info(
            "Portfolio regime: %d/%d assets computed in parallel",
            len(done),
            len(asset_run_ids),
        )
        result = PortfolioRegimeAttributionReport(
            portfolio_run_id=portfolio_run_id,
            n_assets_computed=len(done),
            git_sha=_prov["git_sha"],
            dirty_flag=_prov["dirty_flag"],
            package_versions=_prov["package_versions"],
        )
        if not done:
            return result

        # The order of the run, not the one in which the threads finished
        per_asset = {a: done[a][0] for a in asset_run_ids if a in done}
        books = {
            a: (proxy.pnl_series, labels)
            for a, (_report, proxy, labels) in done.items()
            if proxy.pnl_series is not None and labels is not None
        }
        # A fixed order, so that a tie never depends on the order of a set
        order = self._get_regime_values()
        keys = [*order, INSUFFICIENT]
        coverage = self._mean_coverage(per_asset, keys)
        calendar = _portfolio_days(runs_dir / portfolio_run_id, done)
        capital = float(summary.get("initial_capital_total") or 0.0) or sum(
            float(proxy.equity_curve.iloc[0])
            for _report, proxy, _labels in done.values()
            if proxy.equity_curve is not None and len(proxy.equity_curve) > 0
        )

        for regime in order if books else []:
            pnl = pd.Series(0.0, index=calendar)
            n_assets = pd.Series(0.0, index=calendar)
            for asset_pnl, labels in books.values():
                days = labels == regime
                pnl += align_to_calendar(asset_pnl.where(days, 0.0), calendar)
                n_assets += align_to_calendar(days.astype(float), calendar)
            held = n_assets > 0
            sharpe, total_return, max_drawdown = self._metrics_of_days(
                pnl[held], capital
            )
            result.portfolio_regime_metrics[regime] = RegimeMetrics(
                regime=regime,
                n_days=int(held.sum()),
                coverage=coverage[regime],
                sharpe=sharpe,
                total_return=total_return,
                max_drawdown=max_drawdown,
                n_trades=sum(
                    report.regime_metrics[regime].n_trades
                    for report in per_asset.values()
                    if regime in report.regime_metrics
                ),
                win_rate=float("nan"),  # not meaningful at portfolio level
            )

        result.assets_computed = list(per_asset)
        result.per_asset_metrics = per_asset
        result.regime_coverage = coverage
        result.dominant_regime = self._dominant_regime(per_asset, keys)
        return result


def _portfolio_days(
    run_dir: Path, done: Mapping[str, tuple[object, _RunProxy, object]]
) -> pd.Index:
    """Return the dates of a portfolio run.

    They are the index of its stored equity. A run without that file has the
    dates that all its assets share.
    """
    stored = run_dir / "portfolio_equity.parquet"
    if stored.exists():
        return pd.read_parquet(stored).index
    days: pd.Index | None = None
    for _report, proxy, _labels in done.values():
        if proxy.pnl_series is not None and len(proxy.pnl_series) > 0:
            index = proxy.pnl_series.index
            days = index if days is None else days.intersection(index)
    return pd.DatetimeIndex([], tz="UTC") if days is None else days
