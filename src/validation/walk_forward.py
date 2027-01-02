"""Walk-forward validation with embargo periods.

Two modes share one split function. "optimise" chooses parameters on each
training window and reports the stitched out-of-sample track. "fixed" holds one
parameter set over every window; it shows stability through time and its figures
are computed on data the parameters were not held out from.
"""

from __future__ import annotations

import datetime
import logging
import math
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from src.core.ids import time_stamped_id
from src.core.provenance import capture
from src.core.types import (
    TrainTestSplit,
    ValidationReport,
    WalkForwardFold,
)
from src.performance.metrics import _max_drawdown, _sortino, _total_return
from src.validation import wfo
from src.validation.basis import ExecutionBasis
from src.validation.inference import (
    dsr_result,
    probabilistic_sharpe_ratio,
    sharpe_se,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from src.core.config import Config
    from src.core.registry import PositionSizer
    from src.data.loader import DataLoader
    from src.performance.report import PerformanceEngine
    from src.validation.trials import TrialRegistry

logger = logging.getLogger(__name__)

MODES = ("optimise", "fixed")
DSR_THRESHOLD = 0.95


def oos_is_ratio(train_sharpe: float, test_sharpe: float) -> float:
    """Test Sharpe over training Sharpe, defined only when training is above 0.

    Without the condition a loss on both windows would read as no degradation.
    """
    if not train_sharpe > 0.0 or math.isnan(test_sharpe):
        return float("nan")
    return test_sharpe / train_sharpe


def median_oos_is_ratio(folds: Sequence[WalkForwardFold]) -> float:
    """Median ratio over the valid folds that have one; NaN if none has."""
    values = [
        fold.oos_is_sharpe_ratio
        for fold in folds
        if fold.valid and not math.isnan(fold.oos_is_sharpe_ratio)
    ]
    return float(np.median(values)) if values else float("nan")


def walk_forward_split(
    dates: pd.DatetimeIndex,
    n_splits: int = 5,
    embargo_bars: int = 10,
    min_train_bars: int = 252,
) -> list[TrainTestSplit]:
    """Produce train/test splits for walk-forward validation.

    Splits are expanding-window: each fold trains on all data up to
    a cutoff date, then tests on the next window. embargo_bars bars
    are excluded between train end and test start to prevent leakage
    from autocorrelated consecutive returns.

    Args:
        dates: Full DatetimeIndex of the strategy's OHLCV data.
        n_splits: Number of train/test folds.
        embargo_bars: Bars to exclude between train and test windows.
        min_train_bars: Minimum training bars required.

    Returns:
        List of TrainTestSplit objects ordered by fold_idx.

    Raises:
        ValueError: If embargo_bars is negative, or if there are insufficient
            bars for the requested splits.
    """
    if embargo_bars < 0:
        # A negative embargo would put test bars inside the training window.
        raise ValueError(f"embargo_bars must be 0 or more, got {embargo_bars}")
    n = len(dates)
    # Reserve min_train_bars + embargo, then divide the remainder into n_splits
    # equal test windows (expanding train grows by test_size each fold).
    available = n - min_train_bars - embargo_bars
    if n_splits < 1 or available < n_splits:
        raise ValueError(
            f"Insufficient bars ({n}) for {n_splits} splits with "
            f"min_train_bars={min_train_bars}, embargo_bars={embargo_bars}, "
            f"test_size={max(available // n_splits, 0) if n_splits else 0}."
        )
    test_size = available // n_splits
    if min_train_bars + embargo_bars + test_size * n_splits > n:
        raise ValueError(
            f"Insufficient bars ({n}) for {n_splits} splits with "
            f"min_train_bars={min_train_bars}, embargo_bars={embargo_bars}, "
            f"test_size={test_size}."
        )

    splits: list[TrainTestSplit] = []
    for fold in range(n_splits):
        # Expanding training window
        train_end_idx = min_train_bars + fold * test_size - 1
        test_start_idx = train_end_idx + 1 + embargo_bars
        test_end_idx = test_start_idx + test_size - 1

        if test_end_idx >= n:
            break

        splits.append(
            TrainTestSplit(
                fold_idx=fold,
                train_start=dates[0].date(),
                train_end=dates[train_end_idx].date(),
                test_start=dates[test_start_idx].date(),
                test_end=dates[test_end_idx].date(),
                n_train_bars=train_end_idx + 1,
                n_test_bars=test_size,
                embargo_bars=embargo_bars,
            )
        )

    if not splits:
        raise ValueError("No valid splits produced — check data size and parameters.")

    return splits


class WalkForwardValidator:
    """Orchestrates walk-forward validation in either mode.

    Signals are computed once on the full history and sliced by window. This is
    sound only for causal signals, which use no later bar.

    Position construction is never performed in this module. Position series
    come from src.validation.trials (``_positions_for``).
    """

    def __init__(
        self, config: Config, trial_registry: TrialRegistry | None = None
    ) -> None:
        self._config = config
        self._trial_registry = trial_registry
        self._logger = logging.getLogger(__name__)

    def validate(
        self,
        asset: str,
        strategy_name: str,
        parameters: dict,
        n_splits: int = 5,
        embargo_bars: int = 10,
        mode: str = "optimise",
        grid: Sequence[Mapping[str, object]] | None = None,
        progress: Callable[[int, int], None] | None = None,
        basis: ExecutionBasis | None = None,
    ) -> ValidationReport:
        """Run walk-forward validation and return a complete ValidationReport.

        Args:
            asset: Asset identifier (e.g. 'gold').
            strategy_name: Strategy name (e.g. 'ema_crossover').
            parameters: Strategy parameter dict. In optimise mode each grid
                point is this dict updated with the grid values.
            n_splits: Number of walk-forward folds.
            embargo_bars: Bars excluded between train and test.
            mode: 'optimise' or 'fixed'.
            grid: Partial parameter maps that replace the configured grid.
                Optimise mode only.
            progress: Called with (completed, total) training evaluations.
                Optimise mode only.
            basis: Sizing, costs, capital and period to trade with. None = the
                platform defaults over the whole history.

        Returns:
            ValidationReport with fold results and statistical inference.

        Raises:
            ValueError: If the mode or grid is not valid, or data is too short.
        """
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
        basis = basis or ExecutionBasis()
        if mode == "optimise":
            return self._validate_optimise(
                asset,
                strategy_name,
                parameters,
                n_splits,
                embargo_bars,
                grid,
                progress,
                basis,
            )
        if grid is not None:
            raise ValueError("grid applies only to mode 'optimise'")
        return self._validate_fixed(
            asset, strategy_name, parameters, n_splits, embargo_bars, basis
        )

    def _validate_fixed(
        self,
        asset: str,
        strategy_name: str,
        parameters: dict,
        n_splits: int,
        embargo_bars: int,
        basis: ExecutionBasis,
    ) -> ValidationReport:
        """Evaluate one parameter set on every window."""
        from src.backtesting.engine import VectorizedBacktester  # noqa: PLC0415
        from src.backtesting.pipeline_builder import (
            build_pipeline_components,  # noqa: PLC0415
        )
        from src.data.loader import DataLoader  # noqa: PLC0415
        from src.performance.report import PerformanceEngine  # noqa: PLC0415
        from src.validation import trials as trials_mod  # noqa: PLC0415

        self._logger.info(
            "WalkForwardValidator: %s/%s — %d splits, %d embargo bars",
            asset,
            strategy_name,
            n_splits,
            embargo_bars,
        )

        config = basis.config(self._config)
        ohlcv = self._prices(DataLoader(config), asset, basis)
        sizer = basis.trading_sizer(ohlcv)

        # Signal generator — only its name is needed here (for fold metadata).
        # No position is constructed in this module.
        _indicators, signal_generator = build_pipeline_components(
            strategy_name=strategy_name,
            parameters=parameters,
            config=config,
        )

        # Full-sample returns AND the position series come from a single
        # trials.backtest_returns call, which runs _positions_for exactly once.
        full_returns, position_signal = trials_mod.backtest_returns(
            asset,
            strategy_name,
            parameters,
            ohlcv,
            config,
            sizer=sizer,
            initial_capital=basis.capital,
        )

        # Full in-sample performance report (scalar metrics for the headline
        # Sharpe / return). Re-runs the backtester on the already-built
        # position series, so it constructs no new positions.
        full_backtester = VectorizedBacktester(
            asset=asset,
            strategy_name=strategy_name,
            signal_name=signal_generator.name,
            config=config,
            parameters=parameters,
            initial_capital_usd=basis.capital,
            sizer=sizer,
        )
        full_result = full_backtester.run(position_signal, ohlcv)
        full_report = PerformanceEngine().compute(full_result)

        # Walk-forward splits
        splits = walk_forward_split(
            dates=ohlcv.index,
            n_splits=n_splits,
            embargo_bars=embargo_bars,
        )

        # Single PerformanceEngine instance for all folds (stateless; reuse is safe)
        fold_perf_engine = PerformanceEngine()

        # Run each fold
        folds: list[WalkForwardFold] = []
        for split in splits:
            fold = self._run_fold(
                split=split,
                ohlcv=ohlcv,
                position_signal=position_signal,
                asset=asset,
                strategy_name=strategy_name,
                signal_generator=signal_generator,
                parameters=parameters,
                perf_engine=fold_perf_engine,
                config=config,
                sizer=sizer,
                initial_capital=basis.capital,
            )
            folds.append(fold)
            self._logger.debug(
                "Fold %d: train_sharpe=%.3f  test_sharpe=%.3f",
                split.fold_idx,
                fold.train_sharpe,
                fold.test_sharpe,
            )

        # Aggregate fold results — skip folds with NaN test Sharpe
        valid_folds = [f for f in folds if not math.isnan(f.test_sharpe)]
        outsample_sharpe = (
            float(sum(f.test_sharpe for f in valid_folds) / len(valid_folds))
            if valid_folds
            else float("nan")
        )
        outsample_return = (
            float(sum(f.test_return for f in valid_folds) / len(valid_folds))
            if valid_folds
            else float("nan")
        )
        # Trial set: driven by the registry when present, otherwise the tested
        # configuration stands alone (no further position construction).
        registry = self._trial_registry
        if registry is not None:
            read = registry.read(asset, strategy_name)
            trial_set = trials_mod.evaluate_trials(
                asset,
                strategy_name,
                list(read.configs),
                parameters,
                ohlcv,
                config,
                invalid=read.invalid,
                n_runs_raw=read.n_runs_raw,
                sizer=sizer,
                initial_capital=basis.capital,
            )
            catalog_checked = getattr(registry, "_catalog", None) is not None
        else:
            trial_set = self._single_trial_set(
                asset,
                strategy_name,
                parameters,
                full_returns,
                position_signal,
            )
            catalog_checked = False

        # Statistical inference on the full in-sample returns
        se = sharpe_se(full_returns)
        psr = probabilistic_sharpe_ratio(full_returns, sr_benchmark=0.0)
        headline = dsr_result(
            full_returns,
            n_trials=trial_set.n_trials_unique,
            trial_sharpe_std=trial_set.trial_sharpe_std,
        )
        effective_dsr = dsr_result(
            full_returns,
            n_trials=trial_set.n_trials_effective,
            trial_sharpe_std=trial_set.trial_sharpe_std,
        ).dsr
        dsr_method = headline.method

        n_folds_valid = sum(1 for f in folds if f.valid)

        # Unique run identifier
        validation_run_id = time_stamped_id("validation", asset, strategy_name)

        _prov = capture()
        manifest = trials_mod.build_trial_manifest(
            trial_set,
            window={
                "start": str(ohlcv.index[0].date()),
                "end": str(ohlcv.index[-1].date()),
                "n_bars": len(ohlcv),
            },
            costs=trials_mod.trial_costs(config, asset),
            sizer=trials_mod.describe_sizer(basis.sizer, config),
            code_sha=_prov["git_sha"],
            dirty=_prov["dirty_flag"],
            annual_factor=252.0,
            catalog_checked=catalog_checked,
            dsr_method=dsr_method,
            sr_benchmark=headline.sr_benchmark,
        )

        return ValidationReport(
            validation_run_id=validation_run_id,
            asset=asset,
            strategy_name=strategy_name,
            parameters=parameters,
            n_splits=len(splits),
            embargo_bars=embargo_bars,
            computation_date=datetime.date.today(),
            folds=folds,
            insample_sharpe=float(
                full_report.scalar_metrics.get("sharpe", float("nan"))
            ),
            outsample_sharpe=outsample_sharpe,
            insample_return=float(
                full_report.scalar_metrics.get("total_return", float("nan"))
            ),
            outsample_return=outsample_return,
            median_oos_is_sharpe_ratio=median_oos_is_ratio(folds),
            sharpe_se=se,
            psr=psr,
            n_trials=trial_set.n_trials_unique,
            sr_benchmark=headline.sr_benchmark,
            dsr=headline.dsr,
            # Without a valid fold nothing was tested out of sample
            is_significant=bool(n_folds_valid > 0 and headline.dsr >= DSR_THRESHOLD),
            dsr_threshold=DSR_THRESHOLD,
            git_sha=_prov["git_sha"],
            dirty_flag=_prov["dirty_flag"],
            package_versions=_prov["package_versions"],
            n_trials_raw=trial_set.n_trials_raw,
            n_trials_distinct=trial_set.n_trials_distinct,
            n_trials_unique=trial_set.n_trials_unique,
            n_trials_effective=trial_set.n_trials_effective,
            n_trials_invalid=trial_set.n_trials_invalid,
            n_trials_legacy=trial_set.n_trials_legacy,
            trial_sharpe_std=trial_set.trial_sharpe_std,
            dsr_effective_n=effective_dsr,
            dsr_method=dsr_method,
            sharpe_se_method="mertens_2002",
            trial_set_manifest=manifest,
            mode="fixed",
            status="ok",
            returns_basis="in_sample",
            n_folds_requested=n_splits,
            n_folds_valid=n_folds_valid,
            execution=basis.describe(config, ohlcv),
        )

    @staticmethod
    def _prices(loader: DataLoader, asset: str, basis: ExecutionBasis) -> pd.DataFrame:
        """Load the prices of the period, without dates for the whole history."""
        if basis.start is None and basis.end is None:
            return loader.load(asset)
        return loader.load(asset, start=basis.start, end=basis.end)

    @staticmethod
    def _single_trial_set(
        asset: str,
        strategy_name: str,
        parameters: dict,
        returns: pd.Series,
        positions: pd.Series,
    ):
        """Build a one-configuration trial set from already-computed results.

        Used when no registry is supplied: the tested configuration is the only
        trial, so every count is one and there is no dispersion. No position is
        constructed here — the position series is reused from backtest_returns.
        """
        from src.validation.trials import (  # noqa: PLC0415
            TrialResult,
            TrialSet,
            _is_legacy,
            _position_hash,
            _sharpe,
            config_key,
        )

        key = config_key(parameters)
        sharpe_value, flat = _sharpe(returns, 252.0)
        legacy = _is_legacy(parameters)
        trial = TrialResult(
            key=key,
            params=dict(parameters),
            n_runs=1,
            legacy=legacy,
            sharpe=sharpe_value,
            position_hash=_position_hash(positions),
            duplicate_of=None,
            flat=flat,
        )
        return TrialSet(
            asset=asset,
            strategy_name=strategy_name,
            tested_key=key,
            tested_in_registry=False,
            trials=[trial],
            invalid=[],
            n_trials_raw=1,
            n_trials_distinct=1,
            n_trials_unique=1,
            n_trials_effective=1,
            n_trials_invalid=0,
            n_trials_legacy=1 if legacy else 0,
            trial_sharpe_std=None,
            eigenvalues=[],
            returns=returns,
        )

    def _run_fold(
        self,
        split: TrainTestSplit,
        ohlcv: pd.DataFrame,
        position_signal: pd.Series,
        asset: str,
        strategy_name: str,
        signal_generator: object,
        parameters: dict,
        perf_engine: PerformanceEngine,
        config: Config,
        sizer: PositionSizer | None,
        initial_capital: float,
    ) -> WalkForwardFold:
        """Run one walk-forward fold and return per-fold metrics.

        The perf_engine parameter is a PerformanceEngine instance created
        once by validate() and reused across folds (it is stateless).
        scalar_metrics live on PerformanceReport, not on BacktestResult —
        _run_and_report calls perf_engine.compute(result) to obtain them.
        """
        from src.backtesting.engine import VectorizedBacktester  # noqa: PLC0415

        def _slice_df(
            df: pd.DataFrame, start: datetime.date, end: datetime.date
        ) -> pd.DataFrame:
            mask = (df.index.date >= start) & (df.index.date <= end)
            return df[mask]

        def _slice_series(
            s: pd.Series, start: datetime.date, end: datetime.date
        ) -> pd.Series:
            mask = (s.index.date >= start) & (s.index.date <= end)
            return s[mask]

        def _run_and_report(
            ohlcv_slice: pd.DataFrame, sig_slice: pd.Series
        ) -> dict[str, float | int]:
            if len(ohlcv_slice) < 20 or len(sig_slice) < 20:
                return {
                    "sharpe": float("nan"),
                    "total_return": float("nan"),
                    "max_drawdown": float("nan"),
                    "n_trades": 0,
                    "position_days": 0,
                }
            backtester = VectorizedBacktester(
                asset=asset,
                strategy_name=strategy_name,
                signal_name=getattr(signal_generator, "name", strategy_name),
                config=config,
                parameters=parameters,
                initial_capital_usd=initial_capital,
                sizer=sizer,
            )
            result = backtester.run(sig_slice, ohlcv_slice)
            metrics = perf_engine.compute(result).scalar_metrics or {}

            return {
                "sharpe": float(metrics.get("sharpe", float("nan"))),
                "total_return": float(metrics.get("total_return", float("nan"))),
                "max_drawdown": float(metrics.get("max_drawdown", float("nan"))),
                "n_trades": len(result.trades),
                "position_days": int((result.positions != 0).sum()),
            }

        # Slice OHLCV and position signal for train and test windows
        ohlcv_train = _slice_df(ohlcv, split.train_start, split.train_end)
        sig_train = _slice_series(position_signal, split.train_start, split.train_end)

        ohlcv_test = _slice_df(ohlcv, split.test_start, split.test_end)
        sig_test = _slice_series(position_signal, split.test_start, split.test_end)

        train_m = _run_and_report(ohlcv_train, sig_train)
        test_m = _run_and_report(ohlcv_test, sig_test)

        train_sharpe = train_m["sharpe"]
        test_sharpe = test_m["sharpe"]
        if min(len(ohlcv_train), len(ohlcv_test)) < 20:
            reason = "window_under_20_bars"
        elif train_m["position_days"] < wfo.MIN_POSITION_DAYS:
            reason = "train_window_thin"
        elif test_m["position_days"] < wfo.MIN_POSITION_DAYS:
            reason = "test_window_thin"
        else:
            reason = None

        return WalkForwardFold(
            split=split,
            train_sharpe=train_sharpe,
            test_sharpe=test_sharpe,
            train_return=train_m["total_return"],
            test_return=test_m["total_return"],
            train_max_dd=train_m["max_drawdown"],
            test_max_dd=test_m["max_drawdown"],
            train_n_trades=int(train_m["n_trades"]),
            test_n_trades=int(test_m["n_trades"]),
            oos_is_sharpe_ratio=oos_is_ratio(train_sharpe, test_sharpe),
            valid=reason is None,
            invalid_reason=reason,
        )

    # -- Optimise mode --------------------------------------------------------

    def _validate_optimise(
        self,
        asset: str,
        strategy_name: str,
        parameters: dict,
        n_splits: int,
        embargo_bars: int,
        grid: Sequence[Mapping[str, object]] | None,
        progress: Callable[[int, int], None] | None,
        basis: ExecutionBasis,
    ) -> ValidationReport:
        """Choose parameters per training window and test the stitched track."""
        from src.data.loader import DataLoader  # noqa: PLC0415
        from src.validation import trials as trials_mod  # noqa: PLC0415

        config = basis.config(self._config)
        ohlcv = self._prices(DataLoader(config), asset, basis)
        points = wfo.build_grid(strategy_name, parameters, config.strategies, grid)
        splits = walk_forward_split(
            dates=ohlcv.index,
            n_splits=n_splits,
            embargo_bars=embargo_bars,
            min_train_bars=wfo.MIN_TRAIN_BARS,
        )
        self._logger.info(
            "WalkForwardValidator: optimising %s/%s over %d points and %d folds",
            asset,
            strategy_name,
            len(points),
            len(splits),
        )

        signals: dict[str, pd.Series] = {}
        signal_name = strategy_name
        for point in points:
            signal_name, signals[point.key] = trials_mod.position_signal(
                asset, strategy_name, point.params, ohlcv, config
            )
        evaluate = wfo.engine_evaluator(
            asset,
            strategy_name,
            signal_name,
            parameters,
            ohlcv,
            config,
            sizer=basis.trading_sizer(ohlcv),
            initial_capital=basis.capital,
        )
        choices = wfo.choose_per_fold(signals, points, splits, evaluate, progress)
        track = wfo.build_track(signals, choices, evaluate)
        params_by_key = {point.key: dict(point.params) for point in points}
        folds = [self._optimised_fold(c, track, params_by_key) for c in choices]

        nan = float("nan")
        sharpe = sortino = max_dd = total = se = psr = nan
        series = pd.DataFrame(
            {"return": [], "equity": []},
            index=ohlcv.index[:0],
        )
        if track is not None:
            returns, equity = track.run.returns, track.run.equity
            value, _flat = trials_mod._sharpe(returns, wfo.ANNUAL_FACTOR)
            if value is not None:
                sharpe, sortino = value, _sortino(returns)
            max_dd = _max_drawdown(equity)
            total = _total_return(equity, float(equity.iloc[0]))
            se = sharpe_se(returns)
            psr = probabilistic_sharpe_ratio(returns, sr_benchmark=0.0)
            series = pd.DataFrame({"return": returns, "equity": equity.iloc[1:]})

        # The evaluation is recorded before the deflated Sharpe ratio, so the
        # count it uses includes this one.
        sha = wfo.grid_sha256(
            points,
            n_splits,
            embargo_bars,
            wfo.MIN_TRAIN_BARS,
            basis.differences(self._config, ohlcv),
        )
        n_configs = 1
        if self._trial_registry is not None:
            n_configs = wfo.record_grid(
                self._trial_registry, asset, strategy_name, sha, points
            )
        dsr = benchmark = nan
        method = None
        if track is not None:
            headline = dsr_result(track.run.returns, n_trials=n_configs)
            dsr, benchmark = headline.dsr, headline.sr_benchmark
            method = headline.method

        _prov = capture()
        manifest = wfo.build_manifest(
            asset=asset,
            strategy_name=strategy_name,
            parameters=parameters,
            points=points,
            choices=choices,
            window={
                "start": str(ohlcv.index[0].date()),
                "end": str(ohlcv.index[-1].date()),
                "n_bars": len(ohlcv),
            },
            costs=trials_mod.trial_costs(config, asset),
            sizer=trials_mod.describe_sizer(basis.sizer, config),
            n_splits=n_splits,
            embargo_bars=embargo_bars,
            sha256=sha,
            n_configs=n_configs,
            code_sha=_prov["git_sha"],
            dirty=_prov["dirty_flag"],
        )

        n_folds_valid = sum(1 for f in folds if f.valid)
        train = [f.train_sharpe for f in folds if f.chosen_parameters is not None]
        chosen = [c.chosen for c in choices if c.chosen is not None]
        return ValidationReport(
            validation_run_id=time_stamped_id("validation", asset, strategy_name),
            asset=asset,
            strategy_name=strategy_name,
            parameters=parameters,
            n_splits=len(splits),
            embargo_bars=embargo_bars,
            computation_date=datetime.date.today(),
            folds=folds,
            insample_sharpe=float(sum(train) / len(train)) if train else nan,
            outsample_sharpe=sharpe,
            insample_return=nan,
            outsample_return=total,
            median_oos_is_sharpe_ratio=median_oos_is_ratio(folds),
            sharpe_se=se,
            psr=psr,
            n_trials=n_configs,
            sr_benchmark=benchmark,
            dsr=dsr,
            is_significant=bool(n_folds_valid > 0 and dsr >= DSR_THRESHOLD),
            dsr_threshold=DSR_THRESHOLD,
            git_sha=_prov["git_sha"],
            dirty_flag=_prov["dirty_flag"],
            package_versions=_prov["package_versions"],
            dsr_method=method,
            sharpe_se_method="mertens_2002",
            trial_set_manifest=manifest,
            mode="optimise",
            status="ok" if track is not None else "no_track",
            returns_basis="out_of_sample",
            grid=[dict(point.params) for point in points],
            grid_sha256=sha,
            n_wfo_configs=n_configs,
            parameter_stability=[
                {
                    "parameters": dict(point.params),
                    "n_folds": chosen.count(point.key),
                }
                for point in points
            ],
            outsample_sortino=sortino,
            outsample_max_drawdown=max_dd,
            oos_series=series,
            n_folds_requested=n_splits,
            n_folds_valid=n_folds_valid,
            execution=basis.describe(config, ohlcv),
        )

    @staticmethod
    def _optimised_fold(
        choice: wfo.FoldChoice,
        track: wfo.Track | None,
        params_by_key: Mapping[str, dict],
    ) -> WalkForwardFold:
        """Training figures of the chosen point and test figures from the track."""
        from src.validation.trials import _sharpe  # noqa: PLC0415

        split = choice.split
        nan = float("nan")
        if choice.chosen is None or choice.train_run is None or track is None:
            return WalkForwardFold(
                split=split,
                train_sharpe=nan,
                test_sharpe=nan,
                train_return=nan,
                test_return=nan,
                train_max_dd=nan,
                test_max_dd=nan,
                train_n_trades=0,
                test_n_trades=0,
                oos_is_sharpe_ratio=nan,
                valid=False,
                invalid_reason="no_eligible_configuration",
            )

        train_sharpe = next(
            s.train_sharpe for s in choice.scores if s.key == choice.chosen
        )
        train_equity = choice.train_run.equity
        first, last = wfo.holdout_bounds(split)
        a, b = first - track.start, last - track.start
        # returns[i] belongs to bar i + 1 of the track
        value, _flat = _sharpe(track.run.returns.iloc[a - 1 : b], wfo.ANNUAL_FACTOR)
        test_sharpe = nan if value is None else value
        test_equity = track.run.equity.iloc[a - 1 : b + 1]
        days = int((track.run.positions.iloc[a : b + 1] != 0).sum())
        thin = days < wfo.MIN_POSITION_DAYS
        return WalkForwardFold(
            split=split,
            train_sharpe=float(train_sharpe),
            test_sharpe=test_sharpe,
            train_return=_total_return(train_equity, float(train_equity.iloc[0])),
            test_return=_total_return(test_equity, float(test_equity.iloc[0])),
            train_max_dd=_max_drawdown(train_equity),
            test_max_dd=_max_drawdown(test_equity),
            train_n_trades=len(choice.train_run.entry_dates),
            test_n_trades=sum(
                split.test_start <= day <= split.test_end
                for day in track.run.entry_dates
            ),
            oos_is_sharpe_ratio=oos_is_ratio(float(train_sharpe), test_sharpe),
            chosen_parameters=dict(params_by_key[choice.chosen]),
            valid=not thin,
            invalid_reason="test_window_thin" if thin else None,
        )
