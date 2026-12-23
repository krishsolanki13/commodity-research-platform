"""Entry and exit levels of each strategy, resolved from its parameters.

Levels are in the units of the strategy's raw score. The constructor in
position.py applies them.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

SOURCE_DEFAULT = "default"
SOURCE_PARAMETERS = "parameters"
SOURCE_LEGACY = "legacy_signal_threshold"

# Names that stored configurations may carry and that new requests may not.
LEGACY_PARAMETER_NAMES: dict[str, frozenset[str]] = {
    "ema_crossover": frozenset({"signal_threshold"}),
    "momentum": frozenset({"signal_threshold"}),
}

_ZERO_LEVEL_STRATEGIES = frozenset(
    {"ema_crossover", "carry", "cot_positioning", "eia_inventory"}
)
_DONCHIAN_ENTRY = 0.5
_ROUNDING_TOLERANCE = 1e-12


@dataclass(frozen=True)
class EntryRule:
    """Entry and exit levels of one configuration."""

    entry_long: float
    entry_short: float
    exit: float
    source: str


def _source(parameters: Mapping[str, Any], names: tuple[str, ...]) -> str:
    """Say whether any level came from the parameters."""
    if any(name in parameters for name in names):
        return SOURCE_PARAMETERS
    return SOURCE_DEFAULT


def _rsi_rule(parameters: Mapping[str, Any]) -> EntryRule:
    """Levels of the RSI score, which is (50 - RSI) / 50."""
    oversold = float(parameters.get("oversold_threshold", 30.0))
    overbought = float(parameters.get("overbought_threshold", 70.0))
    exit_rsi = float(parameters.get("exit_level", 50.0))
    entry_long = (50.0 - oversold) / 50.0
    entry_short = (overbought - 50.0) / 50.0
    exit_level = (50.0 - exit_rsi) / 50.0
    smaller = min(entry_long, entry_short)
    # An exit placed exactly on an entry can differ from it in the last digit.
    if 0.0 < exit_level - smaller < _ROUNDING_TOLERANCE:
        exit_level = smaller
    names = ("oversold_threshold", "overbought_threshold", "exit_level")
    return EntryRule(entry_long, entry_short, exit_level, _source(parameters, names))


def resolve_entry_rule(strategy_name: str, parameters: Mapping[str, Any]) -> EntryRule:
    """Return the entry rule of a strategy for the given parameters.

    Args:
        strategy_name: Catalog name of the strategy.
        parameters: Strategy parameters. Missing values take their defaults.

    Returns:
        EntryRule with source "default" or "parameters".

    Raises:
        ValueError: If the strategy is unknown.
    """
    if strategy_name in _ZERO_LEVEL_STRATEGIES:
        return EntryRule(0.0, 0.0, 0.0, SOURCE_DEFAULT)
    if strategy_name == "donchian_breakout":
        return EntryRule(_DONCHIAN_ENTRY, _DONCHIAN_ENTRY, 0.0, SOURCE_DEFAULT)
    if strategy_name == "momentum":
        entry = float(parameters.get("entry_threshold", 0.5))
        exit_level = float(parameters.get("exit_threshold", 0.0))
        source = _source(parameters, ("entry_threshold", "exit_threshold"))
        return EntryRule(entry, entry, exit_level, source)
    if strategy_name == "wti_brent_spread":
        entry = float(parameters.get("threshold", 1.0))
        exit_level = float(parameters.get("exit_threshold", 0.0))
        source = _source(parameters, ("threshold", "exit_threshold"))
        return EntryRule(entry, entry, exit_level, source)
    if strategy_name == "rsi_reversion":
        return _rsi_rule(parameters)
    raise ValueError(f"unknown strategy: {strategy_name}")


def resolve_legacy_entry_rule(parameters: Mapping[str, Any]) -> EntryRule | None:
    """Return the rule of a stored signal_threshold, or None without one.

    Only the replay of stored configurations uses this rule. It applies to a
    finite, non-zero number: one level for entry and exit, so no memory.
    """
    value = parameters.get("signal_threshold")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    level = float(value)
    if not math.isfinite(level) or level == 0.0:
        return None
    return EntryRule(level, level, level, SOURCE_LEGACY)
