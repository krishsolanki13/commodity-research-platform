#!/usr/bin/env python
"""Replay a completed backtest run from its own artifacts.

The window, the parameters, the entry rule, the sizer, the capital and the
costs are rebuilt from params.json. The inputs are compared first, then the
equity curve. Every artifact of the run is read from --runs-dir.

Usage:
    python scripts/reproduce_run.py --run-id 20260722_120000_ema_crossover_gold

Exit codes:
    0  inputs and equity match (legacy run: equity matches)
    1  inputs match and the equity curve differs
    2  error: the run could not be loaded or replayed
    3  a price series differs
    4  every price series matches and another input differs
    5  legacy run: the equity curve differs, cause not known

A carry run saved without carry_chain whose equity curve differs exits 5: the
chain selection of that time is not reproduced.

A legacy run is one saved without input hashes. It is replayed over its
recorded window at levels of 0, or by its stored signal_threshold where the
stored positions show that the threshold was applied. A legacy spread run is
replayed without a gate.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

# Values the launch paths use when a parameter was left out.
_DEFAULT_PARAMETERS: dict[str, dict[str, Any]] = {
    "ema_crossover": {"fast_period": 50, "slow_period": 200},
    "momentum": {"lookback_period": 20},
    "rsi_reversion": {"period": 14},
    "donchian_breakout": {"channel_period": 20},
}


def _hash_equity_curve(equity_values: list[float]) -> str:
    """SHA256 of rounded equity curve values (2dp). Matches golden-master pattern."""
    rounded = [round(v, 2) for v in equity_values]
    return hashlib.sha256(json.dumps(rounded).encode()).hexdigest()[:16]


def _build_sizer(sizing: dict[str, Any] | None) -> Any:
    """Rebuild the sizer from describe(); None leaves the configured default."""
    from src.backtesting.sizing import FixedNotionalSizer, VolatilityScaledSizer

    if not sizing:
        return None
    values = dict(sizing)
    kind = values.pop("sizer", None)
    if kind == "fixed_notional":
        return FixedNotionalSizer(**values)
    if kind == "volatility_scaled":
        return VolatilityScaledSizer(**values)
    raise ValueError(f"unknown sizer: {kind}")


def _replay(run_dir: Path) -> int:
    """Replay one run and return the exit code."""
    import pandas as pd

    from src.backtesting.engine import VectorizedBacktester
    from src.backtesting.pipeline_builder import build_pipeline_components
    from src.backtesting.run_record import NOT_LOADED, PRICE_PREFIX, build_run_record
    from src.core.config import Config
    from src.data.loader import DataLoader
    from src.research.pipeline import FeaturePipeline
    from src.signal.entry_rules import (
        SOURCE_DEFAULT,
        EntryRule,
        resolve_legacy_entry_rule,
    )
    from src.signal.position import PositionSignalConstructor
    from src.validation.trials import classify_stored_positions

    stored = json.loads((run_dir / "params.json").read_text(encoding="utf-8"))
    strategy = stored.get("strategy_name") or stored.get("strategy", "")
    asset = stored.get("asset", "")
    if not strategy or not asset:
        raise ValueError(f"no strategy or asset in params.json: {list(stored)}")
    parameters = dict(stored.get("parameters") or {})
    original = pd.read_parquet(run_dir / "equity_curve.parquet")["equity"]
    if original.empty:
        raise ValueError("the stored equity curve is empty")
    legacy = stored.get("ohlcv_sha256") is None
    old_chain = strategy == "carry" and stored.get("carry_chain") is None
    chain_note = "the chain selection of that time is not reproduced"

    print(f"  asset:    {asset}")
    print(f"  strategy: {strategy}")
    print(f"  params:   {parameters}")
    print(f"  window:   {stored['data_start']} to {stored['data_end']}")

    config = Config.load()
    costs = stored.get("cost_model_params") or {}
    if costs:
        config.costs = {
            **config.costs,
            "default_commission_usd": costs["commission_per_trade"],
            "default_slippage_ticks": costs["slippage_ticks"],
        }
    ohlcv = DataLoader(config).load(
        asset,
        start=datetime.date.fromisoformat(stored["data_start"]),
        end=datetime.date.fromisoformat(stored["data_end"]),
    )

    used = {**_DEFAULT_PARAMETERS.get(strategy, {}), **parameters}
    # A legacy spread run had one gate over its whole window, which the current
    # signal does not build; it is replayed without a gate.
    legacy_spread = legacy and strategy == "wti_brent_spread"
    if legacy_spread:
        used["gate"] = "none"
    indicators, signal_gen = build_pipeline_components(
        strategy_name=strategy,
        parameters=used,
        config=config,
    )
    frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
    raw_signal = signal_gen.generate(frame)

    def run(rule: EntryRule) -> Any:
        positions = PositionSignalConstructor().build(
            raw_signal,
            entry=rule.entry_long,
            exit=rule.exit,
            entry_short=rule.entry_short,
        )
        backtester = VectorizedBacktester(
            asset=asset,
            strategy_name=strategy,
            signal_name=getattr(signal_gen, "name", strategy),
            config=config,
            parameters=parameters,
            initial_capital_usd=stored.get("initial_capital_usd", 1_000_000.0),
            sizer=_build_sizer(stored.get("sizing")),
        )
        return backtester.run(positions, ohlcv)

    if legacy:
        rule = EntryRule(0.0, 0.0, 0.0, SOURCE_DEFAULT)
        legacy_rule = resolve_legacy_entry_rule(parameters)
        if legacy_rule is not None:
            label = "UNVERIFIED"
            positions_path = run_dir / "positions.parquet"
            if positions_path.is_file():
                label = classify_stored_positions(
                    pd.read_parquet(positions_path)["position"],
                    run(legacy_rule).positions,
                    run(rule).positions,
                    asset=asset,
                ).label
            print(f"  legacy class: {label}")
            if label != "LABEL":
                rule = legacy_rule
    else:
        rule = EntryRule(**stored["entry_rule"])
    print(f"  entry rule: {rule}")

    result = run(rule)
    original_hash = _hash_equity_curve(original.values.tolist())
    reproduced_hash = _hash_equity_curve(result.equity_curve.values.tolist())
    same_equity = original_hash == reproduced_hash
    print(f"  original equity curve hash:   {original_hash} ({len(original)} bars)")
    print(
        f"  reproduced equity curve hash: {reproduced_hash} "
        f"({len(result.equity_curve)} bars)"
    )

    if legacy:
        print()
        if same_equity:
            print("REPRODUCED: legacy run, partial replay: inputs not recorded")
            return 0
        print("MISMATCH: legacy run: cause not known")
        if legacy_spread:
            print("the spread gate of that time is not reproduced")
        if old_chain:
            print(chain_note)
        return 5

    record = build_run_record(
        result.metadata,
        config=config,
        ohlcv=ohlcv,
        rule=rule,
        signal_gen=signal_gen,
    )
    then = {"ohlcv": stored["ohlcv_sha256"], **(stored.get("input_hashes") or {})}
    now = {"ohlcv": record["ohlcv_sha256"], **record["input_hashes"]}
    differing = []
    for name in sorted({*then, *now}):
        state = "matches"
        if then.get(name) != now.get(name):
            state = "differs"
            differing.append(name)
        note = " (not loaded)" if now.get(name) == NOT_LOADED else ""
        print(f"  input {name}: {state}{note}")

    print()
    if old_chain and not same_equity:
        print(f"MISMATCH: carry run saved without carry_chain: {chain_note}")
        return 5
    if differing:
        heading = "equity matches, inputs changed" if same_equity else "inputs changed"
        print(f"{heading}: {', '.join(differing)}")
        prices = [
            name
            for name in differing
            if name == "ohlcv" or name.startswith(PRICE_PREFIX)
        ]
        return 3 if prices else 4
    if same_equity:
        print(f"REPRODUCED: inputs and equity curve match ({reproduced_hash})")
        return 0
    print("MISMATCH: every input matches and the equity curve differs: code changed")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify reproducibility of a completed backtest run."
    )
    parser.add_argument(
        "--run-id",
        required=True,
        help="Run ID to reproduce (e.g. 20260722_120000_ema_crossover_gold)",
    )
    parser.add_argument(
        "--runs-dir",
        default="data/runs",
        help="Directory containing run artifacts (default: data/runs)",
    )
    args = parser.parse_args()

    print(f"Reproducing run: {args.run_id}")
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    try:
        return _replay(Path(args.runs_dir) / args.run_id)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
