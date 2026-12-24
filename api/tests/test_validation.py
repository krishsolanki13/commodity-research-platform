"""API tests for POST /api/validation/run, GET /status, GET /report.

6 tests. Uses TestClient (synchronous). State setup uses the router's
_register/_update helpers to match the module's own state management pattern.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import app

client = TestClient(app)

# ── Shared fixtures ───────────────────────────────────────────────────────────

_LAUNCH_PAYLOAD = {
    "asset": "gold",
    "strategy_name": "ema_crossover",
    "parameters": {"fast_period": 50, "slow_period": 200},
    "n_splits": 2,
    "embargo_bars": 5,
}

_MINIMAL_REPORT = {
    "validation_run_id": "20240101_120000_validation_gold_ema_crossover",
    "asset": "gold",
    "strategy_name": "ema_crossover",
    "parameters": {"fast_period": 50, "slow_period": 200},
    "n_splits": 2,
    "embargo_bars": 5,
    "computation_date": "2024-01-01",
    "folds": [],
    "insample_sharpe": 0.42,
    "outsample_sharpe": 0.18,
    "insample_return": 0.15,
    "outsample_return": 0.06,
    "median_oos_is_sharpe_ratio": 0.43,
    "sharpe_se": 0.22,
    "psr": 0.72,
    "n_trials": 47,
    "sr_benchmark": 1.85,
    "dsr": 0.23,
    "is_significant": False,
    "dsr_threshold": 0.95,
}


# ── Test 1: POST /run returns 202 ─────────────────────────────────────────────


@pytest.mark.slow
@pytest.mark.timeout(0)
def test_validation_launch_returns_202_with_run_id() -> None:
    """POST /api/validation/run returns 202 Accepted with a validation_run_id."""
    response = client.post("/api/validation/run", json=_LAUNCH_PAYLOAD)
    assert response.status_code == 202, response.text
    data = response.json()
    assert "validation_run_id" in data, f"Missing validation_run_id in {data}"
    assert "status" in data
    assert "gold" in data["validation_run_id"]
    assert "ema_crossover" in data["validation_run_id"]


# ── Test 2: GET /status returns queued ───────────────────────────────────────


def test_validation_status_returns_queued_immediately_after_launch() -> None:
    """GET /status returns 'queued' for a task in queued state."""
    import api.routers.validation as val_router

    test_run_id = "20240101_000000_validation_gold_ema_crossover_statustest"
    val_router._register(test_run_id)

    try:
        response = client.get(f"/api/validation/{test_run_id}/status")
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "queued"
        assert data["validation_run_id"] == test_run_id
    finally:
        val_router._validation_tasks.pop(test_run_id, None)


# ── Test 3: GET /report returns 409 before complete ──────────────────────────


def test_validation_report_returns_409_before_complete() -> None:
    """GET /report returns 409 when the run exists but is not yet complete."""
    import api.routers.validation as val_router

    test_run_id = "20240101_000000_validation_gold_ema_crossover_409test"
    val_router._register(test_run_id)
    val_router._update(test_run_id, "running")

    try:
        response = client.get(f"/api/validation/{test_run_id}/report")
        assert response.status_code == 409, response.text
        detail = response.json().get("detail", {})
        assert detail.get("code") == "VALIDATION_NOT_COMPLETE"
    finally:
        val_router._validation_tasks.pop(test_run_id, None)


# ── Test 4: GET /report returns 200 from disk ────────────────────────────────


def test_validation_report_returns_200_from_disk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /report reads from disk and returns 200 with correct fields."""
    import api.routers.validation as val_router

    run_id = _MINIMAL_REPORT["validation_run_id"]
    run_dir = tmp_path / run_id
    run_dir.mkdir()
    (run_dir / "validation_report.json").write_text(
        json.dumps(_MINIMAL_REPORT), encoding="utf-8"
    )

    monkeypatch.setattr(val_router, "_VALIDATION_DIR", tmp_path)
    # Ensure run is NOT in memory (pure disk path)
    val_router._validation_tasks.pop(run_id, None)

    response = client.get(f"/api/validation/{run_id}/report")
    assert response.status_code == 200, response.text

    data = response.json()
    assert data["validation_run_id"] == run_id
    assert data["asset"] == "gold"
    assert data["dsr"] == pytest.approx(0.23)
    assert data["is_significant"] is False
    assert data["n_trials"] == 47
    assert isinstance(data["folds"], list)


# ── Test 5: GET /status returns complete for disk-backed run ─────────────────


def test_validation_status_returns_complete_for_disk_backed_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /status returns 'complete' when artifact is on disk but not in memory."""
    import api.routers.validation as val_router

    run_id = "20240202_090000_validation_gold_ema_crossover_disktest"
    run_dir = tmp_path / run_id
    run_dir.mkdir()
    (run_dir / "validation_report.json").write_text(
        json.dumps({**_MINIMAL_REPORT, "validation_run_id": run_id}),
        encoding="utf-8",
    )

    monkeypatch.setattr(val_router, "_VALIDATION_DIR", tmp_path)
    val_router._validation_tasks.pop(run_id, None)  # simulate post-restart state

    response = client.get(f"/api/validation/{run_id}/status")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "complete"


# ── Test 6: Unknown run returns 404 ──────────────────────────────────────────


def test_validation_unknown_run_returns_404(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /status and GET /report both return 404 for an entirely unknown run_id."""
    import api.routers.validation as val_router

    monkeypatch.setattr(val_router, "_VALIDATION_DIR", tmp_path)  # empty dir

    fake_id = "99991231_235959_validation_nonexistent_run"
    val_router._validation_tasks.pop(fake_id, None)

    status_resp = client.get(f"/api/validation/{fake_id}/status")
    assert status_resp.status_code == 404, status_resp.text
    assert status_resp.json()["detail"]["code"] == "VALIDATION_NOT_FOUND"

    report_resp = client.get(f"/api/validation/{fake_id}/report")
    assert report_resp.status_code == 404, report_resp.text


