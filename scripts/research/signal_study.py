"""Signal study: every signal on every asset it supports, judged as one family.

Phase 1, out of sample (the headline). Each of the 39 rows runs a walk-forward
optimisation with the configured grid: parameters are chosen on each training
window and traded on the next one, and the test windows form one track. No row is
picked first, so nothing is hidden: the decision rule below counts every row.

Decision rule, fixed before any result was seen. With m rows that have a track,
a row clears when its deflated Sharpe ratio, with N = m and sigma = the standard
deviation of the m track Sharpe ratios, is 0.95 or more. Holm at 5% on
1 - PSR(0) is the second view. A row whose track has no valid fold stays in the
family and cannot pass. See study_common.decide_family.

Phase 2, in sample (a second view, always labelled so). It starts when every row
of phase 1 has finished, with a new registry, because the grid points of phase 1
are configurations that were tried and must be counted. It reports the best of
all recorded configurations of a row, deflated by their number.

Earlier configurations. The eight configurations that the September code picked
as its winners are run again as they were, so that a change of a figure at one
configuration can be attributed to the corrected methods.

Carry is run and listed, not evaluated: its curve exists on too few dates.

Returns come from an unadjusted front-month price series and exclude roll return.
Every table says so.

Usage (from the repository root, or from a folder that holds config/ and data/):
    python scripts/research/signal_study.py --out data/research/after

Exit codes: 0 complete; 1 a cell failed (named on stderr, the other rows are
written, phase 2 does not start after a failure in phase 1); 2 refused. A second
run with the same --out reuses each row whose code, inputs and settings are
unchanged. An --out inside the repository must be git-ignored, or the next run is
refused for its untracked files. Walk-forward runs are recorded in the tracking
store, as the platform does for every validation.

This file replaces eight_signal_study.py, regime_conditional_study.py and
regime_dsr_apply.py. Their September 2026 versions are in git at
912fb30f35f368b5221270f408b0f4321d8d5ad7. The regime study has no successor: with
46 to 109 dates per asset the standard error of an annualised Sharpe ratio is
about 1.5 to 2.3, so no conclusion is possible.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import study_common as common

from src.backtesting.pipeline_builder import build_pipeline_components
from src.data.loader import DataLoader
from src.research.feature_frame import FeatureFrame
from src.research.pipeline import FeaturePipeline
from src.signal.evaluation import SignalEvaluator
from src.validation import trials, wfo
from src.validation.inference import dsr_result
from src.validation.walk_forward import WalkForwardValidator

STUDY = "signal"
N_SPLITS = 5
EMBARGO_BARS = 10
CAPITAL_USD = 1_000_000.0  # the engine's account, checked against each track

# The block ICIR is in the table and is quoted nowhere.
ICIR_NOTE = (
    "Block ICIR is not evidence of skill: for a slow signal, noise alone gives "
    "values near -1.3."
)

ROWS: tuple[tuple[str, str], ...] = tuple(
    (signal, asset)
    for signal, assets in common.SUPPORTED_ASSETS.items()
    for asset in assets
)

# The winners of the September code on the frozen data, as that study recorded
# them: signal, asset and the parameters it passed. Names it did not pass take
# the configured default, which is part of the change that is measured.
EARLIER_CONFIGURATIONS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("ema_crossover", "gold", {"fast_period": 20, "slow_period": 100}),
    ("momentum", "brent", {"lookback_period": 20, "z_score_window": 63}),
    (
        "rsi_reversion",
        "natural_gas",
        {"period": 7, "oversold_threshold": 30, "overbought_threshold": 70},
    ),
    ("donchian_breakout", "silver", {"channel_period": 40}),
    ("wti_brent_spread", "wti", {"lookback": 90, "threshold": 1.0}),
    ("cot_positioning", "natural_gas", {"upper_pct": 70.0, "lower_pct": 30.0}),
    ("eia_inventory", "wti", {"threshold": 0.5}),
    (common.CARRY, "natural_gas", {"n_contracts": 2, "threshold": 0.0}),
)

TABLE_COLUMNS = (
    "signal",
    "asset",
    "status",
    "reason",
    "bars",
    "first_bar",
    "last_bar",
    "valid_folds",
    "requested_folds",
    "valid_curve_dates",
    "track_first",
    "track_last",
    "track_days",
    "position_days",
    "ic",
    "rank_ic",
    "block_icir",
    "block_icir_note",
    "sharpe",
    "psr",
    "family_dsr",
    "family_dsr_effective",
    "holm_rejects",
    "verdict",
    "sharpe_needed",
    "median_test_train_ratio",
    "largest_day_share",
    "largest_day_date",
    "sharpe_without_largest_day",
    "in_sample_sharpe",
    "in_sample_psr",
    "in_sample_dsr_unique",
    "in_sample_dsr_effective",
    "in_sample_n_unique",
    "in_sample_n_effective",
    "in_sample_parameters",
    "in_sample_note",
)

EARLIER_COLUMNS = (
    "signal",
    "asset",
    "status",
    "reason",
    "view",
    "parameters",
    "completed_parameters",
    "sharpe_run_record",
    "sharpe",
    "psr",
    "dsr_unique",
    "dsr_effective",
    "n_unique",
    "n_effective",
    "mean_fold_test_sharpe",
    "valid_folds",
)


def cell_name(phase: str, signal: str, asset: str) -> str:
    """The name of one unit of work, in files and in messages."""
    return f"{phase}/{signal}/{asset}"


# -- Phase 1 ----------------------------------------------------------------------


def raw_signal(
    config: Any, signal: str, asset: str, parameters: dict, ohlcv: pd.DataFrame
) -> pd.Series:
    """The score of one signal before any position is built."""
    indicators, generator = build_pipeline_components(signal, parameters, config)
    if indicators:
        frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
    else:
        frame = FeatureFrame(ohlcv, feature_specs=[], asset=asset)
    return generator.generate(frame)


def signal_quality(asset: str, raw: pd.Series, ohlcv: pd.DataFrame) -> dict[str, Any]:
    """IC, rank IC and block ICIR at one bar; null where they are undefined."""
    try:
        # A block in which the signal does not change has no IC and is left out.
        with np.errstate(divide="ignore", invalid="ignore"):
            quality = SignalEvaluator(asset).evaluate(raw, ohlcv)
    except ValueError:
        return {"ic": None, "rank_ic": None, "block_icir": None}
    return {
        "ic": quality.ic,
        "rank_ic": quality.rank_ic,
        "block_icir": quality.icir,
    }


def track_from_folds(
    config: Any,
    signal: str,
    asset: str,
    parameters: dict,
    report: Any,
    ohlcv: pd.DataFrame,
) -> wfo.WindowRun:
    """Build the track again from the parameters that the report says it chose.

    The report holds the track's returns and not its positions. Rebuilding it
    gives the positions and proves that the reported choices give the reported
    returns.

    Raises:
        StudyMismatchError: If one daily return differs.
    """
    signals: dict[str, pd.Series] = {}
    choices = []
    for fold in report.folds:
        key = None
        if fold.chosen_parameters is not None:
            key = trials.config_key(fold.chosen_parameters)
            if key not in signals:
                _, signals[key] = trials.position_signal(
                    asset, signal, fold.chosen_parameters, ohlcv, config
                )
        choices.append(wfo.FoldChoice(fold.split, (), key, None))
    evaluate = wfo.engine_evaluator(asset, signal, signal, parameters, ohlcv, config)
    track = wfo.build_track(signals, choices, evaluate)
    if track is None:
        raise common.StudyMismatchError(
            "the report has a track and its folds give none"
        )
    reported = report.oos_series["return"]
    same_days = track.run.returns.index.equals(reported.index)
    if not same_days or not np.array_equal(
        track.run.returns.to_numpy(), reported.to_numpy()
    ):
        raise common.StudyMismatchError(
            "the reported folds do not give the reported track"
        )
    return track.run


def track_pnl(run: wfo.WindowRun) -> pd.Series:
    """Daily P&L in USD on the days of the track's returns."""
    opening = float(run.equity.iloc[0])
    if opening != CAPITAL_USD:
        raise common.StudyMismatchError(
            f"the track opens with {opening}, not the account"
        )
    return run.equity.diff().iloc[1:]


