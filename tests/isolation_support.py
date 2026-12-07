"""Test-session isolation for the live data stores (EM15-0, TL-R13 E1).

Why this exists: before EM15-0 the test suite wrote into the live stores. On 4 Dec 2026 it left 12 MLflow
runs, 10 run directories with index rows, 1 sweep and 1 validation job in data/. This module does two things:

1. REDIRECT. Before any test module is imported it points every writer the tests can reach at a temporary
   root: the MLflow tracking URI (environment and, for Config.load of the repository's own config/ folder,
   the Config object), paths.runs, the run-index default, the three module-constant store folders of the API
   routers and portfolio.RUNS_DIR. Inputs (data/raw, data/processed, contracts) are not redirected.
2. GUARD. A pytest plugin takes a manifest (path, size, mtime) of data/mlruns, data/runs (which holds
   index.db and its -wal/-shm/-journal sidecars), data/sweeps, data/validation and data/regime_attribution
   before the first test and again at the end of the session. Any file created, deleted, resized or touched
   fails the session (exit status 1) and is listed.

3. SEED. The two regime-attribution test modules pick the newest completed Gold run from the live data/runs
   (a hard-coded relative path) and then load it through paths.runs, which is redirected. For the tests of those
   modules only, a copy of that one run directory is placed in the temporary runs folder at test setup and removed
   at teardown (TL-R13 condition 5). The live folder is only read.

It is loaded by file path from tests/conftest.py and api/tests/conftest.py (tests/ is a namespace package),
under the module name "_em15_isolation_support", so both conftests share one instance.
Importing this module must not import src or api; install() does that.
"""

from __future__ import annotations

import importlib
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.request import url2pathname

import pytest

MODULE_NAME = "_em15_isolation_support"
STORES = ("mlruns", "runs", "sweeps", "validation", "regime_attribution")
REPO_ROOT = Path(__file__).resolve().parents[1]
LIVE_DATA_DIR = REPO_ROOT / "data"
MAX_LISTED = 40
SEED_MODULES = ("test_regime_attribution",)

Manifest = dict[str, tuple[int, int]]

_STATE: dict[str, Any] = {"root": None, "installed": False}


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def take_manifest(data_dir: Path) -> Manifest:
    """Return {relative path: (size, mtime_ns)} for every entry under the five stores.

    Directories are recorded as (-1, 0) so that a created or deleted empty folder is also seen. A missing
    store counts as empty. Only os.stat information is read; no file is opened.
    """
    manifest: Manifest = {}
    base = str(data_dir)
    stack = [str(data_dir / s) for s in STORES if (data_dir / s).is_dir()]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        rel = os.path.relpath(entry.path, base)
                        if entry.is_dir(follow_symlinks=False):
                            manifest[rel] = (-1, 0)
                            stack.append(entry.path)
                        else:
                            st = entry.stat(follow_symlinks=False)
                            manifest[rel] = (st.st_size, st.st_mtime_ns)
                    except OSError:
                        continue
        except OSError:
            continue
    return manifest


def diff_manifests(before: Manifest, after: Manifest) -> list[str]:
    """Describe every difference between two manifests, one line each (empty list = identical)."""
    lines: list[str] = []
    for rel in sorted(after.keys() - before.keys()):
        lines.append(f"created : {rel}")
    for rel in sorted(before.keys() - after.keys()):
        lines.append(f"deleted : {rel}")
    for rel in sorted(before.keys() & after.keys()):
        b, a = before[rel], after[rel]
        if b == a:
            continue
        if b[0] != a[0]:
            lines.append(f"resized : {rel} ({b[0]} -> {a[0]} bytes)")
        else:
            lines.append(f"touched : {rel} (modification time changed)")
    return lines


# ---------------------------------------------------------------------------
# Guard (pytest plugin)
# ---------------------------------------------------------------------------


