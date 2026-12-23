"""PositionSignalConstructor: discretizes RawSignal into {+1, 0, -1}.

Sits between Layer 2 (Signal Research) and Layer 3 (Backtesting Engine).
The VectorizedBacktester in Module 5 consumes PositionSignal.
See ADR-007.
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd


class PositionSignalConstructor:
    """Converts a continuous RawSignal into a discrete PositionSignal.

    Entry and exit levels with memory, in raw-score units:
        +1 when score > entry, or the position is +1 and score > exit
        -1 when score < -entry_short, or the position is -1 and score < -exit
         0 otherwise

    All comparisons are strict. A missing score gives 0 and clears the memory.
    With exit equal to entry the rule has no memory: a symmetric flat zone.

    Output dtype is int8 for memory efficiency.
    See ADR-007.
    """

    def __init__(self) -> None:
        self._logger = logging.getLogger(__name__)

    def build(
        self,
        raw_signal: pd.Series,
        entry: float | None = None,
        exit: float | None = None,
        entry_short: float | None = None,
        *,
        threshold: float | None = None,
    ) -> pd.Series:
        """Discretize RawSignal into {+1, 0, -1} PositionSignal.

        Args:
            raw_signal: RawSignal pd.Series from a SignalGenerator.
            entry: Long entry level. Also the short entry level when
                entry_short is not given.
            exit: Level at which an open position is closed. Defaults to entry.
            entry_short: Short entry level, as a positive number. Defaults to
                entry.
            threshold: One level for entry and exit on both sides. Cannot be
                combined with entry, exit or entry_short.

        Returns:
            PositionSignal pd.Series with int8 dtype, values in {-1, 0, +1}.
            Preserves the RawSignal's name.

        Raises:
            ValueError: If no level is given, if threshold is combined with
                another level, or if 0 <= exit <= both entry levels is false.
        """
        if threshold is not None:
            if entry is not None or exit is not None or entry_short is not None:
                raise ValueError(
                    "threshold cannot be combined with entry, exit or entry_short"
                )
            entry = threshold
        if entry is None:
            raise ValueError("an entry level or a threshold is required")
        entry_long = float(entry)
        short_level = entry_long if entry_short is None else float(entry_short)
        exit_level = entry_long if exit is None else float(exit)
        if not (0.0 <= exit_level <= entry_long and exit_level <= short_level):
            raise ValueError(
                f"levels must satisfy 0 <= exit <= entry: exit={exit_level}, "
                f"entry={entry_long}, entry_short={short_level}"
            )

        scores = raw_signal.to_numpy(dtype="float64", na_value=np.nan).tolist()
        values = np.zeros(len(scores), dtype="int8")
        state = 0
        for i, score in enumerate(scores):
            if score > entry_long or (state == 1 and score > exit_level):
                state = 1
            elif score < -short_level or (state == -1 and score < -exit_level):
                state = -1
            else:
                state = 0
            values[i] = state
        position = pd.Series(
            values,
            index=raw_signal.index,
            dtype="int8",
            name=raw_signal.name,
        )

        long_count = int((position == 1).sum())
        short_count = int((position == -1).sum())
        flat_count = int((position == 0).sum())
        self._logger.debug(
            "PositionSignalConstructor: long=%d, short=%d, flat=%d",
            long_count,
            short_count,
            flat_count,
        )
        return position
