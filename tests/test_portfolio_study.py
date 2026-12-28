"""Tests of the portfolio study and the canonical books.

Every test names an input on which a wrong version fails. All data is synthetic
and small; no stored data and no live tracking store is read.
"""

from __future__ import annotations

import csv
import io
import json
import math
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from scipy import stats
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
study = load_study("portfolio_study")

DAILY = math.sqrt(252.0)
EMA = tuple(("ema_crossover", sizer) for sizer in study.SIZERS)
SPREAD = tuple(("wti_brent_spread", sizer) for sizer in study.SIZERS)
CARRY = tuple((common.CARRY, sizer) for sizer in study.SIZERS)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    return small_store(tmp_path, monkeypatch)


def _rows_of(path: Path) -> dict[tuple[str, str], dict[str, str]]:
    return {(row["signal"], row["sizer"]): row for row in read_table(path)}


def _recorded_runs(config: Config) -> int:
    """Runs in the tracking store, over all experiments."""
    root = Path(config.paths["processed_data"]).parent / "mlruns"
    return sum(1 for _ in root.glob("*/*/meta.yaml"))


@pytest.fixture
def finished(store: Config, tmp_path: Path) -> SimpleNamespace:
    """One complete run on three signals, carry included."""
    add_contracts(store, "gold", trading_days()[-120:])
    out = tmp_path / "out"
    assert study.run_study(out, rows=[*EMA, *SPREAD, *CARRY]) == common.EXIT_OK
    return SimpleNamespace(out=out, config=store)


def test_the_script_replaces_nothing_in_the_platform() -> None:
    """Failing input: a script that assigns over a method of a platform class."""
    assert platform_overrides(study) == []


def test_the_rows_are_eight_signals_by_two_sizers() -> None:
    """Failing input: a study that leaves out the signal with the fewest assets."""
    assert len(study.ROWS) == len(set(study.ROWS)) == 16
    assert len({signal for signal, _ in study.ROWS}) == 8


def test_the_volatility_target_is_the_one_in_the_script(
    finished: SimpleNamespace,
) -> None:
    """The configuration says 0.15 and every output says 0.01.

    Failing input: the September script, which read the configured value and so
    held positions fifteen times as large.
    """
    assert finished.config.sizing["target_annual_vol"] == 0.15
    table = _rows_of(finished.out / "portfolio_table.csv")
    for (_, sizer), row in table.items():
        settings = json.loads(row["sizer_settings"])
        if sizer == study.SCALED:
            assert settings["target_annual_vol"] == 0.01
        else:
            assert settings == {"notional_usd": 100_000.0, "sizer": "fixed_notional"}
    books = read_document(finished.out / "canonical_books.json")["books"]
    assert books[study.SCALED]["sizer_settings"]["target_annual_vol"] == 0.01

    # Not only the label: 1% of an account near 1,000,000 over at least the 5%
    # volatility floor cannot exceed 0.2 of the account.
    held = [
        abs(float(row["position"]))
        for row in read_table(finished.out / "canonical_asset_days.csv")
        if row["sizer"] == study.SCALED
    ]
    assert 0.0 < max(held) < 0.25 * study.CAPITAL_PER_ASSET_USD


def test_the_study_writes_no_run_and_the_books_do(
    store: Config, tmp_path: Path
) -> None:
    """Part 1 leaves the tracking store and the runs folder alone.

    Failing input: a study that logs its rows, which later count as trials.
    """
    runs = Path(store.paths["runs"])
    run = common.open_run("portfolio", tmp_path / "out", rehearsal=False)
    study.portfolio_rows(run, [*EMA, *SPREAD])
    assert run.failed == {}
    assert _recorded_runs(store) == 0
    assert not runs.exists() or not any(runs.iterdir())

    books = study.canonical_books(run)
    assert set(books) == set(study.SIZERS)
    assert _recorded_runs(store) == 12  # six assets under two sizers
    for sizer, book in books.items():
        folder = runs / book["run_id"]
        summary = read_document(folder / "portfolio_summary.json")
        assert summary["assets"] == list(common.ASSETS), sizer
        assert summary["git_sha"] == COMMIT[:8]
        for asset_run in summary["asset_run_ids"].values():
            stored = read_document(runs / asset_run / "params.json")
            assert stored["sizing"] == book["sizer_settings"]


