"""Tests of the signal study and of the decision rule both studies share.

Every test names an input on which a wrong version fails. All data is synthetic
and small; no stored data and no live tracking store is read.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import json
import math
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from scipy import stats
from scipy.special import ndtr
from study_store import (
    COMMIT,
    RETURNS_BASIS,
    add_contracts,
    load_study,
    platform_overrides,
    read_document,
    read_table,
    small_store,
    table_bytes,
    tables_without_basis,
    trading_days,
)

from src.core.config import Config

common = load_study("study_common")
study = load_study("signal_study")

DAILY = math.sqrt(252.0)
# Three rows that take under two seconds each and have a track.
QUICK = (
    ("donchian_breakout", "silver"),
    ("cot_positioning", "copper"),
    ("rsi_reversion", "wti"),
)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    return small_store(tmp_path, monkeypatch)


def _rows_of(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    return {(row["signal"], row["asset"]): row for row in read_table(path)}


# -- The rule on simulated families ---------------------------------------------------


def _moments(sample: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per-day Sharpe ratio, skewness and raw kurtosis along the last axis.

    Skewness and kurtosis are the bias-corrected ones of pandas.
    """
    n = sample.shape[-1]
    mean = sample.mean(axis=-1)
    centred = sample - mean[..., None]
    square = centred * centred
    m2 = square.mean(axis=-1)
    m3 = np.einsum("...i,...i->...", square, centred) / n
    m4 = np.einsum("...i,...i->...", square, square) / n
    ratio = mean / np.sqrt(m2 * n / (n - 1))
    skewness = math.sqrt(n * (n - 1)) / (n - 2) * m3 / m2**1.5
    excess = (n - 1) / ((n - 2) * (n - 3)) * ((n + 1) * (m4 / m2**2 - 3.0) + 6.0)
    return ratio, skewness, excess + 3.0


def _psr(
    ratio: np.ndarray, g3: np.ndarray, g4: np.ndarray, n: int, benchmark: float
) -> np.ndarray:
    """Probabilistic Sharpe ratio against an annualised benchmark."""
    error = np.sqrt((1.0 - g3 * ratio + (g4 - 1.0) / 4.0 * ratio**2) / (n - 1))
    return ndtr((ratio - benchmark / DAILY) / error)


def _judge_family(sample: np.ndarray) -> Any:
    """The study's rule on one family of return rows, with fast arithmetic."""
    days = sample.shape[-1]
    ratio, g3, g4 = _moments(sample)

    def deflate(n_trials: int, sigma: float) -> np.ndarray:
        benchmark = sigma * common.expected_max_z(n_trials)
        return _psr(ratio, g3, g4, days, benchmark)

    zero = _psr(ratio, g3, g4, days, 0.0)
    return common.decide_family(ratio * DAILY, zero, deflate)


def test_error_rates_of_the_rule_on_pure_noise() -> None:
    """1,000 families of 33 independent noise rows of 3,400 days.

    Some row clears the family rule in at most 1% of families, Holm rejects in 3
    to 7%, and some plain PSR reaches 0.95 in 75 to 90%. Failing input: the same
    families judged with N = 1 for each row, where a row clears in 82%.
    """
    families, m, days = 1000, 33, 3400
    rng = np.random.default_rng(20261225)
    cleared = holm = plain = 0
    for _ in range(families):
        decision = _judge_family(rng.standard_normal((m, days)))
        cleared += common.CLEARS in decision.verdicts
        holm += any(decision.holm)
        plain += decision.n_psr_clear > 0

    assert cleared / families <= 0.01
    assert 0.03 <= holm / families <= 0.07
    assert 0.75 <= plain / families <= 0.90


def test_the_fast_arithmetic_is_the_platforms() -> None:
    """The simulation above and the study compute one number from one family.

    Failing input: population instead of bias-corrected moments.
    """
    sample = 0.01 * np.random.default_rng(2).standard_t(5, size=(6, 900))
    decision = _judge_family(sample)
    series = [pd.Series(row) for row in sample]
    platform = common.deflate_returns(series)(6, decision.sharpe_std)
    assert decision.dsr == pytest.approx(platform, abs=1e-12)


def test_only_the_row_with_a_true_edge_clears() -> None:
    """32 noise rows and row 17 with a true Sharpe ratio of 3.0.

    Failing inputs: a dispersion taken from one row, and verdicts given back in
    another order than the rows.
    """
    rng = np.random.default_rng(11)
    index = pd.bdate_range("2010-01-04", periods=3400, tz="UTC")
    sample = 0.01 * rng.standard_normal((33, 3400))
    sample[17] += 0.01 * 3.0 / DAILY
    series = [pd.Series(row, index=index) for row in sample]
    rows = [
        {"name": i, **common.return_moments(returns)}
        for i, returns in enumerate(series)
    ]

    family = common.judge(rows, series)

    verdicts = {row["name"]: row["verdict"] for row in rows}
    assert verdicts.pop(17) == common.CLEARS
    assert common.CLEARS not in verdicts.values()
    assert rows[17]["holm_rejects"] is True
    sharpes = sample.mean(axis=1) / sample.std(axis=1, ddof=1) * DAILY
    assert family["sharpe_std"] == pytest.approx(np.std(sharpes, ddof=1), rel=1e-12)
    assert family["n_rows"] == 33
    assert family["n_psr_95_expected_by_chance"] == pytest.approx(1.65)


