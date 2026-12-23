"""CFTC COT positioning signal — contrarian commodity sentiment.

Net speculative positioning (Managed Money longs minus shorts) from the
CFTC COT disaggregated report is a widely-used sentiment indicator. The signal is
contrarian: crowded long positions (high percentile rank) suggest a
reversal downward; crowded short positions suggest a reversal upward.

Signal generation:
  percentile_rank > upper_pct (default 80) → SHORT (overcrowded long)
  percentile_rank < lower_pct (default 20) → LONG (overcrowded short)
  otherwise → FLAT

Data source: CFTC COT Disaggregated Futures report (weekly).
Run scripts/acquire_cot_data.py to refresh data.

COT data is weekly. A report describes a Tuesday (its report date) but the
CFTC publishes it on the Friday at 15:30 Eastern (later in a holiday week or
after a lapse in appropriations). The signal therefore aligns each weekly value
on its effective date, the first business day after the release, and carries
it forward to every daily bar on or after that date until the next report
takes effect. A bar before the first effective date is flat. Nothing is
back-filled, so a daily value never depends on a report that was not yet
published.

Brent crude uses the NYMEX Brent Last Day contract (CFTC code 06765T), which
starts on 2011-10-18; before that date the Brent signal is flat.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pandas as pd

from src.data.release_calendar import cot_release_table

if TYPE_CHECKING:
    from src.core.config import Config
    from src.research.feature_frame import FeatureFrame

logger = logging.getLogger(__name__)


def _effective_index(cot_df: pd.DataFrame, report_index: pd.Index) -> pd.DatetimeIndex:
    """Effective dates of the given report dates, in the same time zone.

    Uses the effective_date column of the processed file. A file without that
    column (built before the publication-date build) gets its effective dates
    from the release calendar, so the signal never aligns on the report date.
    """
    zone = getattr(report_index, "tz", None)
    if "effective_date" in cot_df.columns:
        effective = pd.DatetimeIndex(cot_df.loc[report_index, "effective_date"])
    else:
        logger.warning(
            "COTPositioningSignal: no effective_date column in the COT data; "
            "dates taken from the release calendar."
        )
        naive_reports = pd.DatetimeIndex(report_index)
        if zone is not None:
            naive_reports = naive_reports.tz_localize(None)
        table = cot_release_table(naive_reports).set_index("report_date")
        effective = pd.DatetimeIndex(table.loc[naive_reports, "effective_date"])
        if zone is not None:
            effective = effective.tz_localize(zone)
    return effective


class COTPositioningSignal:
    """CFTC COT contrarian positioning signal.

    Generates a long/short/flat signal based on the percentile rank of
    net speculative positioning relative to historical levels.

    The percentile rank is pre-computed by scripts/acquire_cot_data.py
    using a 52-week rolling window. The processed file also carries the
    publication dates; the signal aligns on effective_date.

    Args:
        config: Platform Config (required by SignalGenerator convention).
        upper_pct: Percentile rank above which to go short (default 80).
            Crowd is maximally long → expect reversal downward.
        lower_pct: Percentile rank below which to go long (default 20).
            Crowd is maximally short → expect reversal upward.

    Catalog parameters:
        upper_pct: 80.0
        lower_pct: 20.0
    """

    def __init__(
        self,
        config: Config,
        upper_pct: float = 80.0,
        lower_pct: float = 20.0,
    ) -> None:
        self._config = config
        self._upper_pct = upper_pct
        self._lower_pct = lower_pct
        self.run_facts: dict[str, Any] = {}

    @property
    def name(self) -> str:
        """Strategy identifier. DEV-EM7-1: @property required."""
        return "cot_positioning"

    def generate(self, feature_frame: FeatureFrame) -> pd.Series:
        """Generate COT positioning signal for the given asset.

        Args:
            feature_frame: FeatureFrame from FeaturePipeline([]).
                Uses feature_frame.asset and feature_frame.data.index.

        Returns:
            pd.Series of {+1.0, 0.0, -1.0} indexed by trading-day DatetimeIndex.
            series.name = self.name (DEV-EM7-2).
            Returns flat zero signal if COT data unavailable for the asset
            (missing acquisition or insufficient history).
        """
        from src.data.cot_loader import COTDataLoader  # noqa: PLC0415

        # DEV-EM7-3: feature_frame.asset and feature_frame.data.index
        asset = feature_frame.asset
        dates_index = feature_frame.data.index

        flat = pd.Series(0.0, index=dates_index, name=self.name)

        self.run_facts = {
            "data_available": False,
            "degradation_reason": "cot_not_available",
            "inputs": {"cot_frame": None},
        }
        loader = COTDataLoader()
        cot_df = loader.load(asset)

        if cot_df.empty:
            logger.warning(
                "COTPositioningSignal: no COT data for '%s' — returning flat signal. "
                "Run scripts/acquire_cot_data.py to download.",
                asset,
            )
            return flat

        read_columns = [
            name
            for name in ("percentile_rank", "effective_date")
            if name in cot_df.columns
        ]
        # Unless the rows of the run can be picked out below, all rows count.
        self.run_facts["inputs"] = {"cot_frame": cot_df[read_columns]}

        if "percentile_rank" not in cot_df.columns:
            logger.warning(
                "COTPositioningSignal: 'percentile_rank' column missing "
                "in COT data for '%s' — returning flat signal.",
                asset,
            )
            return flat

        pct_rank = cot_df["percentile_rank"].dropna()

        if len(pct_rank) < 10:
            logger.warning(
                "COTPositioningSignal: insufficient COT data for '%s' "
                "(%d records) — returning flat signal.",
                asset,
                len(pct_rank),
            )
            return flat

        # Generate weekly signal from percentile rank
        weekly_signal = pd.Series(0.0, index=pct_rank.index, name=self.name)
        weekly_signal[pct_rank > self._upper_pct] = -1.0  # overcrowded long → short
        weekly_signal[pct_rank < self._lower_pct] = 1.0  # overcrowded short → long

        # Re-index the weekly values from the report date to the effective date
        # (the first business day after the CFTC release), then forward-fill to
        # the daily trading calendar: an as-of join, never a back-fill.
        # DEV-EM7-4 pattern: reindex to union, ffill, reindex to target dates.
        weekly_signal.index = _effective_index(cot_df, pct_rank.index)

        # The run reads the reports in effect by its last bar.
        in_window = weekly_signal.index <= dates_index.max()
        self.run_facts["inputs"] = {
            "cot_frame": cot_df.loc[pct_rank.index[in_window], read_columns]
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
            "COTPositioningSignal: %s — long=%d, short=%d, flat=%d bars",
            asset,
            n_long,
            n_short,
            n_flat,
        )

        return daily_signal