# ── Trial-set report fields ───────────────────────────────────────────────────

_NEW_TRIAL_FIELDS = {
    "n_trials_raw": 5,
    "n_trials_distinct": 4,
    "n_trials_unique": 3,
    "n_trials_effective": 2,
    "n_trials_invalid": 1,
    "n_trials_legacy": 1,
    "trial_sharpe_std": 0.3,
    "dsr_effective_n": 3.0,
    "dsr_method": "trial_dispersion",
    "sharpe_se_method": "mertens_2002",
    "trial_set_sha256": "abc123def456",
}


def _canonical_sha256(obj: object) -> str:
    """SHA-256 of the canonical JSON encoding of obj."""
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def test_report_response_carries_trial_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /report returns every trial-set field and omits the internal path."""
    import api.routers.validation as val_router

    run_id = "20240303_120000_validation_gold_ema_crossover_trialfields"
    run_dir = tmp_path / run_id
    run_dir.mkdir()
    payload = {
        **_MINIMAL_REPORT,
        "validation_run_id": run_id,
        **_NEW_TRIAL_FIELDS,
        "trial_set_path": str(run_dir / "trial_set.json"),
    }
    (run_dir / "validation_report.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )

    monkeypatch.setattr(val_router, "_VALIDATION_DIR", tmp_path)
    val_router._validation_tasks.pop(run_id, None)

    response = client.get(f"/api/validation/{run_id}/report")
    assert response.status_code == 200, response.text

    data = response.json()
    for name, value in _NEW_TRIAL_FIELDS.items():
        assert name in data, f"missing field {name}"
        if isinstance(value, float):
            assert data[name] == pytest.approx(value)
        else:
            assert data[name] == value
    assert "trial_set_path" not in data


def test_report_without_trial_fields_still_loads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A legacy report without trial-set fields still loads with None defaults."""
    import api.routers.validation as val_router

    run_id = "20240303_130000_validation_gold_ema_crossover_legacyfields"
    run_dir = tmp_path / run_id
    run_dir.mkdir()
    (run_dir / "validation_report.json").write_text(
        json.dumps({**_MINIMAL_REPORT, "validation_run_id": run_id}),
        encoding="utf-8",
    )

    monkeypatch.setattr(val_router, "_VALIDATION_DIR", tmp_path)
    val_router._validation_tasks.pop(run_id, None)

    response = client.get(f"/api/validation/{run_id}/report")
    assert response.status_code == 200, response.text

    data = response.json()
    for name in _NEW_TRIAL_FIELDS:
        assert data.get(name) is None


def test_validation_task_writes_trial_set_next_to_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The background task writes trial_set.json beside a matching report hash."""
    import datetime

    import api.routers.validation as val_router
    import src.validation.mlflow_client as mlflow_client_mod
    import src.validation.walk_forward as walk_forward_mod
    from api.models import ValidationLaunchRequest
    from src.core.types import ValidationReport

    run_id = "20240303_140000_validation_gold_ema_crossover_tasktest"
    manifest = {
        "trials": [
            {"key": "a", "sharpe": 0.4, "position_hash": "h1", "legacy": False},
            {"key": "b", "sharpe": 0.1, "position_hash": "h2", "legacy": True},
        ],
        "n_trials_raw": 2,
        "n_trials_distinct": 2,
        "n_trials_unique": 2,
        "n_trials_effective": 2,
    }

    report = ValidationReport(
        validation_run_id=run_id,
        asset="gold",
        strategy_name="ema_crossover",
        parameters={"fast_period": 50, "slow_period": 200},
        n_splits=2,
        embargo_bars=5,
        computation_date=datetime.date(2024, 3, 3),
        folds=[],
        insample_sharpe=0.42,
        outsample_sharpe=0.18,
        insample_return=0.15,
        outsample_return=0.06,
        median_oos_is_sharpe_ratio=0.43,
        sharpe_se=0.22,
        psr=0.72,
        n_trials=2,
        sr_benchmark=1.85,
        dsr=0.23,
        is_significant=False,
        dsr_threshold=0.95,
    )
    # The background task serializes this manifest via write_trial_set and sets
    # the report's trial_set_sha256 from the returned hash.
    report.trial_set_manifest = manifest

    class _StubValidator:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def validate(self, *args: object, **kwargs: object) -> ValidationReport:
            return report

    monkeypatch.setattr(walk_forward_mod, "WalkForwardValidator", _StubValidator)
    monkeypatch.setattr(
        mlflow_client_mod, "get_trial_count", lambda asset, strategy_name: 1
    )
    monkeypatch.setattr(val_router, "_VALIDATION_DIR", tmp_path)

    request = ValidationLaunchRequest(
        asset="gold",
        strategy_name="ema_crossover",
        parameters={"fast_period": 50, "slow_period": 200},
        n_splits=2,
        embargo_bars=5,
    )

    val_router._register(run_id)
    try:
        val_router._run_validation_task(run_id, request)
    finally:
        val_router._validation_tasks.pop(run_id, None)

    run_dir = tmp_path / run_id
    trial_set_path = run_dir / "trial_set.json"
    report_path = run_dir / "validation_report.json"
    assert trial_set_path.exists(), "trial_set.json was not written"
    assert report_path.exists(), "validation_report.json was not written"

    content = json.loads(trial_set_path.read_text(encoding="utf-8"))
    content.pop("manifest_sha256", None)
    recomputed = _canonical_sha256(content)

    report_json = json.loads(report_path.read_text(encoding="utf-8"))
    assert report_json["trial_set_sha256"] == recomputed
