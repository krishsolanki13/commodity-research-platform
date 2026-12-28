"""Pipeline construction utilities for signal research and backtesting.

Extracted from MultiAssetRunner._build_pipeline_components() (TD-M14-A).
Every path that turns a strategy name and parameters into a signal generator uses
build_pipeline_components(): single runs, portfolios, sweeps, validation, the
signal endpoints and the replay.
"""

from __future__ import annotations

from typing import Any

from src.core.config import Config
from src.research.momentum import Momentum
from src.research.moving_averages import EMA
from src.research.oscillators import RSI
from src.signal.breakout import DonchianBreakoutSignal
from src.signal.parameters import complete_params
from src.signal.reversion import RSIReversionSignal
from src.signal.trend import EMACrossoverSignal, MomentumSignal


def build_pipeline_components(
    strategy_name: str,
    parameters: dict[str, Any],
    config: Config,
) -> tuple[list, Any]:
    """Return (indicators, signal_generator) for the given strategy and params.

    Args:
        strategy_name: Catalog name of the strategy.
        parameters: Parameter dict matching the strategy's schema. A missing
            name takes its value from the strategy's block in strategies.yaml;
            the dict itself is not changed.
        config: Platform Config.

    Returns:
        (indicators: list[Indicator], signal_gen: SignalGenerator)

    Raises:
        ValueError: If strategy_name is not recognized.
    """
    parameters = complete_params(
        strategy_name, parameters, getattr(config, "strategies", None)
    )

    if strategy_name == "ema_crossover":
        fast = int(parameters["fast_period"])
        slow = int(parameters["slow_period"])
        return (
            [EMA(period=fast), EMA(period=slow)],
            EMACrossoverSignal(fast_period=fast, slow_period=slow),
        )

    if strategy_name == "momentum":
        lookback = int(parameters["lookback_period"])
        z_window = int(parameters.get("z_score_window", 63))
        return (
            [Momentum(lookback=lookback)],
            MomentumSignal(lookback=lookback, z_score_window=z_window),
        )

    if strategy_name == "rsi_reversion":
        period = int(parameters["period"])
        return (
            [RSI(period=period)],
            RSIReversionSignal(period=period),
        )

    if strategy_name == "donchian_breakout":
        channel = int(parameters["channel_period"])
        return (
            [],
            DonchianBreakoutSignal(channel_period=channel),
        )

    if strategy_name == "carry":
        from src.signal.carry import CarrySignal  # noqa: PLC0415

        indicators: list = []
        signal_gen = CarrySignal(
            config=config,
            threshold=parameters.get("threshold", 0.0),
            n_contracts=int(parameters.get("n_contracts", 4)),
        )
        return indicators, signal_gen

    if strategy_name == "wti_brent_spread":
        from src.signal.spread import WTIBrentSpreadSignal  # noqa: PLC0415

        return [], WTIBrentSpreadSignal(
            config=config,
            lookback=int(parameters.get("lookback", 63)),
            threshold=float(parameters.get("threshold", 1.0)),
            gate=str(parameters.get("gate", "expanding")),
            gate_alpha=float(parameters.get("gate_alpha", 0.05)),
            gate_min_obs=int(parameters.get("gate_min_obs", 252)),
        )

    if strategy_name == "cot_positioning":
        from src.signal.cot import COTPositioningSignal  # noqa: PLC0415

        return [], COTPositioningSignal(
            config=config,
            upper_pct=float(parameters.get("upper_pct", 80.0)),
            lower_pct=float(parameters.get("lower_pct", 20.0)),
        )

    if strategy_name == "eia_inventory":
        from src.signal.eia import EIAInventorySignal  # noqa: PLC0415

        return [], EIAInventorySignal(
            config=config,
            threshold=float(parameters.get("threshold", 1.0)),
        )

    raise ValueError(
        f"MultiAssetRunner: unknown strategy '{strategy_name}'. "
        "Valid: ema_crossover, momentum, rsi_reversion, donchian_breakout, carry"
    )
