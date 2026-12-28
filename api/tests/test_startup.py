"""The run index is filled when the application starts."""

from __future__ import annotations

import json
import time
import warnings
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import create_app
from src.data import run_index


def _wait_for_runs() -> list:
    for _ in range(100):
        rows = run_index.query_runs(limit=5)
        if rows:
            return rows
        time.sleep(0.05)
    return []


def test_the_index_is_filled_from_disk_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failing input: one saved run and no index file."""
    run_id = "20260101_000000-abcdef_ema_crossover_gold"
    folder = tmp_path / run_id
    folder.mkdir()
    metrics = {"run_id": run_id, "scalar_metrics": {"sharpe": 0.5}}
    (folder / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    monkeypatch.setattr(run_index, "_DEFAULT_RUNS_DIR", tmp_path)
    with TestClient(create_app()) as client:
        assert client.get("/api/health").status_code == 200
        rows = _wait_for_runs()
    assert len(rows) == 1
    assert rows[0]["run_id"] == run_id
    assert (rows[0]["strategy"], rows[0]["asset"]) == ("ema_crossover", "gold")


def test_creating_the_application_raises_no_deprecation_warning() -> None:
    """Failing input: a startup hook registered with on_event."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        create_app()
