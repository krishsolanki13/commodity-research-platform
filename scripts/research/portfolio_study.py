"""Portfolio study: eight signals under two sizers, and the two canonical books.

Part 1, sixteen rows. Each signal trades every asset it supports with its
default parameters over the full window, one million dollars per asset, once with
a fixed 100,000 dollars per position and once scaled to 1% annual volatility per
asset. The rows are judged as one family by the rule of the signal study: the
deflated Sharpe ratio with N = the rows that have a Sharpe ratio, and Holm at 5%.
Nothing is fitted, so the first 70% and the last 30% of the days are two parts
of one sample and neither is "out of sample". Carry is listed, not evaluated.

Part 2, the canonical books: EMA 50/200 on six assets under both sizers, launched
through the platform's own portfolio route in this process. They are the records
the screens read, and they are written to the runs folder and the tracking store
as every launch is. Part 1 writes to neither.

Part 3, the VaR of the fixed-notional book in steps, so that the change from the
published figure is a list of numbers and not a story; and the days per term
structure regime, without any performance figure: the curve exists on too few
dates.

Returns come from an unadjusted front-month price series and exclude roll return.
Every table says so.

The sizer settings are written in this file. config.yaml still carries an older
target volatility (0.15) that no launch uses.

Usage (from the repository root, or from a folder that holds config/ and data/):
    python scripts/research/portfolio_study.py --out data/research/after

Use the folder of the signal study: the bundle then holds both. Exit codes and
reuse of finished rows are as in signal_study.py.

This file replaces portfolio_dsr_study.py and print_portfolio_dsr.py, whose
September 2026 versions are in git at 912fb30f35f368b5221270f408b0f4321d8d5ad7.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import study_common as common

from src.backtesting.multi_asset import MultiAssetRunner
from src.backtesting.pipeline_builder import build_pipeline_components
from src.backtesting.sizing import FixedNotionalSizer, VolatilityScaledSizer
from src.commodity.curve import FuturesCurveBuilder
from src.commodity.term_structure import TermStructureAnalyzer
from src.data.loader import DataLoader
from src.performance.portfolio import PortfolioPerformanceEngine
from src.research.feature_frame import FeatureFrame
from src.risk.historical_var import historical_var_es, var_backtest

STUDY = "portfolio"

FIXED = "fixed_notional"
SCALED = "volatility_scaled"
SIZERS = (FIXED, SCALED)
FIXED_NOTIONAL_USD = 100_000.0
TARGET_ANNUAL_VOL = 0.01
CAPITAL_PER_ASSET_USD = 1_000_000.0
FIRST_PART = 0.70
VAR_WINDOW = 252

ROWS: tuple[tuple[str, str], ...] = tuple(
    (signal, sizer) for signal in common.SUPPORTED_ASSETS for sizer in SIZERS
)

CANONICAL_SIGNAL = "ema_crossover"
CANONICAL_PARAMETERS = {"fast_period": 50, "slow_period": 200}
CANONICAL_FILES = (
    "portfolio_summary.json",
    "portfolio_risk.json",
    "portfolio_correlation.json",
    "portfolio_equity.parquet",
    "portfolio_pnl.parquet",
)
CURVE_CONTRACTS = 4
NO_CURVE = "insufficient"

# Two recorded steps of the VaR table, in USD. They are read from the records of
# those runs and are not computed here. "Published" is the run of 10 September
# 2026, whose data end on 7 September; "Before" is the September code on the
# frozen data to 3 December. The two windows differ, so the first line is never
# subtracted from another one.
RECORDED_VAR_STEPS: tuple[dict[str, Any], ...] = (
    {
        "step": "published",
        "source": "recorded run of 2026-09-10, data to 2026-09-07",
        "var_95": None,
        "var_99": 44490.0,
        "es_95": None,
        "es_99": 99095.0,
    },
    {
        "step": "before",
        "source": "September code on the frozen data to 2026-12-03, as recorded",
        "var_95": 32218.55,
        "var_99": 44672.31,
        "es_95": 51667.66,
        "es_99": 98918.22,
    },
)

TABLE_COLUMNS = (
    "signal",
    "sizer",
    "status",
    "reason",
    "sizer_settings",
    "parameters",
    "assets",
    "capital_usd",
    "first_day",
    "last_day",
    "days",
    "sharpe",
    "psr",
    "family_dsr",
    "family_dsr_effective",
    "holm_rejects",
    "verdict",
    "sharpe_needed",
    "sharpe_first_70_percent",
    "sharpe_last_30_percent",
    "last_part_starts",
    "total_return",
    "max_drawdown",
    "largest_day_share",
    "largest_day_date",
    "sharpe_without_largest_day",
)

BACKTEST_COLUMNS = (
    "book",
    "sizer",
    "level",
    "status",
    "reason",
    "n",
    "exceptions",
    "expected",
    "kupiec_lr",
    "kupiec_p",
    "christoffersen_lr",
    "christoffersen_p",
    "cc_lr",
    "cc_p",
    "traffic_light",
    "traffic_light_exceptions",
)

STEP_COLUMNS = ("step", "source", "var_95", "var_99", "es_95", "es_99")


def cell_name(part: str, first: str, second: str) -> str:
    """The name of one unit of work, in files and in messages."""
    return f"{part}/{first}/{second}"


# -- Part 1: sixteen rows -----------------------------------------------------------


def make_sizer(name: str) -> FixedNotionalSizer | VolatilityScaledSizer:
    """A new sizer with the settings of this file."""
    if name == FIXED:
        return FixedNotionalSizer(notional_usd=FIXED_NOTIONAL_USD)
    return VolatilityScaledSizer(target_annual_vol=TARGET_ANNUAL_VOL)


def split_sharpes(returns: pd.Series) -> dict[str, Any]:
    """Sharpe ratio of the first 70% and of the last 30% of the days."""
    cut = int(len(returns) * FIRST_PART)
    return {
        "sharpe_first_70_percent": common.annual_sharpe(returns.iloc[:cut]),
        "sharpe_last_30_percent": common.annual_sharpe(returns.iloc[cut:]),
        "last_part_starts": returns.index[cut].date(),
    }


def carry_dates(config: Any, asset: str, parameters: dict) -> dict[str, Any]:
    """On how many dates of one asset the carry signal has a valid curve."""
    ohlcv = DataLoader(config).load(asset)
    _, generator = build_pipeline_components(common.CARRY, parameters, config)
    raw = generator.generate(FeatureFrame(ohlcv, feature_specs=[], asset=asset))
    return dict(raw.attrs["carry_chain"])


def portfolio_row(run: common.StudyRun, signal: str, sizer_name: str) -> dict:
    """One signal under one sizer on all its assets."""
    config = run.config
    parameters = dict(config.strategies[signal])
    assets = list(common.SUPPORTED_ASSETS[signal])
    sizer = make_sizer(sizer_name)
    head: dict[str, Any] = {
        "sizer_settings": sizer.describe(),
        "parameters": parameters,
        "assets": assets,
    }
    if signal == common.CARRY:
        # Listed, not evaluated: no book is run, so no P&L is stored either.
        dates = {asset: carry_dates(config, asset, parameters) for asset in assets}
        counts = [f"{a} {d['n_valid_dates']}" for a, d in dates.items()]
        total = max(d["n_dates"] for d in dates.values())
        return {
            **head,
            "status": common.NOT_TESTABLE,
            "reason": f"not evaluated: valid curve on few of {total} dates "
            f"({', '.join(counts)})",
            "valid_curve_dates": dates,
        }

    multi = MultiAssetRunner(config).run(
        assets=assets, strategy_name=signal, parameters=parameters, sizer=sizer
    )
    if multi.skipped_assets or multi.assets != assets:
        # The runner goes on without an asset that failed; this study does not.
        raise RuntimeError(f"the runner skipped {', '.join(multi.skipped_assets)}")
    report = PortfolioPerformanceEngine().compute(multi)
    capital = CAPITAL_PER_ASSET_USD * len(assets)
    if report.initial_capital_total != capital:
        raise common.StudyMismatchError(
            f"the account is {report.initial_capital_total}, expected {capital}"
        )
    pnl = multi.portfolio_pnl_series
    returns = pnl / capital
    result: dict[str, Any] = {
        **head,
        "capital_usd": capital,
        "first_day": pnl.index[0].date(),
        "last_day": pnl.index[-1].date(),
        "days": len(pnl),
        "pnl": common.series_to_json(pnl),
    }
    moments = common.return_moments(returns)
    if moments["sharpe"] is None or not np.isfinite(moments["psr"]):
        return {
            **result,
            "status": common.NOT_TESTABLE,
            "reason": "no Sharpe ratio: the book does not vary",
        }
    platform_sharpe = report.portfolio_metrics["sharpe"]
    if abs(moments["sharpe"] - platform_sharpe) > 1e-12:
        raise common.StudyMismatchError(
            f"Sharpe {moments['sharpe']} here and {platform_sharpe} in the platform"
        )
    best = common.largest_day(pnl, returns)
    return {
        **result,
        **moments,
        **split_sharpes(returns),
        "status": common.TESTED,
        "reason": None,
        "total_return": report.portfolio_metrics["total_return"],
        "max_drawdown": report.portfolio_metrics["max_drawdown"],
        "largest_day_share": best["share"],
        "largest_day_date": best["date"],
        "largest_day_pnl": best["pnl"],
        "sharpe_without_largest_day": best["sharpe_without"],
        "var_backtest": asdict(var_backtest(pnl, window=VAR_WINDOW)),
    }


def portfolio_rows(
    run: common.StudyRun, rows: Sequence[tuple[str, str]]
) -> dict[tuple[str, str], dict]:
    """Run every row. A failed row is missing from the answer."""
    results: dict[tuple[str, str], dict] = {}
    for signal, sizer_name in rows:

        def settings(signal: str = signal, sizer_name: str = sizer_name) -> dict:
            return {
                "parameters": run.config.strategies[signal],
                "assets": common.SUPPORTED_ASSETS[signal],
                "sizer": make_sizer(sizer_name).describe(),
                "capital_per_asset_usd": CAPITAL_PER_ASSET_USD,
                "var_window": VAR_WINDOW,
            }

        def compute(signal: str = signal, sizer_name: str = sizer_name) -> dict:
            return portfolio_row(run, signal, sizer_name)

        result = run.cell(cell_name("row", signal, sizer_name), settings, compute)
        if result is not None:
            results[(signal, sizer_name)] = result
    return results


# -- Part 2: the canonical books --------------------------------------------------------


def launch_canonical(run: common.StudyRun, sizer_name: str) -> dict[str, Any]:
    """Launch one canonical book through the portfolio route and read it back.

    Raises:
        RuntimeError: If the launch fails, an asset is skipped or an artifact is
            missing: the route logs a failed write and still says complete.
        StudyMismatchError: If the record of a publication run does not carry
            the commit of this study.
    """
    from fastapi.testclient import TestClient

    from api.main import create_app

    client = TestClient(create_app())
    launched = client.post(
        "/api/portfolio/run",
        json={
            "strategy": CANONICAL_SIGNAL,
            "params": CANONICAL_PARAMETERS,
            "assets": list(common.ASSETS),
            "initial_capital_per_asset": CAPITAL_PER_ASSET_USD,
            "sizing_method": sizer_name,
            "notional_usd": FIXED_NOTIONAL_USD,
            "target_annual_vol": TARGET_ANNUAL_VOL,
        },
    )
    if launched.status_code != 202:
        raise RuntimeError(f"launch refused: {launched.status_code} {launched.text}")
    polling_id = launched.json()["run_id"]
    status = client.get(f"/api/portfolio/{polling_id}/status").json()
    if status["status"] != "complete":
        raise RuntimeError(f"launch {status['status']}: {status.get('error')}")
    run_id = status["run_id"]
    summary = _get(client, f"/api/portfolio/{run_id}/summary")
    risk = _get(client, f"/api/portfolio/{run_id}/risk")
    if summary["skipped_assets"]:
        raise RuntimeError(f"skipped assets: {summary['skipped_assets']}")
    folder = Path(run.config.paths["runs"]) / run_id
    absent = [name for name in CANONICAL_FILES if not (folder / name).is_file()]
    if absent:
        raise RuntimeError(f"artifacts not written: {', '.join(absent)}")
    if run.run_type == common.PUBLICATION:
        recorded = str(summary["git_sha"])
        named = len(recorded) >= 7 and run.git_sha.startswith(recorded)
        if summary["dirty_flag"] or not named:
            raise common.StudyMismatchError(
                f"the run record names commit {recorded}, "
                f"dirty {summary['dirty_flag']}"
            )

    stored = json.loads((folder / "portfolio_summary.json").read_text("utf-8"))
    asset_run_ids = stored["asset_run_ids"]
    pnl = pd.read_parquet(folder / "portfolio_pnl.parquet")["pnl"]
    assets: dict[str, Any] = {}
    for asset in common.ASSETS:
        asset_folder = Path(run.config.paths["runs"]) / asset_run_ids[asset]
        daily = pd.read_parquet(asset_folder / "pnl_series.parquet")["pnl"]
        held = pd.read_parquet(asset_folder / "positions.parquet")["position"]
        assets[asset] = {
            "run_id": asset_run_ids[asset],
            "pnl": common.series_to_json(daily),
            "position": common.series_to_json(held),
        }
    return {
        "run_id": run_id,
        "git_sha": run.git_sha,
        "record_git_sha": summary["git_sha"],
        "record_dirty": summary["dirty_flag"],
        "signal": CANONICAL_SIGNAL,
        "parameters": CANONICAL_PARAMETERS,
        "sizer": sizer_name,
        "sizer_settings": make_sizer(sizer_name).describe(),
        "summary": summary,
        "risk": risk,
        "pnl": common.series_to_json(pnl),
        "assets": assets,
    }


def _get(client: Any, path: str) -> dict[str, Any]:
    answer = client.get(path)
    if answer.status_code != 200:
        raise RuntimeError(f"{path}: {answer.status_code} {answer.text}")
    content = answer.json()
    return dict(content)


def canonical_books(run: common.StudyRun) -> dict[str, dict]:
    """Launch both books, or reuse a launch whose run folder still exists."""
    runs = Path(run.config.paths["runs"])
    books: dict[str, dict] = {}
    for sizer_name in SIZERS:

        def settings(sizer_name: str = sizer_name) -> dict[str, Any]:
            return {
                "signal": CANONICAL_SIGNAL,
                "parameters": CANONICAL_PARAMETERS,
                "sizer": make_sizer(sizer_name).describe(),
                "capital_per_asset_usd": CAPITAL_PER_ASSET_USD,
            }

        def compute(sizer_name: str = sizer_name) -> dict[str, Any]:
            return launch_canonical(run, sizer_name)

        def still_there(result: dict) -> bool:
            return (runs / result["run_id"]).is_dir()

        name = cell_name("canonical", CANONICAL_SIGNAL, sizer_name)
        result = run.cell(name, settings, compute, still_there)
        if result is not None:
            books[sizer_name] = result
    return books


def check_books(
    run: common.StudyRun,
    rows: Mapping[tuple[str, str], Mapping[str, Any]],
    books: Mapping[str, Mapping[str, Any]],
) -> None:
    """A canonical book and the study row of its configuration are one figure."""
    if run.config.strategies[CANONICAL_SIGNAL] != CANONICAL_PARAMETERS:
        return
    for sizer_name, book in books.items():
        row = rows.get((CANONICAL_SIGNAL, sizer_name))
        if row is not None and row["pnl"] != book["pnl"]:
            name = cell_name("check", CANONICAL_SIGNAL, sizer_name)
            run.failed[name] = "the route and the study give two daily P&L series"


# -- Part 3: VaR in steps, and regimes ----------------------------------------------------


def linear_var_es(window: np.ndarray, confidence: float) -> tuple[float, float]:
    """VaR and ES as the September code computed them: the linear quantile."""
    quantile = float(np.quantile(window, 1.0 - confidence))
    tail = window[window <= quantile]
    return abs(quantile), abs(float(tail.mean()))


def var_steps(pnl: pd.Series, risk: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The VaR of the fixed-notional book, one change at a time.

    The two computed steps use the last 252 days of the book's daily P&L, whose
    calendar alignment is today's: first with the old quantile, then with the
    plotting position in use.

    Raises:
        StudyMismatchError: If the last step is not the platform's own figure.
    """
    window = pnl.dropna().to_numpy(dtype=float)[-VAR_WINDOW:]
    steps = [dict(step) for step in RECORDED_VAR_STEPS]
    for step, source, estimate in (
        ("new alignment, old quantile", "computed: linear quantile", linear_var_es),
        (
            "new alignment, new quantile",
            "computed: plotting position p(n + 1)",
            historical_var_es,
        ),
    ):
        var_95, es_95 = estimate(window, 0.95)
        var_99, es_99 = estimate(window, 0.99)
        steps.append(
            {
                "step": step,
                "source": source,
                "var_95": var_95,
                "var_99": var_99,
                "es_95": es_95,
                "es_99": es_99,
            }
        )
    for name in ("var_95", "var_99", "es_95", "es_99"):
        shown = risk[f"portfolio_{name}"]
        if shown != steps[-1][name]:
            raise common.StudyMismatchError(f"{name}: {steps[-1][name]} and {shown}")
    return steps


