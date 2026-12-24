"""Validation of strategy parameters in new requests.

The strategy catalog is the reference for names, kinds and ranges. Stored
configurations are never checked here.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from typing import Any

from api.exceptions import ApiError
from api.models import SIGNAL_THRESHOLD_MESSAGE, ParamSpec
from api.routers.signals import STRATEGY_CATALOG
from src.signal.entry_rules import resolve_entry_rule
from src.validation.wfo import build_grid

_ERROR_CODE = "INVALID_PARAMETERS"
_ALLOWED_TEXT: dict[str, tuple[str, ...]] = {"gate": ("expanding", "none")}
_OPEN_MINIMUM = frozenset({"gate_alpha"})
_CATALOG: dict[str, dict[str, ParamSpec]] = {
    strategy.name: {spec.name: spec for spec in strategy.params_schema}
    for strategy in STRATEGY_CATALOG
}


def _reject(name: str, message: str) -> ApiError:
    return ApiError(
        code=_ERROR_CODE,
        message=message,
        status=422,
        field_errors={name: message},
    )


def _check_value(spec: ParamSpec, value: Any) -> None:
    name = spec.name
    if spec.kind == "str":
        allowed = _ALLOWED_TEXT.get(name, ())
        if value not in allowed:
            raise _reject(name, f"{name} must be one of: {', '.join(allowed)}")
        return
    if spec.kind == "bool":
        if not isinstance(value, bool):
            raise _reject(name, f"{name} must be true or false")
        return
    accepted = int if spec.kind == "int" else (int, float)
    if isinstance(value, bool) or not isinstance(value, accepted):
        noun = "a whole number" if spec.kind == "int" else "a number"
        raise _reject(name, f"{name} must be {noun}")
    if isinstance(value, float) and not math.isfinite(value):
        raise _reject(name, f"{name} must be a finite number")
    if spec.min is not None:
        if name in _OPEN_MINIMUM and value <= spec.min:
            raise _reject(name, f"{name} must be above {spec.min:g}")
        if value < spec.min:
            raise _reject(name, f"{name} must be at least {spec.min:g}")
    if spec.max is not None and value > spec.max:
        raise _reject(name, f"{name} must be at most {spec.max:g}")


def _check_levels(strategy: str, params: Mapping[str, Any]) -> None:
    """Check the limits that involve more than one parameter."""
    if strategy == "rsi_reversion":
        oversold = params.get("oversold_threshold", 30.0)
        overbought = params.get("overbought_threshold", 70.0)
        exit_level = params.get("exit_level", 50.0)
        lowest = max(oversold, 100.0 - overbought)
        if exit_level < lowest - 1e-9:
            raise _reject(
                "exit_level",
                f"exit_level must be at least {lowest:g} for these thresholds",
            )
    if strategy in ("momentum", "wti_brent_spread"):
        rule = resolve_entry_rule(strategy, params)
        if rule.exit > rule.entry_long:
            entry_name = "entry_threshold" if strategy == "momentum" else "threshold"
            raise _reject(
                "exit_threshold",
                f"exit_threshold must not exceed {entry_name}",
            )


def validate_strategy_params(strategy: str, params: Mapping[str, Any]) -> None:
    """Raise a 422 ApiError on an unknown name or a value outside its range.

    A strategy that is not in the catalog is left to the caller, which reports
    it in its own way.

    Raises:
        ApiError: With code INVALID_PARAMETERS and status 422.
    """
    if "signal_threshold" in params:
        raise _reject("signal_threshold", SIGNAL_THRESHOLD_MESSAGE)
    specs = _CATALOG.get(strategy)
    if specs is None:
        return
    for name, value in params.items():
        if name not in specs:
            raise _reject(name, f"unknown parameter for {strategy}: {name}")
        _check_value(specs[name], value)
    _check_levels(strategy, params)


def validate_walk_forward_grid(
    strategy: str,
    params: Mapping[str, Any],
    mode: str,
    grid: Sequence[Mapping[str, Any]] | None,
    strategies: Mapping[str, Any],
) -> None:
    """Check the grid of a walk-forward request, point by point.

    Raises:
        ApiError: With code INVALID_PARAMETERS and status 422 for a grid in
            fixed mode, an empty or oversized grid, or an invalid point.
    """
    if mode == "fixed":
        if grid is not None:
            raise _reject("grid", "grid applies only to mode optimise")
        return
    if strategy not in _CATALOG:
        return
    try:
        points = build_grid(strategy, params, strategies, grid)
    except ValueError as exc:
        raise _reject("grid", str(exc)) from exc
    for point in points:
        validate_strategy_params(strategy, point.params)


def validate_param_grid(strategy: str, grid: Mapping[str, Sequence[Any]]) -> None:
    """Apply validate_strategy_params to every combination of a sweep grid.

    Raises:
        ApiError: With code INVALID_PARAMETERS and status 422.
    """
    names = list(grid)
    for combination in itertools.product(*(grid[name] for name in names)):
        validate_strategy_params(strategy, dict(zip(names, combination, strict=True)))
