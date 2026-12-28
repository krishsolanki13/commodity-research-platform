"""Principal component analysis of the daily moves of a forward curve.

The factors of a curve are read from its daily changes: levels are persistent,
and their first component mostly measures that persistence. References:
  Cortazar, G. & Schwartz, E. (1994). The valuation of commodity contingent
  claims. Journal of Derivatives, 1(4), 27-39.

  Clewlow, L. & Strickland, C. (2000). Energy Derivatives. Lacima Group.

Method, for each trading day t and curve rank k = 1 to K:
  1. Take the contract that was the k-th nearest listed month still trading on
     day t-1, chosen by the expiry calendar.
  2. Its value is the log change of that one contract from t-1 to t. A roll never
     enters: both prices belong to the same contract.
  3. Both bars must exist on their own day. No price is carried forward. A day
     without all K values is left out.
  4. The components are the eigenvectors of the covariance matrix (not the
     correlation matrix) of these changes.

Each component is named from its own loadings: "level" if they all share a sign,
"slope" if the sign changes once along the curve, "curvature" if it changes
twice, else "factor k".
"""

from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from src.core.config import Config
    from src.core.types import CurvePCAResult

logger = logging.getLogger(__name__)

METHOD = "daily log changes, within contract"

Month = tuple[int, int]
Closes = dict[Month, dict[datetime.date, float]]


def factor_label(loadings: np.ndarray, number: int) -> str:
    """Name a component from the signs of its loadings along the curve.

    A loading of exactly zero has no sign and is skipped.
    """
    signs = np.sign(loadings[loadings != 0.0])
    changes = int((signs[1:] != signs[:-1]).sum())
    names = {0: "level", 1: "slope", 2: "curvature"}
    return names.get(changes, f"factor {number}")


