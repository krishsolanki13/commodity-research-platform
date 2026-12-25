"""CFTC COT (Commitments of Traders) data loader.

Reads the weekly CFTC COT disaggregated futures data that
scripts/acquire_cot_data.py downloads, parses and stores.
Net speculative position = Managed Money longs - Managed Money shorts.

Data source: https://www.cftc.gov (public, free, no API key)
Storage: data/processed/cot/{asset}.parquet

Each row is indexed by the report date (the Tuesday the data describes, or the
Monday before when that Tuesday is a federal holiday). The columns
release_date and effective_date give the day the CFTC published the report and
the first business day on which it may drive a position; signals align on
effective_date. The net speculative position is the primary sentiment
indicator for commodity mean-reversion signals.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from src.core.config import Config

logger = logging.getLogger(__name__)

# CFTC contract market code per platform asset identifier. The code is stable
# across the years; the market name is not (the 2010 to 2014 files carry a
# trailing space and other names), so the acquisition script selects by code.
COT_CONTRACT_CODES: dict[str, str] = {
    "gold": "088691",
    "silver": "084691",
    "copper": "085692",
    "wti": "067651",
    "natural_gas": "023651",
    "brent": "06765T",
}

# CFTC market names per platform asset identifier, as of the 2022 and later
# files. Metadata only: the acquisition script does not select rows by name.
COT_MARKET_MAP: dict[str, str] = {
    "gold": "GOLD - COMMODITY EXCHANGE INC.",
    "silver": "SILVER - COMMODITY EXCHANGE INC.",
    "copper": "COPPER- #1 - COMMODITY EXCHANGE INC.",
    "wti": "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
    "natural_gas": "NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE",
    "brent": "BRENT LAST DAY - NEW YORK MERCANTILE EXCHANGE",
}

# None is the cot folder below the configured processed data.
_COT_DIR: Path | None = None


def _cot_dir() -> Path:
    """Return the folder of the processed files."""
    if _COT_DIR is not None:
        return _COT_DIR
    return Path(Config.load().paths["processed_data"]) / "cot"


class COTDataLoader:
    """Loads and provides access to CFTC COT data for platform assets.

    Usage:
        loader = COTDataLoader()
        df = loader.load("gold")  # returns weekly COT DataFrame
    """

    def load(self, asset: str) -> pd.DataFrame:
        """Load COT data for an asset from the processed Parquet.

        Args:
            asset: Platform asset identifier (e.g. 'gold').

        Returns:
            DataFrame with DatetimeIndex (UTC, weekly, the report date) and
            columns: net_speculative, long_specs, short_specs, percentile_rank,
            and from the publication-date build report_date, release_date,
            effective_date, release_verified, release_basis, contract_code and
            market_name. Empty DataFrame if no COT data for the asset.
        """
        parquet_path = _cot_dir() / f"{asset}.parquet"
        if not parquet_path.exists():
            logger.warning(
                "COTDataLoader: no COT data for '%s' at %s. "
                "Run scripts/acquire_cot_data.py to build it.",
                asset,
                parquet_path,
            )
            return pd.DataFrame()

        df = pd.read_parquet(parquet_path)
        logger.info("COTDataLoader: loaded %d COT records for '%s'", len(df), asset)
        return df

    def available_assets(self) -> list[str]:
        """Return list of assets that have COT Parquet files on disk."""
        folder = _cot_dir()
        if not folder.exists():
            return []
        return [f.stem for f in folder.glob("*.parquet")]
