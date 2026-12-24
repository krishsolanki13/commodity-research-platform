"""Record of what a backtest run used: entry rule, input hashes and input state.

A backtest and its replay build the record with the same function, so a hash
is only ever compared with a hash made the same way.

A signal that reads data beyond the price frame it is given states it in an
attribute named run_facts, set by generate():

    {"data_available": bool | None,
     "degradation_reason": str | None,
     "inputs": {input name: the frame it read, or None if it did not load},
     "gate_status": month, tau, p, open (only a signal with a gate),
     "carry_chain": n_valid_dates, n_dates, first_valid_date (only carry)}

An input name that starts with "price_" is a price series.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pandas as pd

OHLCV_HASH_METHOD = (
    "sha256 of the CSV text of the date index and every column, column names "
    "sorted; floats %.12g, dates %Y-%m-%d, line feed"
)
INPUT_HASH_METHOD = (
    "sha256 of the CSV text of the date index and the columns the signal reads, "
    "column names sorted; floats %.12g, dates %Y-%m-%d, line feed"
)
CONTRACT_STORE_METHOD = (
    "sha256 of one line per *.parquet and *.meta.json file of the asset folder, "
    "sorted by name: file name, space, file sha256"
)
NOT_LOADED = "not_loaded"
PRICE_PREFIX = "price_"

DEGRADATION_REASONS = frozenset(
    {
        "cot_not_available",
        "eia_not_available",
        "adf_gate_closed_all_window",
        "carry_no_valid_chain",
        "spread_leg_not_available",
        "spread_window_too_short",
    }
)


def frame_sha256(frame: pd.DataFrame) -> str:
    """Hash the date index and every column of a frame."""
    ordered = frame[sorted(frame.columns, key=str)]
    text = ordered.to_csv(
        float_format="%.12g",
        date_format="%Y-%m-%d",
        lineterminator=chr(10),
        index_label="date",
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def contract_store_sha256(folder: Path) -> str:
    """Hash every contract file of one asset. No files is a value like any other."""
    files: list[Path] = []
    if folder.is_dir():
        files = [*folder.glob("*.parquet"), *folder.glob("*.meta.json")]
    lines = [
        f"{path.name} {hashlib.sha256(path.read_bytes()).hexdigest()}"
        for path in sorted(files, key=lambda item: item.name)
    ]
    return hashlib.sha256(chr(10).join(lines).encode("utf-8")).hexdigest()


def gate_status_of(signal_gen: object) -> pd.DataFrame | None:
    """Return the gate of each month, for a signal that states one."""
    facts = getattr(signal_gen, "run_facts", None)
    return facts.get("gate_status") if isinstance(facts, Mapping) else None


def build_run_record(
    metadata: Any,
    *,
    config: Any,
    ohlcv: pd.DataFrame,
    rule: Any,
    signal_gen: object,
    ic_gate_override: bool = False,
    evaluation_error: str | None = None,
) -> dict[str, Any]:
    """Return the metadata fields that describe one finished run.

    Call it after the signal has been generated: a signal states its inputs
    while it runs, and reading a contract may add a file to the contract store.

    Args:
        metadata: BacktestMetadata of the run (asset and strategy are read).
        config: Platform Config of the run.
        ohlcv: The price frame the run traded.
        rule: EntryRule used to build the positions.
        signal_gen: The signal generator that produced the raw signal.
        ic_gate_override: True if the run was launched without an evaluation.
        evaluation_error: Why the signal evaluation failed, if it did.

    Returns:
        Keyword arguments for dataclasses.replace(metadata, ...).

    Raises:
        ValueError: If a signal states a reason outside the closed list.
    """
    available: bool | None = True
    reason: str | None = None
    carry_chain: dict[str, Any] | None = None
    hashes: dict[str, str] = {}
    methods: dict[str, str] = {}

    facts = getattr(signal_gen, "run_facts", None)
    if isinstance(facts, Mapping):
        available = facts.get("data_available", True)
        reason = facts.get("degradation_reason")
        carry_chain = facts.get("carry_chain")
        for name, frame in facts.get("inputs", {}).items():
            hashes[name] = NOT_LOADED if frame is None else frame_sha256(frame)
            methods[name] = INPUT_HASH_METHOD
    if reason is not None and reason not in DEGRADATION_REASONS:
        raise ValueError(f"unknown degradation reason: {reason}")

    if metadata.strategy_name == "carry":
        folder = Path(config.paths["contracts_processed"]) / metadata.asset
        hashes["contract_store"] = contract_store_sha256(folder)
        methods["contract_store"] = CONTRACT_STORE_METHOD

    return {
        "entry_rule": dataclasses.asdict(rule),
        "ic_gate_override": ic_gate_override,
        "evaluation_error": evaluation_error,
        "data_available": available,
        "degradation_reason": reason,
        "carry_chain": carry_chain,
        "ohlcv_sha256": frame_sha256(ohlcv),
        "ohlcv_hash_method": OHLCV_HASH_METHOD,
        "input_hashes": hashes,
        "input_hash_methods": methods,
    }