def regime_labels(config: Any, asset: str) -> pd.Series:
    """The term structure regime of every trading day of one asset.

    A day without a valid curve is "insufficient", never "flat".
    """
    index = DataLoader(config).load(asset).index
    days = [stamp.date() for stamp in index]
    builder = FuturesCurveBuilder(config)
    labels: dict[Any, str] = {}
    if asset in builder.available_assets():
        curves = builder.build_historical_curves(asset, days, CURVE_CONTRACTS)
        snapshots = TermStructureAnalyzer().analyze_series(
            curves=[curve for curve in curves if curve.has_valid_chain]
        )
        labels = {s.observation_date: str(s.regime.value) for s in snapshots}
    return pd.Series([labels.get(day, NO_CURVE) for day in days], index=index)


def regime_days(run: common.StudyRun) -> dict[str, dict]:
    """Days per regime of the assets in the canonical books."""
    results: dict[str, dict] = {}
    for asset in common.ASSETS:

        def compute(asset: str = asset) -> dict[str, Any]:
            labels = regime_labels(run.config, asset)
            return {
                "dates": [stamp.date().isoformat() for stamp in labels.index],
                "labels": labels.tolist(),
            }

        result = run.cell(
            cell_name("regime", asset, "days"),
            lambda: {"n_contracts": CURVE_CONTRACTS},
            compute,
        )
        if result is not None:
            results[asset] = result
    return results


