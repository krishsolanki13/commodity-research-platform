"""SignalEvaluator: IC, ICIR, signal decay, and turnover computation.

Signal evaluation is a PRECONDITION for backtesting per ADR-007.
IC analysis determines whether a backtest is warranted.
Never run a backtest without first evaluating signal quality here.
"""

from __future__ import annotations

import logging
import math
from datetime import date
from typing import ClassVar

import numpy as np
import pandas as pd

from src.core.returns import price_return
from src.core.types import SignalEvaluation


def ic_standard_error(n_obs: int) -> float:
    """Standard error of an IC over n observations when there is no relation."""
    return 1.0 / math.sqrt(n_obs)


class SignalEvaluator:
    """Evaluates RawSignal quality using IC, ICIR, decay, and turnover.

    All metrics use forward price returns: (close[t+h] - close[t]) / |close[t]|.
    IC = Pearson correlation(signal[t], forward_return[t+1]); rank_ic is the
    Spearman rank correlation of the same pair.
    ICIR = mean(block IC) / std(block IC) over non-overlapping blocks of
    ic_rolling_window bars; icir_rolling_overlapping keeps the mean / std of the
    overlapping rolling IC.
    ic_se = 1 / sqrt(n), the standard error of the IC of an unrelated signal.
    Turnover = mean daily change of the position the strategy holds.
    Decay = IC at horizons {1, 2, 5, 10, 20} bars forward, Pearson and rank.

    See ADR-007 and Architecture Section 10.
    """

    HORIZONS: ClassVar[list[int]] = [1, 2, 5, 10, 20]

    def __init__(self, asset: str, ic_rolling_window: int = 63) -> None:
        """Initialise SignalEvaluator for a specific asset.

        Args:
            asset: Asset identifier for SignalEvaluation metadata (e.g., "gold").
            ic_rolling_window: Rolling window for ICIR computation. Default 63 bars.
        """
        self._asset = asset
        self._ic_rolling_window = ic_rolling_window
        self._logger = logging.getLogger(__name__)

    def evaluate(
        self,
        raw_signal: pd.Series,
        ohlcv: pd.DataFrame,
        position_signal: pd.Series | None = None,
    ) -> SignalEvaluation:
        """Evaluate RawSignal predictive quality against forward returns.

        Args:
            raw_signal: RawSignal Series from a SignalGenerator. Must share
                the same DatetimeIndex (or overlap) with ohlcv.
            ohlcv: NormalizedOHLCV DataFrame from DataLoader.load(). Used
                to compute forward price returns.
            position_signal: Position ({-1, 0, 1}) built from raw_signal with the
                entry and exit rule of the strategy. Its turnover is then the
                turnover of a fixed-size backtest on the same bars. Without it
                the position is the sign of raw_signal, which is the rule only of
                a strategy that is always in the market.

        Returns:
            SignalEvaluation with IC, ICIR, ic_decay, and turnover populated.

        Raises:
            ValueError: If fewer than 10 valid aligned observations exist.
        """
        fwd_1 = self._forward_return(ohlcv, horizon=1)

        # Align signal and 1-bar forward return; drop NaN from both
        signal_aligned, fwd_aligned = raw_signal.align(fwd_1, join="inner")
        valid = signal_aligned.notna() & fwd_aligned.notna()

        if valid.sum() < 10:
            raise ValueError(
                f"Insufficient valid observations for IC computation: "
                f"{valid.sum()} rows after alignment and NaN removal. "
                f"Minimum 10 required."
            )

        s_valid = signal_aligned[valid]
        r_valid = fwd_aligned[valid]

        ic = float(s_valid.corr(r_valid))
        rank_ic = float(s_valid.corr(r_valid, method="spearman"))
        self._logger.info(
            "SignalEvaluator: IC=%.4f for signal '%s' on %s",
            ic,
            raw_signal.name or "unnamed",
            self._asset,
        )

        # ICIR from non-overlapping blocks of ic_rolling_window bars
        icir = self._block_icir(s_valid, r_valid)

        # Overlapping rolling IC, kept under its own name
        rolling_ic = signal_aligned.rolling(
            window=self._ic_rolling_window,
            min_periods=max(10, self._ic_rolling_window // 2),
        ).corr(fwd_aligned)

        ic_mean = float(rolling_ic.mean())
        ic_std = float(rolling_ic.std())
        icir_rolling_overlapping = ic_mean / (ic_std + 1e-10) if ic_std > 1e-10 else 0.0

        # IC decay across multiple horizons
        ic_decay: dict[int, float] = {}
        rank_ic_decay: dict[int, float] = {}
        for h in self.HORIZONS:
            fwd_h = self._forward_return(ohlcv, horizon=h)
            s_h, r_h = raw_signal.align(fwd_h, join="inner")
            valid_h = s_h.notna() & r_h.notna()
            if valid_h.sum() >= 10:
                ic_decay[h] = float(s_h[valid_h].corr(r_h[valid_h]))
                rank_ic_decay[h] = float(
                    s_h[valid_h].corr(r_h[valid_h], method="spearman")
                )
            else:
                ic_decay[h] = float("nan")
                rank_ic_decay[h] = float("nan")
                self._logger.debug(
                    "SignalEvaluator: insufficient data for IC at horizon %d", h
                )

        # A position decided at the close of a bar is held from the next bar on
        if position_signal is None:
            position_signal = pd.Series(
                np.sign(raw_signal.fillna(0.0)), index=raw_signal.index
            )
        held = position_signal.astype(float).shift(1).fillna(0.0)
        turnover = float(held.diff().abs().mean())
        n_obs = len(s_valid)

        return SignalEvaluation(
            signal_name=raw_signal.name or "unnamed",
            asset=self._asset,
            ic=ic,
            icir=icir,
            ic_decay=ic_decay,
            turnover=turnover,
            ic_rolling_window=self._ic_rolling_window,
            evaluation_start=ohlcv.index.min().date(),
            evaluation_end=ohlcv.index.max().date(),
            rank_ic=rank_ic,
            rank_ic_decay=rank_ic_decay,
            icir_rolling_overlapping=icir_rolling_overlapping,
            n_obs=n_obs,
            ic_se=ic_standard_error(n_obs),
        )

    def compute_rolling_ic(
        self,
        strategy_name: str,
        parameters: dict,
        method: str = "pearson",
        start: date | None = None,
        end: date | None = None,
    ) -> pd.Series:
        """Compute rolling information coefficient for this evaluator's asset.

        Rolling IC at bar t = correlation between the raw signal and the
        1-bar-ahead forward price return (close[t+1] - close[t]) / |close[t]|
        over the preceding self._ic_rolling_window bars. The correlation is
        Pearson by default and Spearman rank when method is "spearman".

        Uses RawSignal (not PositionSignal) and the same forward price return as
        the static IC in evaluate(), so the rolling values and the static IC
        scalar come from one return definition.

        NaN for the first ic_rolling_window-1 bars (insufficient history).
        NaN where signal variance is zero over the window.

        Args:
            strategy_name: Strategy name (e.g. 'ema_crossover').
            parameters: Strategy parameter dict (e.g. {'fast_period': 50}).
            method: "pearson" (default) or "spearman".
            start: First day of the prices the signal is built on, as in an
                evaluation of the same window. None = from the first bar.
            end: Last day of the prices. None = to the last bar.

        Returns:
            pd.Series of rolling IC values indexed by DatetimeIndex (UTC).
            Values in [-1.0, 1.0] or NaN. Series named 'rolling_ic' for
            "pearson" and 'rolling_rank_ic' for "spearman".

        Raises:
            ValueError: If method is not "pearson" or "spearman", or if the
                window exceeds available aligned bars.
        """
        if method not in ("pearson", "spearman"):
            raise ValueError(f"method must be 'pearson' or 'spearman', got {method!r}")

        from src.backtesting.pipeline_builder import (  # noqa: PLC0415
            build_pipeline_components,
        )
        from src.core.config import Config  # noqa: PLC0415
        from src.data.loader import DataLoader  # noqa: PLC0415
        from src.research.pipeline import FeaturePipeline  # noqa: PLC0415

        config = Config.load("config/")
        ohlcv = DataLoader(config).load(self._asset, start=start, end=end)

        # DEV-EM5-1: build_pipeline_components returns 2-tuple
        indicators, signal_generator = build_pipeline_components(
            strategy_name=strategy_name,
            parameters=parameters,
            config=config,
        )
        feature_pipeline = FeaturePipeline(indicators)
        feature_frame = feature_pipeline.compute(ohlcv, asset=self._asset)

        raw_signal = signal_generator.generate(feature_frame)

        # Forward price return over one bar, aligned to bar t
        forward_returns = self._forward_return(ohlcv, horizon=1)

        aligned = pd.DataFrame(
            {"signal": raw_signal, "fwd_return": forward_returns},
            index=ohlcv.index,
        ).dropna()

        if len(aligned) < self._ic_rolling_window:
            raise ValueError(
                f"Insufficient data: {len(aligned)} bars < "
                f"window={self._ic_rolling_window}. "
                f"Reduce window or ingest more data for '{self._asset}'."
            )

        if method == "spearman":
            rank_ic = self._rolling_rank_ic(
                aligned["signal"], aligned["fwd_return"], self._ic_rolling_window
            )
            return rank_ic.rename("rolling_rank_ic")

        rolling_ic = (
            aligned["signal"]
            .rolling(
                window=self._ic_rolling_window,
                min_periods=self._ic_rolling_window,
            )
            .corr(aligned["fwd_return"])
        )

        return rolling_ic.rename("rolling_ic")

    def _forward_return(self, ohlcv: pd.DataFrame, horizon: int = 1) -> pd.Series:
        """Compute h-period forward price return at each bar t.

        forward_return[t] = (close[t+h] - close[t]) / |close[t]|
                          = price_return(close, horizon).shift(-horizon)

        The absolute value of the earlier price keeps the sign of the move
        correct through a non-positive price. NaN where close[t] is zero and at
        the last h bars.

        Args:
            ohlcv: NormalizedOHLCV DataFrame with a "close" column.
            horizon: Number of bars forward. Default 1.

        Returns:
            pd.Series of forward price returns. NaN at the last h bars.
        """
        return price_return(ohlcv["close"], horizon).shift(-horizon)

    def _block_icir(self, signal: pd.Series, forward: pd.Series) -> float:
        """ICIR from non-overlapping blocks of ic_rolling_window bars.

        The aligned observations are cut into consecutive blocks of
        ic_rolling_window bars from the first one, and an incomplete last block
        is dropped, so up to the last ic_rolling_window - 1 observations (62 at
        the default of 63) do not enter the figure. ICIR = mean(block IC) / std(block IC) with the sample
        standard deviation. A block with no variance in either series gives no
        IC and is skipped. Fewer than two block ICs, or a standard deviation of
        zero, give 0.0.
        """
        window = self._ic_rolling_window
        block_ics: list[float] = []
        for k in range(len(signal) // window):
            s_block = signal.iloc[k * window : (k + 1) * window]
            r_block = forward.iloc[k * window : (k + 1) * window]
            ic_block = s_block.corr(r_block)
            if pd.notna(ic_block):
                block_ics.append(float(ic_block))
        if len(block_ics) < 2:
            return 0.0
        std_ic = float(np.std(block_ics, ddof=1))
        return float(np.mean(block_ics)) / std_ic if std_ic > 1e-10 else 0.0

    @staticmethod
    def _rolling_rank_ic(
        signal: pd.Series, forward: pd.Series, window: int
    ) -> pd.Series:
        """Rolling Spearman rank correlation over windows of `window` bars.

        Each window is ranked on its own (ties get the average rank) and the
        Pearson correlation of the two rank vectors is taken. NaN for the first
        window - 1 bars and where either rank vector has no variance.
        """
        sig = signal.to_numpy(dtype="float64")
        fwd = forward.to_numpy(dtype="float64")
        out = np.full(len(sig), np.nan)
        for end in range(window, len(sig) + 1):
            s_rank = pd.Series(sig[end - window : end]).rank().to_numpy()
            r_rank = pd.Series(fwd[end - window : end]).rank().to_numpy()
            if s_rank.std() > 0 and r_rank.std() > 0:
                out[end - 1] = float(np.corrcoef(s_rank, r_rank)[0, 1])
        return pd.Series(out, index=signal.index)
