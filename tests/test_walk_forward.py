"""Tests for walk-forward optimisation and the fixed-parameter mode.

Every test names the wrong behaviour that would make it fail. Data is synthetic
and seeded; no data folder or live tracking store is read.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.core.config import Config
from src.core.types import TrainTestSplit, WalkForwardFold
from src.validation import wfo
from src.validation.inference import expected_max_z, probabilistic_sharpe_ratio
from src.validation.walk_forward import (
    WalkForwardValidator,
    median_oos_is_ratio,
    oos_is_ratio,
    walk_forward_split,
)

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

_PREFIX = "commodity_research"


# -- Synthetic data -----------------------------------------------------------


def _frame(close: np.ndarray, start: str = "2008-01-02") -> pd.DataFrame:
    """OHLCV frame whose open is the previous close."""
    n = len(close)
    opens = np.concatenate([[close[0]], close[:-1]])
    frame = pd.DataFrame(
        {
            "open": opens,
            "high": np.maximum(opens, close) * 1.002,
            "low": np.minimum(opens, close) * 0.998,
            "close": close,
            "volume": np.full(n, 25000.0),
            "open_interest": np.full(n, np.nan),
        },
        index=pd.bdate_range(start, periods=n, tz="UTC"),
    )
    frame.attrs["source"] = "synthetic"
    frame.attrs["continuous"] = True
    return frame


def _walk(n: int, rng: np.random.Generator) -> np.ndarray:
    return 100.0 * np.exp(np.cumsum(0.01 * rng.standard_normal(n)))


def _next_sign(close: np.ndarray) -> np.ndarray:
    """Sign of the change from this close to the next; 0 on the last bar."""
    return np.sign(np.diff(close, append=close[-1])).astype("int8")


def _persistent(rng: np.random.Generator, n: int) -> np.ndarray:
    """A signal that starts long and is redrawn with probability 0.05 a bar."""
    redraw = rng.random(n) < 0.05
    values = rng.integers(-1, 2, n)
    redraw[0], values[0] = True, 1
    last = np.maximum.accumulate(np.where(redraw, np.arange(n), 0))
    return values[last].astype("int8")


def _zero_cost(close: pd.Series) -> wfo.Evaluate:
    """Held position times the close-to-close change, with no costs."""
    change = close.pct_change().fillna(0.0)

    def evaluate(signal: pd.Series) -> wfo.WindowRun:
        held = signal.shift(1).fillna(0)
        daily = held * change.loc[signal.index]
        return wfo.WindowRun(
            returns=daily.iloc[1:],
            positions=held,
            equity=(1.0 + daily).cumprod(),
            entry_dates=(),
        )

    return evaluate


def _points(keys: list[str]) -> list[wfo.GridPoint]:
    return [wfo.GridPoint(key, {}, 0.0) for key in keys]


def _splits(index: pd.DatetimeIndex, n_splits: int = 5, embargo: int = 10) -> list:
    return walk_forward_split(index, n_splits, embargo, wfo.MIN_TRAIN_BARS)


def _sharpe(returns: pd.Series) -> float:
    return float(returns.mean() / returns.std() * math.sqrt(252))


def _patch_loader(monkeypatch: pytest.MonkeyPatch, ohlcv: pd.DataFrame) -> None:
    from src.data.loader import DataLoader

    monkeypatch.setattr(DataLoader, "load", lambda self, *a, **k: ohlcv.copy())


# -- Choice per fold ----------------------------------------------------------


def test_noise_does_not_produce_significance() -> None:
    """200 families of nine random signals on a random walk, with no edge.

    The stitched track's PSR passes 0.95 about as often as chance allows, while
    the best of the nine on the full series passes far more often. Fails if the
    choice reads the test window (share 1.00) or the full series (share 0.33).
    """
    n, families = 4250, 200
    index = pd.bdate_range("2008-01-02", periods=n, tz="UTC")
    splits = _splits(index)
    keys = [str(i) for i in range(9)]
    on_track = best_in_sample = 0
    for family in range(families):
        rng = np.random.default_rng(family)
        close = pd.Series(_walk(n, rng), index=index)
        signals = {key: pd.Series(_persistent(rng, n), index=index) for key in keys}
        evaluate = _zero_cost(close)
        choices = wfo.choose_per_fold(signals, _points(keys), splits, evaluate)
        track = wfo.build_track(signals, choices, evaluate)
        assert track is not None
        on_track += probabilistic_sharpe_ratio(track.run.returns) > 0.95
        full = [evaluate(signals[key]).returns for key in keys]
        best_in_sample += probabilistic_sharpe_ratio(max(full, key=_sharpe)) > 0.95

    assert 0.01 <= on_track / families <= 0.10
    assert best_in_sample / families > 0.20


def test_a_point_with_an_edge_is_chosen_in_every_fold() -> None:
    """One signal is right about the next change 58 times in 100.

    It is chosen in every fold and its track keeps the training performance.
    Fails on choosing the lowest training Sharpe or choosing at random.
    """
    n = 4250
    rng = np.random.default_rng(7)
    ohlcv = _frame(_walk(n, rng))
    true = _next_sign(ohlcv["close"].to_numpy())
    edge = np.where(rng.random(n) < 0.58, true, -true).astype("int8")
    signals = {
        "edge": pd.Series(edge, index=ohlcv.index),
        "noise_a": pd.Series(_persistent(rng, n), index=ohlcv.index),
        "noise_b": pd.Series(_persistent(rng, n), index=ohlcv.index),
    }
    evaluate = wfo.engine_evaluator(
        "gold", "ema_crossover", "injected", {}, ohlcv, Config.load("config/")
    )
    splits = _splits(ohlcv.index)

    choices = wfo.choose_per_fold(signals, _points(list(signals)), splits, evaluate)
    track = wfo.build_track(signals, choices, evaluate)

    assert [choice.chosen for choice in choices] == ["edge"] * 5
    assert track is not None
    train = [
        score.train_sharpe
        for choice in choices
        for score in choice.scores
        if score.key == choice.chosen
    ]
    track_sharpe = _sharpe(track.run.returns)
    assert track_sharpe > 1.0
    assert abs(track_sharpe - float(np.mean(train))) < 0.6


def test_first_fold_is_chosen_on_its_training_window_only() -> None:
    """t1 knows the next change up to bar 755 and t2 only after it.

    Fold 0 trains on bars 0 to 755 and must choose t1. Fails on choosing on the
    test window or on the full series, both of which pick t2.
    """
    n = 4250
    rng = np.random.default_rng(3)
    index = pd.bdate_range("2008-01-02", periods=n, tz="UTC")
    close = pd.Series(_walk(n, rng), index=index)
    true = _next_sign(close.to_numpy())
    early = np.arange(n) <= 755
    signals = {
        "t1": pd.Series(np.where(early, true, _persistent(rng, n)), index=index),
        "t2": pd.Series(np.where(early, _persistent(rng, n), true), index=index),
    }

    choices = wfo.choose_per_fold(
        signals, _points(["t1", "t2"]), _splits(index), _zero_cost(close)
    )

    assert choices[0].split.n_train_bars == 756
    assert choices[0].chosen == "t1"


def test_later_prices_leave_earlier_choices_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prices after fold 1's training window are replaced; the grid is EMA's.

    Every training score of folds 0 and 1 must be identical, and fold 2's must
    move. Fails if a training score reads a bar after its training window.
    """
    n = 2400
    ohlcv = _frame(_walk(n, np.random.default_rng(5)))
    validator = WalkForwardValidator(Config.load("config/"))
    params = {"fast_period": 50, "slow_period": 200}

    _patch_loader(monkeypatch, ohlcv)
    before = validator.validate("gold", "ema_crossover", params)
    cut = before.folds[1].split.n_train_bars
    close = ohlcv["close"].to_numpy().copy()
    close[cut:] = close[cut - 1] * _walk(n - cut, np.random.default_rng(6)) / 100.0
    _patch_loader(monkeypatch, _frame(close))
    after = validator.validate("gold", "ema_crossover", params)

    first = before.trial_set_manifest["folds"]
    second = after.trial_set_manifest["folds"]
    assert first[0]["points"] == second[0]["points"]
    assert first[1]["points"] == second[1]["points"]
    assert [first[0]["chosen"], first[1]["chosen"]] == [
        second[0]["chosen"],
        second[1]["chosen"],
    ]
    assert first[2]["points"] != second[2]["points"]


