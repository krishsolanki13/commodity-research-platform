"""Missing strategy parameters, filled from the configured defaults.

A stored or requested parameter map may leave a name out. Every path that
computes something fills it from the strategy's block in strategies.yaml. The
filled map is for computing only: what is stored is the map that was given.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from src.signal.entry_rules import EntryRule, resolve_entry_rule


def complete_params(
    strategy_name: str, parameters: Mapping[str, Any], strategies: Any
) -> dict[str, Any]:
    """Return the parameters with every missing name taken from the defaults.

    Args:
        strategy_name: Catalog name of the strategy.
        parameters: The given parameters. They win over the defaults.
        strategies: The parsed strategies.yaml (Config.strategies).
    """
    block = strategies.get(strategy_name) if isinstance(strategies, Mapping) else None
    defaults = block if isinstance(block, Mapping) else {}
    return {**defaults, **parameters}


def entry_rule_for(
    strategy_name: str, parameters: Mapping[str, Any], strategies: Any
) -> EntryRule:
    """Return the entry rule of the completed parameters.

    The source field still says whether the given parameters set a level.

    Raises:
        ValueError: If the strategy is unknown.
    """
    given = resolve_entry_rule(strategy_name, parameters)
    completed = complete_params(strategy_name, parameters, strategies)
    return replace(resolve_entry_rule(strategy_name, completed), source=given.source)
