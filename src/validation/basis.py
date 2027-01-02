"""The sizing, costs, capital and period that a validation trades with.

A validation without a basis uses the platform defaults: a fixed notional and the
costs of config.yaml over the whole price history. A validation of a stored run
takes all four from the record of the run, so its figures describe the run that
is on the screen and not the strategy under other assumptions.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd

from src.backtesting.sizing import FixedNotionalSizer, VolatilityScaledSizer
from src.core.config import Config
from src.core.registry import PositionSizer

DEFAULT_CAPITAL_USD = 1_000_000.0


def sizer_from_record(record: Mapping[str, Any]) -> PositionSizer:
    """Build the sizer that a run record describes (PositionSizer.describe()).

    Raises:
        ValueError: If the record names a sizer that is not known.
    """
    values = dict(record)
    kind = values.pop("sizer", None)
    if kind == "fixed_notional":
        return FixedNotionalSizer(**values)
    if kind == "volatility_scaled":
        return VolatilityScaledSizer(**values)
    raise ValueError(f"unknown sizer: {kind}")


class _WholeHistorySizer(PositionSizer):
    """Sizes every window with the estimates made on the whole price series.

    The engine prepares a sizer with the prices of the window it is given. The
    first 21 bars of a later window would then have no volatility estimate and no
    position, although the run held one. The estimates use earlier bars only, so
    those of the whole series are still free of look-ahead.
    """

    def __init__(self, sizer: PositionSizer, ohlcv: pd.DataFrame) -> None:
        self._sizer = sizer
        sizer.configure(ohlcv)

    def configure(self, ohlcv: pd.DataFrame) -> None:
        """Keep the estimates of the whole series."""

    def compute_size(
        self, signal: float, asset: str, equity: float, bar_date: object = None
    ) -> float:
        """Return the size of the wrapped sizer."""
        return self._sizer.compute_size(signal, asset, equity, bar_date)


@dataclass(frozen=True)
class ExecutionBasis:
    """What a validation trades with. None stands for the platform default.

    source is "defaults", "request" or "run". sizing_recorded is False for a run
    that was stored before runs recorded their sizing: the default is used then.
    """

    sizer: PositionSizer | None = None
    commission_usd: float | None = None
    slippage_ticks: int | None = None
    initial_capital_usd: float | None = None
    start: date | None = None
    end: date | None = None
    source: str = "defaults"
    run_id: str | None = None
    sizing_recorded: bool = True

    def config(self, config: Config) -> Config:
        """Return the configuration with the costs of this basis."""
        if self.commission_usd is None and self.slippage_ticks is None:
            return config
        changed = copy.copy(config)
        changed.costs = {**config.costs}
        if self.commission_usd is not None:
            changed.costs["default_commission_usd"] = self.commission_usd
        if self.slippage_ticks is not None:
            changed.costs["default_slippage_ticks"] = self.slippage_ticks
        return changed

    def trading_sizer(self, ohlcv: pd.DataFrame) -> PositionSizer | None:
        """Return the sizer for every window of ohlcv, None for the default."""
        return None if self.sizer is None else _WholeHistorySizer(self.sizer, ohlcv)

    def describe(self, config: Config, ohlcv: pd.DataFrame) -> dict[str, Any]:
        """State the basis in full, defaults included, for the report.

        Args:
            config: The configuration returned by config().
            ohlcv: The prices the validation used.
        """
        sizer = self.sizer or FixedNotionalSizer(config.sizing["fixed_notional_usd"])
        return {
            "source": self.source,
            "run_id": self.run_id,
            "sizing": sizer.describe(),  # type: ignore[attr-defined]
            "sizing_recorded": self.sizing_recorded,
            "commission_per_trade": float(config.costs["default_commission_usd"]),
            "slippage_ticks": int(config.costs["default_slippage_ticks"]),
            "initial_capital_usd": self.capital,
            "first_bar": ohlcv.index[0].date().isoformat(),
            "last_bar": ohlcv.index[-1].date().isoformat(),
        }

    @property
    def capital(self) -> float:
        """Initial capital in USD."""
        given = self.initial_capital_usd
        return DEFAULT_CAPITAL_USD if given is None else float(given)

    def differences(self, config: Config, ohlcv: pd.DataFrame) -> dict[str, Any]:
        """Return the entries of describe() that are not the defaults.

        Empty for a basis that trades as the defaults do, however it was given.
        They tell a walk-forward setup from the same grid under other sizing,
        costs, capital or prices.
        """
        mine = self.describe(self.config(config), ohlcv)
        default = ExecutionBasis().describe(config, ohlcv)
        names = (
            "sizing",
            "commission_per_trade",
            "slippage_ticks",
            "initial_capital_usd",
        )
        changed = {name: mine[name] for name in names if mine[name] != default[name]}
        if self.start is not None or self.end is not None:
            changed["period"] = [mine["first_bar"], mine["last_bar"]]
        return changed


def basis_of_run(run_id: str, record: Mapping[str, Any]) -> ExecutionBasis:
    """Return the basis of a stored run.

    Args:
        run_id: Identifier of the run.
        record: The content of its params.json.
    """

    def day(*names: str) -> date | None:
        value = next((record[name] for name in names if record.get(name)), None)
        return None if value is None else date.fromisoformat(str(value)[:10])

    sizing = record.get("sizing")
    costs = record.get("cost_model_params") or {}
    capital = record.get("initial_capital_usd")
    return ExecutionBasis(
        sizer=sizer_from_record(sizing) if sizing else None,
        commission_usd=costs.get("commission_per_trade"),
        slippage_ticks=costs.get("slippage_ticks"),
        initial_capital_usd=None if capital is None else float(capital),
        start=day("first_bar_used", "data_start"),
        end=day("last_bar_used", "data_end"),
        source="run",
        run_id=run_id,
        sizing_recorded=bool(sizing),
    )
