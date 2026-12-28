"""EIA petroleum inventory data loader.

Loads the weekly U.S. commercial crude oil stocks that
scripts/acquire_eia_data.py downloads from the EIA API v2 and processes.

EIA series (Weekly Petroleum Status Report, thousand barrels):
    WCESTUS1  U.S. ending stocks of crude oil excluding the Strategic Petroleum
              Reserve (commercial stocks). It is the series of the WTI asset.

Brent proxy: there is no weekly EIA series for North Sea stocks. The Brent asset
uses the same series WCESTUS1 as a stated proxy. The reason is the link between
the two crude benchmarks through U.S. exports (free since December 2015) and the
arbitrage between WTI and Brent: a build or a draw of U.S. commercial stocks
moves both prices in the same direction. It is an approximation and not a
measure of North Sea supply; the processed Brent file carries proxy = True.

Data source: EIA API v2 (https://api.eia.gov/v2/)
Storage: data/processed/eia/{asset}.parquet, indexed by the period (the Friday
that ends the week of the data). The columns release_date and effective_date
give the day the EIA published the report and the first day on which it may
drive a position; signals align on effective_date.

EIA data is only meaningful for WTI and Brent crude oil.
EIAInventorySignal returns flat zero for all other assets.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from src.core.config import Config

logger = logging.getLogger(__name__)

# None is the eia folder below the configured processed data.
_EIA_DIR: Path | None = None


def _eia_dir() -> Path:
    """Return the folder of the processed files."""
    if _EIA_DIR is not None:
        return _EIA_DIR
    return Path(Config.load().paths["processed_data"]) / "eia"


# The one EIA series that both crude assets read.
EIA_STOCKS_SERIES = "WCESTUS1"

# EIA series IDs per platform asset
EIA_SERIES_MAP: dict[str, str] = {
    "wti": EIA_STOCKS_SERIES,  # U.S. commercial crude stocks excluding the SPR
    "brent": EIA_STOCKS_SERIES,  # the same series as a stated proxy for Brent
}

# Assets whose series is a stated proxy and not a direct measure.
EIA_PROXY_ASSETS: frozenset[str] = frozenset({"brent"})

# Public constant - used by signal generator and API router.
# Derived from EIA_SERIES_MAP so there is a single source of truth.
EIA_SUPPORTED_ASSETS: frozenset[str] = frozenset(EIA_SERIES_MAP.keys())


class EIADataLoader:
    """Loads EIA petroleum inventory data from processed Parquet files.

    Usage:
        loader = EIADataLoader()
        df = loader.load("wti")
    """

    def load(self, asset: str) -> pd.DataFrame:
        """Load EIA data for an asset from the processed Parquet.

        Args:
            asset: Platform asset identifier. Only 'wti' and 'brent' have data.

        Returns:
            DataFrame with DatetimeIndex (UTC, weekly, the period) and columns:
              inventory, inventory_change, seasonal_baseline, surprise,
              surprise_zscore, series_id, proxy, period, release_date,
              effective_date, release_verified, release_basis
            Files built before the publication-date build lack the columns from
            seasonal_baseline on. Empty DataFrame if no EIA data for the asset.
        """
        parquet_path = _eia_dir() / f"{asset}.parquet"
        if not parquet_path.exists():
            if asset in EIA_SERIES_MAP:
                logger.warning(
                    "EIADataLoader: no EIA data for '%s'. "
                    "Run scripts/acquire_eia_data.py to download.",
                    asset,
                )
            return pd.DataFrame()

        df = pd.read_parquet(parquet_path)
        logger.info("EIADataLoader: loaded %d EIA records for '%s'", len(df), asset)
        return df

    def available_assets(self) -> list[str]:
        """Return list of assets with EIA Parquet files on disk."""
        folder = _eia_dir()
        if not folder.exists():
            return []
        return [f.stem for f in folder.glob("*.parquet")]
