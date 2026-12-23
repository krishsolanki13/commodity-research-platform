"""EIA petroleum inventory signal - fundamental supply/demand indicator.

Weekly EIA petroleum storage reports provide the primary fundamental
data for crude oil markets. The inventory surprise (actual change vs
the seasonal baseline of the same week in the previous five years)
indicates whether supply is tighter or looser than expected.

Signal generation:
  surprise_zscore < -threshold -> LONG (inventory drawdown = bullish)
  surprise_zscore > +threshold -> SHORT (inventory build = bearish)
  otherwise -> FLAT (a week without a z-score is flat)

Only valid for WTI and Brent crude oil. Returns flat zero signal for
all other assets (gold, silver, copper, natural_gas) with a log message.
No exception is raised for unsupported assets - graceful degradation.

Data source: EIA API v2 (weekly), series WCESTUS1 (U.S. commercial crude stocks
excluding the Strategic Petroleum Reserve; for Brent a stated proxy).
Run scripts/acquire_eia_data.py with the EIA key configured to refresh data.

EIA data is weekly. A row describes a week that ends on a Friday (its period)
but the EIA publishes it on the Wednesday after it (a Thursday in a holiday
week). The signal therefore aligns each weekly value on its effective date, the
release date, and carries it forward to every daily bar on or after that date
until the next report takes effect. A bar before the first effective date is
flat. Nothing is back-filled, so a daily value never depends on a report that
was not yet published.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pandas as pd

from src.data.release_calendar import eia_release_table

if TYPE_CHECKING:
    from src.core.config import Config
    from src.research.feature_frame import FeatureFrame

logger = logging.getLogger(__name__)

# Module-private constant - assets with EIA inventory data.
# Mirrors EIA_SERIES_MAP keys in eia_loader.py. Kept local to avoid
# circular imports and to make this module independently testable.
_EIA_SUPPORTED_ASSETS = frozenset({"wti", "brent"})


def _effective_index(eia_df: pd.DataFrame, period_index: pd.Index) -> pd.DatetimeIndex:
    """Effective dates of the given periods, in the same time zone.

    Uses the effective_date column of the processed file. A file without that
    column (built before the publication-date build) gets its effective dates
    from the release calendar, so the signal never aligns on the period.
    """
    zone = getattr(period_index, "tz", None)
    if "effective_date" in eia_df.columns:
        effective = pd.DatetimeIndex(eia_df.loc[period_index, "effective_date"])
    else:
        logger.warning(
            "EIAInventorySignal: no effective_date column in the EIA data; "
            "dates taken from the release calendar."
        )
        naive_periods = pd.DatetimeIndex(period_index)
        if zone is not None:
            naive_periods = naive_periods.tz_localize(None)
        table = eia_release_table(naive_periods).set_index("period")
        effective = pd.DatetimeIndex(table.loc[naive_periods, "effective_date"])
        if zone is not None:
            effective = effective.tz_localize(zone)
    return effective


class EIAInventorySignal:
    """EIA petroleum inventory surprise signal.

    Long when inventory draws more than expected (bullish crude).
    Short when inventory builds more than expected (bearish crude).
    Flat for all non-crude assets - no exception raised.

    Args:
        config: Platform Config.
        threshold: Z-score threshold for signal entry (default 1.0).
            Entry when |surprise_zscore| > threshold.

    Catalog parameters:
        threshold: 1.0
    """

    def __init__(
        self,
        config: Config,
        threshold: float = 1.0,
    ) -> None:
        self._config = config
        self._threshold = threshold
        self.run_facts: dict[str, Any] = {}

    @property
    def name(self) -> str:
        """Strategy identifier. DEV-EM7-1: @property required."""
        return "eia_inventory"

    def generate(self, feature_frame: FeatureFrame) -> pd.Series:
        """Generate EIA inventory signal for the given asset.

        Args:
            feature_frame: FeatureFrame from FeaturePipeline([]).
                Uses feature_frame.asset and feature_frame.data.index.

        Returns:
            pd.Series of {+1.0, 0.0, -1.0} indexed by trading-day DatetimeIndex.
            series.name = self.name (DEV-EM7-2).
            Returns flat zero signal if:
              - Asset is not WTI or Brent (immediately, with log info)
              - EIA data unavailable (with log warning)
              - Insufficient history (< 10 weeks with a z-score)
        """
        from src.data.eia_loader import EIADataLoader  # noqa: PLC0415

        # DEV-EM7-3: feature_frame.asset and feature_frame.data.index
        asset = feature_frame.asset
        dates_index = feature_frame.data.index

        flat = pd.Series(0.0, index=dates_index, name=self.name)

        self.run_facts = {
            "data_available": False,
            "degradation_reason": "eia_not_available",
            "inputs": {"eia_frame": None},
        }

        if asset not in _EIA_SUPPORTED_ASSETS:
            logger.info(
                "EIAInventorySignal: '%s' is not a crude oil asset - "
                "returning flat signal. Supported: %s",
                asset,
                sorted(_EIA_SUPPORTED_ASSETS),
            )
            return flat

        loader = EIADataLoader()
        eia_df = loader.load(asset)

        if eia_df.empty:
            logger.warning(
                "EIAInventorySignal: no EIA data for '%s' - returning flat signal. "
                "Run scripts/acquire_eia_data.py to download.",
                asset,
            )
            return flat

        read_columns = [
            name
            for name in ("surprise_zscore", "effective_date")
            if name in eia_df.columns
        ]
        # Unless the rows of the run can be picked out below, all rows count.
        self.run_facts["inputs"] = {"eia_frame": eia_df[read_columns]}

        if "surprise_zscore" not in eia_df.columns:
            logger.warning(
                "EIAInventorySignal: 'surprise_zscore' column missing "
                "for '%s' - returning flat signal.",
                asset,
            )
            return flat

        zscore = eia_df["surprise_zscore"]

        if int(zscore.notna().sum()) < 10:
            logger.warning(
                "EIAInventorySignal: insufficient EIA data for '%s' "
                "(%d weeks with a z-score) - returning flat signal.",
                asset,
                int(zscore.notna().sum()),
            )
            return flat

        # Generate weekly signal from z-score. A week without a z-score is flat:
        # it must not keep the signal of the week before it alive.
        weekly_signal = pd.Series(0.0, index=zscore.index, name=self.name)
        # Negative surprise = drawdown = less supply than expected = bullish = LONG
        weekly_signal[zscore < -self._threshold] = 1.0
        # Positive surprise = build = more supply than expected = bearish = SHORT
        weekly_signal[zscore > self._threshold] = -1.0

        # Re-index the weekly values from the period to the effective date (the
        # day the EIA published the report), then forward-fill to the daily
        # trading calendar: an as-of join, never a back-fill.
        weekly_signal.index = _effective_index(eia_df, zscore.index)

        # The run reads the reports in effect by its last bar.
        in_window = weekly_signal.index <= dates_index.max()
        self.run_facts["inputs"] = {
            "eia_frame": eia_df.loc[zscore.index[in_window], read_columns]
        }
        if in_window.any():
            self.run_facts["data_available"] = True
            self.run_facts["degradation_reason"] = None
        weekly_signal = weekly_signal.sort_index()
        weekly_signal = weekly_signal[~weekly_signal.index.duplicated(keep="last")]
        daily_signal = (
            weekly_signal.reindex(dates_index.union(weekly_signal.index))
            .ffill()
            .reindex(dates_index)
            .fillna(0.0)
        )
        daily_signal.name = self.name  # DEV-EM7-2

        n_long = int((daily_signal > 0).sum())
        n_short = int((daily_signal < 0).sum())
        n_flat = int((daily_signal == 0).sum())
        logger.info(
            "EIAInventorySignal: %s - long=%d, short=%d, flat=%d bars",
            asset,
            n_long,
            n_short,
            n_flat,
        )

        return daily_signal