def test_a_flat_or_rarely_held_point_is_not_chosen() -> None:
    """A losing signal against a flat one, then against a ten-day winner.

    The losing one is chosen both times. Fails on taking the highest Sharpe
    whatever the number of days held (the platform reports 0.0 when flat).
    """
    n = 1500
    rng = np.random.default_rng(11)
    index = pd.bdate_range("2008-01-02", periods=n, tz="UTC")
    close = pd.Series(_walk(n, rng), index=index)
    true = _next_sign(close.to_numpy())
    ten = np.zeros(n, dtype="int8")
    ten[10:110:10] = true[10:110:10]
    flat = pd.Series(np.zeros(n, dtype="int8"), index=index)
    losing = pd.Series((-true).astype("int8"), index=index)
    evaluate = _zero_cost(close)
    splits = _splits(index, n_splits=2)

    for other in (flat, pd.Series(ten, index=index)):
        signals = {"other": other, "losing": losing}
        choices = wfo.choose_per_fold(
            signals, _points(["other", "losing"]), splits, evaluate
        )
        assert [choice.chosen for choice in choices] == ["losing", "losing"]

    first_fold = choices[0].scores[0]
    assert first_fold.position_days == 10
    assert first_fold.train_sharpe is not None and first_fold.train_sharpe > 1.0
    assert not first_fold.eligible


