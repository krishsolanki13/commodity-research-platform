"""Tests for entry and exit levels: the constructor and the rule resolver."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from src.signal.position import PositionSignalConstructor


def _build(scores: list[float], *args: float, **kwargs: float) -> list[int]:
    series = pd.Series(scores, dtype="float64")
    return PositionSignalConstructor().build(series, *args, **kwargs).tolist()


def _levels(strategy: str, parameters: dict) -> tuple[float, float, float]:
    from src.signal.entry_rules import resolve_entry_rule

    rule = resolve_entry_rule(strategy, parameters)
    return (rule.entry_long, rule.entry_short, rule.exit)


def test_position_is_held_until_the_exit_level() -> None:
    scores = [0.0, 0.6, 0.3, 0.1, -0.1, -0.7, -0.3, -0.1, float("nan"), 0.3, 0.6]

    assert _build(scores, 0.5, 0.2) == [0, 1, 1, 0, 0, -1, -1, 0, 0, 0, 1]


def test_a_position_reverses_in_one_bar() -> None:
    assert _build([0.6, -0.6], 0.5, 0.2) == [1, -1]


def test_short_entry_level_can_differ_from_long() -> None:
    assert _build([-0.35], entry=0.5, exit=0.2, entry_short=0.3) == [-1]


def test_equal_entry_and_exit_has_no_memory() -> None:
    scores = np.random.default_rng(0).standard_normal(500)
    stateless = np.where(scores > 0.5, 1, np.where(scores < -0.5, -1, 0))

    assert _build(scores.tolist(), 0.5, 0.5) == stateless.tolist()


def test_threshold_is_one_level_for_entry_and_exit() -> None:
    scores = np.random.default_rng(1).standard_normal(500).tolist()

    assert _build(scores, threshold=0.3) == _build(scores, entry=0.3, exit=0.3)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"entry": 0.5, "exit": 0.6},
        {"entry": 0.5, "exit": -0.1},
        {},
        {"threshold": 0.3, "entry": 0.5},
        {"threshold": 0.3, "exit": 0.1},
        {"threshold": 0.3, "entry_short": 0.5},
    ],
    ids=[
        "exit_above_entry",
        "negative_exit",
        "no_level",
        "threshold_and_entry",
        "threshold_and_exit",
        "threshold_and_entry_short",
    ],
)
def test_unusable_levels_are_refused(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        _build([0.6, -0.6], **kwargs)


@pytest.mark.parametrize(
    ("strategy", "parameters", "expected"),
    [
        ("ema_crossover", {}, (0.0, 0.0, 0.0)),
        ("momentum", {}, (0.5, 0.5, 0.0)),
        (
            "rsi_reversion",
            {"oversold_threshold": 30, "overbought_threshold": 70},
            (0.4, 0.4, 0.0),
        ),
        (
            "rsi_reversion",
            {"oversold_threshold": 20, "overbought_threshold": 80},
            (0.6, 0.6, 0.0),
        ),
        (
            "rsi_reversion",
            {"oversold_threshold": 25, "overbought_threshold": 70},
            (0.5, 0.4, 0.0),
        ),
        ("rsi_reversion", {"exit_level": 40}, (0.4, 0.4, 0.2)),
        ("donchian_breakout", {}, (0.5, 0.5, 0.0)),
        ("wti_brent_spread", {}, (1.0, 1.0, 0.0)),
        ("carry", {}, (0.0, 0.0, 0.0)),
    ],
)
def test_resolver_levels(
    strategy: str, parameters: dict, expected: tuple[float, float, float]
) -> None:
    assert _levels(strategy, parameters) == pytest.approx(expected)


def test_resolver_says_where_the_levels_came_from() -> None:
    from src.signal.entry_rules import resolve_entry_rule

    assert resolve_entry_rule("momentum", {}).source == "default"
    assert resolve_entry_rule("momentum", {"lookback_period": 9}).source == "default"
    given = resolve_entry_rule("momentum", {"entry_threshold": 0.5})
    assert given.source == "parameters"


def test_resolver_refuses_an_unknown_strategy() -> None:
    from src.signal.entry_rules import resolve_entry_rule

    with pytest.raises(ValueError, match="unknown strategy"):
        resolve_entry_rule("mystery", {})


def test_an_exit_on_the_entry_level_builds_despite_rounding() -> None:
    parameters = {
        "oversold_threshold": 25,
        "overbought_threshold": 70.3,
        "exit_level": 29.7,
    }
    long_level, short_level, exit_level = _levels("rsi_reversion", parameters)

    assert exit_level == short_level
    assert exit_level < long_level


def test_legacy_rule_of_a_stored_threshold() -> None:
    from src.signal.entry_rules import resolve_legacy_entry_rule

    rule = resolve_legacy_entry_rule({"signal_threshold": 20})

    assert rule is not None
    assert (rule.entry_long, rule.entry_short, rule.exit) == (20.0, 20.0, 20.0)
    assert rule.source == "legacy_signal_threshold"


@pytest.mark.parametrize(
    "parameters",
    [{"signal_threshold": 0}, {}, {"signal_threshold": "abc"}],
    ids=["zero", "absent", "text"],
)
def test_no_legacy_rule_without_a_usable_threshold(parameters: dict) -> None:
    from src.signal.entry_rules import resolve_legacy_entry_rule

    assert resolve_legacy_entry_rule(parameters) is None


def test_donchian_opens_only_beyond_the_channel() -> None:
    from src.research.feature_frame import FeatureFrame
    from src.signal.breakout import DonchianBreakoutSignal
    from src.signal.entry_rules import resolve_entry_rule

    closes = [105.0] * 5 + [106.0, 111.0, 106.0, 104.0]
    index = pd.date_range("2024-01-01", periods=len(closes), freq="B", tz="UTC")
    ohlcv = pd.DataFrame(
        {
            "open": closes,
            "high": 110.0,
            "low": 100.0,
            "close": closes,
            "volume": 1000,
        },
        index=index,
    )
    raw = DonchianBreakoutSignal(channel_period=5).generate(
        FeatureFrame(ohlcv, feature_specs=[], asset="gold")
    )
    rule = resolve_entry_rule("donchian_breakout", {})
    positions = PositionSignalConstructor().build(
        raw, entry=rule.entry_long, exit=rule.exit, entry_short=rule.entry_short
    )

    assert raw.iloc[5:].tolist() == pytest.approx([0.1, 0.6, 0.1, -0.1])
    assert positions.iloc[5:].tolist() == [0, 1, 1, 0]


def test_portfolio_runner_applies_the_resolved_levels(
    config, gold_ohlcv: pd.DataFrame, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backtesting.multi_asset import MultiAssetRunner

    seen: list[dict] = []
    original = PositionSignalConstructor.build

    def record(self, raw_signal, *args, **kwargs):
        seen.append(dict(kwargs))
        return original(self, raw_signal, *args, **kwargs)

    monkeypatch.setattr(PositionSignalConstructor, "build", record)
    runner = MultiAssetRunner(config)
    runner._loader = SimpleNamespace(load=lambda asset: gold_ohlcv)

    runner.run(
        assets=["gold"],
        strategy_name="momentum",
        parameters={
            "lookback_period": 20,
            "z_score_window": 63,
            "entry_threshold": 1.5,
            "exit_threshold": 0.25,
        },
    )

    assert seen == [{"entry": 1.5, "exit": 0.25, "entry_short": 1.5}]


def test_rsi_levels_change_the_positions() -> None:
    from src.core.config import Config
    from src.validation.trials import _position_hash, backtest_returns

    rng = np.random.default_rng(5)
    close = 100.0 + rng.normal(0.0, 0.8, size=600).cumsum()
    ohlcv = pd.DataFrame(
        {
            "open": np.r_[close[0], close[:-1]],
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 1000.0,
        },
        index=pd.bdate_range("2019-01-02", periods=600, tz="UTC"),
    )
    config = Config.load("config/")
    held = {}
    for low, high in ((30.0, 70.0), (20.0, 80.0)):
        params = {
            "period": 14,
            "oversold_threshold": low,
            "overbought_threshold": high,
        }
        _, held[low] = backtest_returns("gold", "rsi_reversion", params, ohlcv, config)

    assert _position_hash(held[30.0]) != _position_hash(held[20.0])
    entries = {key: int((series.diff() != 0).sum()) for key, series in held.items()}
    assert entries[30.0] != entries[20.0]


def test_validation_path_uses_the_resolver_for_new_configurations() -> None:
    from src.validation.trials import _positions_for

    raw = pd.Series([0.3, 0.6, 0.3, 0.1, -0.1], dtype="float64")

    assert _positions_for("momentum", {}, raw).tolist() == [0, 1, 1, 1, 0]
    assert _positions_for("momentum", {}, raw, 0.0).tolist() == [1, 1, 1, 1, -1]
    legacy = _positions_for("momentum", {"signal_threshold": 0.2}, raw)
    assert legacy.tolist() == [1, 1, 1, 0, 0]
