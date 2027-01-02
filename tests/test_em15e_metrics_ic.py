"""Tests for the Sortino downside deviation and the forward-return definition of the IC.

The Sortino ratio divides by the downside deviation over all observations. The
IC, the rank IC, the decay table and the rolling IC use one forward price return,
(close[t+h] - close[t]) / |close[t]|, which keeps the sign of a move through a
non-positive price. The ICIR is taken over non-overlapping blocks.
"""

from __future__ import annotations

import datetime
import math

import numpy as np
import pandas as pd
import pytest

from src.performance.metrics import _sortino
from src.signal.evaluation import SignalEvaluator

_HORIZONS = [1, 2, 5, 10, 20]


def _frame(closes: np.ndarray | list[float]) -> pd.DataFrame:
    index = pd.bdate_range("2019-01-01", periods=len(closes))
    return pd.DataFrame({"close": np.asarray(closes, dtype="float64")}, index=index)


def _walk(n: int, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    return _frame(50.0 + np.cumsum(rng.standard_normal(n)) * 0.5)


def _forward(close: pd.Series, horizon: int) -> pd.Series:
    return (close.shift(-horizon) - close) / close.abs()


def _signal_for(ohlcv: pd.DataFrame, seed: int = 5) -> pd.Series:
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(len(ohlcv))
    fwd = _forward(ohlcv["close"], 1).fillna(0.0).to_numpy()
    return pd.Series(noise + 40.0 * fwd, index=ohlcv.index, name="sig")


def test_forward_return_through_the_negative_settle() -> None:
    ohlcv = _frame([20.0, 18.27, -37.63, 10.01, 12.0, 12.5])
    forward = SignalEvaluator("wti")._forward_return(ohlcv, horizon=1)
    assert forward.iloc[1] == pytest.approx(-3.0597, abs=1e-4)
    assert forward.iloc[2] == pytest.approx(1.2660, abs=1e-4)
    assert forward.iloc[2] > 0.0


@pytest.mark.parametrize("horizon", [1, 2, 5])
def test_forward_return_equals_pct_change_on_positive_prices(horizon: int) -> None:
    ohlcv = _walk(120)
    got = SignalEvaluator("gold")._forward_return(ohlcv, horizon=horizon)
    expected = ohlcv["close"].pct_change(horizon).shift(-horizon)
    assert np.allclose(
        got.to_numpy(), expected.to_numpy(), rtol=0, atol=1e-12, equal_nan=True
    )


def test_static_ic_is_the_pearson_correlation_with_the_price_return() -> None:
    ohlcv = _walk(400)
    signal = _signal_for(ohlcv)
    got = SignalEvaluator("gold").evaluate(signal, ohlcv)
    forward = _forward(ohlcv["close"], 1)
    valid = signal.notna() & forward.notna()
    expected = np.corrcoef(signal[valid], forward[valid])[0, 1]
    assert got.ic == pytest.approx(expected, abs=1e-12)


def test_rank_ic_is_the_spearman_correlation_of_the_same_pair() -> None:
    ohlcv = _walk(400)
    signal = _signal_for(ohlcv)
    got = SignalEvaluator("gold").evaluate(signal, ohlcv)
    forward = _forward(ohlcv["close"], 1)
    valid = signal.notna() & forward.notna()
    expected = signal[valid].rank().corr(forward[valid].rank())
    assert got.rank_ic == pytest.approx(expected, abs=1e-12)


def test_decay_tables_use_the_price_return_at_every_horizon() -> None:
    ohlcv = _walk(500)
    signal = _signal_for(ohlcv)
    got = SignalEvaluator("gold").evaluate(signal, ohlcv)
    assert set(got.ic_decay) == set(_HORIZONS)
    assert got.rank_ic_decay is not None
    assert set(got.rank_ic_decay) == set(_HORIZONS)
    for horizon in _HORIZONS:
        forward = _forward(ohlcv["close"], horizon)
        valid = signal.notna() & forward.notna()
        pearson = np.corrcoef(signal[valid], forward[valid])[0, 1]
        rank = signal[valid].rank().corr(forward[valid].rank())
        assert got.ic_decay[horizon] == pytest.approx(pearson, abs=1e-12)
        assert got.rank_ic_decay[horizon] == pytest.approx(rank, abs=1e-12)


def test_icir_comes_from_non_overlapping_blocks_and_the_old_one_is_kept() -> None:
    ohlcv = _walk(600)
    signal = _signal_for(ohlcv)
    got = SignalEvaluator("gold", ic_rolling_window=63).evaluate(signal, ohlcv)
    forward = _forward(ohlcv["close"], 1)
    valid = signal.notna() & forward.notna()
    s_valid, r_valid = signal[valid], forward[valid]
    block_ics = [
        np.corrcoef(
            s_valid.iloc[k * 63 : (k + 1) * 63], r_valid.iloc[k * 63 : (k + 1) * 63]
        )[0, 1]
        for k in range(len(s_valid) // 63)
    ]
    assert len(block_ics) >= 8
    expected = np.mean(block_ics) / np.std(block_ics, ddof=1)
    assert got.icir == pytest.approx(expected, rel=1e-9)
    s_al, f_al = signal.align(forward, join="inner")
    rolling = s_al.rolling(window=63, min_periods=31).corr(f_al)
    overlapping = float(rolling.mean()) / (float(rolling.std()) + 1e-10)
    assert got.icir_rolling_overlapping == pytest.approx(overlapping, rel=1e-9)
    assert got.icir != pytest.approx(got.icir_rolling_overlapping, rel=1e-3)


def test_icir_is_zero_with_fewer_than_two_blocks() -> None:
    ohlcv = _walk(100)
    signal = _signal_for(ohlcv)
    got = SignalEvaluator("gold", ic_rolling_window=63).evaluate(signal, ohlcv)
    assert got.icir == 0.0


def test_rolling_rank_ic_matches_a_window_by_window_spearman() -> None:
    ohlcv = _walk(160)
    signal = _signal_for(ohlcv)
    forward = _forward(ohlcv["close"], 1)
    frame = pd.DataFrame({"s": signal, "f": forward}).dropna()
    got = SignalEvaluator._rolling_rank_ic(frame["s"], frame["f"], 30)
    assert got.iloc[:29].isna().all()
    for end in (30, 77, len(frame)):
        window = frame.iloc[end - 30 : end]
        expected = window["s"].rank().corr(window["f"].rank())
        assert got.iloc[end - 1] == pytest.approx(expected, abs=1e-12)


def _patch_inputs(
    monkeypatch: pytest.MonkeyPatch, ohlcv: pd.DataFrame, signal: pd.Series
) -> None:
    class _Loader:
        def __init__(self, config: object) -> None:
            pass

        def load(
            self, asset: str, start: object = None, end: object = None
        ) -> pd.DataFrame:
            return ohlcv

    class _Pipeline:
        def __init__(self, indicators: object) -> None:
            pass

        def compute(self, frame: pd.DataFrame, asset: str) -> pd.DataFrame:
            return frame

    class _Generator:
        def generate(self, frame: pd.DataFrame) -> pd.Series:
            return signal

    monkeypatch.setattr(
        "src.core.config.Config.load", staticmethod(lambda *a, **k: object())
    )
    monkeypatch.setattr("src.data.loader.DataLoader", _Loader)
    monkeypatch.setattr("src.research.pipeline.FeaturePipeline", _Pipeline)
    monkeypatch.setattr(
        "src.backtesting.pipeline_builder.build_pipeline_components",
        lambda **kwargs: ([], _Generator()),
    )


def _crossing_frame() -> pd.DataFrame:
    rng = np.random.default_rng(11)
    closes = list(30.0 + np.cumsum(rng.standard_normal(150)) * 0.3)
    closes[70:73] = [18.27, -37.63, 10.01]
    closes[73:] = [10.0 + 0.1 * k for k in range(len(closes) - 73)]
    return _frame(closes)


def test_rolling_ic_uses_the_price_return_through_the_negative_settle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ohlcv = _crossing_frame()
    signal = _signal_for(ohlcv)
    _patch_inputs(monkeypatch, ohlcv, signal)
    got = SignalEvaluator("wti", ic_rolling_window=40).compute_rolling_ic(
        "ema_crossover", {}
    )
    forward = _forward(ohlcv["close"], 1)
    frame = pd.DataFrame({"s": signal, "f": forward}).dropna()
    expected = frame["s"].rolling(window=40, min_periods=40).corr(frame["f"])
    assert got.name == "rolling_ic"
    assert np.allclose(
        got.to_numpy(), expected.to_numpy(), rtol=0, atol=1e-12, equal_nan=True
    )


def test_rolling_rank_ic_is_available_through_the_method_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ohlcv = _walk(200)
    signal = _signal_for(ohlcv)
    _patch_inputs(monkeypatch, ohlcv, signal)
    evaluator = SignalEvaluator("gold", ic_rolling_window=40)
    got = evaluator.compute_rolling_ic("ema_crossover", {}, method="spearman")
    forward = _forward(ohlcv["close"], 1)
    frame = pd.DataFrame({"s": signal, "f": forward}).dropna()
    expected = SignalEvaluator._rolling_rank_ic(frame["s"], frame["f"], 40)
    assert got.name == "rolling_rank_ic"
    assert np.allclose(
        got.to_numpy(), expected.to_numpy(), rtol=0, atol=1e-12, equal_nan=True
    )
    with pytest.raises(ValueError, match="method"):
        evaluator.compute_rolling_ic("ema_crossover", {}, method="kendall")


def test_sortino_divides_by_the_downside_deviation_over_all_observations() -> None:
    returns = pd.Series([0.01, -0.02, 0.005, -0.01, 0.0, 0.015, -0.005])
    shortfall = np.minimum(returns.to_numpy(), 0.0)
    dd = math.sqrt(float(np.mean(shortfall**2)))
    expected = returns.mean() / dd * math.sqrt(252)
    assert _sortino(returns) == pytest.approx(expected, rel=1e-12)


def test_downside_deviation_counts_every_observation() -> None:
    from src.performance.metrics import downside_deviation

    returns = pd.Series([0.0] * 9 + [-0.1])
    assert downside_deviation(returns) == pytest.approx(0.1 / math.sqrt(10), rel=1e-12)
    assert downside_deviation(pd.Series([0.02, 0.01])) == 0.0
    assert downside_deviation(pd.Series([], dtype="float64")) == 0.0
    assert downside_deviation(pd.Series([0.0, 0.0, -0.01]), mar=-0.01) == 0.0


def test_downside_deviation_of_iid_normal_returns_is_sigma_over_root_two() -> None:
    from src.performance.metrics import downside_deviation

    sigma = 0.01
    rng = np.random.default_rng(7)
    returns = pd.Series(rng.normal(0.0, sigma, 100_000))
    assert downside_deviation(returns) == pytest.approx(sigma / math.sqrt(2), rel=0.02)
    sortino = _sortino(returns)
    implied = math.sqrt(252) * returns.mean() / sortino
    assert implied == pytest.approx(sigma / math.sqrt(2), rel=0.02)


def test_sortino_is_zero_when_no_return_is_negative() -> None:
    assert _sortino(pd.Series([0.01, 0.02, 0.0, 0.03])) == 0.0


def test_signal_evaluation_carries_the_new_fields_with_defaults() -> None:
    from src.core.types import SignalEvaluation

    evaluation = SignalEvaluation(
        signal_name="sig",
        asset="gold",
        ic=0.03,
        icir=0.4,
        ic_decay={1: 0.03},
        turnover=0.1,
        ic_rolling_window=63,
        evaluation_start=datetime.date(2020, 1, 1),
        evaluation_end=datetime.date(2020, 12, 31),
    )
    assert evaluation.rank_ic is None
    assert evaluation.rank_ic_decay is None
    assert evaluation.icir_rolling_overlapping is None


def test_evaluation_response_model_carries_the_new_fields() -> None:
    from api.models import DecayEntry, SignalEvaluationData

    data = SignalEvaluationData(
        ic=0.03,
        icir=0.4,
        turnover=0.1,
        decay=[DecayEntry(horizon=1, ic=0.03)],
        evaluation_window=500,
        computed_at="2026-12-16T00:00:00.000Z",
        ic_band="weak_positive",
    )
    assert data.rank_ic is None
    assert data.rank_decay is None
    assert data.icir_rolling_overlapping is None
    full = SignalEvaluationData(
        ic=0.03,
        icir=0.4,
        turnover=0.1,
        decay=[DecayEntry(horizon=1, ic=0.03)],
        evaluation_window=500,
        computed_at="2026-12-16T00:00:00.000Z",
        ic_band="weak_positive",
        rank_ic=0.04,
        rank_decay=[DecayEntry(horizon=1, ic=0.04)],
        icir_rolling_overlapping=0.9,
    )
    assert full.rank_ic == 0.04
    assert full.rank_decay is not None and full.rank_decay[0].ic == 0.04
    assert full.icir_rolling_overlapping == 0.9