def test_a_row_without_a_valid_fold_counts_and_cannot_pass() -> None:
    """A planted row with a track Sharpe ratio of 3.0 and 0 valid folds of 5,
    among 32 noise rows, judged with and without its valid folds.

    Failing inputs: the verdict "clears", or "Holm only" when only the deflated
    ratio is overruled; the row left out, which makes m 32 and moves the others.
    """
    rng = np.random.default_rng(13)
    index = pd.bdate_range("2010-01-04", periods=3400, tz="UTC")
    sample = 0.01 * rng.standard_normal((33, 3400))
    planted = sample[17] - sample[17].mean()
    sample[17] = planted + planted.std(ddof=1) * 3.0 / DAILY
    names = [(f"signal_{i}", "gold") for i in range(33)]
    run = SimpleNamespace(
        failed={},
        run_type=common.PUBLICATION,
        git_sha=COMMIT,
        dirty=False,
        inputs_sha256="0" * 64,
    )

    def judged(planted_folds: int) -> tuple[list[dict], dict, str]:
        first = {}
        for i, name in enumerate(names):
            returns = pd.Series(sample[i], index=index)
            first[name] = {
                "status": common.TESTED,
                "reason": None,
                "valid_folds": planted_folds if i == 17 else 5,
                **common.return_moments(returns),
                "track": {"returns": common.series_to_json(returns)},
            }
        table, family = study.build_table(run, names, first, {})
        report = "\n".join(study.report_lines(run, table, family, []))
        return table, family, report

    valid, family_valid, _ = judged(5)
    table, family, report = judged(0)

    assert valid[17]["sharpe"] == pytest.approx(3.0, abs=1e-9)
    assert (valid[17]["verdict"], valid[17]["reason"]) == (common.CLEARS, None)
    row = table[17]
    assert (row["verdict"], row["reason"]) == (common.NOT_SUPPORTED, "no valid fold")
    assert row["sharpe_needed"] is None
    # It keeps its figures and its place in the count, the spread and Holm's list.
    for name in ("sharpe", "psr", "family_dsr", "family_dsr_effective"):
        assert row[name] == valid[17][name]
    assert row["family_dsr"] >= 0.95 and row["holm_rejects"] is True
    assert family["n_rows"] == 33
    assert (family["n_no_valid_fold"], family_valid["n_no_valid_fold"]) == (1, 0)
    moved = {"n_clears", "n_not_supported", "n_no_valid_fold"}
    assert {k for k in family if family[k] != family_valid[k]} == moved
    assert [r for i, r in enumerate(table) if i != 17] == [
        r for i, r in enumerate(valid) if i != 17
    ]
    assert "| not supported | no valid fold |" in report
    assert "no valid fold: 1." in report


def test_the_needed_sharpe_is_the_one_that_clears() -> None:
    """A row moved to the Sharpe ratio it needed has a DSR of exactly 0.95.

    Adding a constant changes the mean and neither the spread nor the shape.
    Failing input: the needed ratio computed with the standard error of the
    observed ratio, which misses by 0.001 on this skewed series.
    """
    rng = np.random.default_rng(5)
    returns = pd.Series(0.01 * (rng.gamma(2.0, 1.0, 900) - 2.0))
    benchmark = 1.3
    needed = common.sharpe_needed(returns, benchmark)
    shift = needed / DAILY * returns.std() - returns.mean()
    moved = common.probabilistic_sharpe_ratio(returns + shift, benchmark)
    assert moved == pytest.approx(0.95, abs=1e-9)


def test_holm_stops_at_the_first_failure() -> None:
    """Failing input: 0.04 compared with 5% and not with 5% / 2."""
    assert common.holm_rejects([0.04, 0.001, 0.03]) == [False, True, False]
    assert common.holm_rejects([0.04, 0.001, 0.02]) == [True, True, True]
    assert common.holm_rejects([float("nan"), 0.001]) == [False, True]
    assert common.holm_rejects([]) == []


def test_effective_rows_count_copies_once() -> None:
    """Three copies of one series and one other are two rows, on common dates.

    Failing input: a count over the union of the dates, or of the columns.
    """
    rng = np.random.default_rng(8)
    index = pd.bdate_range("2015-01-01", periods=600, tz="UTC")
    first, other = (pd.Series(rng.normal(size=600), index=index) for _ in range(2))
    count, days = common.effective_rows([first, first, first.iloc[100:], other])
    assert (count, days) == (2, 500)
    assert common.effective_rows([first]) == (None, 600)


