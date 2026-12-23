"""The point-in-time ADF gate of the WTI-Brent spread.

Every test works on generated data under tmp_path and never reads live data.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.core.config import Config
from src.signal.spread import WTIBrentSpreadSignal

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reproduce_run.py"
_NEW_FIELDS = (
    "key_package_versions",
    "sizing",
    "first_bar_used",
    "last_bar_used",
    "entry_rule",
    "ic_gate_override",
    "evaluation_error",
    "data_available",
    "degradation_reason",
    "ohlcv_sha256",
    "ohlcv_hash_method",
    "input_hashes",
    "input_hash_methods",
)


def _days(n: int, start: str = "2019-01-02") -> pd.DatetimeIndex:
    return pd.bdate_range(start, periods=n, tz="UTC")


def _ar_series(seed: int, phi: float, n: int = 3000) -> pd.Series:
    """y(t) = phi * y(t-1) + noise; phi of 1 is a random walk."""
    noise = np.random.default_rng(seed).normal(0.0, 1.0, size=n)
    values = np.empty(n)
    values[0] = noise[0]
    for i in range(1, n):
        values[i] = phi * values[i - 1] + noise[i]
    return pd.Series(values, index=_days(n, "2010-01-04"))


def _prices(close: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "open": np.r_[close[0], close[:-1]],
            "high": close * 1.001,
            "low": close * 0.999,
            "close": close,
            "volume": 25000.0,
            "open_interest": np.nan,
        },
        index=_days(len(close)),
    )


def _walk(seed: int, n: int = 500) -> np.ndarray:
    steps = np.random.default_rng(seed).normal(0.0, 0.8, size=n)
    return np.maximum(100.0 + steps.cumsum(), 5.0)


def _reverting_legs() -> tuple[np.ndarray, np.ndarray]:
    """WTI a random walk, Brent WTI plus 2 and independent noise."""
    wti = _walk(11)
    noise = np.random.default_rng(3).normal(0.0, 0.6, size=len(wti))
    return wti, wti + 2.0 + noise


def _write_legs(env: Config, wti: np.ndarray, brent: np.ndarray) -> None:
    folder = Path(env.paths["processed_data"]) / "continuous"
    folder.mkdir(parents=True, exist_ok=True)
    _prices(wti).to_parquet(folder / "wti.parquet")
    _prices(brent).to_parquet(folder / "brent.parquet")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    config = Config.load("config/")
    config.paths = {
        **config.paths,
        "raw_data": str(tmp_path / "raw"),
        "processed_data": str(tmp_path / "processed"),
        "runs": str(tmp_path / "runs"),
    }
    monkeypatch.setattr(Config, "load", lambda *args, **kwargs: copy.copy(config))
    _write_legs(config, *_reverting_legs())
    return config


def _generate(env: Config, **options: object) -> tuple[WTIBrentSpreadSignal, pd.Series]:
    from src.data.loader import DataLoader
    from src.research.pipeline import FeaturePipeline

    signal = WTIBrentSpreadSignal(config=env, **options)  # type: ignore[arg-type]
    frame = FeaturePipeline([]).compute(DataLoader(env).load("wti"), asset="wti")
    return signal, signal.generate(frame)


def _open_share(seed: int, phi: float) -> float:
    """Share of the evaluated months in which the gate is open."""
    series = _ar_series(seed, phi)
    signal = WTIBrentSpreadSignal(config=None)  # type: ignore[arg-type]
    status = signal._gate_months(series, series.index)
    evaluated = status.dropna(subset=["p"])
    assert len(evaluated) > 100
    return float(evaluated["open"].mean())


def test_a_random_walk_rarely_opens_the_gate() -> None:
    shares = [_open_share(seed, 1.0) for seed in range(20)]

    assert float(np.mean(shares)) <= 0.20


def test_a_mean_reverting_series_mostly_opens_the_gate() -> None:
    shares = [_open_share(seed, 0.95) for seed in range(20)]

    assert float(np.mean(shares)) >= 0.85


@pytest.mark.parametrize(
    ("tau", "expected"),
    [(-4.354, 0.000358), (-3.43, 0.009978), (-2.862, 0.049949)],
)
def test_the_p_value_is_mackinnon(tau: float, expected: float) -> None:
    from src.signal.spread import _mackinnon_p_value

    assert _mackinnon_p_value(tau) == pytest.approx(expected, rel=0.01)


def test_a_month_under_the_minimum_is_closed_without_a_statistic() -> None:
    series = _ar_series(0, 0.95, n=600)
    signal = WTIBrentSpreadSignal(config=None)  # type: ignore[arg-type]

    status = signal._gate_months(series, series.index)

    months = series.index.strftime("%Y-%m")
    for row in status.itertuples():
        before = int((months < row.month).sum())
        assert pd.isna(row.tau) == (before < 252)
        assert pd.isna(row.p) == (before < 252)
        if before < 252:
            assert not row.open
    assert status["open"].any()


def test_later_data_does_not_change_the_gate_of_earlier_months(env: Config) -> None:
    wti, brent = _reverting_legs()
    days = _days(len(wti))
    months = days.strftime("%Y-%m")
    cut = months.unique()[16]
    after = months > cut
    signal, first = _generate(env)
    status = signal.run_facts["gate_status"]

    changed_wti, changed_brent = wti.copy(), brent.copy()
    changed_wti[after] = _walk(21)[after]
    changed_brent[after] = _walk(22)[after]
    _write_legs(env, changed_wti, changed_brent)
    again, second = _generate(env)
    changed = again.run_facts["gate_status"]

    # The month after the cut is decided on data up to the cut.
    following = months.unique()[17]
    kept = status[status["month"] <= following].reset_index(drop=True)
    pd.testing.assert_frame_equal(
        changed[changed["month"] <= following].reset_index(drop=True), kept
    )
    assert kept["open"].any()
    pd.testing.assert_series_equal(second[~after], first[~after])
    assert not changed["p"].equals(status["p"])


def test_a_closed_month_has_no_signal(env: Config) -> None:
    gated_signal, gated = _generate(env)
    _, ungated = _generate(env, gate="none")
    status = gated_signal.run_facts["gate_status"]

    open_months = status.loc[status["open"], "month"]
    is_open = gated.index.strftime("%Y-%m").isin(open_months)
    assert is_open.any() and not is_open.all()
    assert (gated[~is_open] == 0.0).all()
    pd.testing.assert_series_equal(gated[is_open], ungated[is_open])
    assert (ungated[~is_open] != 0.0).any()


def test_no_gate_states_no_months_and_no_reason(env: Config) -> None:
    signal, _ = _generate(env, gate="none")

    assert "gate_status" not in signal.run_facts
    assert signal.run_facts["degradation_reason"] is None


def test_an_unknown_gate_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown gate"):
        WTIBrentSpreadSignal(config=None, gate="always")  # type: ignore[arg-type]


def _run(env: Config, parameters: dict):
    from src.backtesting.multi_asset import MultiAssetRunner

    return MultiAssetRunner(env).run(["wti"], "wti_brent_spread", parameters)


def test_a_gate_closed_all_window_is_recorded(env: Config) -> None:
    _write_legs(env, _walk(11), _walk(3))

    result = _run(env, {"gate_alpha": 1e-9}).asset_results["wti"]

    assert result.metadata.data_available is True
    assert result.metadata.degradation_reason == "adf_gate_closed_all_window"
    assert not result.gate_status["open"].any()
    assert result.trades == []


@pytest.mark.parametrize("gate", ["expanding", "none"])
def test_the_saved_run_holds_the_gate_only_with_a_gate(env: Config, gate: str) -> None:
    from src.backtesting.run_manager import RunManager

    result = _run(env, {"gate": gate}).asset_results["wti"]
    run_dir = RunManager(env).save(result)
    path = run_dir / "gate_status.parquet"

    assert path.exists() == (gate == "expanding")
    if gate == "expanding":
        stored = pd.read_parquet(path)
        assert list(stored.columns) == ["month", "tau", "p", "open"]
        assert len(stored) == _days(500).strftime("%Y-%m").nunique()


def test_the_table_has_the_window_and_five_year_blocks() -> None:
    series = _ar_series(0, 0.95, n=2800)
    signal = WTIBrentSpreadSignal(config=None)  # type: ignore[arg-type]

    rows = signal._adf_table(series)

    assert rows is not None
    labels = ["full window", "2010-2014", "2015-2019", "2020-2020"]
    assert [row["label"] for row in rows] == labels
    assert rows[0]["n_obs"] == 2800
    assert sum(row["n_obs"] for row in rows[1:]) == 2800
    assert rows[1]["tau"] is not None and rows[1]["p_value"] < 0.05
    assert rows[3]["n_obs"] < 252
    assert rows[3]["tau"] is None and rows[3]["p_value"] is None


def test_the_evaluation_reports_the_table_for_the_spread_only(env: Config) -> None:
    from api.models import SignalEvaluateRequest
    from api.routers.signals import _evaluate_signal_sync

    def evaluate(strategy: str, params: dict):
        request = SignalEvaluateRequest(asset="wti", strategy=strategy, params=params)
        return _evaluate_signal_sync(request)

    table = evaluate("wti_brent_spread", {"lookback": 63}).adf_table
    other = evaluate("ema_crossover", {"fast_period": 10, "slow_period": 50})

    assert table is not None
    assert [row.label for row in table] == ["full window", "2019-2020"]
    assert table[0].n_obs == 500
    assert other.adf_table is None


def _save_legacy_spread(env: Config) -> str:
    """Save a run as the code before the run record did: no gate, level 0."""
    from src.backtesting.engine import VectorizedBacktester
    from src.backtesting.run_manager import RunManager
    from src.data.loader import DataLoader
    from src.signal.position import PositionSignalConstructor

    ohlcv = DataLoader(env).load("wti")
    _, raw = _generate(env, gate="none")
    positions = PositionSignalConstructor().build(raw, threshold=0.0)
    result = VectorizedBacktester(
        asset="wti",
        strategy_name="wti_brent_spread",
        signal_name="wti_brent_spread",
        config=env,
        parameters={"lookback": 63},
    ).run(positions, ohlcv)
    run_dir = RunManager(env).save(result)
    path = run_dir / "params.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    for name in _NEW_FIELDS:
        stored.pop(name, None)
    path.write_text(json.dumps(stored), encoding="utf-8")
    return result.run_id


def _replay(
    env: Config, run_id: str, monkeypatch: pytest.MonkeyPatch, capsys
) -> tuple[int, str]:
    spec = importlib.util.spec_from_file_location("reproduce_run_gate", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    argv = ["reproduce_run.py", "--run-id", run_id, "--runs-dir", env.paths["runs"]]
    monkeypatch.setattr(sys, "argv", argv)
    capsys.readouterr()
    code = module.main()
    return code, capsys.readouterr().out


def test_a_legacy_spread_run_is_replayed_without_a_gate(
    env: Config, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    run_id = _save_legacy_spread(env)

    code, out = _replay(env, run_id, monkeypatch, capsys)

    assert code == 0, out
    assert "legacy run, partial replay" in out


def test_a_legacy_spread_mismatch_names_the_gate(
    env: Config, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from src.backtesting.costs import CostModel

    run_id = _save_legacy_spread(env)
    monkeypatch.setattr(CostModel, "compute", lambda self, tick_value: 900.0)

    code, out = _replay(env, run_id, monkeypatch, capsys)

    assert code == 5, out
    assert "the spread gate of that time is not reproduced" in out
