"""FuturesCurveBuilder: constructs term structure snapshots from contract data.

Takes contract OHLCV DataFrames from ContractDataLoader and assembles FuturesCurve
objects representing the forward price structure at a given observation date.

This module produces the curve — a price snapshot. Analytics (contango,
backwardation, roll yield, basis, regime detection) belong in Module 10
(TermStructureAnalytics, src/commodity/term_structure.py).

Architecture: Layer 5 — Commodity Intelligence.
See ADR-001 for the contract vs. continuous data strategy.
See Architecture Section 5 (Layer 5 Responsibilities).
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from datetime import date
from pathlib import Path

import pandas as pd

from src.core.config import Config
from src.core.types import (
    CHAIN_VALID,
    ContractMetadata,
    CurvePoint,
    FuturesCurve,
)
from src.data.contract_loader import ContractDataLoader
from src.data.expiry_calendar import live_contracts

# D-2: a price is current if its bar is at most this many calendar days old,
# and the front contract delivers at most this many months ahead.
MAX_BAR_AGE_DAYS = 5
MAX_FRONT_MONTHS = 3

Month = tuple[int, int]


class _Contracts:
    """The stored contracts of one asset, each read at most once."""

    def __init__(
        self,
        loader: ContractDataLoader,
        asset: str,
        force_reload: bool = False,
    ) -> None:
        self._loader = loader
        self._asset = asset
        self._force_reload = force_reload
        self.stored: dict[Month, ContractMetadata] = {
            (m.contract_year, m.contract_month): m for m in loader.list_contracts(asset)
        }
        self._bars: dict[Month, tuple[list[date], pd.DataFrame] | None] = {}

    def _read(self, month: Month) -> tuple[list[date], pd.DataFrame] | None:
        if month not in self._bars:
            meta = self.stored.get(month)
            bars = None
            if meta is not None:
                try:
                    df = self._loader.load_contract(
                        self._asset, meta.ticker, force_reload=self._force_reload
                    ).sort_index()
                    bars = ([stamp.date() for stamp in df.index], df)
                except FileNotFoundError:
                    logging.getLogger(__name__).warning(
                        "FuturesCurveBuilder: %s/%s has metadata but no data",
                        self._asset,
                        meta.ticker,
                    )
            self._bars[month] = bars
        return self._bars[month]

    def point(self, month: Month, day: date) -> CurvePoint | None:
        """The last bar of one delivery month on or before the day, if any."""
        bars = self._read(month)
        if bars is None:
            return None
        dates, df = bars
        position = bisect_right(dates, day) - 1
        if position < 0:
            return None
        row = df.iloc[position]
        volume = (
            float(row["volume"])
            if "volume" in row.index and pd.notna(row["volume"])
            else float("nan")
        )
        # days_to_delivery: approximate using delivery month start date
        delivery_start = date(month[0], month[1], 1)
        return CurvePoint(
            metadata=self.stored[month],
            close=float(row["close"]),
            volume=volume,
            observation_date=day,
            data_date=dates[position],
            days_to_delivery=(delivery_start - day).days,
        )


def _is_current(point: CurvePoint | None, day: date) -> bool:
    return point is not None and (day - point.data_date).days <= MAX_BAR_AGE_DAYS


def _curve_at(
    contracts: _Contracts, asset: str, day: date, n_contracts: int
) -> FuturesCurve:
    """The curve of one date, or an empty curve that says why there is none.

    Front and second are the first two listed months still trading on the day.
    Both are chosen by the calendar; the store never decides which they are.
    """
    live = live_contracts(asset, day, max(n_contracts, 2))

    def empty(reason: str) -> FuturesCurve:
        return FuturesCurve(
            asset=asset, observation_date=day, points=[], chain_state=reason
        )

    front_month, second_month = live[0], live[1]
    if front_month not in contracts.stored:
        return empty("front_not_in_store")
    if second_month not in contracts.stored:
        return empty("second_not_in_store")
    ahead = (front_month[0] * 12 + front_month[1]) - (day.year * 12 + day.month)
    if ahead > MAX_FRONT_MONTHS:
        return empty("front_too_far")
    front = contracts.point(front_month, day)
    if front is None or not _is_current(front, day):
        return empty("front_stale")
    second = contracts.point(second_month, day)
    if second is None or not _is_current(second, day):
        return empty("second_stale")
    if not (front.close > 0 and second.close > 0):
        return empty("non_positive_price")

    points: list[CurvePoint] = []
    for month in live[:n_contracts]:
        point = contracts.point(month, day)
        if point is not None and _is_current(point, day) and point.close > 0:
            points.append(point)
    return FuturesCurve(
        asset=asset, observation_date=day, points=points, chain_state=CHAIN_VALID
    )


class FuturesCurveBuilder:
    """Constructs FuturesCurve snapshots from contract OHLCV data.

    Each call to build() is stateless and independent — no curve state is
    retained between calls. The builder holds a ContractDataLoader for
    data access only.

    Layer 5 analytical separation: this class constructs curves (price facts).
    It does not compute analytics. Contango detection, roll yield, and basis
    are Module 10 responsibilities.

    Usage:
        builder = FuturesCurveBuilder(config)
        curve = builder.build("gold", observation_date=date(2026, 7, 1))
        print(f"Gold forward curve: {curve.n_points} contracts")
        print(f"Front price: {curve.front_price:.2f}")
        print(f"Structure: {'contango' if curve.is_contango else 'backwardation'}")
    """

    def __init__(self, config: Config) -> None:
        """Initialise FuturesCurveBuilder.

        Args:
            config: Config instance from Config.load().
                Reads contracts_raw and contracts_processed paths.
        """
        self._config = config
        self._loader = ContractDataLoader(config)
        self._logger = logging.getLogger(__name__)

    def build(
        self,
        asset: str,
        observation_date: date | None = None,
        n_contracts: int = 6,
        force_reload: bool = False,
    ) -> FuturesCurve:
        """Build a futures term structure snapshot.

        The curve has a valid chain when the front and second contracts chosen
        by the expiry calendar are stored, the front delivers within three
        months, both have a bar at most five days old and both prices are
        positive. Point k is the k-th live listed month; a month that is not
        stored or not current is left out and nothing takes its place.

        Args:
            asset: Platform asset identifier (e.g. 'gold').
            observation_date: Anchor date for the curve snapshot. Defaults to today.
                Pass a historical date to reconstruct the past term structure.
            n_contracts: Number of live months to include.
            force_reload: If True, re-runs the contract pipeline even when
                Parquet files exist.

        Returns:
            FuturesCurve with points sorted by delivery date (nearest first).
            Without a valid chain the points are empty and chain_state says why.

        Raises:
            ValueError: If no contracts are available for this asset.
                Run scripts/acquire_contract_data.py first.
        """
        if observation_date is None:
            observation_date = date.today()

        contracts = _Contracts(self._loader, asset, force_reload)
        if not contracts.stored:
            raise ValueError(
                f"No contract data available for '{asset}'. "
                f"Run: python scripts/acquire_contract_data.py --assets {asset}"
            )
        curve = _curve_at(contracts, asset, observation_date, n_contracts)

        self._logger.info(
            "FuturesCurveBuilder: %s curve at %s: %s, %d/%d points",
            asset,
            observation_date,
            curve.chain_state,
            curve.n_points,
            n_contracts,
        )
        return curve

    def build_historical_curves(
        self,
        asset: str,
        dates: list[date],
        n_contracts: int = 6,
    ) -> list[FuturesCurve]:
        """Build term structure snapshots for a list of observation dates.

        Each date produces an independent FuturesCurve; each stored contract is
        read at most once per call.

        Args:
            asset: Platform asset identifier.
            dates: List of observation dates. May be historical.
                Dates are processed in chronological order.
            n_contracts: Number of live months per snapshot.

        Returns:
            List of FuturesCurve objects, one per date, sorted by
            observation_date ascending. A date without a valid chain gives a
            curve with empty points and its chain_state (not omitted).
        """
        contracts = _Contracts(self._loader, asset)
        return [
            _curve_at(contracts, asset, obs_date, n_contracts)
            for obs_date in sorted(dates)
        ]

    def available_assets(self) -> list[str]:
        """Return assets that have at least one contract Parquet file.

        Uses the contracts_processed directory to determine which assets
        have been fully ingested (not just acquired).

        Returns:
            Sorted list of asset identifiers with processed contract data.
            Empty list if no contract data has been processed.
        """
        processed_dir = Path(self._config.paths["contracts_processed"])
        if not processed_dir.exists():
            return []
        return sorted(
            d.name
            for d in processed_dir.iterdir()
            if d.is_dir() and any(d.glob("*.parquet"))
        )

    def list_contracts(self, asset: str) -> list[ContractMetadata]:
        """Return ContractMetadata for all available contracts for this asset.

        Public delegation to ContractDataLoader.list_contracts(), provided to
        avoid external callers accessing the private _loader attribute.

        Pre-M14 housekeeping: replaces builder._loader.list_contracts(asset)
        in dashboard/pages/6_futures_curve.py.

        Args:
            asset: Platform asset identifier (e.g. 'gold').

        Returns:
            List of ContractMetadata sorted by (contract_year, contract_month).
            Empty list if no contracts are available for this asset.
        """
        return self._loader.list_contracts(asset)