class CurvePCAEngine:
    """Computes PCA on the daily log changes of a commodity's forward curve.

    Args:
        config: Platform Config for loading contract data.
    """

    def __init__(self, config: Config) -> None:
        self._config = config

    def compute(
        self,
        asset: str,
        n_components: int = 3,
        n_contracts: int = 4,
        from_date: datetime.date | None = None,
        to_date: datetime.date | None = None,
    ) -> CurvePCAResult:
        """Run forward curve PCA for the specified asset and date range.

        Args:
            asset: Asset identifier (e.g. 'gold').
            n_components: Number of principal components to retain (default 3).
            n_contracts: Number of forward curve contracts to include.
            from_date: First day whose change is used. Default: earliest available.
            to_date: Last day whose change is used. Default: latest available.

        Returns:
            CurvePCAResult with loadings, explained variance, and PC series.

        Raises:
            ValueError: If asset has no contract data or insufficient observations.
        """
        from src.commodity.curve import FuturesCurveBuilder  # noqa: PLC0415
        from src.core.types import CurvePCAResult  # noqa: PLC0415
        from src.data.loader import DataLoader  # noqa: PLC0415

        available = FuturesCurveBuilder(self._config).available_assets()
        if asset not in available:
            raise ValueError(
                f"No contract data for '{asset}'. Available: {sorted(available)}"
            )

        # The continuous series gives the trading days, never a price.
        days = [stamp.date() for stamp in DataLoader(self._config).load(asset).index]
        pairs = [
            (before, day)
            for before, day in zip(days[:-1], days[1:], strict=True)
            if (from_date is None or day >= from_date)
            and (to_date is None or day <= to_date)
        ]
        if not pairs:
            raise ValueError(
                f"No trading dates for '{asset}' in range [{from_date}, {to_date}]."
            )

        changes, dates = self._log_changes(
            asset, pairs, n_contracts, self._closes(asset)
        )
        if len(dates) < n_components + 5:
            raise ValueError(
                f"Insufficient valid curve observations for PCA on '{asset}'. "
                f"Got {len(dates)} valid dates, need at least {n_components + 5}."
            )

        n_kept = min(n_components, n_contracts, len(dates) - 1)
        loadings, explained, scores = self._run_pca(changes, n_components=n_kept)
        pc_labels = [f"PC{i + 1}" for i in range(n_kept)]
        logger.info(
            "CurvePCAEngine: %s, %d of %d days (%s to %s), explained %s",
            asset,
            len(dates),
            len(pairs),
            dates[0],
            dates[-1],
            [round(float(value), 4) for value in explained],
        )

        return CurvePCAResult(
            asset=asset,
            n_components=n_kept,
            n_contracts=n_contracts,
            n_observation_dates=len(dates),
            computation_date=datetime.date.today(),
            explained_variance_ratio=[float(v) for v in explained],
            cumulative_variance_ratio=[float(v) for v in np.cumsum(explained)],
            loadings={
                label: [float(v) for v in loadings[i]]
                for i, label in enumerate(pc_labels)
            },
            factor_series={
                label: [float(v) for v in scores[:, i]]
                for i, label in enumerate(pc_labels)
            },
            factor_index_epoch_ms=[
                int(pd.Timestamp(d, tz="UTC").as_unit("ns").value // 1_000_000)
                for d in dates
            ],
            pc_labels=pc_labels,
            factor_labels=[
                factor_label(loadings[i], i + 1) for i in range(len(pc_labels))
            ],
            method=METHOD,
            n_obs=len(dates),
            first_date=dates[0],
            last_date=dates[-1],
        )

    def _closes(self, asset: str) -> Closes:
        """The closes of every stored contract, by delivery month and day."""
        from src.data.contract_loader import ContractDataLoader  # noqa: PLC0415

        loader = ContractDataLoader(self._config)
        closes: Closes = {}
        for meta in loader.list_contracts(asset):
            try:
                frame = loader.load_contract(asset, meta.ticker)
            except FileNotFoundError:
                logger.warning(
                    "CurvePCAEngine: %s/%s has metadata but no data",
                    asset,
                    meta.ticker,
                )
                continue
            closes[(meta.contract_year, meta.contract_month)] = {
                stamp.date(): float(value)
                for stamp, value in frame["close"].items()
                if value > 0.0
            }
        return closes

    @staticmethod
    def _log_changes(
        asset: str,
        pairs: list[tuple[datetime.date, datetime.date]],
        n_contracts: int,
        closes: Closes,
    ) -> tuple[np.ndarray, list[datetime.date]]:
        """Log changes by curve rank, one row per day that has every rank.

        Args:
            asset: Asset identifier, for its listed months.
            pairs: The previous trading day and the day itself.
            n_contracts: Number of curve ranks.
            closes: Positive closes by delivery month and day.

        Returns:
            The matrix (days by ranks) and its days.
        """
        from src.data.expiry_calendar import live_contracts  # noqa: PLC0415

        rows: list[list[float]] = []
        dates: list[datetime.date] = []
        for before, day in pairs:
            row: list[float] = []
            for month in live_contracts(asset, before, n_contracts):
                prices = closes.get(month, {})
                if before not in prices or day not in prices:
                    break
                row.append(float(np.log(prices[day]) - np.log(prices[before])))
            if len(row) == n_contracts:
                rows.append(row)
                dates.append(day)
        return np.array(rows, dtype=float).reshape(len(rows), n_contracts), dates

    def _run_pca(
        self,
        matrix: np.ndarray,
        n_components: int,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """PCA on the covariance of the columns.

        The sign of a component is arbitrary. Here the loading of the farthest
        contract is positive, so a positive slope factor steepens the curve.

        Returns:
            loadings: shape (n_components, n_features), eigenvectors in rows
            explained_variance_ratio: shape (n_components,), fraction of variance
            scores: shape (n_observations, n_components), factor time series
        """
        centred = matrix - matrix.mean(axis=0)
        covariance = np.atleast_2d(np.cov(centred, rowvar=False))
        values, vectors = np.linalg.eigh(covariance)
        order = np.argsort(values)[::-1][:n_components]
        total = float(values.sum())
        explained = (
            np.clip(values[order], 0.0, None) / total
            if total > 0
            else np.zeros(len(order))
        )
        loadings = vectors[:, order].T
        loadings = loadings * np.where(loadings[:, -1:] < 0.0, -1.0, 1.0)
        return loadings, explained, centred @ loadings.T
