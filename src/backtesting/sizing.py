"""FixedNotionalSizer: Phase 1 position sizing per ADR-005.

Each signal receives a fixed USD notional exposure regardless of asset
volatility. Phase 2 will add VolatilityScaledSizer implementing the
same PositionSizer interface. See ADR-005.
"""

from __future__ import annotations

import logging
import math

import numpy as np
import pandas as pd

from src.core.registry import PositionSizer
from src.core.returns import price_return


class FixedNotionalSizer(PositionSizer):
    """Phase 1 position sizing: fixed USD notional per signal.

    Position size does not vary with signal strength, asset, or current
    equity. This is a documented Phase 1 simplification — results
    represent relative signal performance, not realistic risk-adjusted
    dollar PnL. See ADR-005.
    """

    def __init__(self, notional_usd: float) -> None:
        """Initialise FixedNotionalSizer.

        Args:
            notional_usd: Fixed USD notional exposure per signal.
                Default 100000.0 per config.yaml sizing.fixed_notional_usd.
        """
        self._notional_usd = notional_usd
        self._logger = logging.getLogger(__name__)

    def compute_size(
        self,
        signal: float,
        asset: str,
        equity: float,
        bar_date: object = None,
    ) -> float:
        """Return the fixed notional size, ignoring signal/asset/equity.

        Args:
            signal: Unused in Phase 1. Accepted for interface compliance
                with Phase 2 VolatilityScaledSizer.
            asset: Unused in Phase 1. Accepted for interface compliance.
            equity: Unused in Phase 1. Accepted for interface compliance.

        Returns:
            Signed USD notional size (notional_usd * signal). See ADR-005.
        """
        return self._notional_usd * signal

    def describe(self) -> dict[str, object]:
        """Return the parameters that define this sizer, as plain values."""
        return {"sizer": "fixed_notional", "notional_usd": float(self._notional_usd)}


