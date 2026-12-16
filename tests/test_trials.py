"""Behaviour tests for the trial registry and trial-set evaluation.

The registry reads finished strategy runs from an MLflow file store, collapses
duplicate parameter configurations, flags legacy and out-of-bounds entries, and
feeds trial-set evaluation (distinct / unique / effective counts and a hashed
manifest). Each test builds its own store under tmp_path, passes a lightweight
config namespace, and never touches a live tracking store or the network.
Names under test are imported inside each test body.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")

_PREFIX = "commodity_research"


# ---------------------------------------------------------------------------
# Store + data builders (not the names under test)
# ---------------------------------------------------------------------------


def _store_uri(tmp_path: Path) -> str:
    """File-store tracking URI rooted under tmp_path."""
    return (tmp_path / "mlruns").as_uri()


def _client(uri: str):
    from mlflow.tracking import MlflowClient

    return MlflowClient(tracking_uri=uri)


def _config(uri: str) -> SimpleNamespace:
    """Minimal config namespace carrying the two MLflow attributes used."""
    return SimpleNamespace(
        mlflow_experiment_prefix=_PREFIX,
        mlflow_tracking_uri=uri,
    )


def _experiment(client, asset: str) -> str:
    return client.create_experiment(f"{_PREFIX}_{asset}")


def _make_run(
    client,
    exp_id: str,
    strategy_name: str | None,
    params: dict,
    *,
    kind: str | None = "backtest",
    status: str = "FINISHED",
    run_name: str | None = None,
) -> str:
    """Create one MLflow run with params, an optional kind tag, and a status.

    Strategy parameters are logged with the live-store ``param_`` prefix.
    """
    run = client.create_run(exp_id, run_name=run_name)
    run_id = run.info.run_id
    if strategy_name is not None:
        client.log_param(run_id, "strategy_name", strategy_name)
    for key, value in params.items():
        client.log_param(run_id, f"param_{key}", value)
    if kind is not None:
        client.set_tag(run_id, "kind", kind)
    if status != "RUNNING":
        client.set_terminated(run_id, status=status)
    return run_id


def _synthetic_ohlcv(n: int = 400, seed: int = 7) -> pd.DataFrame:
    """Deterministic NormalizedOHLCV frame long enough for EMA strategies."""
    rng = np.random.default_rng(seed)
    walk = rng.normal(0.0, 0.8, size=n).cumsum()
    closes = [max(100.0 + float(step), 5.0) for step in walk]
    dates = pd.bdate_range(start="2020-01-02", periods=n, freq="B")
    opens = [closes[0]] + closes[:-1]
    df = pd.DataFrame(
        {
            "open": opens,
            "high": [c * 1.001 for c in closes],
            "low": [c * 0.999 for c in closes],
            "close": closes,
            "volume": [25000.0] * n,
            "open_interest": [float("nan")] * n,
        },
        index=pd.DatetimeIndex(dates, tz="UTC"),
    )
    df.attrs["source"] = "synthetic"
    df.attrs["continuous"] = True
    return df


def _canonical_sha256(obj: object) -> str:
    """SHA-256 of the canonical JSON encoding of obj."""
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Registry filtering
# ---------------------------------------------------------------------------


def test_registry_excludes_pytest_test_runs(tmp_path: Path) -> None:
    """Pytest sentinel runs are absent from a catalog strategy's population."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover", {"fast_period": 10, "slow_period": 50})
    _make_run(client, exp, "test", {"fast_period": 10, "slow_period": 50})

    result = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")

    assert len(result.configs) == 1
    assert result.n_runs_raw == 1


def test_registry_exact_strategy_match(tmp_path: Path) -> None:
    """Only exact strategy_name param matches count; run-name substrings do not."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover_v2", {"fast_period": 10, "slow_period": 50})
    _make_run(
        client,
        exp,
        "momentum",
        {"lookback_period": 20},
        run_name="20200101_000000_ema_crossover_gold",
    )

    registry = TrialRegistry(_config(uri), tracking_uri=uri)

    assert len(registry.read("gold", "ema_crossover").configs) == 0
    assert len(registry.read("gold", "ema_crossover_v2").configs) == 1


def test_registry_finished_only(tmp_path: Path) -> None:
    """Only FINISHED runs count — FAILED and RUNNING share the same param set."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    params = {"fast_period": 10, "slow_period": 50}
    _make_run(client, exp, "ema_crossover", params, status="FINISHED")
    _make_run(client, exp, "ema_crossover", params, status="FAILED")
    _make_run(client, exp, "ema_crossover", params, status="RUNNING")

    result = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")

    assert len(result.configs) == 1
    assert result.configs[0].n_runs == 1


