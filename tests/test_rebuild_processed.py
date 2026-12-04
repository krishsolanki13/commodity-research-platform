"""Offline tests for scripts/rebuild_processed.py (OPS-01).

No real loader and no real data folder: loaders are fakes, paths live in tmp_path.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pandas as pd
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "rebuild_processed.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("rebuild_processed_ut", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rp = _load_script()


def _frame(first: str = "2026-11-02", last: str = "2026-12-03") -> pd.DataFrame:
    index = pd.date_range(first, last, freq="B", tz="UTC", name="date")
    return pd.DataFrame({"close": 1.0}, index=index)


class FakeContinuousLoader:
    def __init__(self, fail: tuple[str, ...] = (), empty: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[str, bool]] = []
        self._fail = fail
        self._empty = empty

    def load(
        self,
        asset: str,
        start: Any = None,
        end: Any = None,
        force_reload: bool = False,
    ) -> pd.DataFrame:
        self.calls.append((asset, force_reload))
        if asset in self._fail:
            raise ValueError(f"boom {asset}")
        if asset in self._empty:
            return _frame().iloc[0:0]
        return _frame()


class FakeContractLoader:
    def __init__(self, fail: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[str, str, bool]] = []
        self._fail = fail

    def load_contract(
        self, asset: str, ticker: str, force_reload: bool = False
    ) -> pd.DataFrame:
        self.calls.append((asset, ticker, force_reload))
        if ticker in self._fail:
            raise FileNotFoundError(ticker)
        return _frame()


def _make_cfg(tmp_path: Path, backend: str = "parquet") -> SimpleNamespace:
    raw_contracts = tmp_path / "data" / "raw" / "contracts"
    for ticker, asset in (
        ("GCZ26", "gold"),
        ("GCG27", "gold"),
        ("XYZ", "gold"),
        ("SIZ26", "silver"),
    ):
        (raw_contracts / asset).mkdir(parents=True, exist_ok=True)
        (raw_contracts / asset / f"{ticker}.csv").write_text(
            "Date,Open,High,Low,Close,Volume\n", encoding="utf-8"
        )
    processed = tmp_path / "data" / "processed" / "contracts" / "gold"
    processed.mkdir(parents=True)
    (processed / "GCZ26.parquet").write_bytes(b"x")
    (processed / "GCZ26.meta.json").write_text(
        json.dumps({"expiry_date": "2026-12-29", "first_notice_date": None}),
        encoding="utf-8",
    )
    (processed / "GCH26.parquet").write_bytes(b"x")  # processed, no raw CSV
    continuous_raw = tmp_path / "data" / "raw" / "continuous"
    continuous_raw.mkdir(parents=True)
    (continuous_raw / "gold.csv").write_text("Date,Close\n", encoding="utf-8")
    return SimpleNamespace(
        paths={
            "raw_data": str(tmp_path / "data" / "raw") + "/",
            "processed_data": str(tmp_path / "data" / "processed") + "/",
            "contracts_raw": str(raw_contracts) + "/",
            "contracts_processed": str(tmp_path / "data" / "processed" / "contracts")
            + "/",
        },
        assets={"gold": {"contract_root": "GC"}, "silver": {"contract_root": "SI"}},
        storage_backend=backend,
    )


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file()
    }


def test_rebuild_continuous_forces_reload_and_summarises() -> None:
    loader = FakeContinuousLoader()
    bars, first, last = rp.rebuild_continuous(loader, "gold")
    assert loader.calls == [("gold", True)]
    assert bars == len(_frame())
    assert (first, last) == ("2026-11-02", "2026-12-03")


def test_rebuild_contract_forces_reload() -> None:
    loader = FakeContractLoader()
    bars, first, last = rp.rebuild_contract(loader, "gold", "GCZ26")
    assert loader.calls == [("gold", "GCZ26", True)]
    assert bars == len(_frame())
    assert (first, last) == ("2026-11-02", "2026-12-03")


def test_empty_frame_is_an_error() -> None:
    with pytest.raises(ValueError, match="0 rows"):
        rp.rebuild_continuous(FakeContinuousLoader(empty=("gold",)), "gold")


def test_run_rebuilds_every_asset_and_every_raw_contract(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    continuous = FakeContinuousLoader()
    contracts = FakeContractLoader()
    lines: list[str] = []
    code = rp.run(
        cfg,
        ["gold", "silver"],
        do_continuous=True,
        do_contracts=True,
        dry_run=False,
        continuous_loader=continuous,
        contract_loader=contracts,
        out=lines.append,
    )
    assert code == 0
    assert continuous.calls == [("gold", True), ("silver", True)]
    assert sorted(contracts.calls) == [
        ("gold", "GCG27", True),
        ("gold", "GCZ26", True),
        ("gold", "XYZ", True),
        ("silver", "SIZ26", True),
    ]
    assert lines[-1] == "RESULT: OK"
    assert any(line.startswith("gold") and "contracts: 3 ok" in line for line in lines)


def test_run_continues_after_a_failure_and_exits_nonzero(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    continuous = FakeContinuousLoader(fail=("gold",))
    contracts = FakeContractLoader(fail=("GCG27",))
    lines: list[str] = []
    code = rp.run(
        cfg,
        ["gold", "silver"],
        do_continuous=True,
        do_contracts=True,
        dry_run=False,
        continuous_loader=continuous,
        contract_loader=contracts,
        out=lines.append,
    )
    assert code == 1
    assert ("silver", True) in continuous.calls
    assert ("silver", "SIZ26", True) in contracts.calls
    assert ("gold", "GCZ26", True) in contracts.calls
    assert any("FAILED gold: continuous: ValueError: boom gold" in x for x in lines)
    assert any("FAILED gold: contract GCG27: FileNotFoundError" in x for x in lines)
    assert lines[-1] == "RESULT: FAILED (2 failure(s))"


def test_flags_select_what_is_rebuilt(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path)
    continuous = FakeContinuousLoader()
    contracts = FakeContractLoader()
    code = rp.run(
        cfg,
        ["silver"],
        do_continuous=False,
        do_contracts=True,
        dry_run=False,
        continuous_loader=continuous,
        contract_loader=contracts,
        out=lambda _line: None,
    )
    assert code == 0
    assert continuous.calls == []
    assert contracts.calls == [("silver", "SIZ26", True)]


def test_dry_run_builds_no_loader_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path)

    class Boom:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("a loader was constructed during --dry-run")

    monkeypatch.setattr("src.data.loader.DataLoader", Boom)
    monkeypatch.setattr("src.data.contract_loader.ContractDataLoader", Boom)
    before = _snapshot(tmp_path)
    lines: list[str] = []
    code = rp.run(
        cfg,
        ["gold", "silver"],
        do_continuous=True,
        do_contracts=True,
        dry_run=True,
        out=lines.append,
    )
    assert code == 0
    assert _snapshot(tmp_path) == before
    assert lines[-1].startswith("DRY RUN: no loader was constructed")


def test_dry_run_reports_unprocessed_orphans_unparseable_and_sidecars(
    tmp_path: Path,
) -> None:
    cfg = _make_cfg(tmp_path)
    lines: list[str] = []
    rp.run(
        cfg,
        ["gold"],
        do_continuous=True,
        do_contracts=True,
        dry_run=True,
        out=lines.append,
    )
    text = "\n".join(lines)
    assert "contracts: 3 raw CSV" in text
    assert "no processed Parquet yet: ['GCG27', 'XYZ']" in text
    assert "no raw CSV (not touched by this script): ['GCH26']" in text
    assert "cannot parse: ['XYZ']" in text
    assert "expiry_date set: 1; first_notice_date set: 0" in text


def test_non_parquet_backend_is_refused(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, backend="clickhouse")
    lines: list[str] = []
    code = rp.run(
        cfg,
        ["gold"],
        do_continuous=True,
        do_contracts=True,
        dry_run=True,
        out=lines.append,
    )
    assert code == 2
    assert "Refusing to run" in lines[0]


def test_main_with_nothing_to_do_exits_2() -> None:
    assert rp.main(["--no-continuous", "--no-contracts"]) == 2


def test_main_rejects_an_unknown_asset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(SCRIPT.parent.parent)  # restored after the test
    assert rp.main(["--assets", "no_such_asset", "--dry-run"]) == 2