class VolatilityScaledSizer(PositionSizer):
    """Sizes positions to target a fixed annualized volatility contribution.

    Addresses the limitation of FixedNotionalSizer (ADR-005): fixed notional
    does not equalize risk across assets with different volatility profiles.
    Natural Gas (~60%/yr vol) with $100K notional has 4x the risk of Gold
    (~15%/yr vol) with the same notional.

    VolatilityScaledSizer targets the same annualized volatility contribution
    from each asset, regardless of its price level or current volatility regime.

    Formula, with returns taken as price changes over the absolute previous price
    (see src.core.returns.price_return), so that a non-positive price does not
    flip the sign of a return:
        realized_vol[t] = std(returns[t-lookback : t-1]) * sqrt(252)
        effective_vol[t] = max(realized_vol[t], vol_floor)
        target_notional = (target_annual_vol * current_equity) / effective_vol[t]
        position_size = target_notional * |signal|

    The estimate used at bar t is shifted by one bar: it ends with the return of
    bar t-1, so a position entered at the open of bar t does not see the close of
    bar t. Nothing is filled backwards: bars without enough history have no
    estimate and are sized at zero. An estimate needs 20 returns and is used one
    bar later, so the first 21 bars of a price series have size zero, and a trade
    entered on one of them holds no position.

    configure() must be called with the OHLCV DataFrame before size() is called.
    VectorizedBacktester.run() handles this automatically before the simulation
    loop.

    size() returns 0.0 if configure() has not been called, if realized vol is NaN
    (insufficient data for the lookback window), if realized vol is zero, or if
    equity is zero or negative: an account without equity takes no position.

    See ADR-005 for the sizing architecture decision.
    See Architecture Section 12 (PositionSizer Interface).
    """

    def __init__(
        self,
        target_annual_vol: float = 0.01,
        lookback_days: int = 63,
        vol_floor: float = 0.05,
        min_notional: float = 0.0,
        max_notional: float | None = None,
    ) -> None:
        """Initialise VolatilityScaledSizer.

        Args:
            target_annual_vol: Target annualized volatility contribution per
                asset as a fraction of account equity. Default 0.01 (1%/yr).
                e.g. 0.01 with $1M equity targets $10,000/yr volatility per asset.
                Use the same value across all assets to achieve equal risk weighting.
            lookback_days: Rolling window in trading days for realized volatility
                estimate. Default 63 (~3 months). Shorter windows are more
                responsive to volatility regime changes but noisier.
            vol_floor: Smallest annualized volatility the sizer divides by. Default
                0.05 (5%/yr). A calm lookback window cannot produce a position
                larger than target_annual_vol * equity / vol_floor, so the
                leverage of a quiet regime is bounded.
            min_notional: Minimum position size in USD. Default 0.0 (no floor).
                Applied after volatility scaling.
            max_notional: Maximum position size in USD. Default None (no ceiling).
                Applied after volatility scaling. Useful to prevent single-asset
                concentration in low-volatility regimes.
        """
        self._target_annual_vol = target_annual_vol
        self._lookback_days = lookback_days
        self._vol_floor = vol_floor
        self._min_notional = min_notional
        self._max_notional = max_notional
        self._realized_vol: float = float("nan")  # populated by configure()
        self._vol_series: pd.Series | None = None
        self._logger = logging.getLogger(__name__)

    def configure(self, ohlcv: pd.DataFrame) -> None:
        """Pre-compute realized volatility from OHLCV data.

        Called by VectorizedBacktester.run() before the simulation loop.
        Must be called before size() — size() returns 0.0 if not configured.

        Overwrites any previously computed realized_vol. Safe to call multiple
        times (e.g. on force_reload scenarios), though not expected in normal use.

        Args:
            ohlcv: NormalizedOHLCV DataFrame from DataLoader.load().
                Uses the 'close' column to compute daily close-to-close returns.
        """
        returns = price_return(ohlcv["close"])

        # Rolling volatility, shifted by one bar: the estimate at bar t ends with
        # the return of bar t-1. Leading bars stay NaN and are sized at zero.
        sigma = (
            returns.rolling(window=self._lookback_days, min_periods=20)
            .std()
            .mul(np.sqrt(252))
            .shift(1)
        )
        self._vol_series = sigma.clip(lower=self._vol_floor)

        # Scalar fallback for callers that pass no date: the latest estimate
        self._realized_vol = float(self._vol_series.iloc[-1])

        self._logger.info(
            "VolatilityScaledSizer: configured — realized_vol=%.4f "
            "(lookback=%d days, floor=%.2f, target_vol=%.4f)",
            self._realized_vol if not math.isnan(self._realized_vol) else -1.0,
            self._lookback_days,
            self._vol_floor,
            self._target_annual_vol,
        )

    def compute_realized_vol(self, ohlcv: pd.DataFrame) -> float:
        """Compute annualized realized volatility from close price series.

        Uses the most recent lookback_days of daily close-to-close price returns
        (see src.core.returns.price_return). This is the latest estimate, not a
        point-in-time estimate for an earlier bar.
        Applies vol_floor: if raw realized vol is below the floor, the floor is
        used instead.

        Args:
            ohlcv: NormalizedOHLCV DataFrame. Must contain 'close' column.

        Returns:
            Annualized realized volatility as decimal fraction (e.g. 0.15 = 15%/yr).
            NaN if: 'close' column absent, or fewer than lookback_days + 1 rows.
            Raised to vol_floor if raw annual vol is below it.
        """
        if "close" not in ohlcv.columns:
            self._logger.warning(
                "VolatilityScaledSizer: 'close' column absent in OHLCV. "
                "size() will return 0.0 until configure() succeeds."
            )
            return float("nan")

        daily_returns = price_return(ohlcv["close"]).dropna()

        if len(daily_returns) < self._lookback_days:
            self._logger.warning(
                "VolatilityScaledSizer: insufficient data — %d bars available, "
                "%d required for lookback. size() will return 0.0.",
                len(daily_returns),
                self._lookback_days,
            )
            return float("nan")

        recent_returns = daily_returns.iloc[-self._lookback_days :]
        daily_std = float(recent_returns.std())

        if daily_std <= 0.0:
            return float("nan")

        annual_vol = daily_std * math.sqrt(252)

        if annual_vol < self._vol_floor:
            self._logger.debug(
                "VolatilityScaledSizer: raw vol %.4f is below floor %.4f — "
                "applying floor",
                annual_vol,
                self._vol_floor,
            )
            annual_vol = self._vol_floor

        return annual_vol

    def size(
        self, signal: float, current_equity: float, realized_vol: float | None = None
    ) -> float:
        """Return position size in USD notional scaled to target volatility.

        Returns 0.0 if signal is flat, configure() has not been called,
        realized_vol is NaN or non-positive, or current_equity is not positive.

        Signed notional per ADR-003: positive = long, negative = short.

        Args:
            signal: Position signal. -1 = full short, 0 = flat, +1 = full long.
                Signal sign scales the notional proportionally (Phase 3 compatibility).
                For Phase 1 where signal is always {-1, 0, +1}, signal is -1, 0, or +1.
            current_equity: Current portfolio equity in USD.

        Returns:
            Signed position size in USD notional.
            0.0 if signal == 0, current_equity <= 0, configure() not called, or
            realized_vol invalid.
        """
        if signal == 0.0 or current_equity <= 0.0:
            return 0.0

        vol = realized_vol if realized_vol is not None else self._realized_vol
        if math.isnan(vol) or vol <= 0.0:
            return 0.0

        target_notional = (self._target_annual_vol * current_equity) / vol
        target_notional *= float(signal)

        magnitude = abs(target_notional)
        if self._min_notional > 0.0:
            magnitude = max(magnitude, self._min_notional)
        if self._max_notional is not None:
            magnitude = min(magnitude, self._max_notional)
        sign = 1.0 if signal >= 0.0 else -1.0
        target_notional = sign * magnitude

        return float(target_notional)

    def compute_size(
        self,
        signal: float,
        asset: str,
        equity: float,
        bar_date: object = None,
    ) -> float:
        """PositionSizer interface: delegates to size().

        Raises:
            ValueError: If bar_date is given and is not a bar of the configured
                series. The latest estimate would be information from the future.
        """
        # TD-C: look up vol from rolling series at bar_date if available
        if (
            bar_date is not None
            and hasattr(self, "_vol_series")
            and self._vol_series is not None
        ):
            try:
                pit_vol: float = float(self._vol_series.loc[bar_date])
            except KeyError as exc:
                raise ValueError(
                    f"VolatilityScaledSizer: no volatility estimate for {asset} "
                    f"at {bar_date}: the date is not in the configured price series"
                ) from exc
        else:
            pit_vol = self._realized_vol  # backward compat: no date provided

        return self.size(signal, equity, realized_vol=pit_vol)

    def describe(self) -> dict[str, object]:
        """Return the parameters that define this sizer, as plain values."""
        return {
            "sizer": "volatility_scaled",
            "target_annual_vol": float(self._target_annual_vol),
            "lookback_days": int(self._lookback_days),
            "vol_floor": float(self._vol_floor),
            "min_notional": float(self._min_notional),
            "max_notional": (
                None if self._max_notional is None else float(self._max_notional)
            ),
        }

    @property
    def realized_vol(self) -> float:
        """The most recently computed realized volatility. NaN if not configured."""
        return self._realized_vol

    @property
    def target_annual_vol(self) -> float:
        """The target annualized volatility contribution per asset."""
        return self._target_annual_vol

    @property
    def lookback_days(self) -> int:
        """Rolling window in trading days for realized vol computation."""
        return self._lookback_days

    @property
    def is_configured(self) -> bool:
        """True if configure() has been called and produced a valid vol estimate."""
        return not math.isnan(self._realized_vol) and self._realized_vol > 0.0