def phase_one_row(run: common.StudyRun, registry: Any, signal: str, asset: str) -> dict:
    """Walk-forward optimisation of one row, and the figures of its track."""
    config = run.config
    parameters = dict(config.strategies[signal])
    ohlcv = DataLoader(config).load(asset)
    report = WalkForwardValidator(config, trial_registry=registry).validate(
        asset=asset,
        strategy_name=signal,
        parameters=parameters,
        n_splits=N_SPLITS,
        embargo_bars=EMBARGO_BARS,
        mode="optimise",
    )
    raw = raw_signal(config, signal, asset, parameters, ohlcv)
    result: dict[str, Any] = {
        "bars": len(ohlcv),
        "first_bar": ohlcv.index[0].date(),
        "last_bar": ohlcv.index[-1].date(),
        "requested_folds": report.n_folds_requested,
        "valid_folds": report.n_folds_valid,
        "grid_sha256": report.grid_sha256,
        "grid_keys": sorted(trials.config_key(point) for point in report.grid),
        "n_walk_forward_procedures": report.n_wfo_configs,
        "raw_signal": common.series_to_json(raw),
    }
    if signal == common.CARRY:
        # Listed, not evaluated: nothing that measures performance is kept.
        chain = raw.attrs["carry_chain"]
        valid = chain["n_valid_dates"]
        return {
            **result,
            "status": common.NOT_TESTABLE,
            "reason": f"not evaluated: valid curve on {valid} of {chain['n_dates']} "
            "dates",
            "valid_curve_dates": valid,
        }

    result.update(signal_quality(asset, raw, ohlcv))
    result["manifest"] = report.trial_set_manifest
    if report.status != "ok":
        reasons = sorted({f.invalid_reason for f in report.folds if f.invalid_reason})
        return {
            **result,
            "status": common.NOT_TESTABLE,
            "reason": f"no track: {', '.join(reasons)}",
        }

    track = track_from_folds(config, signal, asset, parameters, report, ohlcv)
    pnl = track_pnl(track)
    moments = common.return_moments(track.returns)
    result.update(
        {
            "track_first": track.returns.index[0].date(),
            "track_last": track.returns.index[-1].date(),
            "track_days": len(track.returns),
            "position_days": int((track.positions != 0).sum()),
            "track": {
                "returns": common.series_to_json(track.returns),
                "pnl": common.series_to_json(pnl),
                "positions": common.series_to_json(track.positions.iloc[1:]),
            },
        }
    )
    if moments["sharpe"] is None or not np.isfinite(moments["psr"]):
        return {
            **result,
            "status": common.NOT_TESTABLE,
            "reason": "the track has no Sharpe ratio: it does not vary",
        }
    if moments["sharpe"] != report.outsample_sharpe or moments["psr"] != report.psr:
        raise common.StudyMismatchError(
            "track figures differ from the validation report"
        )
    best = common.largest_day(pnl, track.returns)
    return {
        **result,
        **moments,
        "status": common.TESTED,
        "reason": None,
        "median_test_train_ratio": report.median_oos_is_sharpe_ratio,
        "largest_day_share": best["share"],
        "largest_day_date": best["date"],
        "largest_day_pnl": best["pnl"],
        "sharpe_without_largest_day": best["sharpe_without"],
    }