def test_registry_kind_filter(tmp_path: Path) -> None:
    """Walk-forward runs are excluded and counted; other kinds are kept."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(
        client, exp, "ema_crossover", {"fast_period": 10, "slow_period": 50}, kind="wfo"
    )
    _make_run(
        client,
        exp,
        "ema_crossover",
        {"fast_period": 20, "slow_period": 100},
        kind="backtest",
    )
    _make_run(
        client,
        exp,
        "ema_crossover",
        {"fast_period": 30, "slow_period": 150},
        kind="sweep",
    )
    _make_run(
        client,
        exp,
        "ema_crossover",
        {"fast_period": 40, "slow_period": 200},
        kind=None,
    )

    result = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")

    assert len(result.configs) == 3
    assert result.n_runs_kind_excluded == 1


def test_registry_duplicates_collapse(tmp_path: Path) -> None:
    """Five runs over two distinct param sets collapse to two configs."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    set_a = {"fast_period": 10, "slow_period": 50}
    set_b = {"fast_period": 20, "slow_period": 100}
    for _ in range(3):
        _make_run(client, exp, "ema_crossover", set_a)
    for _ in range(2):
        _make_run(client, exp, "ema_crossover", set_b)

    result = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")

    assert len(result.configs) == 2
    assert sorted(cfg.n_runs for cfg in result.configs) == [2, 3]


def test_registry_lists_invalid_configs(tmp_path: Path) -> None:
    """Unknown params and non-numeric values are listed as invalid with a reason."""
    from src.validation.trials import ParamBound, StrategyBounds, TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover", {"fast_period": 10, "slow_period": 50})
    _make_run(
        client,
        exp,
        "ema_crossover",
        {"fast_period": 10, "slow_period": 50, "mystery": 5},
    )
    _make_run(client, exp, "ema_crossover", {"fast_period": "abc", "slow_period": 50})

    catalog = {
        "ema_crossover": StrategyBounds(
            params={
                "fast_period": ParamBound(kind="int", minimum=2, maximum=200),
                "slow_period": ParamBound(kind="int", minimum=10, maximum=500),
                "signal_threshold": ParamBound(kind="float", minimum=0.0, maximum=1.0),
            }
        )
    }

    result = TrialRegistry(_config(uri), catalog=catalog, tracking_uri=uri).read(
        "gold", "ema_crossover"
    )

    assert len(result.configs) == 1
    assert len(result.invalid) == 2
    reasons = [invalid.reason for invalid in result.invalid]
    for reason in reasons:
        assert isinstance(reason, str)
        assert reason.startswith("unknown_parameter:") or reason.startswith(
            "not_numeric:"
        )
    assert any(r.startswith("unknown_parameter:") for r in reasons)
    assert any(r.startswith("not_numeric:") for r in reasons)


def test_registry_marks_legacy_threshold(tmp_path: Path) -> None:
    """A config carrying signal_threshold is legacy; one without it is not."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(
        client,
        exp,
        "ema_crossover",
        {"fast_period": 10, "slow_period": 50, "signal_threshold": 0.2},
    )
    _make_run(client, exp, "ema_crossover", {"fast_period": 20, "slow_period": 100})

    result = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")

    by_legacy = {
        ("signal_threshold" in cfg.params): cfg.legacy for cfg in result.configs
    }
    assert by_legacy[True] is True
    assert by_legacy[False] is False


def test_registry_reads_each_experiment_once(tmp_path: Path) -> None:
    """Reading two strategies of one asset pages the experiment a single time."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover", {"fast_period": 10, "slow_period": 50})
    _make_run(client, exp, "momentum", {"lookback_period": 20})

    counters = {"factory": 0, "search": 0}

    def factory(uri: str):
        counters["factory"] += 1
        made = _client(uri)
        original = made.search_runs

        def counted(*args, **kwargs):
            counters["search"] += 1
            return original(*args, **kwargs)

        made.search_runs = counted  # type: ignore[method-assign]
        return made

    registry = TrialRegistry(_config(uri), tracking_uri=uri, client_factory=factory)
    registry.read("gold", "ema_crossover")
    registry.read("gold", "momentum")

    assert counters["factory"] >= 1
    assert counters["search"] == 1


