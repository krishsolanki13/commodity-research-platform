"""The fingerprint names revised prices without failing on them."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import numpy as np
import pandas as pd
import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "data_fingerprint.py"


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("data_fingerprint", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _store(repo: Path, closes: np.ndarray) -> Path:
    index = pd.bdate_range("2026-01-01", periods=len(closes), tz="UTC", name="date")
    frame = pd.DataFrame({"close": closes}, index=index)
    for name in ("continuous/gold", "contracts/gold/GCG26"):
        path = repo / "data" / "processed" / f"{name}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(path)
    weekly = repo / "data" / "processed" / "cot" / "gold.parquet"
    weekly.parent.mkdir(parents=True)
    frame.rename(columns={"close": "net_speculative"}).to_parquet(weekly)
    return repo


def _compare(tool: ModuleType, a: Path, b: Path, tmp_path: Path) -> int:
    files = []
    for number, repo in enumerate((a, b)):
        out = tmp_path / f"{number}.json"
        assert tool.main(["--repo", str(repo), "--out", str(out)]) == 0
        files.append(str(out))
    return tool.main(["--compare", *files])


def test_a_revised_close_is_information_and_not_a_failure(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Failing input: two stores with the same rows and dates, one close changed."""
    closes = np.arange(100.0, 130.0)
    revised = closes.copy()
    revised[7] += 0.01
    a, b = _store(tmp_path / "a", closes), _store(tmp_path / "b", revised)
    code = _compare(tool, a, b, tmp_path)
    printed = capsys.readouterr().out
    assert code == 0
    for name in ("continuous/gold", "contracts/gold/GCG26"):
        assert f"{name}: close prices changed on the same rows and dates" in printed


def test_equal_and_longer_series_are_not_called_revised(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    closes = np.arange(100.0, 130.0)
    a, b = _store(tmp_path / "a", closes), _store(tmp_path / "b", closes)
    longer = _store(tmp_path / "c", np.append(closes, 131.0))
    assert _compare(tool, a, b, tmp_path) == 0
    assert "2 series compared, 0 revised" in capsys.readouterr().out
    assert _compare(tool, a, longer, tmp_path) == 0
    printed = capsys.readouterr().out
    assert "0 series compared, 0 revised" in printed
    assert "2 series have other rows or dates" in printed
    # Lost history still fails.
    assert _compare(tool, longer, a, tmp_path) == 1


def test_an_older_file_without_hashes_is_not_called_unchanged(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Failing input: a fingerprint taken before the hashes were added."""
    new = tool.take_fingerprint(_store(tmp_path, np.arange(100.0, 130.0)))
    old = json.loads(json.dumps(new))
    del old["continuous"]["gold"]["close_sha256"]
    del old["contracts"]["gold"]["tickers"]["GCG26"]["close_sha256"]
    files = [str(tmp_path / "old.json"), str(tmp_path / "new.json")]
    for path, content in zip(files, (old, new), strict=True):
        Path(path).write_text(json.dumps(content), encoding="utf-8")
    assert tool.main(["--compare", *files]) == 0
    printed = capsys.readouterr().out
    assert "0 series compared, 0 revised" in printed
    assert "2 series have no hash in the older file and were not compared" in printed


def test_the_hash_is_the_one_of_the_golden_master(
    tool: ModuleType, tmp_path: Path
) -> None:
    import hashlib

    closes = np.arange(100.0, 130.0)
    fingerprint = tool.take_fingerprint(_store(tmp_path, closes))
    digest = hashlib.sha256(closes.astype("<f8").tobytes()).hexdigest()
    assert fingerprint["continuous"]["gold"]["close_sha256"] == digest
    assert "close_sha256" not in fingerprint["cot"]["gold"]