def test_a_family_of_one_is_not_deflated() -> None:
    """Failing input: a standard deviation of one value, which is not a number."""
    decision = common.decide_family([0.8], [0.97], lambda n, sigma: [0.97 - sigma * n])
    assert (decision.n_rows, decision.sharpe_std) == (1, 0.0)
    assert decision.verdicts == [common.CLEARS]


# -- The largest day --------------------------------------------------------------------


def test_the_share_of_the_largest_day() -> None:
    """One day earns 60 of a total of 100.

    Failing input: the share of the gross P&L (60 of 180), and a share given for
    a losing track.
    """
    index = pd.bdate_range("2020-01-01", periods=5, tz="UTC")
    pnl = pd.Series([30.0, -40.0, 60.0, 30.0, 20.0], index=index)
    best = common.largest_day(pnl, pnl / 1000.0)
    assert best["share"] == pytest.approx(0.60)
    assert best["date"] == "2020-01-03"
    rest = pnl.drop(index[2])
    assert best["sharpe_without"] == pytest.approx(rest.mean() / rest.std() * DAILY)

    losing = common.largest_day(pnl - 40.0, pnl / 1000.0)
    assert losing["share"] is None
    assert losing["date"] == "2020-01-03"


# -- What is refused ----------------------------------------------------------------------


