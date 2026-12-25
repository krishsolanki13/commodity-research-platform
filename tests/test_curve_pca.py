"""Backend tests for CurvePCAEngine.

The method is tested on a synthetic curve whose daily moves are planted by curve
rank. Two further tests read the stored contracts and skip without them.
"""

from __future__ import annotations

import datetime
import math
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest
from synthetic_store import bars, temporary_config, write_contracts, write_prices

from src.data.contract_store import ContractParquetStore
from src.data.expiry_calendar import last_trade_date, live_contracts

CONTRACT_PATH = Path("data/processed/contracts")
HAS_CONTRACT_DATA = CONTRACT_PATH.exists() and any(CONTRACT_PATH.iterdir())
SKIP_NO_CONTRACT = pytest.mark.skipif(
    not HAS_CONTRACT_DATA,
    reason="Contract Parquet files not available in CI",
)


def test_curve_pca_engine_run_pca_explained_variance_sums_correctly() -> None:
    """_run_pca() explained_variance_ratio values sum to <= 1.0.

    Tests the PCA computation in isolation using synthetic data.
    Verifies that explained variance is a valid probability distribution.
    """
    from src.commodity.pca import CurvePCAEngine

    config = MagicMock()
    engine = CurvePCAEngine(config=config)

    # Synthetic curve price matrix: 100 dates × 4 contracts
    rng = np.random.default_rng(42)
    matrix = rng.normal(0, 1, size=(100, 4))

    loadings, evr, scores = engine._run_pca(matrix, n_components=3)

    assert len(evr) == 3, f"Expected 3 EVR values, got {len(evr)}"
    assert all(0.0 <= v <= 1.0 for v in evr), f"EVR values must be in [0, 1]: {evr}"
    assert sum(evr) <= 1.0 + 1e-9, f"EVR values must sum to <= 1.0: sum={sum(evr):.6f}"
    assert loadings.shape == (3, 4), f"Loadings shape: {loadings.shape}"
    assert scores.shape == (100, 3), f"Scores shape: {scores.shape}"
    # The components are those of the covariance, largest first, sign fixed.
    covariance = np.cov(matrix, rowvar=False)
    values = np.sort(np.linalg.eigvalsh(covariance))[::-1]
    assert evr == pytest.approx(values[:3] / values.sum())
    assert covariance @ loadings.T == pytest.approx(loadings.T * values[:3])
    assert (loadings[:, -1] > 0).all()


# -- A planted curve -----------------------------------------------------------

_SHAPES = np.array(
    [
        [0.5, 0.5, 0.5, 0.5],
        np.array([-3.0, -1.0, 1.0, 3.0]) / math.sqrt(20.0),
        [0.5, -0.5, -0.5, 0.5],
    ]
)
_SIZES = np.array([0.010, 0.004, 0.0015])
_DAYS = pd.bdate_range("2023-01-03", "2024-12-31")