def phase_one(
    run: common.StudyRun, rows: Sequence[tuple[str, str]]
) -> dict[tuple[str, str], dict]:
    """Run every row of phase 1. A failed row is missing from the answer."""
    config = run.config
    registry = trials.TrialRegistry(config, catalog=common.trial_catalog())
    results: dict[tuple[str, str], dict] = {}
    timed: list[float] = []
    for done, (signal, asset) in enumerate(rows, start=1):
        name = cell_name("phase1", signal, asset)

        def settings(signal: str = signal) -> dict[str, Any]:
            return {
                "mode": "optimise",
                "parameters": config.strategies[signal],
                "grid": config.strategies[wfo.GRID_KEY][signal],
                "n_splits": N_SPLITS,
                "embargo_bars": EMBARGO_BARS,
                "min_train_bars": wfo.MIN_TRAIN_BARS,
                "sizer": trials.describe_sizer(None, config),
            }

        def compute(signal: str = signal, asset: str = asset) -> dict:
            return phase_one_row(run, registry, signal, asset)

        begun = time.monotonic()
        result = run.cell(name, settings, compute)
        if result is not None:
            results[(signal, asset)] = result
        if name in run.seconds:
            timed.append(time.monotonic() - begun)
            if len(timed) == 2:
                left = sum(timed) / 2 * (len(rows) - done)
                common.log(
                    f"  estimate from two rows: {left / 60:.0f} minutes for the other "
                    f"{len(rows) - done} rows of phase 1; phase 2 evaluates every "
                    "recorded configuration and comes on top"
                )
    return results


