"""Walk-forward optimisation: grid, choice per fold, stitched track and records.

The functions here take position signals that are already built and a function
that evaluates a signal window, so each step can be driven with any evaluator.
No position is constructed in this module. The only writer to the tracking store
on the validation side is record_grid; src.validation.trials stays read-only.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd

from src.validation.basis import DEFAULT_CAPITAL_USD
from src.validation.trials import (
    WFO_KIND,
    TrialRegistryError,
    _sharpe,
    config_key,
    seal_manifest,
)

if TYPE_CHECKING:
    from src.core.config import Config
    from src.core.registry import PositionSizer
    from src.core.types import TrainTestSplit
    from src.validation.trials import TrialRegistry

MIN_TRAIN_BARS = 756
MIN_POSITION_DAYS = 60
MAX_GRID_POINTS = 27
ANNUAL_FACTOR = 252.0
GRID_KEY = "wfo_grid"


@dataclass(frozen=True)
class GridPoint:
    """One parameter configuration of a grid."""

    key: str
    params: Mapping[str, Any]
    distance: float  # from the strategy's configured defaults, for ties


@dataclass(frozen=True)
class WindowRun:
    """One backtest of a signal window.

    returns holds one value for every bar after the first; positions and equity
    hold one value for every bar.
    """

    returns: pd.Series
    positions: pd.Series
    equity: pd.Series
    entry_dates: tuple


Evaluate = Callable[[pd.Series], WindowRun]


@dataclass(frozen=True)
class PointScore:
    """One grid point on one training window."""

    key: str
    train_sharpe: float | None
    position_days: int
    eligible: bool


@dataclass(frozen=True)
class FoldChoice:
    """Every score of one fold and the point chosen on its training window."""

    split: TrainTestSplit
    scores: tuple
    chosen: str | None
    train_run: WindowRun | None


@dataclass(frozen=True)
class Track:
    """The stitched signal and its single backtest.

    start is the position of the first signal bar in the full series, one bar
    before the first traded test day.
    """

    signal: pd.Series
    run: WindowRun
    start: int


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _distance(
    params: Mapping[str, Any],
    names: Sequence[str],
    defaults: Mapping[str, Any],
) -> float:
    """Sum of relative distances from the defaults over the gridded names."""
    total = 0.0
    for name in names:
        if name not in params or name not in defaults:
            continue
        value, default = params[name], defaults[name]
        if _is_number(value) and _is_number(default):
            total += abs(value - default) / (abs(default) or 1.0)
        elif value != default:
            total += 1.0
    return total


def build_grid(
    strategy_name: str,
    parameters: Mapping[str, Any],
    strategies: Mapping[str, Any],
    grid: Sequence[Mapping[str, Any]] | None = None,
) -> list[GridPoint]:
    """Return the distinct points of a grid, in grid order.

    A point is the request parameters updated with one set of grid values. The
    configured grid is the product of the strategy's axes; an explicit grid
    replaces it.

    Raises:
        ValueError: If no grid is configured, the grid is empty or it holds more
            than MAX_GRID_POINTS distinct points.
    """
    if grid is None:
        axes = (strategies.get(GRID_KEY) or {}).get(strategy_name)
        if not axes:
            raise ValueError(f"no walk-forward grid is configured for {strategy_name}")
        overlays = []
        for combination in itertools.product(*axes):
            merged: dict[str, Any] = {}
            for part in combination:
                merged.update(part)
            overlays.append(merged)
    else:
        overlays = [dict(overlay) for overlay in grid]
    if not overlays:
        raise ValueError("the grid is empty")

    names = sorted({name for overlay in overlays for name in overlay})
    defaults = strategies.get(strategy_name) or {}
    points: dict[str, GridPoint] = {}
    for overlay in overlays:
        params = {**parameters, **overlay}
        key = config_key(params)
        if key not in points:
            points[key] = GridPoint(key, params, _distance(params, names, defaults))
    if len(points) > MAX_GRID_POINTS:
        raise ValueError(
            f"the grid has {len(points)} points; at most {MAX_GRID_POINTS} are allowed"
        )
    return list(points.values())


def grid_sha256(
    points: Sequence[GridPoint],
    n_splits: int,
    embargo_bars: int,
    min_train_bars: int,
    execution: Mapping[str, Any] | None = None,
) -> str:
    """Identify one walk-forward procedure by its points and split settings.

    execution holds the sizing, costs, capital and period that differ from the
    defaults. They make another procedure, with a track of its own. Without a
    difference the identity is that of the points and the splits alone.
    """
    content: dict[str, Any] = {
        "points": sorted(point.key for point in points),
        "n_splits": int(n_splits),
        "embargo_bars": int(embargo_bars),
        "min_train_bars": int(min_train_bars),
    }
    if execution:
        content["execution"] = dict(execution)
    payload = json.dumps(
        content,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def engine_evaluator(
    asset: str,
    strategy_name: str,
    signal_name: str,
    parameters: Mapping[str, Any],
    ohlcv: pd.DataFrame,
    config: Config,
    sizer: PositionSizer | None = None,
    initial_capital: float = DEFAULT_CAPITAL_USD,
) -> Evaluate:
    """Evaluate a signal window with the backtesting engine, costs and sizer.

    Without a sizer the default of the configuration is used.
    """
    from src.backtesting.engine import VectorizedBacktester  # noqa: PLC0415

    def evaluate(signal: pd.Series) -> WindowRun:
        backtester = VectorizedBacktester(
            asset=asset,
            strategy_name=strategy_name,
            signal_name=signal_name,
            config=config,
            parameters=dict(parameters),
            initial_capital_usd=initial_capital,
            sizer=sizer,
        )
        result = backtester.run(signal, ohlcv.loc[signal.index[0] : signal.index[-1]])
        return WindowRun(
            returns=result.equity_curve.pct_change().iloc[1:],
            positions=result.positions,
            equity=result.equity_curve,
            entry_dates=tuple(trade.entry_date for trade in result.trades),
        )

    return evaluate


def holdout_bounds(split: TrainTestSplit) -> tuple[int, int]:
    """Positions of the first and last test bar in the full series."""
    first = split.n_train_bars + split.embargo_bars
    return first, first + split.n_test_bars - 1


def choose_per_fold(
    signals: Mapping[str, pd.Series],
    points: Sequence[GridPoint],
    splits: Sequence[TrainTestSplit],
    evaluate: Evaluate,
    progress: Callable[[int, int], None] | None = None,
) -> list[FoldChoice]:
    """Choose one point for every fold from its training window alone.

    A point is eligible when its Sharpe ratio is defined and it holds a
    position on at least MIN_POSITION_DAYS training days. The highest training
    Sharpe ratio wins; ties go to the point closest to the defaults, then to
    the smallest key. An error from evaluate is not caught.
    """
    total = len(points) * len(splits)
    done = 0
    if progress is not None:
        progress(done, total)
    choices: list[FoldChoice] = []
    for split in splits:
        scores: list[PointScore] = []
        best: tuple | None = None
        best_run: WindowRun | None = None
        for point in points:
            run = evaluate(signals[point.key].iloc[: split.n_train_bars])
            sharpe, _flat = _sharpe(run.returns, ANNUAL_FACTOR)
            days = int((run.positions != 0).sum())
            eligible = sharpe is not None and days >= MIN_POSITION_DAYS
            scores.append(PointScore(point.key, sharpe, days, eligible))
            if eligible and sharpe is not None:
                rank = (-sharpe, point.distance, point.key)
                if best is None or rank < best:
                    best, best_run = rank, run
            done += 1
            if progress is not None:
                progress(done, total)
        chosen = None if best is None else best[2]
        choices.append(FoldChoice(split, tuple(scores), chosen, best_run))
    return choices


def build_track(
    signals: Mapping[str, pd.Series],
    choices: Sequence[FoldChoice],
    evaluate: Evaluate,
) -> Track | None:
    """Join the chosen signals into one book and backtest it once.

    Each fold's chosen signal covers the bar before its test window and the test
    window itself; the later fold takes the shared bar. A change of parameters
    therefore trades and pays costs. Returns None when no fold has a choice.

    Raises:
        ValueError: If a fold without a choice follows a fold with one.
    """
    traded = [(c.split, c.chosen) for c in choices if c.chosen is not None]
    if not traded:
        return None
    first_traded = next(i for i, c in enumerate(choices) if c.chosen is not None)
    if len(traded) != len(choices) - first_traded:
        raise ValueError("a fold without a choice follows a traded fold")

    start = holdout_bounds(traded[0][0])[0] - 1
    end = holdout_bounds(traded[-1][0])[1]
    stitched = signals[traded[0][1]].iloc[start : end + 1].copy()
    for split, key in traded:
        first, last = holdout_bounds(split)
        stitched.iloc[first - 1 - start : last + 1 - start] = (
            signals[key].iloc[first - 1 : last + 1].to_numpy()
        )
    return Track(signal=stitched, run=evaluate(stitched), start=start)


def record_grid(
    registry: TrialRegistry,
    asset: str,
    strategy_name: str,
    sha256: str,
    points: Sequence[GridPoint],
) -> int:
    """Record one evaluation in the tracking store and count the procedures.

    Returns the number of distinct grid hashes recorded for this asset and
    strategy, this one included. A failure to write is not caught.

    Raises:
        TrialRegistryError: If the record cannot be read back.
    """
    client = registry.client
    name = registry.experiment_name(asset)
    experiment = client.get_experiment_by_name(name)
    experiment_id = (
        client.create_experiment(name)
        if experiment is None
        else experiment.experiment_id
    )
    run_id = client.create_run(
        experiment_id,
        tags={"kind": WFO_KIND},
        run_name=f"wfo_{asset}_{strategy_name}_{sha256[:12]}",
    ).info.run_id
    client.log_param(run_id, "strategy_name", strategy_name)
    client.log_param(run_id, "grid_sha256", sha256)
    for index, key in enumerate(sorted(point.key for point in points)):
        client.log_param(run_id, f"point_{index:02d}", key)
    client.set_terminated(run_id, status="FINISHED")

    hashes = registry.wfo_grid_hashes(asset, strategy_name)
    if sha256 not in hashes:
        raise TrialRegistryError(f"walk-forward record not found after writing: {name}")
    return len(hashes)


def build_manifest(
    *,
    asset: str,
    strategy_name: str,
    parameters: Mapping[str, Any],
    points: Sequence[GridPoint],
    choices: Sequence[FoldChoice],
    window: Mapping[str, Any],
    costs: Mapping[str, Any],
    sizer: Mapping[str, Any],
    n_splits: int,
    embargo_bars: int,
    sha256: str,
    n_configs: int,
    code_sha: str,
    dirty: bool,
) -> dict:
    """Assemble the walk-forward record from which each choice can be checked."""
    return seal_manifest(
        {
            "schema": "wfo/1",
            "asset": asset,
            "strategy_name": strategy_name,
            "parameters": dict(parameters),
            "window": dict(window),
            "costs": dict(costs),
            "sizer": dict(sizer),
            "annual_factor": ANNUAL_FACTOR,
            "n_splits": n_splits,
            "embargo_bars": embargo_bars,
            "min_train_bars": MIN_TRAIN_BARS,
            "min_position_days": MIN_POSITION_DAYS,
            "selection": "highest training Sharpe among eligible points; "
            "ties by default_distance, then key",
            "grid_sha256": sha256,
            "n_wfo_configs": n_configs,
            "points": [
                {
                    "key": point.key,
                    "params": dict(point.params),
                    "default_distance": point.distance,
                }
                for point in points
            ],
            "folds": [
                {
                    "fold_idx": choice.split.fold_idx,
                    "train_start": str(choice.split.train_start),
                    "train_end": str(choice.split.train_end),
                    "test_start": str(choice.split.test_start),
                    "test_end": str(choice.split.test_end),
                    "chosen": choice.chosen,
                    "points": [
                        {
                            "key": score.key,
                            "train_sharpe": score.train_sharpe,
                            "position_days": score.position_days,
                            "eligible": score.eligible,
                        }
                        for score in choice.scores
                    ],
                }
                for choice in choices
            ],
            "code_sha": code_sha,
            "dirty": dirty,
        }
    )
