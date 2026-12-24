"""Live curve-coverage dates for curve-dependent strategies (Carry).

Computes the dates on which an asset has a valid carry chain,
cached in memory until invalidate_curve_coverage_cache() is called
(e.g. after a contract-data acquisition run).
"""

from __future__ import annotations

import datetime
import logging

from fastapi import HTTPException

logger = logging.getLogger(__name__)

# asset -> (dates with a valid chain, number of dates looked at)
_coverage_cache: dict[str, tuple[list[datetime.date], int]] = {}


def invalidate_curve_coverage_cache(asset: str | None = None) -> None:
    """Drop cached coverage dates. Pass asset to invalidate one name."""
    if asset is None:
        _coverage_cache.clear()
        return
    _coverage_cache.pop(asset, None)


def get_valid_chain_dates(asset: str) -> tuple[list[datetime.date], int]:
    """Return the cached valid-chain dates, computing them on first miss."""
    if asset not in _coverage_cache:
        _coverage_cache[asset] = compute_valid_chain_dates(asset)
    return _coverage_cache[asset]


def compute_valid_chain_dates(asset: str) -> tuple[list[datetime.date], int]:
    """Scan the continuous trading days for the dates with a valid chain.

    Returns the sorted valid dates and the number of days looked at. The result
    grows as contract history accumulates.
    """
    from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
    from src.core.config import Config  # noqa: PLC0415
    from src.data.loader import DataLoader  # noqa: PLC0415

    config = Config.load()
    ohlcv = DataLoader(config).load(asset)
    if ohlcv.empty:
        return [], 0

    dates = [ts.date() for ts in ohlcv.index]
    curves = FuturesCurveBuilder(config).build_historical_curves(
        asset=asset, dates=dates, n_contracts=2
    )
    valid = [curve.observation_date for curve in curves if curve.has_valid_chain]

    logger.info(
        "curve coverage for %s: valid chain on %d of %d days, first %s",
        asset,
        len(valid),
        len(dates),
        valid[0] if valid else None,
    )
    return valid, len(dates)


def get_curve_coverage_start(asset: str, n_contracts: int = 4) -> datetime.date | None:
    """Return the first date with a valid chain, or None.

    Validity rests on the front and second contracts, so the date is the same
    for every n_contracts; the argument stays for the callers that pass it.
    """
    valid, _ = get_valid_chain_dates(asset)
    return valid[0] if valid else None


def raise_if_insufficient_curve_coverage(
    strategy: str,
    asset: str,
    from_date: str | None,
    n_contracts: int = 4,
) -> None:
    """Raise 400 INSUFFICIENT_CURVE_COVERAGE for Carry windows that start too early.

    No-op for non-Carry strategies. Missing from_date is left to the caller
    (full-history requests); only an explicit from_date before coverage errors.
    """
    if strategy != "carry":
        return

    coverage_start = get_curve_coverage_start(asset, n_contracts)
    if coverage_start is None:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INSUFFICIENT_CURVE_COVERAGE",
                "message": f"No usable curve data found for {asset} at any date.",
                "curve_coverage_start": None,
                "first_valid_date": None,
            },
        )

    if not from_date:
        return

    parsed = datetime.date.fromisoformat(from_date)
    if parsed < coverage_start:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "INSUFFICIENT_CURVE_COVERAGE",
                "message": (
                    f"Requested window starts {from_date}, but curve "
                    f"data for {asset} is only available from "
                    f"{coverage_start} onward."
                ),
                "curve_coverage_start": str(coverage_start),
                "first_valid_date": str(coverage_start),
            },
        )