def test_a_book_and_its_row_are_one_figure(
    finished: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EMA 50/200 through the route and in the table: the same daily P&L.

    Failing input: a route that sizes with another notional, planted below.
    """
    books = read_document(finished.out / "canonical_books.json")["books"]
    table = _rows_of(finished.out / "portfolio_table.csv")
    for sizer in study.SIZERS:
        shown = books[sizer]["summary"]["portfolio_metrics"]["sharpe"]
        row = table[("ema_crossover", sizer)]
        assert float(row["sharpe"]) == pytest.approx(shown, abs=1e-12)

    monkeypatch.setattr(study, "FIXED_NOTIONAL_USD", 100_000.0)
    real = study.launch_canonical

    def other_notional(run: Any, sizer: str) -> dict:
        monkeypatch.setattr(study, "FIXED_NOTIONAL_USD", 90_000.0)
        try:
            return real(run, sizer)
        finally:
            monkeypatch.setattr(study, "FIXED_NOTIONAL_USD", 100_000.0)

    monkeypatch.setattr(study, "launch_canonical", other_notional)
    out = tmp_path / "other"
    assert study.run_study(out, rows=EMA) == common.EXIT_FAILED_CELL
    failed = read_document(out / "portfolio_manifest.json")["failed"]
    assert list(failed) == ["check/ema_crossover/fixed_notional"]


def test_a_skipped_asset_fails_the_study(
    store: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """The runner drops copper from the EMA book and goes on with five assets.

    Failing input: a study that takes the five-asset book as the six-asset row,
    and the September script, which left with exit code 0 when every row failed.
    """
    real = study.MultiAssetRunner._run_single_asset

    def one_asset(self: Any, asset: str, strategy_name: str, **rest: Any) -> Any:
        if asset == "copper" and strategy_name == "ema_crossover":
            raise RuntimeError("planted")
        return real(self, asset=asset, strategy_name=strategy_name, **rest)

    monkeypatch.setattr(study.MultiAssetRunner, "_run_single_asset", one_asset)
    monkeypatch.setattr(study, "canonical_books", lambda run: {})
    out = tmp_path / "out"
    assert study.run_study(out, rows=[EMA[0], SPREAD[0]]) == common.EXIT_FAILED_CELL
    message = capsys.readouterr().err
    assert "row/ema_crossover/fixed_notional" in message and "copper" in message
    table = _rows_of(out / "portfolio_table.csv")
    assert table[EMA[0]]["status"] == common.FAILED
    assert float(table[SPREAD[0]]["sharpe"]) and table[SPREAD[0]]["verdict"] == ""


def test_a_failed_launch_fails_the_study(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route cannot write the risk file, logs it and says complete.

    Failing input: a study that trusts the status of the launch.
    """

    def refuse(*arguments: Any, **options: Any) -> None:
        raise OSError("planted")

    monkeypatch.setattr("src.performance.portfolio.save_risk_report", refuse)
    out = tmp_path / "out"
    assert study.run_study(out, rows=[SPREAD[0]]) == common.EXIT_FAILED_CELL
    failed = read_document(out / "portfolio_manifest.json")["failed"]
    assert set(failed) == {f"canonical/ema_crossover/{s}" for s in study.SIZERS}
    assert all("portfolio_risk.json" in why for why in failed.values())


def test_a_book_of_another_commit_is_not_published(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run record names a commit that is not the one of the study.

    Failing input: a publication run started in a folder that is no checkout, or
    in another one. A rehearsal may do that, because nothing is quoted from it.
    """
    versions = {"pandas": "0"}  # an empty map would make the writer ask git again
    record = {
        "git_sha": "unknown",
        "dirty_flag": False,
        "package_versions": versions,
    }
    monkeypatch.setattr("src.performance.portfolio.capture", lambda: dict(record))
    out = tmp_path / "out"
    assert study.run_study(out, rows=[SPREAD[0]]) == common.EXIT_FAILED_CELL
    failed = read_document(out / "portfolio_manifest.json")["failed"]
    assert all("names commit unknown" in why for why in failed.values())
    rehearsal = tmp_path / "rehearsal"
    code = study.run_study(rehearsal, rehearsal=True, rows=[SPREAD[0]])
    assert code == common.EXIT_OK


def test_books_are_reused_while_their_record_exists(
    finished: SimpleNamespace,
) -> None:
    """A second run launches nothing and writes the same tables; a deleted record
    is launched again.

    Failing input: a second pair of books at every resume, assets in another
    order when a row comes from its file, and a stored result that points at a
    run folder which is gone.
    """
    tables = table_bytes(finished.out)
    runs = Path(finished.config.paths["runs"])
    rows = [*EMA, *SPREAD, *CARRY]

    def books() -> dict[str, str]:
        assert study.run_study(finished.out, rows=rows) == common.EXIT_OK
        stored = read_document(finished.out / "canonical_books.json")["books"]
        return {sizer: book["run_id"] for sizer, book in stored.items()}

    first = books()
    count = len(list(runs.iterdir()))
    assert books() == first
    assert table_bytes(finished.out) == tables
    assert len(list(runs.iterdir())) == count
    shutil.rmtree(runs / first[study.FIXED])
    second = books()
    assert second[study.SCALED] == first[study.SCALED]
    assert second[study.FIXED] != first[study.FIXED]


def test_carry_is_listed_without_a_book(finished: SimpleNamespace) -> None:
    """Failing input: a carry Sharpe ratio in the table, and N = 6 and not 4."""
    table = _rows_of(finished.out / "portfolio_table.csv")
    for name in CARRY:
        row = table[name]
        assert row["status"] == common.NOT_TESTABLE
        assert "gold 1" in row["reason"] and "silver 0" in row["reason"]
        assert {column for column, value in row.items() if value} == {
            *("run_type", "signal", "sizer", "status", "reason"),
            *("sizer_settings", "parameters", "assets", "returns_basis"),
        }
    family = read_document(finished.out / "portfolio_family.json")["family"]
    assert family["n_rows"] == 4
    signals = {row["signal"] for row in read_table(finished.out / "portfolio_pnl.csv")}
    assert signals == {"ema_crossover", "wti_brent_spread"}


def test_every_table_says_what_its_returns_are(finished: SimpleNamespace) -> None:
    """Failing input: a P&L, Sharpe or VaR table without the sentence."""
    tables = {path.name for path in finished.out.glob("*.csv")}
    assert {"portfolio_pnl.csv", "var_steps.csv", "regime_days.csv"} < tables
    assert tables_without_basis(finished.out) == []
    books = read_document(finished.out / "canonical_books.json")
    assert books["returns_basis"] == RETURNS_BASIS
    report = (finished.out / "portfolio_report.md").read_text(encoding="utf-8")
    assert RETURNS_BASIS in report
    assert "No 12-month trend rule was tested" in report


def test_the_two_parts_of_the_sample() -> None:
    """Twenty days: fourteen and six. Failing input: a cut by calendar time."""
    index = pd.DatetimeIndex(
        [*pd.bdate_range("2020-01-01", periods=19), pd.Timestamp("2025-01-01")]
    )
    values = np.random.default_rng(1).normal(0.1, 1.0, size=20)
    returns = pd.Series(values, index=index)
    split = study.split_sharpes(returns)
    parts = (("first_70_percent", values[:14]), ("last_30_percent", values[14:]))
    for name, part in parts:
        expected = part.mean() / part.std(ddof=1) * DAILY
        assert split[f"sharpe_{name}"] == pytest.approx(expected, rel=1e-12)
    assert split["last_part_starts"] == index[14].date()


def test_var_changes_one_step_at_a_time(finished: SimpleNamespace) -> None:
    """The two computed steps differ by the quantile and share the P&L.

    Failing input: the old quantile on the old alignment, or the last step taken
    from anything but the figure the platform shows.
    """
    steps = read_table(finished.out / "var_steps.csv")
    assert [row["step"] for row in steps] == [
        "published",
        "before",
        "new alignment, old quantile",
        "new alignment, new quantile",
    ]
    assert (steps[0]["var_99"], steps[0]["var_95"]) == ("44490.0", "")
    assert steps[1]["var_99"] == "44672.31"
    pnl = np.array(
        [
            float(row["pnl"])
            for row in read_table(finished.out / "portfolio_pnl.csv")
            if (row["signal"], row["sizer"]) == EMA[0]
        ]
    )[-252:]
    ordered = np.sort(pnl)
    # Linear: position 0.01 * 251 from zero. New: 0.01 * 253 from one.
    old = ordered[2] + 0.51 * (ordered[3] - ordered[2])
    new = ordered[1] + 0.53 * (ordered[2] - ordered[1])
    assert float(steps[2]["var_99"]) == pytest.approx(-old, rel=1e-9)
    assert float(steps[3]["var_99"]) == pytest.approx(-new, rel=1e-9)
    risk = read_document(finished.out / "canonical_books.json")["books"][study.FIXED][
        "risk"
    ]
    assert float(steps[3]["es_99"]) == risk["portfolio_es_99"]

    changed = {**risk, "portfolio_var_99": risk["portfolio_var_99"] + 0.01}
    index = pd.bdate_range("2020-01-01", periods=len(pnl), tz="UTC")
    with pytest.raises(common.StudyMismatchError, match="var_99"):
        study.var_steps(pd.Series(pnl, index=index), changed)


def test_regime_days_are_the_platforms_counts(finished: SimpleNamespace) -> None:
    """Gold has a curve on the last 120 days, the other assets on none.

    Failing input: the September regime scripts, which called a day without a
    curve "flat"; and any performance figure per regime.
    """
    from src.analytics.regime_attribution import RegimeAttributionEngine

    table = {row["asset"]: row for row in read_table(finished.out / "regime_days.csv")}
    assert set(table["gold"]) == {
        *("run_type", "asset", "days", "contango", "backwardation", "flat"),
        *("insufficient", "insufficient_share"),
    }
    gold = table["gold"]
    index = trading_days().tz_localize("UTC")
    flat = pd.Series(0.0, index=index)
    result = SimpleNamespace(
        run_id="r", strategy_name="s", pnl_series=flat, equity_curve=flat, trades=[]
    )
    report = RegimeAttributionEngine(finished.config).compute(result, "gold")
    for regime, metrics in report.regime_metrics.items():
        name = regime.rsplit(".", 1)[-1].lower()
        assert int(gold[name]) == metrics.n_days, regime
    known = report.total_days_with_regime
    assert 100 <= known <= 125
    assert int(gold["insufficient"]) == len(index) - known
    assert float(table["silver"]["insufficient_share"]) == 1.0
    assert table["silver"]["flat"] == "0"


def test_the_bundle_holds_both_studies_and_reproduces_the_books(
    finished: SimpleNamespace,
) -> None:
    """Sharpe, PSR, family DSR and VaR exceptions from the zip, to 1e-9.

    The reader uses csv, numpy and scipy only. Failing inputs: P&L rounded to
    cents, and a bundle written before the second study.
    """
    signal = load_study("signal_study")
    rows = [("donchian_breakout", "silver")]
    assert signal.run_study(finished.out, rows=rows) == common.EXIT_OK
    bundle = zipfile.ZipFile(finished.out / common.BUNDLE_NAME)
    contents = json.loads(bundle.read("contents.json"))
    assert contents["studies"] == ["portfolio", "signal"]
    assert set(contents["files"]) | {"contents.json"} == set(bundle.namelist())

    def read(name: str) -> list[dict[str, str]]:
        text = io.TextIOWrapper(bundle.open(name), encoding="utf-8", newline="")
        return list(csv.DictReader(text))

    daily: dict[tuple[str, str], list[float]] = {}
    for row in read("portfolio_pnl.csv"):
        daily.setdefault((row["signal"], row["sizer"]), []).append(float(row["pnl"]))
    table = {
        (row["signal"], row["sizer"]): row
        for row in read("portfolio_table.csv")
        if row["status"] == "tested"
    }
    assert set(daily) == set(table) and len(table) == 4

    def figures(name: tuple[str, str], benchmark: float) -> tuple[float, float]:
        returns = np.array(daily[name]) / float(table[name]["capital_usd"])
        ratio = returns.mean() / returns.std(ddof=1)
        g3 = stats.skew(returns, bias=False)
        g4 = stats.kurtosis(returns, bias=False) + 3.0
        spread = 1.0 - g3 * ratio + (g4 - 1.0) / 4.0 * ratio**2
        z = (ratio - benchmark / DAILY) / math.sqrt(spread / (len(returns) - 1))
        return ratio * DAILY, float(stats.norm.cdf(z))

    n = len(table)
    gamma = 0.5772156649015329
    top = stats.norm.ppf([1.0 - 1.0 / n, 1.0 - 1.0 / (n * math.e)])
    sigma = np.std([figures(name, 0.0)[0] for name in table], ddof=1)
    benchmark = sigma * ((1.0 - gamma) * top[0] + gamma * top[1])
    for name, row in table.items():
        sharpe, psr = figures(name, 0.0)
        assert float(row["sharpe"]) == pytest.approx(sharpe, abs=1e-9)
        assert float(row["psr"]) == pytest.approx(psr, abs=1e-9)
        assert float(row["family_dsr"]) == pytest.approx(
            figures(name, benchmark)[1], abs=1e-9
        )

    for row in read("portfolio_var_backtest.csv"):
        pnl = np.array(daily[(row["book"], row["sizer"])])
        tail = 1.0 - int(row["level"]) / 100.0
        exceptions = sum(
            pnl[t] < min(np.quantile(pnl[t - 252 : t], tail, method="weibull"), 0.0)
            for t in range(252, len(pnl))
        )
        assert int(row["exceptions"]) == exceptions
        assert int(row["n"]) == len(pnl) - 252


def test_the_portfolio_script_refuses_what_the_signal_script_refuses(
    store: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing input: the September default folder data/sweeps/_portfolio_dsr."""
    assert study.main(["--out", "data/sweeps/_portfolio_dsr"]) == common.EXIT_REFUSED
    with pytest.raises(SystemExit) as stopped:
        study.main([])
    assert stopped.value.code == common.EXIT_REFUSED
    monkeypatch.setattr(common, "code_state", lambda: (COMMIT, True))
    assert study.main(["--out", str(tmp_path / "out")]) == common.EXIT_REFUSED


@pytest.mark.slow
def test_the_whole_portfolio_study_runs(store: Config, tmp_path: Path) -> None:
    """All sixteen rows. Failing input: any row that cannot run."""
    out = tmp_path / "out"
    assert study.run_study(out) == common.EXIT_OK
    table = read_table(out / "portfolio_table.csv")
    assert [row["status"] for row in table].count(common.TESTED) == 14
    family = read_document(out / "portfolio_family.json")["family"]
    assert family["n_rows"] == 14
