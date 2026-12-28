"""Shared parts of the signal study and the portfolio study.

Three things live here: the rules that refuse a run, the result files with the
key that decides whether one may be reused, and the decision rule for a family
of rows. No figure is computed here that the platform already computes: Sharpe
ratios, the probabilistic and the deflated Sharpe ratio come from
src.validation.

The September 2026 versions of the scripts that the two studies replace are in
git at 912fb30f35f368b5221270f408b0f4321d8d5ad7.
"""

# The tracking client reads these variables when it is imported, and api and src
# are found through the root of this checkout, whatever the working directory.
# ruff: noqa: E402

from __future__ import annotations

import csv
import datetime
import hashlib
import json
import math
import os
import platform
import secrets
import subprocess
import sys
import time
import traceback
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist
from typing import Any

os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from src.core.config import Config
from src.core.provenance import get_all_package_versions
from src.validation.inference import (
    dsr_result,
    effective_trials,
    expected_max_z,
    probabilistic_sharpe_ratio,
    sharpe_se,
)
from src.validation.trials import _sharpe

ASSETS = ("gold", "silver", "copper", "wti", "brent", "natural_gas")
CARRY = "carry"

# Every signal on every asset it supports. The list was fixed before any result
# was seen and is not a choice among results.
SUPPORTED_ASSETS: dict[str, tuple[str, ...]] = {
    "ema_crossover": ASSETS,
    "momentum": ASSETS,
    "rsi_reversion": ASSETS,
    "donchian_breakout": ASSETS,
    "cot_positioning": ASSETS,
    "eia_inventory": ("wti", "brent"),
    "wti_brent_spread": ("wti",),
    CARRY: ASSETS,
}

ANNUAL_FACTOR = 252.0
CLEAR_LEVEL = 0.95
HOLM_LEVEL = 0.05

PUBLICATION = "publication"
REHEARSAL = "rehearsal"

TESTED = "tested"
NOT_TESTABLE = "not_testable"
FAILED = "failed"

CLEARS = "clears"
HOLM_ONLY = "Holm only"
NOT_SUPPORTED = "not supported"
NO_VALID_FOLD = "no valid fold"

EXIT_OK = 0
EXIT_FAILED_CELL = 1
EXIT_REFUSED = 2

BUNDLE_NAME = "study_bundle.zip"

# Every table of returns, P&L, Sharpe ratios or VaR says what its returns are.
RETURNS_BASIS = (
    "Returns use an unadjusted front-month price series and exclude roll return."
)


class StudyRefusedError(RuntimeError):
    """The run must not start: nothing has been computed or written."""


class StudyMismatchError(RuntimeError):
    """The study and the platform give two figures for one configuration."""


def log(message: str) -> None:
    """Print one progress line at once."""
    print(message, flush=True)


# -- What may run ---------------------------------------------------------------