class _Planted:
    """A stored curve whose move at rank k on day t is moves[t, k]."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.config = temporary_config(tmp_path, monkeypatch)
        rng = np.random.default_rng(17)
        self.factors = rng.normal(size=(len(_DAYS), 3)) * _SIZES
        self.moves = self.factors @ _SHAPES
        self.days = [stamp.date() for stamp in _DAYS]
        ranks = [
            {month: k for k, month in enumerate(live_contracts("gold", day, 4))}
            for day in self.days
        ]

        def closes(month: int, traded: pd.DatetimeIndex) -> np.ndarray:
            # Neighbouring contracts differ by 5 percent, so a price series that
            # changes contract jumps by 5 percent at every roll.
            key = (month // 12, month % 12 + 1)
            log_price = np.empty(len(traded))
            log_price[0] = math.log(1800.0) + 0.05 * (month - _FIRST)
            for t in range(1, len(traded)):
                rank = ranks[t - 1].get(key, 3)
                log_price[t] = log_price[t - 1] + self.moves[t, rank]
            return np.exp(log_price)

        write_contracts(self.config, "gold", _DAYS, closes)
        write_prices(self.config, "gold", bars(np.full(len(_DAYS), 1.0), _DAYS))

    def usable(self) -> list[datetime.date]:
        """Days on which the four contracts of the day before still trade."""
        return [
            day
            for before, day in zip(self.days[:-1], self.days[1:], strict=True)
            if all(
                last_trade_date("gold", *month) >= day
                for month in live_contracts("gold", before, 4)
            )
        ]


_FIRST = 2023 * 12


@pytest.fixture
def planted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Planted:
    return _Planted(tmp_path, monkeypatch)


def test_the_planted_factors_are_recovered_in_order(planted: _Planted) -> None:
    """Failing input: the old method, which analysed prices over the front price."""
    from src.commodity.pca import CurvePCAEngine

    result = CurvePCAEngine(planted.config).compute("gold", 3, 4)

    assert result.factor_labels == ["level", "slope", "curvature"]
    assert result.pc_labels == ["PC1", "PC2", "PC3"]
    used = planted.usable()
    rows = [planted.days.index(day) for day in used]
    for number, label in enumerate(result.pc_labels):
        found = np.array(result.loadings[label])
        assert found @ _SHAPES[number] > 0.99
        series = np.array(result.factor_series[label])
        truth = planted.factors[rows, number]
        assert np.corrcoef(series, truth)[0, 1] > 0.99
    share = _SIZES**2 / (_SIZES**2).sum()
    assert result.explained_variance_ratio == pytest.approx(share, abs=0.03)
    assert result.cumulative_variance_ratio[-1] == pytest.approx(1.0)
    assert result.method == "daily log changes, within contract"
    assert result.n_obs == result.n_observation_dates == len(used)
    assert (result.first_date, result.last_date) == (used[0], used[-1])
    assert result.n_contracts == 4


def test_a_roll_is_not_a_move_of_the_curve(planted: _Planted) -> None:
    """Failing input: a front price that steps to the next contract, 5% higher."""
    from src.commodity.pca import CurvePCAEngine

    engine = CurvePCAEngine(planted.config)
    pairs = list(zip(planted.days[:-1], planted.days[1:], strict=True))
    changes, dates = engine._log_changes("gold", pairs, 4, engine._closes("gold"))
    rows = [planted.days.index(day) for day in dates]
    assert changes == pytest.approx(planted.moves[rows], abs=1e-9)

    fronts = [live_contracts("gold", day, 1)[0] for day in planted.days]
    rolls = [
        t for t in range(1, len(fronts)) if fronts[t] != fronts[t - 1] and t + 1 in rows
    ]
    assert len(rolls) > 5
    for t in rolls:
        assert changes[rows.index(t + 1), 0] == pytest.approx(planted.moves[t + 1, 0])
    assert np.abs(changes).max() < 0.045


def test_a_missing_bar_removes_only_the_days_that_need_it(planted: _Planted) -> None:
    """Failing input: a missing bar filled with the price of the day before."""
    from src.commodity.pca import CurvePCAEngine

    engine = CurvePCAEngine(planted.config)
    before = engine.compute("gold", 3, 4)
    t = 200
    year, month = live_contracts("gold", planted.days[t - 1], 2)[1]
    store = ContractParquetStore(planted.config)
    code = {2: "G", 4: "J", 6: "M", 8: "Q", 12: "Z"}[month]
    path = store._parquet_path("gold", f"GC{code}{year % 100}")
    frame = pd.read_parquet(path)
    frame.drop(_DAYS[t].tz_localize("UTC")).to_parquet(path)
    after = engine.compute("gold", 3, 4)

    gone = set(before.factor_index_epoch_ms) - set(after.factor_index_epoch_ms)
    needed = {int(_DAYS[i].timestamp() * 1000) for i in (t, t + 1)}
    assert gone == needed
    assert after.n_obs == before.n_obs - 2


def test_the_window_selects_the_days_of_the_changes(planted: _Planted) -> None:
    from src.commodity.pca import CurvePCAEngine

    first, last = datetime.date(2024, 3, 1), datetime.date(2024, 9, 30)
    result = CurvePCAEngine(planted.config).compute("gold", 2, 3, first, last)
    # The change of the first day uses the bar of the day before the window.
    assert (result.first_date, result.last_date) == (first, last)
    assert result.n_components == 2 and len(result.loadings["PC1"]) == 3
    with pytest.raises(ValueError, match="No trading dates"):
        CurvePCAEngine(planted.config).compute("gold", 2, 3, datetime.date(2030, 1, 1))


@pytest.mark.parametrize(
    "loadings, label",
    [
        ([0.5, 0.4, 0.6], "level"),
        ([-0.5, -0.4, -0.6], "level"),
        ([-0.7, 0.1, 0.7], "slope"),
        ([-0.7, 0.0, 0.7], "slope"),
        ([0.4, -0.8, 0.4], "curvature"),
        ([0.5, -0.5, 0.5, -0.5], "factor 4"),
    ],
)
def test_the_label_comes_from_the_signs(loadings: list[float], label: str) -> None:
    from src.commodity.pca import factor_label

    assert factor_label(np.array(loadings), 4) == label


def test_the_route_reports_the_method_and_the_days(planted: _Planted) -> None:
    from fastapi.testclient import TestClient

    from api.curve_coverage import invalidate_curve_coverage_cache
    from api.main import create_app

    invalidate_curve_coverage_cache()
    response = TestClient(create_app()).get("/api/intelligence/pca?asset=gold")
    invalidate_curve_coverage_cache()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["factor_labels"] == ["level", "slope", "curvature"]
    assert body["pc_labels"] == ["PC1", "PC2", "PC3"]
    assert body["method"] == "daily log changes, within contract"
    assert body["n_obs"] == body["n_observation_dates"] == len(planted.usable())
    assert body["last_date"] == str(planted.usable()[-1])
    assert body["first_date"] == str(planted.usable()[0])


# -- Stored contracts ----------------------------------------------------------


@SKIP_NO_CONTRACT
@pytest.mark.slow
@pytest.mark.timeout(0)
def test_curve_pca_gold_produces_valid_result() -> None:
    """CurvePCAEngine.compute() on Gold produces a valid CurvePCAResult."""
    from src.commodity.pca import CurvePCAEngine
    from src.core.config import Config
    from src.core.types import CurvePCAResult

    config = Config.load()
    engine = CurvePCAEngine(config=config)
    result = engine.compute(asset="gold", n_components=3, n_contracts=4)

    assert isinstance(result, CurvePCAResult)
    assert result.asset == "gold"
    assert result.n_components <= 3
    assert result.n_observation_dates > 0
    assert len(result.explained_variance_ratio) == result.n_components
    assert len(result.loadings) == result.n_components
    assert len(result.factor_index_epoch_ms) == result.n_observation_dates


@SKIP_NO_CONTRACT
@pytest.mark.slow
@pytest.mark.timeout(0)
def test_curve_pca_explained_variance_invariants() -> None:
    """Explained variance invariants: monotone, sums correctly, PC1 is largest."""
    from src.commodity.pca import CurvePCAEngine
    from src.core.config import Config

    config = Config.load()
    engine = CurvePCAEngine(config=config)
    result = engine.compute(asset="gold", n_components=3, n_contracts=4)

    evr = result.explained_variance_ratio
    if len(evr) < 2:
        pytest.skip("Too few components for monotonicity check")

    # PC1 explains the most variance
    assert evr[0] == max(
        evr
    ), f"PC1 ({evr[0]:.4f}) must explain >= variance of any other PC: {evr}"

    # Cumulative variance is non-decreasing
    cumvar = result.cumulative_variance_ratio
    for i in range(1, len(cumvar)):
        assert (
            cumvar[i] >= cumvar[i - 1] - 1e-9
        ), f"Cumulative variance must be non-decreasing: {cumvar}"

    # Total explained variance is in [0, 1]
    assert (
        0.0 <= cumvar[-1] <= 1.0 + 1e-9
    ), f"Total explained variance {cumvar[-1]:.4f} out of [0, 1]"

    # Factor series lengths match observation count
    for pc_label, series in result.factor_series.items():
        assert len(series) == result.n_observation_dates, (
            f"{pc_label} factor series length {len(series)} != "
            f"n_observation_dates {result.n_observation_dates}"
        )
