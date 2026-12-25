"""One variable moves every store, and one helper opens the tracking store.

The API and sweep tests run in a new process, because some paths are read when a
module is imported.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pandas as pd
import pytest
from synthetic_store import bars, random_walk

from src.core.config import DATA_ROOT_VARIABLE, Config, ConfigError

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
_DAYS = pd.bdate_range("2019-01-02", periods=1500)


def _seed_prices(root: Path) -> None:
    folder = root / "processed" / "continuous"
    folder.mkdir(parents=True)
    for seed, asset in enumerate(("gold", "silver")):
        frame = bars(random_walk(len(_DAYS), seed), _DAYS)
        frame.to_parquet(folder / f"{asset}.parquet")


def _files(folder: Path) -> dict[str, tuple[int, int]]:
    """Size and time of every file below a folder (empty if it is absent)."""
    found: dict[str, tuple[int, int]] = {}
    waiting = [str(folder)] if folder.is_dir() else []
    while waiting:
        # A directory entry already holds the size and time on Windows.
        with os.scandir(waiting.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    waiting.append(entry.path)
                else:
                    stat = entry.stat(follow_symlinks=False)
                    found[entry.path] = (stat.st_size, stat.st_mtime_ns)
    return found


def _run(code: str, cwd: Path, root: Path) -> subprocess.CompletedProcess[str]:
    """Run code in a new process that has no tracking variable of its own."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MLFLOW_")}
    env.update(
        {
            DATA_ROOT_VARIABLE: str(root),
            "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


# -- Resolution ----------------------------------------------------------------


def test_without_the_variable_every_path_is_the_configured_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Checked on a copy, because the test session redirects the real config."""
    import yaml

    for name in ("config.yaml", "assets.yaml", "strategies.yaml"):
        shutil.copy(CONFIG / name, tmp_path / name)
    raw = yaml.safe_load((tmp_path / "config.yaml").read_text(encoding="utf-8"))
    for value in (None, ""):
        if value is None:
            monkeypatch.delenv(DATA_ROOT_VARIABLE, raising=False)
        else:
            monkeypatch.setenv(DATA_ROOT_VARIABLE, value)
        config = Config.load(str(tmp_path))
        assert config.paths == raw["paths"]
        assert config.logging == raw["logging"]
        assert config.mlflow_tracking_uri == raw["mlflow"]["tracking_uri"]
    for name in ("runs", "sweeps", "validation", "regime_attribution"):
        assert Path(config.paths[name]) == Path("data") / name


def test_with_the_variable_every_path_is_below_the_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Failing input: any entry of paths that still points at ./data."""
    copied, root = tmp_path / "config", tmp_path / "root"
    shutil.copytree(CONFIG, copied, ignore=shutil.ignore_patterns("local*"))
    monkeypatch.setenv(DATA_ROOT_VARIABLE, str(root))
    config = Config.load(str(copied))
    for name, value in config.paths.items():
        assert root in Path(value).parents, name
    assert Path(config.paths["runs"]) == root / "runs"
    assert Path(config.paths["contracts_raw"]) == root / "raw" / "contracts"
    assert Path(config.paths["logs"]) == root / "logs"
    assert Path(config.logging["file"]) == root / "logs" / "platform.log"
    assert config.mlflow_tracking_uri == (root / "mlruns").as_uri()


@pytest.mark.parametrize(
    "section, name, value",
    [
        ("paths", "runs", "/srv/data/runs/"),
        ("paths", "runs", "../data/runs/"),
        ("mlflow", "tracking_uri", "file:///srv/mlruns"),
    ],
)
def test_a_path_that_would_escape_the_root_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    section: str,
    name: str,
    value: str,
) -> None:
    import yaml

    copied = tmp_path / "config"
    shutil.copytree(CONFIG, copied, ignore=shutil.ignore_patterns("local*"))
    raw = yaml.safe_load((copied / "config.yaml").read_text(encoding="utf-8"))
    raw[section][name] = value
    (copied / "config.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    monkeypatch.setenv(DATA_ROOT_VARIABLE, str(tmp_path / "root"))
    with pytest.raises(ConfigError, match=DATA_ROOT_VARIABLE):
        Config.load(str(copied))


def test_a_tracking_server_is_not_moved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    copied = tmp_path / "config"
    shutil.copytree(CONFIG, copied, ignore=shutil.ignore_patterns("local*"))
    path = copied / "config.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count("file:./data/mlruns") == 1
    path.write_text(
        text.replace("file:./data/mlruns", "http://localhost:5000"), encoding="utf-8"
    )
    monkeypatch.setenv(DATA_ROOT_VARIABLE, str(tmp_path / "root"))
    assert Config.load(str(copied)).mlflow_tracking_uri == "http://localhost:5000"


# -- Source text ---------------------------------------------------------------


def _sources() -> list[Path]:
    files = [*(ROOT / "src").rglob("*.py"), *(ROOT / "api").rglob("*.py")]
    return [path for path in files if "tests" not in path.parts]


def test_no_source_file_names_a_folder_below_data() -> None:
    """Failing input: Path("data/runs") anywhere in src or api."""
    found = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        prose = {
            id(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in prose
                and node.value.startswith(("data/", "./data", "file:./data"))
            ):
                found.append(f"{path.relative_to(ROOT)}: {node.value}")
    assert found == []


def test_only_the_helper_imports_mlflow() -> None:
    """Failing input: import mlflow in any other module of src, api or dashboard."""
    users = set()
    for path in [*_sources(), *(ROOT / "dashboard").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            if any(name.split(".")[0] == "mlflow" for name in names):
                users.add(path.relative_to(ROOT).as_posix())
    assert users == {"src/core/tracking.py"}


# -- Whole jobs ----------------------------------------------------------------

_API_JOBS = """
    import json
    from fastapi.testclient import TestClient
    from api.main import create_app

    client = TestClient(create_app())
    out = {}
    seeded = client.get("/api/portfolio/20260101_000000_portfolio_momentum/summary")
    out["seeded"] = [seeded.status_code, seeded.json().get("strategy")]

    ema = {"fast_period": 10, "slow_period": 50}
    launched = client.post(
        "/api/backtests",
        json={
            "asset": "gold",
            "strategy": "ema_crossover",
            "params": ema,
            "evaluation_window": {"from_date": "2020-01-01", "to_date": None},
        },
    ).json()["run_id"]
    status = client.get(f"/api/backtests/{launched}/status").json()
    out["backtest"] = [status["status"], status["run_id"], status["error"]]
    out["listed"] = [r["run_id"] for r in client.get("/api/runs").json()["runs"]]

    sweep = client.post(
        "/api/sweeps",
        json={
            "asset": "silver",
            "strategy_name": "ema_crossover",
            "param_grid": {"fast_period": [5, 10], "slow_period": [50]},
        },
    ).json()["sweep_id"]
    out["sweep"] = [client.get(f"/api/sweeps/{sweep}/status").json()["status"], sweep]

    made = client.post(
        "/api/validation/run",
        json={
            "asset": "gold",
            "strategy_name": "ema_crossover",
            "parameters": ema,
            "n_splits": 3,
            "mode": "fixed",
        },
    ).json()["validation_run_id"]
    state = client.get(f"/api/validation/{made}/status").json()
    out["validation"] = [state["status"], made, state.get("error")]
    print("RESULT" + json.dumps(out))
"""


def test_the_api_reads_and_writes_only_below_the_root(tmp_path: Path) -> None:
    """Failing input: a root with one seeded portfolio run, then three jobs."""
    root = tmp_path / "root"
    _seed_prices(root)
    seeded = root / "runs" / "20260101_000000_portfolio_momentum"
    seeded.mkdir(parents=True)
    (seeded / "portfolio_summary.json").write_text(
        json.dumps({"run_id": seeded.name, "strategy_name": "momentum"}),
        encoding="utf-8",
    )
    before = _files(ROOT / "data")
    top = sorted(path.name for path in ROOT.iterdir())
    done = _run(_API_JOBS, ROOT, root)
    assert "RESULT" in done.stdout, done.stderr[-3000:]
    out = json.loads(done.stdout.split("RESULT")[1])

    assert out["seeded"] == [200, "momentum"]
    status, run_id, error = out["backtest"]
    assert status == "complete", error
    assert out["listed"] == [run_id]
    assert (root / "runs" / run_id / "params.json").is_file()
    assert (root / "runs" / "index.db").is_file()
    status, sweep_id = out["sweep"]
    assert status == "complete"
    assert (root / "sweeps" / sweep_id / "sweep_result.json").is_file()
    status, validation_id, error = out["validation"]
    assert status == "complete", error
    report = root / "validation" / validation_id / "validation_report.json"
    # The registry of the root holds the one configuration that was launched.
    assert json.loads(report.read_text(encoding="utf-8"))["n_trials_raw"] == 1
    assert len(list((root / "mlruns").glob("*/*/meta.yaml"))) == 3

    assert _files(ROOT / "data") == before
    assert sorted(path.name for path in ROOT.iterdir()) == top


def test_a_sweep_uses_only_the_configured_tracking_store(tmp_path: Path) -> None:
    """Failing input: an empty working folder and no MLFLOW_TRACKING_URI.

    The tag of a sweep is written before any run has named a store, which made
    MLflow open its default store in the working folder.
    """
    root, empty = tmp_path / "root", tmp_path / "empty"
    empty.mkdir()
    _seed_prices(root)
    code = f"""
        import os
        from src.core.config import Config
        from src.backtesting.sweep_runner import SweepRunner

        assert "MLFLOW_TRACKING_URI" not in os.environ
        runner = SweepRunner(Config.load({str(CONFIG)!r}))
        runner._tag_mlflow_run("no_run", "sweep_z", "gold")
        print("FOLDER", sorted(os.listdir(".")))
        grid = {{"fast_period": [10], "slow_period": [50]}}
        done = runner.run_sweep("gold", "ema_crossover", grid, "sweep_z")
        print("STATUS", done.runs[0].status, done.runs[0].error)
        print("TELEMETRY", os.environ["MLFLOW_DISABLE_TELEMETRY"])
    """
    done = _run(code, empty, root)
    assert "FOLDER []" in done.stdout, done.stdout + done.stderr[-3000:]
    assert "STATUS complete" in done.stdout, done.stdout
    assert "TELEMETRY true" in done.stdout
    assert list(empty.iterdir()) == []
    names = [
        path.read_text(encoding="utf-8")
        for path in (root / "mlruns").glob("*/meta.yaml")
    ]
    assert any("commodity_research_gold" in text for text in names)
    tags = list((root / "mlruns").glob("*/*/tags/sweep_id"))
    assert [tag.read_text(encoding="utf-8") for tag in tags] == ["sweep_z"]


def test_the_environment_is_prepared_before_mlflow_is_imported() -> None:
    code = """
        import sys
        import src.validation.trials
        import os
        assert "mlflow" not in sys.modules
        print(os.environ["MLFLOW_DISABLE_TELEMETRY"])
    """
    done = _run(code, ROOT, ROOT / "unused")
    assert done.stdout.strip() == "true", done.stderr[-2000:]