class Guard:
    """Fails the session if anything under the five stores of data_dir changed during it."""

    def __init__(self, data_dir: Path, cleanup_root: Path | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.cleanup_root = cleanup_root
        t = time.perf_counter()
        self.before: Manifest = take_manifest(self.data_dir)
        self.start_seconds = time.perf_counter() - t
        self.after: Manifest | None = None
        self.end_seconds = 0.0
        self.differences: list[str] = []

    def finish(self) -> list[str]:
        """Take the closing manifest and return the differences (empty list: the stores are untouched)."""
        t = time.perf_counter()
        self.after = take_manifest(self.data_dir)
        self.end_seconds = time.perf_counter() - t
        self.differences = diff_manifests(self.before, self.after)
        return self.differences

    def summary_lines(self) -> list[str]:
        n_before = len(self.before)
        n_after = len(self.after) if self.after is not None else 0
        lines = [
            f"EM15 isolation guard: {n_before} entries recorded at start in {self.start_seconds:.1f} s, "
            f"{n_after} at end in {self.end_seconds:.1f} s (size and mtime only; no file is opened or hashed)."
        ]
        if self.differences:
            lines.append(
                f"EM15 isolation guard: FAILED. The test session changed {len(self.differences)} "
                f"entr{'y' if len(self.differences) == 1 else 'ies'} under {self.data_dir}:"
            )
            lines.extend("    " + d for d in self.differences[:MAX_LISTED])
            if len(self.differences) > MAX_LISTED:
                lines.append(f"    ... and {len(self.differences) - MAX_LISTED} more")
        else:
            lines.append("EM15 isolation guard: passed. The live stores are unchanged.")
        return lines

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        self.finish()
        if self.differences and session.exitstatus in (
            pytest.ExitCode.OK,
            pytest.ExitCode.NO_TESTS_COLLECTED,
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        if self.cleanup_root is not None:
            shutil.rmtree(self.cleanup_root, ignore_errors=True)

    def pytest_terminal_summary(self, terminalreporter: Any) -> None:
        # Called inside the terminal reporter's own sessionfinish, which may run before ours; finish() is
        # idempotent, so make sure the closing manifest exists.
        if self.after is None:
            self.finish()
        for line in self.summary_lines():
            terminalreporter.write_line(line, red=bool(self.differences))


# ---------------------------------------------------------------------------
# Seed (a copy of the one live run the regime-attribution tests need)
# ---------------------------------------------------------------------------


def latest_gold_run(runs_dir: Path) -> str | None:
    """Name of the run the regime-attribution tests pick: the last, in descending name order, of the directories
    whose name ends in _gold and that hold trades.parquet. None if there is none (or no folder)."""
    if not runs_dir.is_dir():
        return None
    names = sorted(
        (
            d.name
            for d in runs_dir.iterdir()
            if d.name.endswith("_gold") and (d / "trades.parquet").exists()
        ),
        reverse=True,
    )
    return names[0] if names else None


class RunSeeder:
    """Copies that run from the live runs folder into the temporary one while a test of SEED_MODULES runs."""

    def __init__(self, live_runs: Path, temp_runs: Path) -> None:
        self.live_runs = Path(live_runs)
        self.temp_runs = Path(temp_runs)
        self.seeded: str | None = None

    def seed(self) -> str | None:
        run_id = latest_gold_run(self.live_runs)
        if run_id is None:
            return None
        dest = self.temp_runs / run_id
        if not dest.exists():
            shutil.copytree(self.live_runs / run_id, dest)
        self.seeded = run_id
        return run_id

    def unseed(self) -> None:
        if self.seeded is not None:
            shutil.rmtree(self.temp_runs / self.seeded, ignore_errors=True)
            self.seeded = None

    @staticmethod
    def wants_seed(item: Any) -> bool:
        module = getattr(item, "module", None)
        return module is not None and module.__name__.rsplit(".", 1)[-1] in SEED_MODULES

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: Any) -> None:
        if self.wants_seed(item):
            self.seed()

    @pytest.hookimpl(trylast=True)
    def pytest_runtest_teardown(self, item: Any) -> None:
        self.unseed()


# ---------------------------------------------------------------------------
# Redirect
# ---------------------------------------------------------------------------


def _config_dir_is_repo(config_dir: object) -> bool:
    try:
        return os.path.normcase(
            str(Path(str(config_dir)).resolve())
        ) == os.path.normcase(str((REPO_ROOT / "config").resolve()))
    except OSError:
        return False


def install() -> Path:
    """Redirect every writer the tests can reach to a temporary root. Idempotent. Returns the root."""
    if _STATE["installed"]:
        return _STATE["root"]
    if str(REPO_ROOT) not in sys.path:
        sys.path.append(str(REPO_ROOT))
    root = Path(tempfile.mkdtemp(prefix="em15_isolation_"))
    for s in STORES:
        (root / s).mkdir()
    _STATE["root"] = root
    mlflow_uri = (root / "mlruns").as_uri()
    runs_value = str(root / "runs") + "/"

    # 1. MLflow, for code that reads the environment.
    os.environ["MLFLOW_TRACKING_URI"] = mlflow_uri

    # 2. Config.load for the repository's own config/ folder (tmp configs built by tests are left alone).
    from src.core.config import Config

    if not getattr(Config.load, "_em15_wrapped", False):
        original = Config.load.__func__  # type: ignore[attr-defined]

        def load(cls: type, config_dir: str = "config/") -> Any:
            cfg = original(cls, config_dir)
            if _config_dir_is_repo(config_dir):
                cfg._config.setdefault("mlflow", {})["tracking_uri"] = mlflow_uri
                cfg.paths["runs"] = runs_value
            return cfg

        load._em15_wrapped = True  # type: ignore[attr-defined]
        Config.load = classmethod(load)  # type: ignore[method-assign]

    # 3. Module constants that are fixed when their module is imported.
    for mod_name, attr, target in _constant_targets(root):
        mod = importlib.import_module(mod_name)
        setattr(mod, attr, target)

    _STATE["installed"] = True
    return root


def _constant_targets(root: Path) -> list[tuple[str, str, Path]]:
    return [
        ("src.data.run_index", "_DEFAULT_RUNS_DIR", root / "runs"),
        ("api.routers.sweeps", "_SWEEPS_DIR", root / "sweeps"),
        ("api.routers.validation", "_VALIDATION_DIR", root / "validation"),
        ("api.routers.regime_attribution", "_REGIME_DIR", root / "regime_attribution"),
        ("api.routers.portfolio", "RUNS_DIR", root / "runs"),
    ]


def resolved_locations() -> dict[str, str]:
    """What each redirected writer resolves to right now (used by the session-start check and a test)."""
    from src.core.config import Config

    cfg = Config.load(str(REPO_ROOT / "config") + "/")
    out = {
        "MLFLOW_TRACKING_URI (environment)": os.environ.get("MLFLOW_TRACKING_URI", ""),
        "Config.mlflow_tracking_uri": cfg.mlflow_tracking_uri,
        "Config.paths['runs']": cfg.paths["runs"],
    }
    for mod_name, attr, _ in _constant_targets(Path("unused")):
        out[f"{mod_name}.{attr}"] = str(
            getattr(importlib.import_module(mod_name), attr)
        )
    return out


def _as_path(value: str) -> str:
    """Turn a path or a file: URI into a normalised, case-folded path string."""
    if value.startswith("file:"):
        value = url2pathname(urlparse(value).path)
    return os.path.normcase(os.path.normpath(value))


def unredirected(root: Path) -> list[str]:
    """Names of redirected writers that do not resolve under the temporary root (empty list: all do)."""
    prefix = os.path.normcase(os.path.normpath(str(root)))
    bad = []
    for name, value in resolved_locations().items():
        if not value or not _as_path(value).startswith(prefix):
            bad.append(f"{name} = {value}")
    return bad


def register_guard(config: pytest.Config) -> None:
    """pytest_configure helper for both conftests: verify the redirect, then register the guard once."""
    if config.pluginmanager.has_plugin("em15_isolation_guard"):
        return
    root = install()
    bad = unredirected(root)
    if bad:
        raise pytest.UsageError(
            "EM15 isolation: the redirect is not active, so the session is stopped before any test runs. "
            "Not under the temporary root: " + "; ".join(bad)
        )
    config.pluginmanager.register(
        RunSeeder(LIVE_DATA_DIR / "runs", root / "runs"), "em15_isolation_seeder"
    )
    config.pluginmanager.register(
        Guard(LIVE_DATA_DIR, cleanup_root=root), "em15_isolation_guard"
    )