def test_registry_missing_experiment_is_empty(tmp_path: Path) -> None:
    """A missing experiment yields no configs and creates no store entries."""
    from src.validation.trials import TrialRegistry

    uri = _store_uri(tmp_path)
    client = _client(uri)
    _make_run(client, _experiment(client, "gold"), "ema_crossover", {"fast_period": 10})

    root = tmp_path / "mlruns"
    before = sorted(os.listdir(root))

    result = TrialRegistry(_config(uri), tracking_uri=uri).read(
        "silver", "ema_crossover"
    )

    after = sorted(os.listdir(root))
    assert result.configs == []
    assert before == after


def test_config_key_is_canonical(tmp_path: Path) -> None:
    """Key order and numeric string/int/float forms collapse to one key."""
    from src.validation.trials import config_key

    k1 = config_key({"fast_period": "10", "slow_period": 50})
    k2 = config_key({"slow_period": 50, "fast_period": 10})
    k3 = config_key({"fast_period": 10.0, "slow_period": 50})

    assert k1 == k2 == k3


# ---------------------------------------------------------------------------
# Trial-set evaluation
# ---------------------------------------------------------------------------


def test_evaluate_trials_identical_positions_collapse(tmp_path: Path) -> None:
    """Two configs with identical positions stay distinct but collapse to one unique."""
    from src.core.config import Config
    from src.validation.trials import TrialRegistry, evaluate_trials

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover", {"fast_period": 10, "slow_period": 50})
    _make_run(
        client,
        exp,
        "ema_crossover",
        {"fast_period": 10, "slow_period": 50, "signal_threshold": 0.0},
    )

    read = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")
    ohlcv = _synthetic_ohlcv()
    result = evaluate_trials(
        "gold",
        "ema_crossover",
        list(read.configs),
        {"fast_period": 10, "slow_period": 50},
        ohlcv,
        Config.load("config/"),
        invalid=read.invalid,
        n_runs_raw=read.n_runs_raw,
    )

    assert result.n_trials_distinct == 2
    assert result.n_trials_unique == 1
    duplicates = [t for t in result.trials if t.duplicate_of is not None]
    assert len(duplicates) == 1
    keys = {t.key for t in result.trials}
    assert duplicates[0].duplicate_of in keys


def test_evaluate_trials_tested_config_is_a_trial(tmp_path: Path) -> None:
    """A tested config absent from the registry is added with tested_in_registry False."""
    from src.core.config import Config
    from src.validation.trials import TrialRegistry, config_key, evaluate_trials

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover", {"fast_period": 20, "slow_period": 100})

    read = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")
    ohlcv = _synthetic_ohlcv()
    tested = {"fast_period": 10, "slow_period": 50}
    result = evaluate_trials(
        "gold",
        "ema_crossover",
        list(read.configs),
        tested,
        ohlcv,
        Config.load("config/"),
        invalid=read.invalid,
        n_runs_raw=read.n_runs_raw,
    )

    assert result.tested_in_registry is False
    keys = {t.key for t in result.trials}
    assert config_key(tested) in keys