# -- Phase 2 and the earlier configurations ------------------------------------------


def configuration_figures(
    run: common.StudyRun,
    signal: str,
    asset: str,
    parameters: Mapping[str, Any],
    manifest: Mapping[str, Any],
    stored_sharpe: float | None,
    entry: str = "dead_band",
) -> dict[str, Any]:
    """In-sample figures of one configuration of an evaluated trial set.

    Raises:
        StudyMismatchError: If its Sharpe ratio is not the one in the trial set.
    """
    ohlcv = DataLoader(run.config).load(asset)
    returns, _positions = trials.backtest_returns(
        asset,
        signal,
        parameters,
        ohlcv,
        run.config,
        threshold=0.0 if entry == "zero" else None,
    )
    moments = common.return_moments(returns)
    if moments["sharpe"] != stored_sharpe:
        raise common.StudyMismatchError(
            "a configuration has two full-window Sharpe ratios"
        )
    counts, sigma = manifest["counts"], manifest["trial_sharpe_std"]
    unique = dsr_result(returns, n_trials=counts["unique"], trial_sharpe_std=sigma)
    effective = dsr_result(
        returns, n_trials=counts["effective"], trial_sharpe_std=sigma
    )
    return {
        "view": "in_sample",
        "parameters": dict(parameters),
        "note": "the recorded signal_threshold was not applied by its run"
        if entry == "zero"
        else None,
        **moments,
        "dsr_unique": unique.dsr,
        "dsr_effective": effective.dsr,
        "n_unique": counts["unique"],
        "n_effective": counts["effective"],
        "returns": common.series_to_json(returns),
        "manifest": manifest,
    }


def phase_two_row(
    run: common.StudyRun, registry: Any, signal: str, asset: str
) -> dict[str, Any]:
    """The best recorded configuration of one row on the full window."""
    report = WalkForwardValidator(run.config, trial_registry=registry).validate(
        asset=asset,
        strategy_name=signal,
        parameters=dict(run.config.strategies[signal]),
        n_splits=N_SPLITS,
        embargo_bars=EMBARGO_BARS,
        mode="fixed",
    )
    manifest = report.trial_set_manifest
    candidates = [
        trial
        for trial in manifest["trials"]
        if trial["duplicate_of"] is None and trial["sharpe"] is not None
    ]
    if not candidates:
        return {
            "view": "in_sample",
            "reason": "no configuration takes a position",
            "manifest": manifest,
        }
    best = min(candidates, key=lambda trial: (-trial["sharpe"], trial["key"]))
    return configuration_figures(
        run, signal, asset, best["params"], manifest, best["sharpe"], best["entry"]
    )


def registry_digest(registry: Any, signal: str, asset: str) -> list[list[Any]]:
    """The recorded configurations of one row, as part of its key.

    The trial set of phase 2 comes from the tracking store, which is not an input
    file. A store with other configurations must give a new result.
    """
    read = registry.read(asset, signal)
    recorded = [*read.configs, *read.invalid]
    return sorted([item.key, item.n_runs] for item in recorded)