def test_ties_go_to_the_point_nearest_the_defaults() -> None:
    """Two identical signals under fast/slow 20/100 and 50/200, in both orders.

    50/200 is chosen each time. Fails if the first or the last point seen wins.
    """
    config = Config.load("config/")
    near = {"fast_period": 50, "slow_period": 200}
    far = {"fast_period": 20, "slow_period": 100}
    n = 1500
    index = pd.bdate_range("2008-01-02", periods=n, tz="UTC")
    rng = np.random.default_rng(13)
    close = pd.Series(_walk(n, rng), index=index)
    signal = pd.Series(_persistent(rng, n), index=index)

    for grid in ([far, near], [near, far]):
        points = wfo.build_grid("ema_crossover", {}, config.strategies, grid)
        signals = {point.key: signal for point in points}
        choices = wfo.choose_per_fold(
            signals, points, _splits(index, n_splits=2), _zero_cost(close)
        )
        wanted = next(p.key for p in points if p.params == near)
        assert [choice.chosen for choice in choices] == [wanted, wanted]


def test_training_slices_stop_at_the_training_end_and_the_embargo_holds() -> None:
    """A spy records the last bar of every slice it is asked to evaluate.

    No slice passes the fold's training end, and each test window starts
    embargo_bars + 1 bars after it. Fails on training on the test window.
    """
    n, embargo = 1500, 7
    index = pd.bdate_range("2008-01-02", periods=n, tz="UTC")
    rng = np.random.default_rng(17)
    close = pd.Series(_walk(n, rng), index=index)
    signals = {key: pd.Series(_persistent(rng, n), index=index) for key in "ab"}
    splits = _splits(index, n_splits=3, embargo=embargo)
    last_bars: list = []
    inner = _zero_cost(close)

    def spy(signal: pd.Series) -> wfo.WindowRun:
        last_bars.append(signal.index[-1].date())
        return inner(signal)

    wfo.choose_per_fold(signals, _points(["a", "b"]), splits, spy)

    assert len(last_bars) == len(splits) * 2
    for number, day in enumerate(last_bars):
        assert day <= splits[number // 2].train_end
    days = [stamp.date() for stamp in index]
    for split in splits:
        gap = days.index(split.test_start) - days.index(split.train_end) - 1
        assert gap == embargo


def test_a_negative_embargo_is_refused_by_the_split() -> None:
    """embargo_bars -100 would test on training bars. Fails if splits return."""
    index = pd.bdate_range("2008-01-02", periods=1500, tz="UTC")
    with pytest.raises(ValueError, match="embargo_bars"):
        walk_forward_split(index, n_splits=2, embargo_bars=-100)


# -- Stitched track -----------------------------------------------------------


def _forced(split: TrainTestSplit, key: str) -> wfo.FoldChoice:
    return wfo.FoldChoice(split, (), key, None)


def test_a_change_of_parameters_trades_once_and_no_day_is_lost() -> None:
    """Forced choices: long in fold 0 and short in fold 1, on the real engine.

    Two trades, the second on fold 1's first test day; one return per test day
    and the first is not zero. Fails on joining separate return series (the
    switch is free) or on slicing from the test start (one day short).
    """
    n = 1100
    ohlcv = _frame(_walk(n, np.random.default_rng(19)))
    splits = _splits(ohlcv.index, n_splits=2)
    signals = {
        "long": pd.Series(1, index=ohlcv.index, dtype="int8"),
        "short": pd.Series(-1, index=ohlcv.index, dtype="int8"),
    }
    evaluate = wfo.engine_evaluator(
        "gold", "ema_crossover", "injected", {}, ohlcv, Config.load("config/")
    )

    track = wfo.build_track(
        signals, [_forced(splits[0], "long"), _forced(splits[1], "short")], evaluate
    )

    assert track is not None
    size = splits[0].n_test_bars
    assert track.run.entry_dates == (splits[0].test_start, splits[1].test_start)
    assert len(track.run.returns) == 2 * size
    assert track.run.returns.index[0].date() == splits[0].test_start
    assert track.run.returns.index[-1].date() == splits[1].test_end
    assert track.run.returns.iloc[0] != 0.0
    assert list(np.sign(track.run.positions.iloc[1:])) == [1] * size + [-1] * size


def _stub_signals(
    monkeypatch: pytest.MonkeyPatch, signal: pd.Series
) -> list[Mapping[str, int]]:
    """Every point gets the same injected signal."""
    import src.validation.trials as trials_mod

    monkeypatch.setattr(
        trials_mod, "position_signal", lambda *a, **k: ("injected", signal.copy())
    )
    return [{"fast_period": 10}, {"fast_period": 20}]


def test_folds_without_a_choice_are_left_out_and_thin_ones_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing is held before bar 2000, and nothing in fold 3's test window.

    Folds 0 and 1 are invalid and untraded; the track starts at fold 2. Fold 3
    is invalid but its days stay in the track. Fails on padding the track with
    zeros or on dropping a test window because of what happened in it.
    """
    n = 4250
    ohlcv = _frame(_walk(n, np.random.default_rng(23)))
    splits = _splits(ohlcv.index)
    held = _persistent(np.random.default_rng(29), n)
    held[:2000] = 0
    first, last = wfo.holdout_bounds(splits[3])
    held[first - 1 : last + 1] = 0
    grid = _stub_signals(monkeypatch, pd.Series(held, index=ohlcv.index))
    _patch_loader(monkeypatch, ohlcv)

    report = WalkForwardValidator(Config.load("config/")).validate(
        "gold", "ema_crossover", {"slow_period": 200}, grid=grid
    )

    assert [fold.invalid_reason for fold in report.folds] == [
        "no_eligible_configuration",
        "no_eligible_configuration",
        None,
        "test_window_thin",
        None,
    ]
    assert [fold.valid for fold in report.folds] == [False, False, True, False, True]
    assert report.status == "ok"
    assert report.n_folds_requested == 5
    assert report.n_folds_valid == 2
    assert len(report.oos_series) == 3 * splits[0].n_test_bars
    assert report.oos_series.index[0].date() == splits[2].test_start
    assert math.isnan(report.folds[0].test_sharpe)


def test_no_eligible_point_anywhere_completes_without_a_track(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A grid that never takes a position. Fails on an error or a zero track."""
    n = 1500
    ohlcv = _frame(_walk(n, np.random.default_rng(31)))
    zero = pd.Series(0, index=ohlcv.index, dtype="int8")
    grid = _stub_signals(monkeypatch, zero)
    _patch_loader(monkeypatch, ohlcv)

    report = WalkForwardValidator(Config.load("config/")).validate(
        "gold", "ema_crossover", {"slow_period": 200}, n_splits=2, grid=grid
    )

    assert report.status == "no_track"
    assert report.n_folds_valid == 0
    assert len(report.oos_series) == 0
    assert list(report.oos_series.columns) == ["return", "equity"]
    for value in (report.outsample_sharpe, report.psr, report.dsr):
        assert math.isnan(value)
    assert report.is_significant is False
    assert [entry["n_folds"] for entry in report.parameter_stability] == [0, 0]


# -- Degradation --------------------------------------------------------------


def _fold(train: float, test: float, valid: bool = True) -> WalkForwardFold:
    split = TrainTestSplit(0, None, None, None, None, 756, 100, 10)  # type: ignore[arg-type]
    return WalkForwardFold(
        split=split,
        train_sharpe=train,
        test_sharpe=test,
        train_return=0.0,
        test_return=0.0,
        train_max_dd=0.0,
        test_max_dd=0.0,
        train_n_trades=0,
        test_n_trades=0,
        oos_is_sharpe_ratio=oos_is_ratio(train, test),
        valid=valid,
    )


def test_degradation_is_the_median_over_folds_with_positive_training() -> None:
    """(1, .5), (2, 1.8), (-1, -1), (.5, .1) give 0.5.

    Fails on the mean of all ratios (0.65) and on the median of all (0.7),
    where a loss on both windows reads as no degradation.
    """
    folds = [_fold(1.0, 0.5), _fold(2.0, 1.8), _fold(-1.0, -1.0), _fold(0.5, 0.1)]

    assert median_oos_is_ratio(folds) == pytest.approx(0.5)
    assert math.isnan(folds[2].oos_is_sharpe_ratio)
    assert median_oos_is_ratio([*folds, _fold(1.0, 50.0, valid=False)]) == (
        pytest.approx(0.5)
    )
    assert math.isnan(median_oos_is_ratio([_fold(-1.0, -1.0)]))


# -- Tried configurations and the deflated Sharpe ratio -----------------------


def _store(tmp_path: Path):
    from mlflow.tracking import MlflowClient

    from src.validation.trials import TrialRegistry

    uri = (tmp_path / "mlruns").as_uri()
    config = SimpleNamespace(mlflow_experiment_prefix=_PREFIX, mlflow_tracking_uri=uri)

    def registry() -> TrialRegistry:
        return TrialRegistry(config, tracking_uri=uri)

    return MlflowClient(tracking_uri=uri), registry


def test_every_walk_forward_is_counted_and_its_points_become_trials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same grid twice, another embargo, another strategy, then fixed runs.

    N counts distinct procedures, not runs: 1, 1, then 2. A later fixed run
    counts the three grid points as configurations that were tried. Fails on
    counting runs, on ignoring the points, or on counting 20 and 20.0 twice.
    """
    client, registry = _store(tmp_path)
    ohlcv = _frame(_walk(1500, np.random.default_rng(37)))
    _patch_loader(monkeypatch, ohlcv)
    config = Config.load("config/")
    params = {"fast_period": 10, "slow_period": 50}
    grid = [
        {"fast_period": 10, "slow_period": 50},
        {"fast_period": 20, "slow_period": 100},
        {"fast_period": 30, "slow_period": 150},
    ]

    def optimise(embargo: int = 10, name: str = "ema_crossover", **kwargs):
        chosen = {"parameters": params, "grid": grid, **kwargs}
        return WalkForwardValidator(config, trial_registry=registry()).validate(
            "gold", name, n_splits=2, embargo_bars=embargo, **chosen
        )

    first = optimise()
    again = optimise()
    assert (first.n_wfo_configs, again.n_wfo_configs) == (1, 1)
    assert again.dsr == pytest.approx(again.psr)
    assert again.n_trials == 1 and again.n_trials_unique is None

    other_embargo = optimise(embargo=11)
    assert other_embargo.n_wfo_configs == 2
    assert other_embargo.sr_benchmark == pytest.approx(
        other_embargo.sharpe_se * expected_max_z(2)
    )
    assert other_embargo.dsr < other_embargo.psr
    assert other_embargo.dsr_method == "null_approx"

    channel = optimise(
        name="donchian_breakout",
        parameters={},
        grid=[{"channel_period": 20}, {"channel_period": 55}],
    )
    assert channel.n_wfo_configs == 1
    assert optimise().n_wfo_configs == 2

    def fixed():
        return WalkForwardValidator(config, trial_registry=registry()).validate(
            "gold", "ema_crossover", params, n_splits=2, mode="fixed"
        )

    counted = fixed()
    assert counted.n_trials_distinct == 3
    assert counted.n_trials_raw == 0

    experiment = client.get_experiment_by_name(f"{_PREFIX}_gold").experiment_id
    run_id = client.create_run(experiment).info.run_id
    client.log_param(run_id, "strategy_name", "ema_crossover")
    client.log_param(run_id, "param_fast_period", "20.0")
    client.log_param(run_id, "param_slow_period", "100.0")
    client.set_tag(run_id, "kind", "backtest")
    client.set_terminated(run_id, status="FINISHED")

    repeated = fixed()
    assert repeated.n_trials_distinct == 3
    assert repeated.n_trials_raw == 1


def test_a_failed_record_fails_the_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store refuses the write. Fails if a DSR is returned anyway."""
    _client, registry = _store(tmp_path)
    _patch_loader(monkeypatch, _frame(_walk(1500, np.random.default_rng(41))))
    broken = registry()

    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError("store is read-only")

    monkeypatch.setattr(broken.client, "create_run", refuse)

    with pytest.raises(OSError, match="read-only"):
        WalkForwardValidator(Config.load("config/"), trial_registry=broken).validate(
            "gold",
            "ema_crossover",
            {"fast_period": 10, "slow_period": 50},
            n_splits=2,
            grid=[{"fast_period": 10}],
        )


# -- Fixed mode ---------------------------------------------------------------

# Computed with the code as it was before walk-forward optimisation was added.
_BEFORE = {
    "ema_crossover": {
        "params": {"fast_period": 10, "slow_period": 50},
        "train": [
            -2.607915390845133,
            -1.0551276214691727,
            -0.5936239933877737,
            -0.443873886737337,
        ],
        "test": [
            0.05644188191849871,
            0.052917635594857466,
            0.01365137103993743,
            -0.13429427870444968,
        ],
        "mean_test": -0.002820847537789016,
        "psr": 0.22012203642659417,
    },
    "rsi_reversion": {
        "params": {"period": 14},
        "train": [
            -0.3170519555809814,
            0.34488792672356255,
            -0.0611418428169252,
            -0.003972489105780724,
        ],
        "test": [
            1.0053931781666523,
            -0.578077150906214,
            -0.07376132564729877,
            1.5739465243574324,
        ],
        "mean_test": 0.481875306492643,
        "psr": 0.7455415508111722,
    },
}


@pytest.mark.parametrize("strategy", sorted(_BEFORE))
def test_fixed_mode_keeps_its_figures(
    strategy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seeded series, 4 folds, embargo 10. Fails on any change to this path."""
    n = 1500
    close = _walk(n, np.random.default_rng(20261224))
    _patch_loader(monkeypatch, _frame(close, start="2015-01-02"))
    want = _BEFORE[strategy]

    report = WalkForwardValidator(Config.load("config/")).validate(
        "gold", strategy, want["params"], n_splits=4, embargo_bars=10, mode="fixed"
    )

    assert [f.train_sharpe for f in report.folds] == pytest.approx(
        want["train"], rel=1e-9
    )
    assert [f.test_sharpe for f in report.folds] == pytest.approx(
        want["test"], rel=1e-9
    )
    assert report.outsample_sharpe == pytest.approx(want["mean_test"], rel=1e-9)
    assert report.psr == pytest.approx(want["psr"], rel=1e-9)
    assert (report.mode, report.returns_basis) == ("fixed", "in_sample")
    assert report.oos_series is None and report.parameter_stability == []


def test_fixed_mode_says_why_a_fold_is_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Folds of 312 bars and of 12. Fails if a thin window passes as valid."""
    _patch_loader(monkeypatch, _frame(_walk(312, np.random.default_rng(43))))
    validator = WalkForwardValidator(Config.load("config/"))
    params = {"fast_period": 10, "slow_period": 50}

    short = validator.validate(
        "gold", "ema_crossover", params, n_splits=5, mode="fixed"
    )
    wide = validator.validate("gold", "ema_crossover", params, n_splits=2, mode="fixed")

    assert {f.invalid_reason for f in short.folds} == {"window_under_20_bars"}
    assert {f.invalid_reason for f in wide.folds} == {"test_window_thin"}
    assert short.n_folds_valid == wide.n_folds_valid == 0
    assert math.isnan(wide.median_oos_is_sharpe_ratio)


def test_an_error_in_a_fold_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine raises inside a fold. Fails if the fold is reported as NaN."""
    from src.backtesting.engine import VectorizedBacktester

    _patch_loader(monkeypatch, _frame(_walk(900, np.random.default_rng(47))))
    original = VectorizedBacktester.run

    def run(self, position_signal, ohlcv):
        if len(ohlcv) < 600:
            raise RuntimeError("fold failed")
        return original(self, position_signal, ohlcv)

    monkeypatch.setattr(VectorizedBacktester, "run", run)

    with pytest.raises(RuntimeError, match="fold failed"):
        WalkForwardValidator(Config.load("config/")).validate(
            "gold",
            "ema_crossover",
            {"fast_period": 10, "slow_period": 50},
            n_splits=2,
            mode="fixed",
        )
