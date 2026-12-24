"""Commodity carry signal based on futures curve roll yield.

The carry signal is the canonical commodity risk premium: long assets in
backwardation (positive roll yield), short assets in contango (negative
roll yield). This implements the time-series carry strategy:

  signal[t] = +1  if roll_yield[t] > threshold   (backwardation)
  signal[t] = -1  if roll_yield[t] < -threshold  (contango)
  signal[t] =  0  if |roll_yield[t]| <= threshold
  signal[t] = NaN  if date t has no valid carry chain

Roll yield is computed from individual contract data via FuturesCurveBuilder
and TermStructureAnalyzer — the same infrastructure used by the commodity
intelligence layer (Phase 2, M08-M13).

The carry signal uses no OHLCV-derived indicators. FeaturePipeline([]) is
passed in pipeline_builder.py (empty indicators list), and generate() uses
only feature_frame.data.index for dates and feature_frame.asset for the asset.

References:
    Koijen, R., Moskowitz, T., Pedersen, L. & Vrugt, E. (2018).
    Carry. Journal of Financial Economics, 127(2), 197-225.

    Erb, C. & Harvey, C. (2006). The strategic and tactical value of
    commodity futures. Financial Analysts Journal, 62(2), 69-97.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pandas as pd

from src.signal.base import SignalGenerator

if TYPE_CHECKING:
    from src.core.config import Config
    from src.research.feature_frame import FeatureFrame

logger = logging.getLogger(__name__)


class CarrySignal(SignalGenerator):
    """Commodity carry signal from futures curve roll yield.

    Long in backwardation (positive roll yield), short in contango
    (negative roll yield). Roll yield is annualized and computed from
    the slope of the forward curve between the front and second contract.

    Parameters:
        config: Platform Config object for loading contract data.
        threshold: Minimum |roll yield| to generate a signal.
            Default 0.0 = any positive/negative roll yield generates.
            Example: 0.02 = only signal when |roll yield| > 2%/yr.
        n_contracts: Number of contracts to include in the forward curve.
            Default 4. Affects slope and roll yield calculation.
    """

    def __init__(
        self,
        config: Config,
        threshold: float = 0.0,
        n_contracts: int = 4,
    ) -> None:
        self._config = config
        self._threshold = threshold
        self._n_contracts = n_contracts
        self.run_facts: dict[str, Any] | None = None

    @property
    def name(self) -> str:
        """Strategy identifier used in run_id and MLflow logging."""
        return "carry"

    def generate(self, feature_frame: FeatureFrame) -> pd.Series:
        """Generate carry signal from roll yield time series.

        Loads individual contract data for the asset, builds forward curves
        for each trading day in feature_frame.data.index, computes roll yield
        via TermStructureAnalyzer, and returns a signed signal series.

        Args:
            feature_frame: FeatureFrame produced by FeaturePipeline([]).
                Used only for .asset (str) and .data.index (DatetimeIndex).
                No indicator columns are read from feature_frame.

        Returns:
            pd.Series (RawSignal) with values in {+1.0, 0.0, -1.0, NaN}, indexed
            by feature_frame.data.index. series.name == "carry". NaN where the
            date has no valid chain; 0.0 where the roll yield is within the
            threshold. attrs["carry_chain"] and run_facts give n_valid_dates,
            n_dates and first_valid_date.
        """
        from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
        from src.commodity.term_structure import TermStructureAnalyzer  # noqa: PLC0415

        asset = feature_frame.asset
        dates_index = feature_frame.data.index
        dates = [d.date() for d in dates_index]

        logger.info(
            "CarrySignal: computing roll yield for %s over %d bars "
            "(n_contracts=%d, threshold=%.4f)",
            asset,
            len(dates),
            self._n_contracts,
            self._threshold,
        )

        builder = FuturesCurveBuilder(self._config)
        curves = []
        available = builder.available_assets()
        if asset in available:
            curves = builder.build_historical_curves(
                asset=asset,
                dates=dates,
                n_contracts=self._n_contracts,
            )
        else:
            logger.warning(
                "CarrySignal: no contract data for '%s': no carry value on any "
                "date. Assets with contract data: %s",
                asset,
                available,
            )

        valid = [curve for curve in curves if curve.has_valid_chain]
        # continuous_close=None: carry signal does not need basis (ADR-001)
        snapshots = TermStructureAnalyzer().analyze_series(
            curves=valid,
            continuous_closes=None,
        )
        roll_yield_map = {
            snap.observation_date: snap.roll_yield_annualized for snap in snapshots
        }
        roll_yield = pd.Series(
            [roll_yield_map.get(d, float("nan")) for d in dates],
            index=dates_index,
            dtype=float,
        )

        signal = pd.Series(0.0, index=dates_index)
        signal[roll_yield > self._threshold] = 1.0
        signal[roll_yield < -self._threshold] = -1.0
        signal[roll_yield.isna()] = float("nan")
        signal.name = self.name

        valid_dates = sorted(curve.observation_date for curve in valid)
        chain = {
            "n_valid_dates": len(valid_dates),
            "n_dates": len(dates),
            "first_valid_date": valid_dates[0].isoformat() if valid_dates else None,
        }
        self.run_facts = {
            "data_available": bool(valid_dates),
            "degradation_reason": None if valid_dates else "carry_no_valid_chain",
            "carry_chain": chain,
            "inputs": {},
        }
        signal.attrs["carry_chain"] = chain

        logger.info(
            "CarrySignal: %s: valid chain on %d of %d bars; long=%d, short=%d, flat=%d",
            asset,
            len(valid_dates),
            len(dates),
            int((signal > 0).sum()),
            int((signal < 0).sum()),
            int((signal == 0).sum()),
        )

        return signal