def regime_table(labels: Mapping[str, Mapping[str, list]]) -> list[dict[str, Any]]:
    """Counts per asset, and over all asset days. No performance figure."""
    rows = []
    everything: Counter = Counter()
    counts = {asset: Counter(stored["labels"]) for asset, stored in labels.items()}
    for count in counts.values():
        everything.update(count)
    for name, count in [*counts.items(), ("all asset days", everything)]:
        total = sum(count.values())
        rows.append(
            {
                "asset": name,
                "days": total,
                "contango": count["contango"],
                "backwardation": count["backwardation"],
                "flat": count["flat"],
                NO_CURVE: count[NO_CURVE],
                "insufficient_share": count[NO_CURVE] / total if total else None,
            }
        )
    return rows


# -- Outputs ------------------------------------------------------------------------


def build_table(
    run: common.StudyRun,
    rows: Sequence[tuple[str, str]],
    results: Mapping[tuple[str, str], Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One table row per study row, and the family block."""
    table = []
    for signal, sizer_name in rows:
        result = results.get((signal, sizer_name))
        if result is None:
            reason = run.failed[cell_name("row", signal, sizer_name)]
            body = {"status": common.FAILED, "reason": reason}
        else:
            body = {name: result.get(name) for name in TABLE_COLUMNS}
        table.append({**body, "signal": signal, "sizer": sizer_name})
    if len(results) < len(rows):
        return table, {"status": "incomplete", "rule": common.FAMILY_RULE}
    tested = [row for row in table if row["status"] == common.TESTED]
    series = []
    for row in tested:
        stored = results[(row["signal"], row["sizer"])]
        pnl = common.series_from_json(stored["pnl"])
        series.append(pnl / stored["capital_usd"])
    return table, {"status": "complete", **common.judge(tested, series)}


def backtest_rows(
    book: str, sizer_name: str, block: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """One line per confidence level of a VaR backtest."""
    head = {
        "book": book,
        "sizer": sizer_name,
        "status": block["status"],
        "reason": block.get("reason"),
    }
    levels = block.get("levels") or {}
    if not levels:
        return [head]
    return [{**head, "level": level, **levels[level]} for level in sorted(levels)]


def write_outputs(
    run: common.StudyRun,
    rows: Sequence[tuple[str, str]],
    results: Mapping[tuple[str, str], Mapping[str, Any]],
    books: Mapping[str, Mapping[str, Any]],
    labels: Mapping[str, Mapping[str, list]],
) -> None:
    """Write the tables, the series behind them and the report."""
    table, family = build_table(run, rows, results)
    run.table("portfolio_table.csv", TABLE_COLUMNS, table)
    run.document("portfolio_family.json", {"family": family})

    backtests: list[dict[str, Any]] = []
    daily: list[dict[str, Any]] = []
    for (signal, sizer_name), result in results.items():
        if "var_backtest" in result:
            backtests += backtest_rows(signal, sizer_name, result["var_backtest"])
        if "pnl" in result:
            stored = result["pnl"]
            daily += [
                {"signal": signal, "sizer": sizer_name, "date": day, "pnl": value}
                for day, value in zip(stored["dates"], stored["values"], strict=True)
            ]
    run.table("portfolio_var_backtest.csv", BACKTEST_COLUMNS, backtests)
    run.table("portfolio_pnl.csv", ("signal", "sizer", "date", "pnl"), daily)

    steps: list[dict[str, Any]] = []
    if FIXED in books:
        book = books[FIXED]
        try:
            steps = var_steps(common.series_from_json(book["pnl"]), book["risk"])
        except common.StudyMismatchError as error:
            run.failed[cell_name("check", "var_steps", FIXED)] = str(error)
    run.table("var_steps.csv", STEP_COLUMNS, steps)

    asset_days: list[dict[str, Any]] = []
    for sizer_name, book in books.items():
        for asset, stored in book["assets"].items():
            pnl, held = stored["pnl"], stored["position"]
            asset_days += [
                {
                    "sizer": sizer_name,
                    "asset": asset,
                    "date": day,
                    "pnl": pnl["values"][i],
                    "position": held["values"][i],
                }
                for i, day in enumerate(pnl["dates"])
            ]
    run.table(
        "canonical_asset_days.csv",
        ("sizer", "asset", "date", "pnl", "position"),
        asset_days,
    )
    records = {
        sizer_name: {
            name: value for name, value in book.items() if name not in ("pnl", "assets")
        }
        | {"asset_run_ids": {a: s["run_id"] for a, s in book["assets"].items()}}
        for sizer_name, book in books.items()
    }
    run.document("canonical_books.json", {"books": records})

    counted = regime_table(labels)
    run.table(
        "regime_days.csv",
        (
            "asset",
            "days",
            "contango",
            "backwardation",
            "flat",
            NO_CURVE,
            "insufficient_share",
        ),
        counted,
        states_returns=False,
    )
    run.table(
        "regime_labels.csv",
        ("asset", "date", "regime"),
        [
            {"asset": asset, "date": day, "regime": label}
            for asset, stored in labels.items()
            for day, label in zip(stored["dates"], stored["labels"], strict=True)
        ],
        states_returns=False,
    )
    run.text(
        "portfolio_report.md",
        report_lines(run, table, family, backtests, steps, records, counted),
    )


def report_lines(
    run: common.StudyRun,
    table: Sequence[Mapping[str, Any]],
    family: Mapping[str, Any],
    backtests: Sequence[Mapping[str, Any]],
    steps: Sequence[Mapping[str, Any]],
    records: Mapping[str, Mapping[str, Any]],
    counted: Sequence[Mapping[str, Any]],
) -> list[str]:
    """The text report."""
    lines = common.report_head(run, "Portfolio study")
    lines += [
        f"Fixed notional {FIXED_NOTIONAL_USD:,.0f} USD per position; volatility "
        f"target {TARGET_ANNUAL_VOL} per asset; {CAPITAL_PER_ASSET_USD:,.0f} USD per "
        "asset; default parameters; full window. Nothing is fitted, so no figure "
        "here is out of sample.",
        "",
        "## Family",
        "",
    ]
    if family["status"] == "complete" and family["n_rows"]:
        lines += [
            f"- Rows: {len(table)}; with a Sharpe ratio: {family['n_rows']}. "
            f"Verdicts: {family['n_clears']} clear, {family['n_holm_only']} Holm "
            f"only, {family['n_not_supported']} not supported.",
            f"- Rule: {family['rule']['primary']}. Second view: "
            f"{family['rule']['secondary']}.",
            f"- Dispersion {family['sharpe_std']:.3f}; benchmark "
            f"{family['sharpe_benchmark']:.3f}; effective rows "
            f"{common.format_number(family['n_rows_effective'])}.",
            *common.reading_notes(family),
        ]
    else:
        lines.append("- No verdict: the family is incomplete or has no tested row.")
    lines += [
        "",
        *common.markdown_table(
            (
                ("signal", "Signal"),
                ("sizer", "Sizer"),
                ("status", "Status"),
                ("sharpe", "Sharpe"),
                ("sharpe_first_70_percent", "First 70%"),
                ("sharpe_last_30_percent", "Last 30%"),
                ("psr", "PSR(0)"),
                ("family_dsr", "Family DSR"),
                ("holm_rejects", "Holm"),
                ("verdict", "Verdict"),
                ("sharpe_needed", "Sharpe needed"),
                ("largest_day_share", "Largest day"),
            ),
            table,
        ),
        "",
    ]
    lines += [
        f"- {row['signal']}, {row['sizer']}: {row['status']}; {row['reason']}"
        for row in table
        if row["status"] != common.TESTED
    ]
    lines += [
        "",
        "## VaR backtest, one day ahead",
        "",
        *common.markdown_table(
            (
                ("book", "Signal"),
                ("sizer", "Sizer"),
                ("level", "Level"),
                ("n", "Days"),
                ("exceptions", "Exceptions"),
                ("expected", "Expected"),
                ("kupiec_p", "Kupiec p"),
                ("christoffersen_p", "Christoffersen p"),
                ("cc_p", "Coverage p"),
                ("traffic_light", "Zone"),
            ),
            backtests,
        ),
        "",
        "A test that does not reject is weak evidence that the VaR is right.",
        "",
        "## Canonical books",
        "",
    ]
    for sizer_name, record in records.items():
        settings = common.canonical_json(record["sizer_settings"])
        lines.append(f"- {sizer_name}: run `{record['run_id']}`, sizer {settings}")
    lines += [
        "",
        "## VaR of the fixed-notional book, in steps (USD)",
        "",
        *common.markdown_table(
            (
                ("step", "Step"),
                ("var_95", "VaR 95"),
                ("var_99", "VaR 99"),
                ("es_95", "ES 95"),
                ("es_99", "ES 99"),
                ("source", "Source"),
            ),
            steps,
        ),
        "",
        "The published line has another window and is not subtracted from the others.",
        "",
        "## Days per term structure regime",
        "",
        "Counts only. The curve exists on too few dates for a performance figure.",
        "",
        *common.markdown_table(
            (
                ("asset", "Asset"),
                ("days", "Days"),
                ("contango", "Contango"),
                ("backwardation", "Backwardation"),
                ("flat", "Flat"),
                (NO_CURVE, "Insufficient"),
                ("insufficient_share", "Insufficient share"),
            ),
            counted,
        ),
    ]
    return lines


# -- Entry point ----------------------------------------------------------------------


def run_study(
    out: Path, rehearsal: bool = False, rows: Sequence[tuple[str, str]] = ROWS
) -> int:
    """Run the study and return the exit code.

    Args:
        out: Folder for every output.
        rehearsal: Accept a checkout with changes and mark every output.
        rows: The rows of part 1. The command line always runs all of them; a
            test may pass fewer.
    """
    run = common.open_run(STUDY, out, rehearsal)
    common.log(f"{STUDY} study, {run.run_type}, commit {run.git_sha}, {len(rows)} rows")
    results = portfolio_rows(run, rows)
    common.log("canonical books, through the portfolio route")
    books = canonical_books(run)
    check_books(run, results, books)
    common.log("days per regime")
    labels = regime_days(run)
    write_outputs(run, rows, results, books, labels)
    return run.finish()


def main(argv: Sequence[str] | None = None) -> int:
    """Read the command line and run the study."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, required=True, help="output folder")
    parser.add_argument(
        "--rehearsal",
        action="store_true",
        help="accept a checkout with changes and mark every output as a rehearsal",
    )
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    try:
        return run_study(arguments.out, rehearsal=arguments.rehearsal)
    except common.StudyRefusedError as refusal:
        print(f"REFUSED: {refusal}", file=sys.stderr, flush=True)
        return common.EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
