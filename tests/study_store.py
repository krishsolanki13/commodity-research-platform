"""A small synthetic data folder and a loader for the research studies.

A helper for the tests of scripts/research. The store has six price series, the
weekly positioning and inventory files, and contracts only where a test asks.
"""

from __future__ import annotations

import ast
import csv
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd
import pytest
from synthetic_store import (
    bars,
    random_walk,
    temporary_config,
    write_contracts,
    write_prices,
)

from src.core.config import Config
from src.data.release_calendar import cot_release_table, eia_release_table

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "research"
ASSETS = ("gold", "silver", "copper", "wti", "brent", "natural_gas")
FIRST_DAY = "2018-01-02"
N_BARS = 1100
COMMIT = "a" * 40
RETURNS_BASIS = (
    "Returns use an unadjusted front-month price series and exclude roll return."
)


def load_study(name: str) -> ModuleType:
    """Import a module of scripts/research, as the script itself would be run."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    return importlib.import_module(name)


def trading_days(n: int = N_BARS) -> pd.DatetimeIndex:
    """Business days without a time zone."""
    return pd.bdate_range(FIRST_DAY, periods=n)


def _weekly(days: pd.DatetimeIndex, frequency: str) -> pd.DatetimeIndex:
    return pd.date_range(days[0], days[-10], freq=frequency)


def _write_weekly(config: Config, days: pd.DatetimeIndex) -> None:
    """Positioning ranks and inventory surprises with their effective dates."""
    processed = Path(config.paths["processed_data"])
    reports, periods = _weekly(days, "W-TUE"), _weekly(days, "W-FRI")
    cot = cot_release_table(reports).set_index("report_date")
    eia = eia_release_table(periods).set_index("period")
    for folder in ("cot", "eia"):
        (processed / folder).mkdir(parents=True, exist_ok=True)
    for seed, asset in enumerate(ASSETS):
        rng = np.random.default_rng(900 + seed)
        level = 50.0 + 45.0 * np.sin(np.arange(len(reports)) / (4.0 + seed))
        frame = pd.DataFrame(
            {
                "percentile_rank": np.clip(
                    level + rng.normal(0, 5, len(level)), 0, 100
                ),
                "effective_date": pd.DatetimeIndex(
                    cot.loc[reports, "effective_date"]
                ).tz_localize("UTC"),
            },
            index=reports.tz_localize("UTC"),
        )
        frame.to_parquet(processed / "cot" / f"{asset}.parquet")
    surprise = np.random.default_rng(950).normal(0.0, 1.5, len(periods))
    for asset in ("wti", "brent"):
        frame = pd.DataFrame(
            {
                "surprise_zscore": surprise,
                "effective_date": pd.DatetimeIndex(
                    eia.loc[periods, "effective_date"]
                ).tz_localize("UTC"),
            },
            index=periods.tz_localize("UTC"),
        )
        frame.to_parquet(processed / "eia" / f"{asset}.parquet")


def add_contracts(config: Config, asset: str, days: pd.DatetimeIndex) -> None:
    """Contracts with bars on these days only, so the curve is valid on them."""

    def closes(month: int, traded: pd.DatetimeIndex) -> np.ndarray:
        wave = 0.6 * np.sin(np.arange(len(traded)) / 6.0)
        return 80.0 + (month % 12) * wave

    write_contracts(config, asset, days, closes, n_ahead=6)


def small_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, n: int = N_BARS
) -> Config:
    """A complete store in tmp_path, and a checkout that looks clean.

    The commit and the state of the real checkout would make a test depend on
    whether its author has committed, so both are fixed here.
    """
    config = temporary_config(tmp_path, monkeypatch)
    processed = Path(config.paths["processed_data"])
    monkeypatch.setattr(
        "src.data.cot_loader._COT_DIR", processed / "cot", raising=False
    )
    monkeypatch.setattr(
        "src.data.eia_loader._EIA_DIR", processed / "eia", raising=False
    )
    days = trading_days(n)
    for seed, asset in enumerate(ASSETS):
        write_prices(config, asset, bars(random_walk(n, 40 + seed), days))
    wti = pd.read_parquet(processed / "continuous" / "wti.parquet")["close"]
    gap = np.random.default_rng(3).normal(2.0, 0.6, size=n)
    write_prices(config, "brent", bars(wti.to_numpy() + gap, days))
    _write_weekly(config, days)

    common = load_study("study_common")
    monkeypatch.setattr(common, "code_state", lambda: (COMMIT, False))
    snapshot = {"git_sha": COMMIT[:8], "dirty_flag": False, "package_versions": {}}
    # Each backtest asks git for the commit; the answer does not matter here.
    monkeypatch.setattr("src.core.provenance.capture", lambda: dict(snapshot))
    monkeypatch.setattr(
        "src.backtesting.engine.VectorizedBacktester._get_git_commit_hash",
        staticmethod(lambda: COMMIT),
    )
    for module in ("src.validation.walk_forward", "src.performance.portfolio"):
        monkeypatch.setattr(f"{module}.capture", lambda: dict(snapshot))
    return config


def read_table(path: Path) -> list[dict[str, str]]:
    """The rows of a study CSV as text."""
    with open(path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def table_bytes(folder: Path) -> dict[str, bytes]:
    """Every CSV of a study folder, to compare two runs byte by byte."""
    return {path.name: path.read_bytes() for path in sorted(folder.glob("*.csv"))}


def read_document(path: Path) -> dict[str, Any]:
    """A study JSON document."""
    content = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(content, dict)
    return content


def tables_without_basis(folder: Path) -> list[str]:
    """CSV files with a figure that depends on returns and no basis on a row."""
    words = ("return", "pnl", "sharpe", "psr", "dsr", "var_", "exceptions")
    found = []
    for path in sorted(folder.glob("*.csv")):
        rows = read_table(path)
        with open(path, encoding="utf-8", newline="") as handle:
            columns = next(csv.reader(handle))
        depends = any(word in name for name in columns for word in words)
        said = {row.get("returns_basis") for row in rows}
        if depends and ("returns_basis" not in columns or not said <= {RETURNS_BASIS}):
            found.append(path.name)
    return found


def platform_overrides(module: ModuleType) -> list[str]:
    """Assignments to an attribute of an imported name, and the data-root name.

    A study that changes the platform while it runs does not measure the
    platform. Paths come from Config, never from the environment.
    """
    text = Path(str(module.__file__)).read_text(encoding="utf-8")
    tree = ast.parse(text)
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom | ast.Import)
        for alias in node.names
    }
    found = [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id in imported
    ]
    return found + (["CRP_DATA_ROOT"] if "CRP_DATA_ROOT" in text else [])