def test_positions_for_is_called_once_per_trial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Position construction runs exactly once for each evaluated trial."""
    import src.validation.trials as trials_mod
    from src.core.config import Config

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover", {"fast_period": 10, "slow_period": 50})
    _make_run(client, exp, "ema_crossover", {"fast_period": 20, "slow_period": 100})

    read = trials_mod.TrialRegistry(_config(uri), tracking_uri=uri).read(
        "gold", "ema_crossover"
    )
    ohlcv = _synthetic_ohlcv()

    original = trials_mod._positions_for
    counter = {"n": 0}

    def wrapped(*args, **kwargs):
        counter["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(trials_mod, "_positions_for", wrapped)

    result = trials_mod.evaluate_trials(
        "gold",
        "ema_crossover",
        list(read.configs),
        {"fast_period": 30, "slow_period": 150},
        ohlcv,
        Config.load("config/"),
        invalid=read.invalid,
        n_runs_raw=read.n_runs_raw,
    )

    assert counter["n"] == len(result.trials)


def test_effective_n_bounds(tmp_path: Path) -> None:
    """Effective trials are bounded by unique, which is bounded by distinct."""
    from src.core.config import Config
    from src.validation.trials import TrialRegistry, evaluate_trials

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    for fast, slow in [(10, 50), (12, 60), (15, 80), (20, 100)]:
        _make_run(
            client, exp, "ema_crossover", {"fast_period": fast, "slow_period": slow}
        )

    read = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")
    ohlcv = _synthetic_ohlcv()
    result = evaluate_trials(
        "gold",
        "ema_crossover",
        list(read.configs),
        {"fast_period": 10, "slow_period": 50},
        ohlcv,
        Config.load("config/"),
        invalid=read.invalid,
        n_runs_raw=read.n_runs_raw,
    )

    assert result.n_trials_effective >= 1
    assert result.n_trials_effective <= result.n_trials_unique
    assert result.n_trials_unique <= result.n_trials_distinct


def _evaluate_for_manifest(tmp_path: Path):
    """Build a trial set and its source frame for the manifest tests."""
    from src.core.config import Config
    from src.validation.trials import TrialRegistry, evaluate_trials

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    _make_run(client, exp, "ema_crossover", {"fast_period": 10, "slow_period": 50})
    _make_run(client, exp, "ema_crossover", {"fast_period": 20, "slow_period": 100})

    read = TrialRegistry(_config(uri), tracking_uri=uri).read("gold", "ema_crossover")
    ohlcv = _synthetic_ohlcv()
    trial_set = evaluate_trials(
        "gold",
        "ema_crossover",
        list(read.configs),
        {"fast_period": 10, "slow_period": 50},
        ohlcv,
        Config.load("config/"),
        invalid=read.invalid,
        n_runs_raw=read.n_runs_raw,
    )
    return trial_set, ohlcv


def _build_manifest(trial_set, ohlcv):
    from src.validation.trials import build_trial_manifest

    return build_trial_manifest(
        trial_set,
        window={
            "start": str(ohlcv.index[0].date()),
            "end": str(ohlcv.index[-1].date()),
            "n_bars": len(ohlcv),
        },
        costs={},
        sizer="default",
        code_sha="abc",
        dirty=False,
        annual_factor=252.0,
        catalog_checked=False,
        dsr_method="null_approx",
        sr_benchmark=0.0,
    )


def test_trial_set_manifest_hash_recomputes(tmp_path: Path) -> None:
    """The written manifest hash equals the canonical hash of its own content."""
    from src.validation.trials import write_trial_set

    trial_set, ohlcv = _evaluate_for_manifest(tmp_path)
    manifest = _build_manifest(trial_set, ohlcv)

    out_dir = tmp_path / "artifact"
    out_dir.mkdir()
    path, returned_sha = write_trial_set(manifest, out_dir)

    assert path == out_dir / "trial_set.json"
    written = json.loads(path.read_text(encoding="utf-8"))
    stored = written.pop("manifest_sha256")
    assert stored == returned_sha
    assert stored == _canonical_sha256(written)


def test_trial_set_manifest_is_sorted_and_complete(tmp_path: Path) -> None:
    """The manifest carries every required key and key-sorted trial entries."""
    from src.validation.trials import write_trial_set

    trial_set, ohlcv = _evaluate_for_manifest(tmp_path)
    manifest = _build_manifest(trial_set, ohlcv)

    out_dir = tmp_path / "artifact"
    out_dir.mkdir()
    path, _ = write_trial_set(manifest, out_dir)
    written = json.loads(path.read_text(encoding="utf-8"))

    required = [
        "schema",
        "asset",
        "strategy_name",
        "tested_config",
        "tested_in_registry",
        "window",
        "costs",
        "sizer",
        "annual_factor",
        "catalog_checked",
        "counts",
        "trial_sharpe_std",
        "eigenvalues",
        "sr_benchmark",
        "dsr_method",
        "trials",
        "invalid",
        "code_sha",
        "dirty",
        "manifest_sha256",
    ]
    for key in required:
        assert key in written, f"missing manifest key {key}"

    for count_key in ("raw", "distinct", "unique", "effective", "invalid", "legacy"):
        assert count_key in written["counts"], f"missing count {count_key}"

    trials = written["trials"]
    keys = [t["key"] for t in trials]
    assert keys == sorted(keys)
    for trial in trials:
        assert "sharpe" in trial
        assert "position_hash" in trial
        assert "legacy" in trial


def test_get_trial_count_wrapper_logs_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """get_trial_count returns the distinct count and logs render without error."""
    import src.core.config as config_mod
    from src.validation.mlflow_client import get_trial_count

    uri = _store_uri(tmp_path)
    client = _client(uri)
    exp = _experiment(client, "gold")
    set_a = {"fast_period": 10, "slow_period": 50}
    set_b = {"fast_period": 20, "slow_period": 100}
    _make_run(client, exp, "ema_crossover", set_a)
    _make_run(client, exp, "ema_crossover", set_a)
    _make_run(client, exp, "ema_crossover", set_b)

    fake = _config(uri)
    monkeypatch.setattr(
        config_mod.Config,
        "load",
        classmethod(lambda cls, *a, **k: fake),
        raising=True,
    )

    caplog.set_level(logging.DEBUG)
    count = get_trial_count("gold", "ema_crossover")

    assert count == 2
    for record in caplog.records:
        record.getMessage()
