"""Tests for the test-session isolation guard (tests/isolation_support.py, EM15-0)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.config import Config

iso = sys.modules["_em15_isolation_support"]

STORES = iso.STORES


def _make_data(base: Path) -> Path:
    data = base / "data"
    for store in STORES:
        (data / store / "sub").mkdir(parents=True)
        (data / store / "sub" / "existing.txt").write_text("existing")
    (data / "runs" / "index.db").write_bytes(b"0123456789")
    return data


# --- the comparison -----------------------------------------------------------------------------------


def test_nothing_changed_passes(tmp_path: Path) -> None:
    guard = iso.Guard(_make_data(tmp_path))
    assert guard.finish() == []


@pytest.mark.parametrize("store", STORES)
def test_a_file_created_in_each_store_fails(tmp_path: Path, store: str) -> None:
    data = _make_data(tmp_path)
    guard = iso.Guard(data)
    (data / store / "leak.txt").write_text("x")
    diffs = guard.finish()
    assert len(diffs) == 1
    assert diffs[0].startswith("created") and "leak.txt" in diffs[0]


def test_index_db_resized_fails(tmp_path: Path) -> None:
    data = _make_data(tmp_path)
    guard = iso.Guard(data)
    with open(data / "runs" / "index.db", "ab") as f:
        f.write(b"more")
    diffs = guard.finish()
    assert len(diffs) == 1 and diffs[0].startswith("resized") and "index.db" in diffs[0]


@pytest.mark.parametrize(
    "sidecar", ["index.db-wal", "index.db-shm", "index.db-journal"]
)
def test_index_db_sidecar_created_fails(tmp_path: Path, sidecar: str) -> None:
    data = _make_data(tmp_path)
    guard = iso.Guard(data)
    (data / "runs" / sidecar).write_bytes(b"x")
    assert [d for d in guard.finish() if sidecar in d]


def test_a_file_deleted_fails(tmp_path: Path) -> None:
    data = _make_data(tmp_path)
    guard = iso.Guard(data)
    (data / "mlruns" / "sub" / "existing.txt").unlink()
    diffs = guard.finish()
    assert len(diffs) == 1 and diffs[0].startswith("deleted")


def test_a_file_touched_without_size_change_fails(tmp_path: Path) -> None:
    data = _make_data(tmp_path)
    guard = iso.Guard(data)
    target = data / "validation" / "sub" / "existing.txt"
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    diffs = guard.finish()
    assert len(diffs) == 1 and diffs[0].startswith("touched")


def test_an_empty_folder_created_fails(tmp_path: Path) -> None:
    data = _make_data(tmp_path)
    guard = iso.Guard(data)
    (data / "sweeps" / "new_empty_folder").mkdir()
    assert [d for d in guard.finish() if "new_empty_folder" in d]


def test_a_missing_store_counts_as_empty(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    assert iso.Guard(data).finish() == []


# --- the session mechanism: a real pytest session in a scratch project ------------------------------------


def _run_nested(tmp_path: Path, test_body: str) -> subprocess.CompletedProcess[str]:
    data = _make_data(tmp_path)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "conftest.py").write_text(
        textwrap.dedent(
            f"""
            import importlib.util
            from pathlib import Path

            spec = importlib.util.spec_from_file_location("iso_nested", r"{iso.__file__}")
            iso = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(iso)


            def pytest_configure(config):
                config.pluginmanager.register(iso.Guard(Path(r"{data}")), "em15_isolation_guard")
            """
        ),
        encoding="utf-8",
    )
    (proj / "test_nested.py").write_text(textwrap.dedent(test_body), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(proj)],
        cwd=proj,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_session_fails_when_a_test_writes_into_a_store(tmp_path: Path) -> None:
    result = _run_nested(
        tmp_path,
        f"""
        def test_leaks():
            open(r"{tmp_path / 'data' / 'sweeps' / 'leak.txt'}", "w").write("x")
        """,
    )
    out = result.stdout + result.stderr
    assert "1 passed" in out, out
    assert result.returncode != 0, out
    assert "isolation guard: FAILED" in out and "leak.txt" in out, out


def test_session_passes_when_nothing_is_written(tmp_path: Path) -> None:
    result = _run_nested(
        tmp_path,
        """
        def test_quiet():
            assert True
        """,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "isolation guard: passed" in out, out


# --- the redirect -----------------------------------------------------------------------------------------


def test_redirect_is_active() -> None:
    root = iso._STATE["root"]
    assert root is not None
    assert iso.unredirected(root) == []
    locations = iso.resolved_locations()
    assert len(locations) == 8
    assert all(locations.values())


def test_redirect_check_can_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.routers.sweeps as sweeps_router

    monkeypatch.setattr(sweeps_router, "_SWEEPS_DIR", Path("data/sweeps"))
    bad = iso.unredirected(iso._STATE["root"])
    assert len(bad) == 1 and "_SWEEPS_DIR" in bad[0]


def test_tmp_config_dirs_are_not_redirected(tmp_path: Path) -> None:
    repo_config = iso.REPO_ROOT / "config"
    for name in ("config.yaml", "assets.yaml", "strategies.yaml"):
        shutil.copy(repo_config / name, tmp_path / name)
    cfg = Config.load(str(tmp_path) + "/")
    assert "em15_isolation_" not in cfg.paths["runs"]
    assert "em15_isolation_" not in cfg.mlflow_tracking_uri


# --- the seed ---------------------------------------------------------------------------------------------


def _make_runs(base: Path) -> Path:
    runs = base / "runs"
    for name, with_trades in (
        ("20260101_000000_ema_crossover_gold", True),
        ("20261104_104618_ema_crossover_gold", True),
        (
            "20261201_000000_ema_crossover_gold",
            False,
        ),  # newest name, but no trades.parquet
        ("20261201_000000_ema_crossover_silver", True),  # newest name, wrong asset
    ):
        d = runs / name
        d.mkdir(parents=True)
        (d / "params.json").write_text("{}")
        if with_trades:
            (d / "trades.parquet").write_bytes(b"t")
    (runs / "index.db").write_bytes(b"x")  # a file, not a run
    return runs


def test_latest_gold_run_picks_the_run_the_tests_pick(tmp_path: Path) -> None:
    assert (
        iso.latest_gold_run(_make_runs(tmp_path))
        == "20261104_104618_ema_crossover_gold"
    )


def test_latest_gold_run_is_none_without_candidates(tmp_path: Path) -> None:
    assert iso.latest_gold_run(tmp_path / "missing") is None
    (tmp_path / "runs").mkdir()
    assert iso.latest_gold_run(tmp_path / "runs") is None


def test_seeder_copies_the_run_and_removes_it_again(tmp_path: Path) -> None:
    live = _make_runs(tmp_path / "live")
    temp = tmp_path / "temp" / "runs"
    temp.mkdir(parents=True)
    before = sorted(str(p.relative_to(live)) for p in live.rglob("*"))
    seeder = iso.RunSeeder(live, temp)
    assert seeder.seed() == "20261104_104618_ema_crossover_gold"
    assert (temp / "20261104_104618_ema_crossover_gold" / "trades.parquet").exists()
    assert [p.name for p in temp.iterdir()] == ["20261104_104618_ema_crossover_gold"]
    seeder.unseed()
    assert list(temp.iterdir()) == []
    assert sorted(str(p.relative_to(live)) for p in live.rglob("*")) == before


def test_seeder_applies_only_to_the_regime_attribution_modules() -> None:
    def item(module_name: str) -> SimpleNamespace:
        return SimpleNamespace(module=SimpleNamespace(__name__=module_name))

    assert iso.RunSeeder.wants_seed(item("api.tests.test_regime_attribution"))
    assert iso.RunSeeder.wants_seed(item("test_regime_attribution"))
    assert not iso.RunSeeder.wants_seed(item("api.tests.test_runs"))
    assert not iso.RunSeeder.wants_seed(SimpleNamespace())


def test_seeder_is_registered_in_this_session(request: pytest.FixtureRequest) -> None:
    assert request.config.pluginmanager.has_plugin("em15_isolation_seeder")