def phase_two(
    run: common.StudyRun, first: Mapping[tuple[str, str], Mapping[str, Any]]
) -> dict[tuple[str, str], dict]:
    """Run the in-sample view of every evaluated row of phase 1.

    The registry is new, so it reads the store as phase 1 left it. A row whose
    grid is not in the store (rows reused with another store) fails: its count of
    trials would be too small.
    """
    registry = trials.TrialRegistry(run.config, catalog=common.trial_catalog())
    results: dict[tuple[str, str], dict] = {}
    for (signal, asset), row in first.items():
        if signal == common.CARRY:
            continue

        def settings(
            signal: str = signal,
            asset: str = asset,
            grid_keys: Sequence[str] = tuple(row["grid_keys"]),
        ) -> dict[str, Any]:
            recorded = registry_digest(registry, signal, asset)
            absent = set(grid_keys) - {key for key, _ in recorded}
            if absent:
                raise common.StudyMismatchError(
                    f"{len(absent)} grid points of phase 1 are not in the tracking "
                    "store; run the study into an empty --out"
                )
            return {
                "mode": "fixed",
                "parameters": run.config.strategies[signal],
                "recorded": recorded,
            }

        def compute(signal: str = signal, asset: str = asset) -> dict:
            return phase_two_row(run, registry, signal, asset)

        result = run.cell(cell_name("phase2", signal, asset), settings, compute)
        if result is not None:
            results[(signal, asset)] = result
    return results


def earlier_row(
    run: common.StudyRun, registry: Any, signal: str, asset: str, given: dict
) -> dict[str, Any]:
    """One earlier configuration with today's code, over the full window."""
    report = WalkForwardValidator(run.config, trial_registry=registry).validate(
        asset=asset,
        strategy_name=signal,
        parameters=dict(given),
        n_splits=N_SPLITS,
        embargo_bars=EMBARGO_BARS,
        mode="fixed",
    )
    manifest = report.trial_set_manifest
    figures = configuration_figures(
        run, signal, asset, given, manifest, manifest["tested"]["sharpe"]
    )
    return {
        **figures,
        "status": common.TESTED,
        "completed_parameters": {**run.config.strategies[signal], **given},
        # The figure a stored run and the September study call Sharpe: it counts
        # the first bar, which has no return, as a zero.
        "sharpe_run_record": report.insample_sharpe,
        "mean_fold_test_sharpe": report.outsample_sharpe,
        "valid_folds": report.n_folds_valid,
    }


def earlier_configurations(
    run: common.StudyRun, rows: Sequence[tuple[str, str]]
) -> list[dict[str, Any]]:
    """Run the earlier winners whose row is part of this study."""
    registry = trials.TrialRegistry(run.config, catalog=common.trial_catalog())
    listed = []
    for signal, asset, given in EARLIER_CONFIGURATIONS:
        if (signal, asset) not in rows:
            continue
        head = {"signal": signal, "asset": asset, "parameters": given}
        if signal == common.CARRY:
            listed.append(
                {
                    **head,
                    "status": common.NOT_TESTABLE,
                    "reason": "not evaluated: see the row of this signal",
                }
            )
            continue

        def settings(
            signal: str = signal, asset: str = asset, given: dict = given
        ) -> dict[str, Any]:
            return {
                "mode": "fixed",
                "parameters": given,
                "recorded": registry_digest(registry, signal, asset),
            }

        def compute(
            signal: str = signal, asset: str = asset, given: dict = given
        ) -> dict:
            return earlier_row(run, registry, signal, asset, given)

        name = cell_name("earlier", signal, asset)
        result = run.cell(name, settings, compute)
        if result is None:
            listed.append({**head, "status": common.FAILED, "reason": run.failed[name]})
        else:
            listed.append({**head, **result})
    return listed


# -- Outputs ------------------------------------------------------------------------