def test_refusals(
    store: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """A sweeps folder, no --out, and a checkout with changes.

    Failing input: the September default folder data/sweeps/_honest_dsr.
    """
    for folder in ("data/sweeps/x", "data/sweeps", "data/research/../sweeps/x"):
        assert study.main(["--out", folder]) == common.EXIT_REFUSED
        assert "sweeps" in capsys.readouterr().err
    beside = Path(store.paths["processed_data"]).parent / "sweeps" / "x"
    assert study.main(["--out", str(beside)]) == common.EXIT_REFUSED
    assert not beside.exists()
    with pytest.raises(SystemExit) as stopped:
        study.main([])
    assert stopped.value.code == common.EXIT_REFUSED

    monkeypatch.setattr(common, "code_state", lambda: (COMMIT, True))
    out = tmp_path / "out"
    assert study.main(["--out", str(out)]) == common.EXIT_REFUSED
    assert "--rehearsal" in capsys.readouterr().err
    assert not out.exists()
    assert common.open_run("signal", out, rehearsal=True).run_type == "rehearsal"


def test_a_missing_input_is_refused(store: Config, tmp_path: Path) -> None:
    """Failing input: no positioning file for brent, which gives a flat signal."""
    (Path(store.paths["processed_data"]) / "cot" / "brent.parquet").unlink()
    with pytest.raises(common.StudyRefusedError, match="brent"):
        common.open_run("signal", tmp_path / "out", rehearsal=False)


def test_a_rehearsal_says_so_in_every_output(store: Config, tmp_path: Path) -> None:
    """Failing input: a table without the word, which could be quoted later."""
    out = tmp_path / "out"
    assert study.run_study(out, rehearsal=True, rows=QUICK[:1]) == common.EXIT_OK
    files = [path for path in out.rglob("*") if path.is_file()]
    assert len(files) > 10
    for path in files:
        if path.suffix == ".zip":
            contents = json.loads(zipfile.ZipFile(path).read("contents.json"))
            assert contents["run_type"] == "rehearsal"
        elif path.suffix == ".csv":
            lines = path.read_text(encoding="utf-8").splitlines()
            assert all(line.startswith("rehearsal,") for line in lines[1:]), path
        else:
            assert "rehearsal" in path.read_text(encoding="utf-8"), path


def test_every_table_says_what_its_returns_are(store: Config, tmp_path: Path) -> None:
    """A Sharpe ratio, a P&L or a return never stands without its basis.

    Failing input: a results table without the sentence about roll return. The
    report also says what was not tested, and what a row would have needed.
    """
    out = tmp_path / "out"
    assert study.run_study(out, rows=QUICK[:1]) == common.EXIT_OK
    tables = {path.name for path in out.glob("*.csv")}
    assert {"signal_table.csv", "track_returns.csv", "closes.csv"} < tables
    assert tables_without_basis(out) == []
    for name in ("signal_family.json", "signal_trial_manifests.json"):
        assert read_document(out / name)["returns_basis"] == RETURNS_BASIS
    report = (out / "signal_report.md").read_text(encoding="utf-8")
    assert RETURNS_BASIS in report
    assert "No 12-month trend rule was tested" in report
    assert "Sharpe needed" in report


def test_the_table_takes_the_valid_folds_from_the_report(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two rows through the whole script. On this store the platform reports a
    track without a valid fold for both; the first is given 3 valid folds here.

    Failing input: a row without its fold count, which would be judged by its
    figures alone.
    """
    real = study.WalkForwardValidator.validate

    def validate(self: Any, **kwargs: Any) -> Any:
        report = real(self, **kwargs)
        if (kwargs["strategy_name"], kwargs["asset"]) == QUICK[0]:
            return dataclasses.replace(report, n_folds_valid=3)
        return report

    monkeypatch.setattr(study.WalkForwardValidator, "validate", validate)
    out = tmp_path / "out"
    assert study.run_study(out, rows=QUICK[:2]) == common.EXIT_OK
    table = _rows_of(out / "signal_table.csv")
    judged, barred = table[QUICK[0]], table[QUICK[1]]
    assert (barred["status"], barred["valid_folds"]) == (common.TESTED, "0")
    assert barred["verdict"] == common.NOT_SUPPORTED
    assert barred["reason"] == "no valid fold"
    assert barred["sharpe"] and barred["family_dsr"] and not barred["sharpe_needed"]
    assert (judged["valid_folds"], judged["reason"]) == ("3", "")
    assert judged["verdict"] and judged["sharpe_needed"]
    family = read_document(out / "signal_family.json")["family"]
    assert (family["n_rows"], family["n_no_valid_fold"]) == (2, 1)


def test_block_icir_never_stands_without_its_note(
    store: Config, tmp_path: Path
) -> None:
    """The note stands beside every block ICIR, and the report gives no value.

    Failing input: a table with the ratio and without the sentence.
    """
    out = tmp_path / "out"
    assert study.run_study(out, rows=QUICK[:1]) == common.EXIT_OK
    note = (
        "Block ICIR is not evidence of skill: for a slow signal, noise alone gives "
        "values near -1.3."
    )
    rows = read_table(out / "signal_table.csv")
    assert rows and all(row["block_icir"] for row in rows)
    assert {row["block_icir_note"] for row in rows} == {note}
    report = (out / "signal_report.md").read_text(encoding="utf-8")
    assert note in report
    assert f"{float(rows[0]['block_icir']):.3f}" not in report


# -- Rows, order and counting -------------------------------------------------------------


def test_the_rows_are_the_fixed_list() -> None:
    """39 rows, 33 without carry. Failing input: brent left out of positioning."""
    assert len(study.ROWS) == len(set(study.ROWS)) == 39
    evaluated = [row for row in study.ROWS if row[0] != common.CARRY]
    assert len(evaluated) == 33
    assert ("cot_positioning", "brent") in evaluated
    assert {asset for signal, asset in study.ROWS if signal == "eia_inventory"} == {
        "wti",
        "brent",
    }


def _record_backtest(config: Config, asset: str, strategy: str, params: dict) -> None:
    """Put one finished backtest of a configuration in the tracking store."""
    from src.validation.trials import TrialRegistry

    client = TrialRegistry(config).client
    name = f"{config.mlflow_experiment_prefix}_{asset}"
    experiment = client.get_experiment_by_name(name)
    experiment_id = (
        experiment.experiment_id if experiment else client.create_experiment(name)
    )
    run_id = client.create_run(experiment_id, run_name="earlier").info.run_id
    client.log_param(run_id, "strategy_name", strategy)
    for key, value in params.items():
        client.log_param(run_id, f"param_{key}", value)
    client.set_terminated(run_id, status="FINISHED")


def test_phase_two_counts_the_grid_of_phase_one(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store with one recorded configuration, 40, and a grid of three.

    Before phase 1 the trial set holds 40 and the default 20; after it, also 55
    and 100. The script's order must give the larger count, read by a registry
    that was made after the last row of phase 1. Failing inputs: phase 2 first,
    and one registry object for both phases.
    """
    row = ("donchian_breakout", "silver")
    _record_backtest(store, row[1], row[0], {"channel_period": 40})
    events: list[tuple[str, int]] = []
    made: list[Any] = []
    real_registry = study.trials.TrialRegistry
    real_first, real_second = study.phase_one_row, study.phase_two_row

    def registry(*args: Any, **kwargs: Any) -> Any:
        made.append(real_registry(*args, **kwargs))
        events.append(("registry", id(made[-1])))
        return made[-1]

    def first(run: Any, used: Any, *rest: Any) -> dict:
        events.append(("phase1", id(used)))
        return real_first(run, used, *rest)

    def second(run: Any, used: Any, *rest: Any) -> dict:
        events.append(("phase2", id(used)))
        return real_second(run, used, *rest)

    monkeypatch.setattr(study.trials, "TrialRegistry", registry)
    before = real_second(
        common.open_run("signal", tmp_path / "before", False),
        real_registry(store),
        *row,
    )
    monkeypatch.setattr(study, "phase_one_row", first)
    monkeypatch.setattr(study, "phase_two_row", second)
    assert study.run_study(tmp_path / "out", rows=[row]) == common.EXIT_OK

    counts = before["manifest"]["counts"]
    assert (counts["raw"], counts["distinct"]) == (1, 2)
    manifests = read_document(tmp_path / "out" / "signal_trial_manifests.json")
    after = manifests["manifests"]["phase2/donchian_breakout/silver"]
    assert after["counts"]["distinct"] == counts["distinct"] + 2
    assert {trial["params"]["channel_period"] for trial in after["trials"]} == {
        20,
        40,
        55,
        100,
    }
    kinds = [kind for kind, _ in events]
    last_first, only_second = kinds.index("phase1"), kinds.index("phase2")
    assert kinds[last_first + 1 : only_second] == ["registry"]
    assert events[only_second][1] == events[last_first + 1][1]
    assert events[only_second][1] != events[last_first][1]


def test_a_second_run_gives_the_same_table(store: Config, tmp_path: Path) -> None:
    """The study twice on one store, into two folders.

    Failing input: a run id or a date in the grid hash, which makes the second
    run a second procedure (N = 2) and moves nothing else.
    """
    tables = []
    for name in ("one", "two"):
        out = tmp_path / name
        assert study.run_study(out, rows=QUICK) == common.EXIT_OK
        tables.append(table_bytes(out))
        for signal, asset in QUICK:
            stored = read_document(
                out / "rows/signal" / f"phase1__{signal}__{asset}.json"
            )
            assert stored["result"]["n_walk_forward_procedures"] == 1
        assert not read_document(out / "signal_manifest.json")["reused"]
    assert tables[0] == tables[1]
    table = _rows_of(tmp_path / "one" / "signal_table.csv")
    assert [row["status"] for row in table.values()] == ["tested"] * 3


def test_a_failed_cell_is_named_and_the_rest_is_written(
    store: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """The second of three rows raises.

    Failing input: the September portfolio script, which caught every error,
    wrote its report and left with exit code 0.
    """
    real = study.phase_one_row
    started: list[str] = []

    def phase_one_row(run: Any, registry: Any, signal: str, asset: str) -> dict:
        if signal == "cot_positioning":
            raise RuntimeError("planted")
        return real(run, registry, signal, asset)

    monkeypatch.setattr(study, "phase_one_row", phase_one_row)
    monkeypatch.setattr(study, "phase_two_row", lambda *a: started.append("phase2"))
    out = tmp_path / "out"

    assert study.run_study(out, rows=QUICK) == common.EXIT_FAILED_CELL

    assert "phase1/cot_positioning/copper: RuntimeError: planted" in (
        capsys.readouterr().err
    )
    assert started == []
    table = _rows_of(out / "signal_table.csv")
    failed = table[("cot_positioning", "copper")]
    assert (failed["status"], failed["sharpe"]) == ("failed", "")
    for signal, asset in (QUICK[0], QUICK[2]):
        assert float(table[(signal, asset)]["sharpe"])
        # The family is not known without the failed row, so nobody is judged.
        assert table[(signal, asset)]["verdict"] == ""
    assert read_document(out / "signal_family.json")["family"]["status"] == "incomplete"
    manifest = read_document(out / "signal_manifest.json")
    assert manifest["complete"] is False
    assert list(manifest["failed"]) == ["phase1/cot_positioning/copper"]


def test_a_result_is_reused_only_for_equal_code_and_inputs(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same folder again: as it was, at another commit, on other data.

    Failing input: the September study, which reused any file with the right
    name.
    """
    row = QUICK[0]
    out = tmp_path / "out"
    calls: list[str] = []
    real = study.phase_one_row

    def counted(run: Any, registry: Any, signal: str, asset: str) -> dict:
        calls.append(run.git_sha[:1])
        return real(run, registry, signal, asset)

    monkeypatch.setattr(study, "phase_one_row", counted)

    def again() -> list[str]:
        calls.clear()
        assert study.run_study(out, rows=[row]) == common.EXIT_OK
        return list(calls)

    assert again() == ["a"]
    first = table_bytes(out)
    assert again() == []
    assert table_bytes(out) == first
    assert (
        "phase1/donchian_breakout/silver"
        in (read_document(out / "signal_manifest.json")["reused"])
    )

    monkeypatch.setattr(common, "code_state", lambda: ("b" * 40, False))
    assert again() == ["b"]
    assert again() == []
    path = Path(store.paths["processed_data"]) / "continuous" / "silver.parquet"
    prices = pd.read_parquet(path)
    prices.iloc[-1, prices.columns.get_loc("close")] *= 1.01
    prices.to_parquet(path)
    assert again() == ["b"]

    # A checkout with changes has no name for its code: nothing is reused.
    monkeypatch.setattr(common, "code_state", lambda: ("b" * 40, True))
    calls.clear()
    for _ in range(2):
        assert study.run_study(out, rehearsal=True, rows=[row]) == common.EXIT_OK
    assert calls == ["b", "b"]


def test_rows_of_another_store_do_not_enter_phase_two(
    store: Config, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """Rows of phase 1 are reused while the tracking store was replaced.

    Failing input: a phase 2 that goes on and counts one trial, not three.
    """
    out, row = tmp_path / "out", QUICK[0]
    assert study.run_study(out, rows=[row]) == common.EXIT_OK
    store._config["mlflow"]["tracking_uri"] = (tmp_path / "another").as_uri()
    assert study.run_study(out, rows=[row]) == common.EXIT_FAILED_CELL
    assert "not in the tracking store" in capsys.readouterr().err


# -- Carry ----------------------------------------------------------------------------------


def _names(value: Any) -> set[str]:
    """Every name in a nested JSON value."""
    if isinstance(value, dict):
        return set(value) | {n for item in value.values() for n in _names(item)}
    if isinstance(value, list):
        return {n for item in value for n in _names(item)}
    return set()


def test_carry_is_listed_and_not_evaluated(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Carry on gold with a curve on about 100 dates, placed so that the
    platform finds a track with a Sharpe ratio.

    The row is not testable, no output holds a performance figure for it, and m
    is the same as without the row. Failing input: that Sharpe ratio in the
    table, which also raises m from 2 to 3.
    """
    add_contracts(store, "gold", trading_days()[950:1050])
    seen: list[Any] = []
    real = study.WalkForwardValidator.validate

    def validate(self: Any, **kwargs: Any) -> Any:
        report = real(self, **kwargs)
        if kwargs["strategy_name"] == common.CARRY:
            seen.append(report)
        return report

    monkeypatch.setattr(study.WalkForwardValidator, "validate", validate)
    out, without = tmp_path / "with", tmp_path / "without"
    rows = [*QUICK[:2], (common.CARRY, "gold")]
    assert study.run_study(out, rows=rows) == common.EXIT_OK
    assert study.run_study(without, rows=rows[:2]) == common.EXIT_OK

    assert len(seen) == 1 and seen[0].status == "ok"
    assert math.isfinite(seen[0].outsample_sharpe)
    row = _rows_of(out / "signal_table.csv")[(common.CARRY, "gold")]
    assert row["status"] == common.NOT_TESTABLE
    assert 95 <= int(row["valid_curve_dates"]) <= 110
    described = {
        *("run_type", "signal", "asset", "status", "reason", "bars", "first_bar"),
        *("last_bar", "valid_folds", "requested_folds", "valid_curve_dates"),
        "returns_basis",
    }
    assert {name for name, value in row.items() if value} <= described

    stored = read_document(out / "rows/signal/phase1__carry__gold.json")
    performance = ("sharpe", "psr", "dsr", "return", "pnl", "ic", "track")
    assert not [
        name
        for name in _names(stored["result"])
        if any(name == word or name.startswith(f"{word}_") for word in performance)
    ]
    manifests = read_document(out / "signal_trial_manifests.json")["manifests"]
    assert not [name for name in manifests if common.CARRY in name]
    for name in ("track_returns.csv", "in_sample_returns.csv"):
        assert common.CARRY not in {r["signal"] for r in read_table(out / name)}
    families = [
        read_document(folder / "signal_family.json")["family"]
        for folder in (out, without)
    ]
    assert families[0] == families[1]
    assert families[0]["n_rows"] == 2


# -- One configuration, one figure -------------------------------------------------------------


def test_rsi_positions_equal_the_backtest_path(store: Config, tmp_path: Path) -> None:
    """RSI 14 at 30/70 on synthetic WTI, in the study and as a backtest.

    The grid holds that one point, so every fold trades it. Failing input: the
    September study, which replaced the position constructor with its own
    threshold rule: it leaves a position at 30 or 70 and not at 50.
    """
    from api import state
    from api.models import BacktestLaunchRequest
    from api.routers.backtests import _run_backtest_task

    params = dict(store.strategies["rsi_reversion"])
    store.strategies["wfo_grid"]["rsi_reversion"] = [[{"period": params["period"]}]]
    out = tmp_path / "out"
    assert study.run_study(out, rows=[("rsi_reversion", "wti")]) == common.EXIT_OK

    state.register("poll_study")
    request = BacktestLaunchRequest(
        asset="wti", strategy="rsi_reversion", params=params
    )
    _run_backtest_task("poll_study", request)
    assert state.get("poll_study")["status"] == "complete", state.get("poll_study")
    (folder,) = Path(store.paths["runs"]).glob("*_rsi_reversion_wti")
    backtest = pd.read_parquet(folder / "positions.parquet")["position"]

    held = {
        row["date"]: float(row["position"])
        for row in read_table(out / "track_returns.csv")
    }
    expected = {
        stamp.date().isoformat(): value
        for stamp, value in backtest.items()
        if stamp.date().isoformat() in held
    }
    assert len(held) == 330
    assert held == expected
    assert {np.sign(value) for value in held.values()} == {-1.0, 0.0, 1.0}


def test_reported_choices_must_give_the_reported_track(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report whose fold names another parameter than the one it traded.

    Failing input: a study that copies the report's Sharpe ratio unchecked.
    """
    import dataclasses

    real = study.WalkForwardValidator.validate

    def validate(self: Any, **kwargs: Any) -> Any:
        report = real(self, **kwargs)
        other = {"channel_period": 21}
        report.folds[2] = dataclasses.replace(report.folds[2], chosen_parameters=other)
        return report

    monkeypatch.setattr(study.WalkForwardValidator, "validate", validate)
    out = tmp_path / "out"
    assert study.run_study(out, rows=[QUICK[0]]) == common.EXIT_FAILED_CELL
    (why,) = read_document(out / "signal_manifest.json")["failed"].values()
    assert "do not give the reported track" in why


def test_the_earlier_winners_keep_their_parameters(
    store: Config, tmp_path: Path
) -> None:
    """The September winner of one strategy is run as it was recorded.

    Failing input: the configured default (channel 20) in its place, or the
    figures of the best configuration of phase 2.
    """
    from src.validation.trials import backtest_returns

    assert len(study.EARLIER_CONFIGURATIONS) == 8
    out = tmp_path / "out"
    rows = [QUICK[0], (common.CARRY, "natural_gas")]
    assert study.run_study(out, rows=rows) == common.EXIT_OK
    earlier = _rows_of(out / "earlier_configurations.csv")
    donchian = earlier[QUICK[0]]
    assert json.loads(donchian["parameters"]) == {"channel_period": 40}
    ohlcv = pd.read_parquet(
        Path(store.paths["processed_data"]) / "continuous" / "silver.parquet"
    )
    returns, _ = backtest_returns(
        "silver", "donchian_breakout", {"channel_period": 40}, ohlcv, store
    )
    assert float(donchian["sharpe"]) == common.annual_sharpe(returns)
    assert donchian["view"] == "in_sample"
    carry = earlier[(common.CARRY, "natural_gas")]
    assert (carry["status"], carry["sharpe"]) == (common.NOT_TESTABLE, "")


# -- The bundle ------------------------------------------------------------------------------


class Reader:
    """Recomputes the study's figures from the zip alone, with other code.

    It uses the csv module, numpy and scipy, and nothing from src or scripts.
    """

    def __init__(self, path: Path) -> None:
        self.bundle = zipfile.ZipFile(path)

    def rows(self, name: str) -> list[dict[str, str]]:
        text = io.TextIOWrapper(self.bundle.open(name), encoding="utf-8", newline="")
        return list(csv.DictReader(text))

    def series(
        self, name: str, keep: Callable[[dict[str, str]], tuple], column: str
    ) -> dict[tuple, np.ndarray]:
        found: dict[tuple, list[float]] = {}
        for row in self.rows(name):
            found.setdefault(keep(row), []).append(float(row[column] or "nan"))
        return {key: np.array(values) for key, values in found.items()}

    @staticmethod
    def psr(returns: np.ndarray, benchmark: float) -> tuple[float, float]:
        ratio = returns.mean() / returns.std(ddof=1)
        g3 = stats.skew(returns, bias=False)
        g4 = stats.kurtosis(returns, bias=False) + 3.0
        spread = 1.0 - g3 * ratio + (g4 - 1.0) / 4.0 * ratio**2
        z = (ratio - benchmark / DAILY) / math.sqrt(spread / (len(returns) - 1))
        return ratio * DAILY, float(stats.norm.cdf(z))

    @staticmethod
    def benchmark(sharpes: list[float], n: int) -> float:
        gamma = 0.5772156649015329
        top = stats.norm.ppf([1.0 - 1.0 / n, 1.0 - 1.0 / (n * math.e)])
        spread = np.std(sharpes, ddof=1)
        return float(spread * ((1.0 - gamma) * top[0] + gamma * top[1]))


def test_the_bundle_alone_reproduces_every_figure(
    store: Config, tmp_path: Path
) -> None:
    """Every Sharpe, PSR, family DSR and IC from the zip, to 1e-9.

    Failing inputs: returns rounded to 6 digits, and a track that is missing.
    """
    out = tmp_path / "out"
    assert study.run_study(out, rows=QUICK) == common.EXIT_OK
    reader = Reader(out / common.BUNDLE_NAME)
    key = lambda row: (row["signal"], row["asset"])  # noqa: E731
    tracks = reader.series("track_returns.csv", key, "return")
    table = {key(row): row for row in reader.rows("signal_table.csv")}
    assert set(tracks) == set(table) == set(QUICK)

    sharpes = [Reader.psr(tracks[name], 0.0)[0] for name in table]
    benchmark = Reader.benchmark(sharpes, len(table))
    for name, row in table.items():
        sharpe, psr = Reader.psr(tracks[name], 0.0)
        assert float(row["sharpe"]) == pytest.approx(sharpe, abs=1e-9)
        assert float(row["psr"]) == pytest.approx(psr, abs=1e-9)
        deflated = Reader.psr(tracks[name], benchmark)[1]
        assert float(row["family_dsr"]) == pytest.approx(deflated, abs=1e-9)

    # The in-sample view: returns of the best configuration, trials from the
    # manifest.
    manifests = json.loads(reader.bundle.read("signal_trial_manifests.json"))
    best = reader.series(
        "in_sample_returns.csv", lambda row: (row["part"], *key(row)), "return"
    )
    for name, row in table.items():
        trials = manifests["manifests"]["/".join(("phase2", *name))]["trials"]
        # A configuration that never trades counts as a trial with a ratio of 0.
        unique = [t["sharpe"] or 0.0 for t in trials if t["duplicate_of"] is None]
        limit = Reader.benchmark(unique, len(unique))
        sharpe, deflated = Reader.psr(best[("phase2", *name)], limit)
        assert float(row["in_sample_sharpe"]) == pytest.approx(sharpe, abs=1e-9)
        assert float(row["in_sample_dsr_unique"]) == pytest.approx(deflated, abs=1e-9)

    closes = reader.series("closes.csv", lambda row: row["asset"], "close")
    signals = reader.series("raw_signals.csv", key, "raw_signal")
    for name, row in table.items():
        close = closes[name[1]]
        known = np.isfinite(signals[name][:-1])
        ahead = (np.diff(close) / np.abs(close[:-1]))[known]
        score = signals[name][:-1][known]
        ic = np.corrcoef(score, ahead)[0, 1]
        rank = stats.spearmanr(score, ahead).statistic
        assert float(row["ic"]) == pytest.approx(ic, abs=1e-9)
        assert float(row["rank_ic"]) == pytest.approx(rank, abs=1e-9)


def test_the_bundle_never_mixes_two_runs(tmp_path: Path) -> None:
    """A folder that also holds the outputs of another commit.

    Failing input: every manifest in the folder taken into the zip.
    """
    identity = {"inputs_sha256": "i", "run_type": "publication", "complete": True}
    for name, sha in (("signal", "new"), ("portfolio", "old")):
        (tmp_path / f"{name}.csv").write_text(name, encoding="utf-8")
        manifest = {
            **identity,
            "study": name,
            "git_sha": sha,
            "files": {f"{name}.csv": common._sha256(name.encode())},
        }
        common.write_json(tmp_path / f"{name}_manifest.json", manifest)
    current = {**identity, "git_sha": "new"}
    assert common.write_bundle(tmp_path, current) == ["signal"]
    names = zipfile.ZipFile(tmp_path / common.BUNDLE_NAME).namelist()
    assert "portfolio.csv" not in names and "signal.csv" in names

    (tmp_path / "signal.csv").write_text("changed", encoding="utf-8")
    with pytest.raises(common.StudyMismatchError, match="changed"):
        common.write_bundle(tmp_path, current)


def test_an_interrupted_write_leaves_the_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing input: a file opened for writing in place, then cut off."""
    target = tmp_path / "row.json"
    common.write_json(target, {"value": 1})

    def stop(descriptor: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(common, "os", SimpleNamespace(fsync=stop, replace=None))
    with pytest.raises(OSError, match="disk full"):
        common.write_json(target, {"value": 2})
    assert read_document(target) == {"value": 1}
    assert [path.name for path in tmp_path.iterdir()] == ["row.json"]


def test_the_script_replaces_nothing_in_the_platform() -> None:
    """No method is assigned over, and the data-root variable is not named.

    Failing input: the September script, which assigned DataLoader.load and
    PositionSignalConstructor.build.
    """
    assert platform_overrides(common) == platform_overrides(study) == []


@pytest.mark.slow
def test_the_whole_study_runs(store: Config, tmp_path: Path) -> None:
    """All 39 rows, twice on one store. Failing input: any row that cannot run."""
    add_contracts(store, "gold", trading_days()[950:1050])
    for name in ("one", "two"):
        assert study.run_study(tmp_path / name) == common.EXIT_OK
    one, two = (
        (tmp_path / name / "signal_table.csv").read_bytes() for name in ("one", "two")
    )
    assert one == two
    table = read_table(tmp_path / "one" / "signal_table.csv")
    assert len(table) == 39
    assert sum(row["status"] == common.NOT_TESTABLE for row in table) >= 6
    earlier = read_table(tmp_path / "one" / "earlier_configurations.csv")
    assert len(earlier) == 8