def _git(*arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise StudyRefusedError(f"git {' '.join(arguments)}: {result.stderr.strip()}")
    return result.stdout


def code_state() -> tuple[str, bool]:
    """Return the full commit of this checkout and whether it has changes.

    The checkout is the one that holds this file, not the working directory: the
    studies may run from a copy of the data that is not a repository.
    """
    return _git("rev-parse", "HEAD").strip(), bool(_git("status", "--porcelain"))


def _normal(path: Path) -> Path:
    return Path(os.path.normcase(path.resolve()))


def check_output_folder(out: Path, config: Config) -> Path:
    """Refuse a folder in or under a sweeps folder; return the resolved path.

    The sweeps folders hold the September outputs, which are a record.
    """
    folders = [Path("data") / "sweeps", ROOT / "data" / "sweeps"]
    folders.append(Path(config.paths["processed_data"]).parent / "sweeps")
    if config.paths.get("sweeps"):
        folders.append(Path(config.paths["sweeps"]))
    target = _normal(out)
    for folder in folders:
        sweeps = _normal(folder)
        if target == sweeps or sweeps in target.parents:
            raise StudyRefusedError(f"--out must not be in or under {folder}")
    return out.resolve()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> str:
    """One text for one value: sorted names, no spaces, no NaN."""
    return json.dumps(
        plain(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def input_hashes(config: Config) -> dict[str, str]:
    """SHA-256 of every input the studies can read, by name.

    The price, positioning and inventory files must exist: without one of them a
    signal would be flat and look like a result. Contract files are optional,
    because an asset without them has no curve and says so.

    Raises:
        StudyRefusedError: If a required file is missing or the prices are not read
            from the files that are hashed here.
    """
    if config.storage_backend != "parquet":
        raise StudyRefusedError(
            f"storage backend {config.storage_backend} is not hashed"
        )
    processed = Path(config.paths["processed_data"])
    required = [processed / "continuous" / f"{asset}.parquet" for asset in ASSETS]
    for folder, signal in (("cot", "cot_positioning"), ("eia", "eia_inventory")):
        assets = SUPPORTED_ASSETS[signal]
        required += [processed / folder / f"{asset}.parquet" for asset in assets]
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise StudyRefusedError(f"input files missing: {', '.join(missing)}")

    hashes = {
        f"processed/{path.relative_to(processed).as_posix()}": _sha256(
            path.read_bytes()
        )
        for path in required
    }
    for name in ("contracts_processed", "contracts_raw"):
        folder = Path(config.paths[name])
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.suffix in (".parquet", ".json", ".csv"):
                relative = path.relative_to(folder).as_posix()
                hashes[f"{name}/{relative}"] = _sha256(path.read_bytes())
    settings = {
        "assets": config.assets,
        "costs": config.costs,
        "data": config.data,
        "sizing": config.sizing,
        "strategies": config.strategies,
    }
    hashes["settings"] = _sha256(canonical_json(settings).encode("ascii"))
    return hashes


# -- Files ----------------------------------------------------------------------


def plain(value: Any) -> Any:
    """Return a value as JSON types, with NaN and infinity as null."""
    if isinstance(value, Mapping):
        return {str(name): plain(item) for name, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value) if isinstance(value, set | frozenset) else value
        return [plain(item) for item in items]
    if isinstance(value, np.ndarray):
        return [plain(item) for item in value.tolist()]
    if isinstance(value, bool | np.bool_):
        return bool(value)
    if isinstance(value, int | np.integer):
        return int(value)
    if isinstance(value, float | np.floating):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, pd.Timestamp | datetime.date | datetime.datetime):
        return value.isoformat()
    return value


def write_bytes(path: Path, data: bytes) -> None:
    """Write a whole file or nothing: a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{secrets.token_hex(4)}.partial")
    try:
        with open(partial, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def write_json(path: Path, value: Any) -> None:
    """Write a value as JSON. Floats keep every digit."""
    text = json.dumps(plain(value), indent=1, sort_keys=True, allow_nan=False)
    write_bytes(path, (text + "\n").encode("utf-8"))


def series_to_json(series: pd.Series) -> dict[str, list]:
    """A daily series as dates and values."""
    return {
        "dates": [stamp.date().isoformat() for stamp in series.index],
        "values": [plain(value) for value in series.tolist()],
    }


def series_from_json(stored: Mapping[str, list]) -> pd.Series:
    """The daily series written by series_to_json. A null becomes NaN."""
    index = pd.DatetimeIndex(stored["dates"], tz="UTC")
    return pd.Series(stored["values"], index=index, dtype="float64")


@dataclass
class StudyRun:
    """One execution of a study: its identity, its files and its failures."""

    study: str
    out: Path
    config: Config
    git_sha: str
    dirty: bool
    run_type: str
    inputs: dict[str, str]
    inputs_sha256: str
    started: float = field(default_factory=time.monotonic)
    failed: dict[str, str] = field(default_factory=dict)
    seconds: dict[str, float] = field(default_factory=dict)
    reused: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)

    def key(self, row: str, settings: Mapping[str, Any]) -> str:
        """Identify a row result by code, inputs, row and settings.

        A checkout with changes has no commit that names its code, so its key
        never repeats and nothing is reused.
        """
        parts = {
            "git_sha": self.git_sha,
            "inputs_sha256": self.inputs_sha256,
            "run_type": self.run_type,
            "study": self.study,
            "row": row,
            "settings": settings,
        }
        if self.dirty:
            parts["unnamed_code"] = secrets.token_hex(16)
        return _sha256(canonical_json(parts).encode("ascii"))

    def _row_path(self, row: str) -> Path:
        name = row.replace("/", "__").replace(" ", "_")
        return self.out / "rows" / self.study / f"{name}.json"

    def stored(self, row: str, key: str) -> dict | None:
        """The result file of a row, only if it was written under this key."""
        path = self._row_path(row)
        if not path.is_file():
            return None
        try:
            content = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return None
        if not isinstance(content, dict) or content.get("key") != key:
            return None
        result = content.get("result")
        return result if isinstance(result, dict) else None

    def cell(
        self,
        row: str,
        describe: Callable[[], Mapping[str, Any]],
        compute: Callable[[], dict],
        still_valid: Callable[[dict], bool] = lambda result: True,
    ) -> dict | None:
        """Return a row's result, reused or computed; None if it failed.

        A failure is recorded under the row's name and the other rows go on. A
        computed result is read back from its file, so a run that reused its rows
        and a run that computed them work on the same values in the same order.

        Args:
            row: Name of the cell, used in files and messages.
            describe: Returns the settings that belong to the key.
            compute: Returns the result.
            still_valid: Says whether a stored result may be used, for results
                that point at something outside the output folder.
        """
        begun = time.monotonic()
        try:
            settings = describe()
            key = self.key(row, settings)
            result = self.stored(row, key)
            if result is not None and still_valid(result):
                self.reused.append(row)
                log(f"  {row}: reused")
                return result
            computed = compute()
            write_json(
                self._row_path(row),
                {
                    "key": key,
                    "run_type": self.run_type,
                    "git_sha": self.git_sha,
                    "inputs_sha256": self.inputs_sha256,
                    "returns_basis": RETURNS_BASIS,
                    "row": row,
                    "settings": settings,
                    "result": computed,
                },
            )
            result = self.stored(row, key)
        except Exception as error:  # noqa: BLE001
            self.failed[row] = f"{type(error).__name__}: {error}"
            log(f"  {row}: FAILED: {self.failed[row]}")
            traceback.print_exc()
            return None
        self.seconds[row] = time.monotonic() - begun
        log(f"  {row}: {self.seconds[row]:.1f} s")
        return result

    # -- Outputs of the whole study -----------------------------------------------

    def _record(self, name: str) -> None:
        self.files[name] = _sha256((self.out / name).read_bytes())

    def table(
        self,
        name: str,
        columns: Sequence[str],
        rows: Iterable[Mapping[str, Any]],
        *,
        states_returns: bool = True,
    ) -> None:
        """Write a CSV whose first column says which kind of run made it.

        A table of returns, P&L, Sharpe ratios or VaR ends with the basis of its
        returns, so that no row can be quoted without it.
        """
        basis = {"returns_basis": RETURNS_BASIS} if states_returns else {}
        target = self.out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f"{name}.{secrets.token_hex(4)}.partial")
        try:
            with open(partial, "w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow(["run_type", *columns, *basis])
                for row in rows:
                    cells = [_cell_text(row.get(column)) for column in columns]
                    writer.writerow([self.run_type, *cells, *basis.values()])
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
        self._record(name)

    def document(self, name: str, value: Mapping[str, Any]) -> None:
        """Write a JSON document that names its run."""
        write_json(
            self.out / name,
            {
                "run_type": self.run_type,
                "git_sha": self.git_sha,
                "inputs_sha256": self.inputs_sha256,
                "returns_basis": RETURNS_BASIS,
                **value,
            },
        )
        self._record(name)

    def text(self, name: str, lines: Sequence[str]) -> None:
        """Write a text report."""
        write_bytes(self.out / name, ("\n".join(lines) + "\n").encode("utf-8"))
        self._record(name)

    def finish(self) -> int:
        """Write the manifest and the bundle; return the exit code."""
        manifest = {
            "study": self.study,
            "run_type": self.run_type,
            "git_sha": self.git_sha,
            "dirty": self.dirty,
            "inputs_sha256": self.inputs_sha256,
            "inputs": self.inputs,
            "complete": not self.failed,
            "failed": self.failed,
            "reused": self.reused,
            "seconds_per_row": self.seconds,
            "seconds_total": time.monotonic() - self.started,
            "finished_at": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "seed": None,
            "seed_note": "no random number enters a result",
            "python": platform.python_version(),
            "platform": platform.platform(),
            "package_versions": get_all_package_versions(),
            "files": self.files,
        }
        write_json(self.out / f"{self.study}_manifest.json", manifest)
        held = write_bundle(self.out, manifest)
        log(f"{BUNDLE_NAME}: {', '.join(held)}")
        if self.failed:
            print(
                f"FAILED cells ({len(self.failed)}): "
                + "; ".join(f"{row}: {why}" for row, why in self.failed.items()),
                file=sys.stderr,
                flush=True,
            )
            return EXIT_FAILED_CELL
        return EXIT_OK


def _cell_text(value: Any) -> Any:
    """A CSV cell: empty for null, compact JSON for a mapping or a list."""
    simple = plain(value)
    if simple is None:
        return ""
    if isinstance(simple, dict | list):
        return canonical_json(simple)
    return simple


def open_run(study: str, out: Path, rehearsal: bool) -> StudyRun:
    """Check every rule that refuses a run and return the run.

    Raises:
        StudyRefusedError: For a folder under data/sweeps, a checkout with changes
            and no rehearsal flag, or missing inputs.
    """
    config = Config.load()
    folder = check_output_folder(out, config)
    git_sha, dirty = code_state()
    if dirty and not rehearsal:
        raise StudyRefusedError(
            "the checkout has uncommitted or untracked files; commit them, or pass "
            "--rehearsal and quote nothing from the run"
        )
    inputs = input_hashes(config)
    return StudyRun(
        study=study,
        out=folder,
        config=config,
        git_sha=git_sha,
        dirty=dirty,
        run_type=REHEARSAL if rehearsal else PUBLICATION,
        inputs=inputs,
        inputs_sha256=_sha256(canonical_json(inputs).encode("ascii")),
    )


def write_bundle(out: Path, manifest: Mapping[str, Any]) -> list[str]:
    """Zip the outputs of every study that ran on this code and these inputs.

    The outputs of another commit, of other inputs or of the other kind of run
    stay out, so one bundle never mixes two runs. Returns the studies it holds.
    """
    identity = ("git_sha", "inputs_sha256", "run_type")
    held: dict[str, Mapping[str, Any]] = {}
    for path in sorted(out.glob("*_manifest.json")):
        other = json.loads(path.read_text(encoding="utf-8"))
        same = all(other.get(name) == manifest[name] for name in identity)
        if same and other.get("study"):
            held[str(other["study"])] = other

    target = out / BUNDLE_NAME
    partial = target.with_name(f"{BUNDLE_NAME}.{secrets.token_hex(4)}.partial")
    listing: dict[str, str] = {}
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as bundle:
            for study, other in held.items():
                for name in [*sorted(other["files"]), f"{study}_manifest.json"]:
                    data = (out / name).read_bytes()
                    listing[name] = _sha256(data)
                    if name in other["files"] and listing[name] != other["files"][name]:
                        raise StudyMismatchError(
                            f"{name} changed after its study wrote it"
                        )
                    bundle.writestr(name, data)
            contents = {
                **{name: manifest[name] for name in identity},
                "returns_basis": RETURNS_BASIS,
                "studies": sorted(held),
                "complete": {name: bool(held[name]["complete"]) for name in held},
                "files": listing,
            }
            bundle.writestr("contents.json", json.dumps(contents, indent=1))
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return sorted(held)


# -- Figures of one return series -------------------------------------------------


def annual_sharpe(returns: pd.Series) -> float | None:
    """Annualised Sharpe ratio, or None for a series without variance."""
    value, _flat = _sharpe(returns, ANNUAL_FACTOR)
    return value


def return_moments(returns: pd.Series) -> dict[str, Any]:
    """What the probabilistic Sharpe ratio is made of."""
    clean = returns.dropna()
    return {
        "n_returns": len(clean),
        "sharpe": annual_sharpe(clean),
        "skewness": float(clean.skew()),
        "excess_kurtosis": float(clean.kurtosis()),
        "sharpe_se": sharpe_se(clean),
        "psr": probabilistic_sharpe_ratio(clean, sr_benchmark=0.0),
    }


def sharpe_needed(returns: pd.Series, benchmark: float) -> float | None:
    """The Sharpe ratio at which this row would have reached the clear level.

    The row keeps its length, skewness and kurtosis, and the benchmark keeps the
    value it has in the observed family. With s the per-day ratio, b the per-day
    benchmark, T days, skewness g3, raw kurtosis g4 and z the normal quantile of
    the level, the answer is the larger root of

        (s - b)^2 (T - 1) = z^2 (1 - g3 s + (g4 - 1) / 4 s^2)
    """
    clean = returns.dropna()
    z = NormalDist().inv_cdf(CLEAR_LEVEL)
    b = benchmark / math.sqrt(ANNUAL_FACTOR)
    steps = len(clean) - 1
    skewness = float(clean.skew())
    quarter = (float(clean.kurtosis()) + 2.0) / 4.0
    square = steps - z * z * quarter
    linear = z * z * skewness - 2.0 * b * steps
    constant = b * b * steps - z * z
    inside = linear * linear - 4.0 * square * constant
    if not (square > 0.0 and inside >= 0.0):
        return None
    root = (-linear + math.sqrt(inside)) / (2.0 * square)
    return math.sqrt(ANNUAL_FACTOR) * root


def largest_day(pnl: pd.Series, returns: pd.Series) -> dict[str, Any]:
    """How much of the total P&L came from its best day.

    The share is null when the total is not positive. The Sharpe ratio without
    the day leaves that one day out of the returns.
    """
    day = pnl.idxmax()
    best, total = float(pnl.loc[day]), float(pnl.sum())
    if not best > 0.0:
        return {"share": None, "date": None, "pnl": None, "sharpe_without": None}
    return {
        "share": best / total if total > 0.0 else None,
        "date": day.date().isoformat(),
        "pnl": best,
        "sharpe_without": annual_sharpe(returns.drop(index=day)),
    }


# -- The decision rule for a family of rows -----------------------------------------


@dataclass(frozen=True)
class FamilyDecision:
    """Outcome of the rule for every row, in the order the rows were given."""

    n_rows: int
    sharpe_std: float
    benchmark: float
    dsr: list[float]
    holm: list[bool]
    verdicts: list[str]
    n_psr_clear: int
    n_psr_expected: float


def holm_rejects(p_values: Sequence[float], level: float = HOLM_LEVEL) -> list[bool]:
    """Holm's step-down test: which hypotheses are rejected at the family level.

    The k-th smallest of m p-values is compared with level / (m - k + 1), and the
    first one that is not below stops the procedure. A missing value never rejects.
    """
    values = [1.0 if math.isnan(value) else value for value in p_values]
    rejected = [False] * len(values)
    order = sorted(range(len(values)), key=lambda i: values[i])
    for rank, i in enumerate(order):
        if values[i] > level / (len(values) - rank):
            break
        rejected[i] = True
    return rejected


def decide_family(
    sharpes: Sequence[float],
    psr_zero: Sequence[float],
    deflate: Callable[[int, float], Sequence[float]],
    barred: Sequence[bool] | None = None,
) -> FamilyDecision:
    """Apply the rule that was fixed before any result was seen.

    Primary: the deflated Sharpe ratio of each row, with N the number of rows and
    sigma the standard deviation (ddof 1) of their Sharpe ratios. A row clears at
    0.95 or more. Secondary: Holm at 5% on 1 - PSR(0).

    Args:
        sharpes: Annualised Sharpe ratio of every row.
        psr_zero: Probabilistic Sharpe ratio against zero of every row.
        deflate: Returns the deflated Sharpe ratio of every row for a given
            number of trials and dispersion.
        barred: Rows that cannot pass. They were tried, so they stay in N, in
            sigma and in Holm's list; only their verdict is fixed.
    """
    m = len(sharpes)
    if m == 0:
        return FamilyDecision(0, 0.0, 0.0, [], [], [], 0, 0.0)
    sigma = float(np.std(np.asarray(sharpes, dtype=float), ddof=1)) if m > 1 else 0.0
    dsr = [float(value) for value in deflate(m, sigma)]
    holm = holm_rejects([1.0 - value for value in psr_zero])
    verdicts = [
        CLEARS if value >= CLEAR_LEVEL else HOLM_ONLY if rejected else NOT_SUPPORTED
        for value, rejected in zip(dsr, holm, strict=True)
    ]
    if barred is not None:
        verdicts = [
            NOT_SUPPORTED if stopped else verdict
            for verdict, stopped in zip(verdicts, barred, strict=True)
        ]
    return FamilyDecision(
        n_rows=m,
        sharpe_std=sigma,
        benchmark=sigma * expected_max_z(m),
        dsr=dsr,
        holm=holm,
        verdicts=verdicts,
        n_psr_clear=sum(1 for value in psr_zero if value >= CLEAR_LEVEL),
        n_psr_expected=(1.0 - CLEAR_LEVEL) * m,
    )


def deflate_returns(
    series: Sequence[pd.Series],
) -> Callable[[int, float], list[float]]:
    """The platform's deflated Sharpe ratio of each return series."""

    def deflate(n_trials: int, sigma: float) -> list[float]:
        return [
            dsr_result(returns, n_trials=n_trials, trial_sharpe_std=sigma).dsr
            for returns in series
        ]

    return deflate


def effective_rows(series: Sequence[pd.Series]) -> tuple[int | None, int]:
    """Effective number of rows and the number of dates they all share.

    The participation ratio of the correlation matrix on the common dates,
    rounded up. Rows without variance on those dates count together as one.
    None when fewer than two rows vary or there are too few common dates.
    """
    if len(series) < 2:
        return None, len(series[0]) if series else 0
    common = series[0].index
    for other in series[1:]:
        common = common.intersection(other.index)
    if len(common) < 20:
        return None, len(common)
    matrix = np.column_stack([item.loc[common].to_numpy() for item in series])
    varies = matrix.std(axis=0) > 0.0
    if int(varies.sum()) < 2:
        return None, len(common)
    correlation = np.corrcoef(matrix[:, varies], rowvar=False)
    count = effective_trials([float(v) for v in np.linalg.eigvalsh(correlation)])
    count += 0 if bool(varies.all()) else 1
    return min(count, len(series)), len(common)


def judge(rows: Sequence[dict], series: Sequence[pd.Series]) -> dict[str, Any]:
    """Add the family columns to the tested rows and return the family block.

    A row whose walk-forward track has no valid fold counts like any other row
    and cannot pass: its verdict is "not supported", its reason says why, and no
    Sharpe ratio would have been enough. A row without folds, as in the portfolio
    study, has no valid_folds entry and is judged by its figures alone.

    Args:
        rows: Table rows with sharpe and psr, changed in place.
        series: Daily returns of each row, in the same order.
    """
    barred = [row.get("valid_folds") == 0 for row in rows]
    deflate = deflate_returns(series)
    decision = decide_family(
        [row["sharpe"] for row in rows],
        [row["psr"] for row in rows],
        deflate,
        barred,
    )
    n_effective, n_common = effective_rows(series)
    at_effective: Sequence[float | None] = [None] * len(rows)
    if n_effective is not None:
        at_effective = deflate(n_effective, decision.sharpe_std)
    for i, row in enumerate(rows):
        row["family_dsr"] = decision.dsr[i]
        row["family_dsr_effective"] = at_effective[i]
        row["holm_rejects"] = decision.holm[i]
        row["verdict"] = decision.verdicts[i]
        row["sharpe_needed"] = sharpe_needed(series[i], decision.benchmark)
        if barred[i]:
            row["reason"] = NO_VALID_FOLD
            row["sharpe_needed"] = None
    return {
        "n_rows": decision.n_rows,
        "sharpe_std": decision.sharpe_std,
        "sharpe_benchmark": decision.benchmark,
        "n_rows_effective": n_effective,
        "n_common_dates": n_common,
        "n_clears": decision.verdicts.count(CLEARS),
        "n_holm_only": decision.verdicts.count(HOLM_ONLY),
        "n_not_supported": decision.verdicts.count(NOT_SUPPORTED),
        "n_no_valid_fold": sum(barred),
        "n_holm_rejects": sum(decision.holm),
        "n_psr_95_or_more": decision.n_psr_clear,
        "n_psr_95_expected_by_chance": decision.n_psr_expected,
        "rule": FAMILY_RULE,
    }


FAMILY_RULE = {
    "primary": "deflated Sharpe ratio with N = rows and sigma = standard deviation "
    "(ddof 1) of the row Sharpe ratios; a row clears at 0.95 or more",
    "secondary": "Holm step-down at 5% on p = 1 - PSR(0)",
    "verdicts": [CLEARS, HOLM_ONLY, NOT_SUPPORTED],
    "no_valid_fold": "a walk-forward row without a valid fold stays in the family "
    "and is not supported, whatever its figures",
    "effective_rows": "reported beside the rule; it never changes a verdict",
    "fixed": "before any result was seen",
}


NEEDED_NOTE = (
    "Sharpe needed: the ratio at which a row of this length and shape would have "
    "cleared, with the benchmark as observed. It shows how little the rule can see."
)


def reading_notes(family: Mapping[str, Any]) -> list[str]:
    """The sentences without which the verdicts would mislead."""
    return [
        f"- {family['n_psr_95_or_more']} of {family['n_rows']} rows have PSR(0) of "
        f"0.95 or more; {family['n_psr_95_expected_by_chance']:.1f} are expected by "
        "chance alone. A single PSR above 0.95 says nothing about a family: with 33 "
        "independent rows of pure noise and 3,400 days, some row passes it in 82% "
        "of 4,000 simulated families.",
        "- A family in which no row clears is weak evidence that there is no edge. In "
        "the same simulation a row with a true Sharpe ratio of 1.0 clears in 30% of "
        "families, and Holm finds it in 75%. Pure noise clears in 0.1% and passes "
        "Holm in 5.2%.",
        f"- {NEEDED_NOTE}",
        "- No 12-month trend rule was tested, so the family says nothing about one.",
    ]


# -- Shared steps ---------------------------------------------------------------------


def trial_catalog() -> Any:
    """The strategy catalog in the form the trial registry checks against."""
    from api.routers.validation import _trial_catalog

    return _trial_catalog()


def format_number(value: Any, digits: int = 3) -> str:
    """A number for a text report; a dash for null."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def markdown_table(
    columns: Sequence[tuple[str, str]], rows: Iterable[Mapping[str, Any]]
) -> list[str]:
    """A markdown table of (column name, heading) pairs."""
    lines = [
        "| " + " | ".join(heading for _, heading in columns) + " |",
        "|" + "---|" * len(columns),
    ]
    for row in rows:
        cells = [format_number(row.get(name)) for name, _ in columns]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def report_head(run: StudyRun, title: str) -> list[str]:
    """Title and identity of a text report."""
    head = [f"# {title}", ""]
    if run.run_type == REHEARSAL:
        head += ["**REHEARSAL: no figure in this file may be quoted.**", ""]
    head += [
        f"Run type: {run.run_type}. Commit: `{run.git_sha}`"
        + (" with uncommitted changes" if run.dirty else "")
        + f". Inputs: `{run.inputs_sha256}`.",
        "",
        f"**{RETURNS_BASIS}**",
        "",
    ]
    if run.failed:
        head += [
            f"**INCOMPLETE: {len(run.failed)} failed cells "
            f"({', '.join(run.failed)}). No family verdict is given.**",
            "",
        ]
    return head