def build_table(
    run: common.StudyRun,
    rows: Sequence[tuple[str, str]],
    first: Mapping[tuple[str, str], Mapping[str, Any]],
    second: Mapping[tuple[str, str], Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One table row per study row, and the family block.

    With a failed cell in phase 1 the family is incomplete, m is unknown and no
    verdict is given.
    """
    table: list[dict[str, Any]] = []
    for signal, asset in rows:
        result = first.get((signal, asset))
        if result is None:
            reason = run.failed[cell_name("phase1", signal, asset)]
            head = {"status": common.FAILED, "reason": reason}
        else:
            head = {name: result.get(name) for name in TABLE_COLUMNS}
        in_sample = second.get((signal, asset), {})
        table.append(
            {
                **head,
                "signal": signal,
                "asset": asset,
                "block_icir_note": (
                    None if head.get("block_icir") is None else ICIR_NOTE
                ),
                "in_sample_sharpe": in_sample.get("sharpe"),
                "in_sample_psr": in_sample.get("psr"),
                "in_sample_dsr_unique": in_sample.get("dsr_unique"),
                "in_sample_dsr_effective": in_sample.get("dsr_effective"),
                "in_sample_n_unique": in_sample.get("n_unique"),
                "in_sample_n_effective": in_sample.get("n_effective"),
                "in_sample_parameters": in_sample.get("parameters"),
                "in_sample_note": in_sample.get("reason") or in_sample.get("note"),
            }
        )
    if len(first) < len(rows):
        return table, {"status": "incomplete", "rule": common.FAMILY_RULE}
    tested = [row for row in table if row["status"] == common.TESTED]
    series = [
        common.series_from_json(
            first[(row["signal"], row["asset"])]["track"]["returns"]
        )
        for row in tested
    ]
    return table, {"status": "complete", **common.judge(tested, series)}


def _series_rows(
    head: Mapping[str, Any], columns: Mapping[str, Mapping[str, list]]
) -> list[dict[str, Any]]:
    """Long-format rows of several series on one list of dates."""
    dates = next(iter(columns.values()))["dates"]
    return [
        {
            **head,
            "date": day,
            **{name: stored["values"][i] for name, stored in columns.items()},
        }
        for i, day in enumerate(dates)
    ]


def write_outputs(
    run: common.StudyRun,
    rows: Sequence[tuple[str, str]],
    first: Mapping[tuple[str, str], Mapping[str, Any]],
    second: Mapping[tuple[str, str], Mapping[str, Any]],
    earlier: Sequence[Mapping[str, Any]],
) -> None:
    """Write the tables, the series behind them and the report."""
    table, family = build_table(run, rows, first, second)
    run.table("signal_table.csv", TABLE_COLUMNS, table)
    run.table("earlier_configurations.csv", EARLIER_COLUMNS, earlier)
    run.document("signal_family.json", {"family": family})

    tracks: list[dict[str, Any]] = []
    raw_rows: list[dict[str, Any]] = []
    manifests: dict[str, Any] = {}
    for (signal, asset), result in first.items():
        head = {"signal": signal, "asset": asset}
        raw_rows += _series_rows(head, {"raw_signal": result["raw_signal"]})
        if "track" in result:
            series = result["track"]
            tracks += _series_rows(
                head,
                {
                    "return": series["returns"],
                    "pnl": series["pnl"],
                    "position": series["positions"],
                },
            )
        if "manifest" in result:
            manifests[cell_name("phase1", signal, asset)] = result["manifest"]
    in_sample: list[dict[str, Any]] = []
    views = [("phase2", key, result) for key, result in second.items()]
    views += [("earlier", (row["signal"], row["asset"]), row) for row in earlier]
    for phase, (signal, asset), result in views:
        if "returns" in result:
            head = {"part": phase, "signal": signal, "asset": asset}
            in_sample += _series_rows(head, {"return": result["returns"]})
        if "manifest" in result:
            manifests[cell_name(phase, signal, asset)] = result["manifest"]
    closes: list[dict[str, Any]] = []
    for asset in dict.fromkeys(asset for _, asset in rows):
        close = DataLoader(run.config).load(asset)["close"]
        closes += _series_rows(
            {"asset": asset}, {"close": common.series_to_json(close)}
        )

    run.table(
        "track_returns.csv",
        ("signal", "asset", "date", "return", "pnl", "position"),
        tracks,
    )
    run.table(
        "in_sample_returns.csv",
        ("part", "signal", "asset", "date", "return"),
        in_sample,
    )
    run.table(
        "raw_signals.csv",
        ("signal", "asset", "date", "raw_signal"),
        raw_rows,
        states_returns=False,
    )
    run.table("closes.csv", ("asset", "date", "close"), closes, states_returns=False)
    run.document("signal_trial_manifests.json", {"manifests": manifests})
    run.text("signal_report.md", report_lines(run, table, family, earlier))


def report_lines(
    run: common.StudyRun,
    table: Sequence[Mapping[str, Any]],
    family: Mapping[str, Any],
    earlier: Sequence[Mapping[str, Any]],
) -> list[str]:
    """The text report: the family first, then the rows."""
    lines = common.report_head(run, "Signal study")
    lines += ["## Family, out of sample", ""]
    if family["status"] == "complete" and family["n_rows"]:
        lines += [
            f"- Rows: {len(table)}; with a track: {family['n_rows']}. Verdicts: "
            f"{family['n_clears']} clear, {family['n_holm_only']} Holm only, "
            f"{family['n_not_supported']} not supported.",
            f"- Rule, fixed before any result was seen: {family['rule']['primary']}. "
            f"Second view: {family['rule']['secondary']}.",
            f"- Dispersion of the row Sharpe ratios {family['sharpe_std']:.3f}; "
            f"benchmark {family['sharpe_benchmark']:.3f}. Effective rows "
            f"{common.format_number(family['n_rows_effective'])} on "
            f"{family['n_common_dates']} common dates (never changes a verdict).",
            f"- Rows with a track and no valid fold: {family['n_no_valid_fold']}. "
            "Such a row was tried, so it counts in the family; it cannot pass.",
            *common.reading_notes(family),
        ]
    else:
        lines.append(
            "- No verdict: the family is incomplete or has no row with a track."
        )
    shown = (
        ("signal", "Signal"),
        ("asset", "Asset"),
        ("valid_folds", "Valid folds"),
        ("position_days", "Position days"),
        ("sharpe", "Sharpe"),
        ("psr", "PSR(0)"),
        ("family_dsr", "Family DSR"),
        ("holm_rejects", "Holm"),
        ("verdict", "Verdict"),
        ("reason", "Reason"),
        ("sharpe_needed", "Sharpe needed"),
        ("largest_day_share", "Largest day"),
    )
    tested = [row for row in table if row["status"] == common.TESTED]
    others = [row for row in table if row["status"] != common.TESTED]
    lines += ["", *common.markdown_table(shown, tested), ""]
    lines += [f"signal_table.csv also holds IC, rank IC and block ICIR. {ICIR_NOTE}"]
    lines.append("")
    if others:
        lines += ["## Rows without a figure", ""]
        lines += [
            f"- {row['signal']} on {row['asset']}: {row['status']}; {row['reason']}"
            for row in others
        ]
        lines.append("")
    lines += [
        "## In sample (second view)",
        "",
        "The best of all recorded configurations over the full window. These "
        "figures are in sample and support no claim of their own.",
        "",
        *common.markdown_table(
            (
                ("signal", "Signal"),
                ("asset", "Asset"),
                ("in_sample_sharpe", "Sharpe, in sample"),
                ("in_sample_psr", "PSR, in sample"),
                ("in_sample_dsr_unique", "DSR at unique trials"),
                ("in_sample_n_unique", "Unique trials"),
                ("in_sample_dsr_effective", "DSR at effective trials"),
                ("in_sample_n_effective", "Effective trials"),
            ),
            [row for row in table if row["in_sample_sharpe"] is not None],
        ),
        "",
        "## Earlier configurations with today's code (in sample)",
        "",
        *common.markdown_table(
            (
                ("signal", "Signal"),
                ("asset", "Asset"),
                ("status", "Status"),
                ("sharpe_run_record", "Sharpe as a run records it"),
                ("psr", "PSR"),
                ("dsr_unique", "DSR at unique trials"),
                ("mean_fold_test_sharpe", "Mean Sharpe of the test windows"),
            ),
            earlier,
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
        rows: The rows to run. The command line always runs all of them; a test
            may pass fewer.
    """
    run = common.open_run(STUDY, out, rehearsal)
    common.log(f"{STUDY} study, {run.run_type}, commit {run.git_sha}, {len(rows)} rows")
    common.log("phase 1: walk-forward optimisation")
    first = phase_one(run, rows)
    second: dict[tuple[str, str], dict] = {}
    earlier: list[dict[str, Any]] = []
    if run.failed:
        common.log("phase 2 is not started: a cell of phase 1 failed")
    else:
        common.log("phase 2: best recorded configuration, in sample")
        second = phase_two(run, first)
        common.log("earlier configurations with today's code")
        earlier = earlier_configurations(run, rows)
    write_outputs(run, rows, first, second, earlier)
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
