"""Trial registry and trial-set evaluation.

Reads finished strategy runs from an MLflow file store, collapses duplicate
parameter configurations, flags legacy entries and entries with an unknown
parameter name or a non-numeric value, and evaluates a trial set into
distinct / unique / effective counts plus a hashed manifest. It reads the
tracking store and the run folders, writes nothing and never touches the
network. Stored values are judged by name and type and never by the catalog's
ranges. Every point of a recorded walk-forward run counts as a configuration
that was tried. The catalog types live here and this module does not import the
public api package.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pandas as pd
from mlflow.entities import ViewType
from mlflow.tracking import MlflowClient

from src.backtesting.engine import VectorizedBacktester
from src.backtesting.pipeline_builder import build_pipeline_components
from src.research.feature_frame import FeatureFrame
from src.research.pipeline import FeaturePipeline
from src.signal.entry_rules import (
    LEGACY_PARAMETER_NAMES,
    resolve_entry_rule,
    resolve_legacy_entry_rule,
)
from src.signal.parameters import complete_params
from src.signal.position import PositionSignalConstructor
from src.validation.inference import (
    effective_trials,
    probabilistic_sharpe_ratio,
    sharpe_se,
)


class TrialRegistryError(RuntimeError):
    """Raised when reading the tracking store fails for an unexpected reason."""


WFO_KIND = "wfo"
_WFO_POINT_PREFIX = "point_"


# ── T-1 Catalog types ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ParamBound:
    """Inclusive numeric bound and declared kind for one parameter."""

    kind: str
    minimum: float | None = None
    maximum: float | None = None


@dataclass(frozen=True)
class StrategyBounds:
    """Declared bounds for every parameter a strategy accepts."""

    params: Mapping[str, ParamBound]


Catalog = Mapping[str, StrategyBounds]


# ── T-3 Configuration records ──────────────────────────────────────────────────


@dataclass(frozen=True)
class TrialConfig:
    """A valid distinct configuration and the number of runs behind it."""

    params: Mapping[str, Any]
    key: str
    n_runs: int
    legacy: bool
    run_names: tuple[str, ...] = ()
    entry: str = "dead_band"
    legacy_classes: Mapping = field(default_factory=dict)
    shared_names: tuple[str, ...] = ()
    legacy_reasons: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class InvalidConfig:
    """A configuration rejected by the catalog or by evaluation, with a reason."""

    params: Mapping[str, Any]
    key: str
    n_runs: int
    reason: str


@dataclass(frozen=True)
class RegistryRead:
    """Outcome of reading one (asset, strategy) pair from the tracking store."""

    asset: str
    strategy_name: str
    n_runs_raw: int
    n_runs_kind_excluded: int
    configs: list
    invalid: list


# ── Canonical values and configuration keys ────────────────────────────────────


def _canonical_value(value: Any) -> Any:
    """Return the canonical form of a logged value.

    A bool stays a bool. A number or a numeric string becomes an int when it is
    integral and a float otherwise. Any other string is returned unchanged.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return value
    else:
        return value
    if number.is_integer():
        return int(number)
    return number


def config_key(params: Mapping[str, Any]) -> str:
    """Return the canonical JSON key for a parameter mapping (T-2)."""
    canonical = {name: _canonical_value(value) for name, value in params.items()}
    return json.dumps(canonical, sort_keys=True, separators=(",", ":"))


def _parse_param(value: Any) -> Any:
    """Parse a logged parameter value: int if integral, else float, else string."""
    if isinstance(value, bool):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    if number.is_integer():
        return int(number)
    return number


# ── Run attribute helpers ──────────────────────────────────────────────────────


def _is_finished(run: Any) -> bool:
    """True when a run reports a finished status (string or int form)."""
    status = run.info.status
    return bool(status == "FINISHED" or status == 3)


def _is_active(run: Any) -> bool:
    """True when a run is in the active lifecycle stage (not deleted)."""
    return getattr(run.info, "lifecycle_stage", "active") == "active"


def _run_kind(run: Any) -> str | None:
    """Return the value of the kind tag, or None when it is absent."""
    return dict(run.data.tags).get("kind")


def _strategy_params(params: Mapping[str, Any]) -> dict[str, Any]:
    """Extract parsed strategy parameters from the param_ prefixed keys."""
    prefix = "param_"
    result: dict[str, Any] = {}
    for name, value in params.items():
        if name.startswith(prefix):
            result[name[len(prefix) :]] = _parse_param(value)
    return result


def _wfo_points(params: Mapping[str, Any]) -> list:
    """Return the parameter mappings recorded by one walk-forward run."""
    points: list = []
    for name in sorted(params):
        if not name.startswith(_WFO_POINT_PREFIX):
            continue
        try:
            stored = json.loads(params[name])
            points.append({key: _parse_param(value) for key, value in stored.items()})
        except (ValueError, TypeError, AttributeError) as exc:
            raise TrialRegistryError(f"unreadable walk-forward record: {name}") from exc
    return points


def _is_legacy(params: Mapping[str, Any]) -> bool:
    """True when params carry a non-zero, non-NaN numeric signal_threshold."""
    value = params.get("signal_threshold")
    if value is None:
        return False
    if isinstance(value, bool):
        return False
    if not isinstance(value, int | float):
        return False
    if math.isnan(float(value)):
        return False
    if value == 0:
        return False
    return True


def _validate_config(
    params: Mapping[str, Any],
    bounds: StrategyBounds,
    legacy_names: frozenset[str] = frozenset(),
) -> str | None:
    """Return the first invalidity reason by parameter name, or None when valid.

    A stored configuration is judged by its parameter names and by the types of
    its values. The catalog's minimum and maximum are not applied: a numeric value
    outside them belongs to a configuration that was run, and it is a valid one.
    A legacy name is one that stored configurations carry and the catalog no
    longer declares; its value must be numeric.
    """
    for name in sorted(params):
        value = params[name]
        if name in bounds.params:
            numeric = bounds.params[name].kind in ("int", "float")
        elif name in legacy_names:
            numeric = True
        else:
            return f"unknown_parameter:{name}"
        if numeric and (isinstance(value, bool) or not isinstance(value, int | float)):
            return f"not_numeric:{name}"
    return None


def _is_file_store_error(exc: Exception) -> bool:
    """Heuristic: does this construction error refer to the file-backed store."""
    text = str(exc).lower()
    return "file store" in text or "mlflow_allow_file_store" in text or "file:" in text


# ── T-4 / T-5 Registry ─────────────────────────────────────────────────────────


class TrialRegistry:
    """Reads finished strategy runs and collapses them into configurations."""

    def __init__(
        self,
        config: Any,
        catalog: Catalog | None = None,
        tracking_uri: str | None = None,
        client_factory: Any | None = None,
    ) -> None:
        """Bind the tracking store and optional catalog.

        Only ``config.mlflow_experiment_prefix`` and
        ``config.mlflow_tracking_uri`` are read from config. The tracking URI
        argument wins when supplied. The global tracking URI is never read and
        is never set.
        """
        self._prefix = config.mlflow_experiment_prefix
        self._catalog = catalog
        self._client_factory = client_factory
        self._uri = (
            tracking_uri if tracking_uri is not None else config.mlflow_tracking_uri
        )
        self.deviations: list[str] = []
        self._runs_cache: dict[str, list] = {}
        self._client = self._build_client(self._uri)

    def _build_client(self, uri: str) -> Any:
        """Build the tracking client, retrying once on a file-store error."""
        if self._client_factory is not None:
            return self._client_factory(uri)
        try:
            return MlflowClient(tracking_uri=uri)
        except Exception as exc:
            if str(uri).startswith("file:") and _is_file_store_error(exc):
                os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")
                self.deviations.append(
                    "set MLFLOW_ALLOW_FILE_STORE default then rebuilt client"
                )
                return MlflowClient(tracking_uri=uri)
            raise

    def _runs_for_experiment(self, experiment_name: str) -> list:
        """Return every active run for an experiment, paging the store once."""
        if experiment_name in self._runs_cache:
            return self._runs_cache[experiment_name]

        client = self._client
        experiment = client.get_experiment_by_name(experiment_name)
        if experiment is None:
            self._runs_cache[experiment_name] = []
            return []

        experiment_id = experiment.experiment_id
        collected: list = []
        page_token: str | None = None
        try:
            while True:
                results = client.search_runs(
                    [experiment_id],
                    run_view_type=ViewType.ACTIVE_ONLY,
                    max_results=1000,
                    page_token=page_token,
                )
                collected.extend(results)
                page_token = getattr(results, "token", None)
                if not page_token:
                    break
        except Exception as exc:
            raise TrialRegistryError(
                f"failed reading experiment {experiment_name}: {exc}"
            ) from exc

        self._runs_cache[experiment_name] = collected
        return collected

    @property
    def client(self) -> Any:
        """The tracking client bound to this registry's store."""
        return self._client

    def experiment_name(self, asset: str) -> str:
        """Name of the experiment that holds one asset's runs."""
        return f"{self._prefix}_{asset}"

    def wfo_grid_hashes(self, asset: str, strategy_name: str) -> set:
        """Distinct grid hashes of the finished walk-forward runs, read afresh."""
        name = self.experiment_name(asset)
        self._runs_cache.pop(name, None)
        hashes: set = set()
        for run in self._runs_for_experiment(name):
            if not _is_finished(run) or not _is_active(run):
                continue
            params = run.data.params
            if _run_kind(run) != WFO_KIND:
                continue
            if params.get("strategy_name") != strategy_name:
                continue
            if params.get("grid_sha256"):
                hashes.add(params["grid_sha256"])
        return hashes

    def read(self, asset: str, strategy_name: str) -> RegistryRead:
        """Read and group the finished runs for one (asset, strategy) pair.

        The points of recorded walk-forward runs are added to the
        configurations. They are not runs: n_runs_raw does not count them.
        """
        experiment_name = self.experiment_name(asset)
        runs = self._runs_for_experiment(experiment_name)

        name_counts: dict[str, int] = {}
        for run in runs:
            if _is_finished(run) and _is_active(run):
                rname = str(run.info.run_name)
                name_counts[rname] = name_counts.get(rname, 0) + 1

        groups: dict[str, dict[str, Any]] = {}
        wfo_points: list = []
        n_runs_raw = 0
        n_runs_kind_excluded = 0

        for run in runs:
            if not _is_finished(run) or not _is_active(run):
                continue
            params = dict(run.data.params)
            if params.get("strategy_name") != strategy_name:
                continue
            kind = _run_kind(run)
            if kind is not None and kind not in ("backtest", "sweep"):
                n_runs_kind_excluded += 1
                if kind == WFO_KIND:
                    wfo_points.extend(_wfo_points(params))
                continue

            strat_params = _strategy_params(params)
            key = config_key(strat_params)
            run_name = str(run.info.run_name)
            n_runs_raw += 1
            group = groups.get(key)
            if group is None:
                groups[key] = {
                    "params": strat_params,
                    "n_runs": 1,
                    "run_name_list": [run_name],
                }
            else:
                group["n_runs"] += 1
                group["run_name_list"].append(run_name)

        for point in wfo_points:
            groups.setdefault(
                config_key(point),
                {"params": point, "n_runs": 0, "run_name_list": []},
            )

        catalog = self._catalog
        if catalog is not None and strategy_name not in catalog:
            raise ValueError(f"strategy not present in catalog: {strategy_name}")
        bounds = catalog[strategy_name] if catalog is not None else None

        configs: list[TrialConfig] = []
        invalid: list[InvalidConfig] = []
        for key, group in groups.items():
            params = group["params"]
            n_runs = group["n_runs"]
            legacy = _is_legacy(params)
            legacy_names = LEGACY_PARAMETER_NAMES.get(strategy_name, frozenset())
            reason = (
                _validate_config(params, bounds, legacy_names)
                if bounds is not None
                else None
            )

            if legacy:
                run_name_list: list[str] = group["run_name_list"]
                run_names = tuple(sorted(run_name_list))
                shared_names = tuple(
                    sorted(
                        {name for name in run_name_list if name_counts.get(name, 0) > 1}
                    )
                )
            else:
                run_names = ()
                shared_names = ()

            if reason is None:
                configs.append(
                    TrialConfig(
                        params=params,
                        key=key,
                        n_runs=n_runs,
                        legacy=legacy,
                        run_names=run_names,
                        shared_names=shared_names,
                    )
                )
            else:
                invalid.append(
                    InvalidConfig(params=params, key=key, n_runs=n_runs, reason=reason)
                )

        configs.sort(key=lambda item: item.key)
        invalid.sort(key=lambda item: item.key)

        return RegistryRead(
            asset=asset,
            strategy_name=strategy_name,
            n_runs_raw=n_runs_raw,
            n_runs_kind_excluded=n_runs_kind_excluded,
            configs=configs,
            invalid=invalid,
        )

    def for_strategy(self, asset: str, strategy_name: str) -> list:
        """Return the valid distinct configurations for one (asset, strategy)."""
        return list(self.read(asset, strategy_name).configs)


# ── Stored position classification ──────────────────────────────────────────

_GOLD_MARGIN = 5


class StoredComparison(NamedTuple):
    """Result of comparing stored positions against two replays."""

    label: str
    reason: str
    diffs_dead_band: int | None
    diffs_zero: int | None


def _day_index(index: Any) -> pd.DatetimeIndex:
    """Convert to timezone-naive normalized calendar-day DatetimeIndex."""
    idx = pd.DatetimeIndex(index)
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    return idx.normalize()


def classify_stored_positions(
    stored: pd.Series,
    dead_band: pd.Series,
    zero: pd.Series,
    asset: str = "",
    shared_id: bool = False,
) -> StoredComparison:
    """Compare stored positions against two replays and return a classification."""
    stored_days = _day_index(stored.index)
    dead = pd.Series(dead_band.to_numpy(), index=_day_index(dead_band.index))
    flat = pd.Series(zero.to_numpy(), index=_day_index(zero.index))
    dead = dead[~dead.index.duplicated(keep="last")]
    flat = flat[~flat.index.duplicated(keep="last")]

    label = "NEITHER"
    reason = ""
    diffs_dead: int | None = None
    diffs_zero_val: int | None = None

    if not (stored_days.isin(dead.index).all() and stored_days.isin(flat.index).all()):
        reason = "stored_dates_not_in_replay"
    else:
        stored_value = np.nan_to_num(stored.to_numpy(dtype=float))
        dead_value = dead.loc[stored_days].to_numpy(dtype=float)
        zero_value = flat.loc[stored_days].to_numpy(dtype=float)
        stored_sign = np.sign(stored_value)
        dead_sign = np.sign(dead_value)
        zero_sign = np.sign(zero_value)

        b = int((stored_sign != dead_sign).sum())
        z = int((stored_sign != zero_sign).sum())
        diffs_dead = b
        diffs_zero_val = z

        if b == 0 and z == 0:
            label = "BOTH"
        elif str(asset).lower() == "gold":
            if _GOLD_MARGIN * z <= b:
                label = "LABEL"
            elif _GOLD_MARGIN * b <= z:
                label = "APPLIED"
        else:
            if z == 0:
                label = "LABEL"
            elif b == 0:
                label = "APPLIED"

    if label == "NEITHER" and shared_id:
        label = "UNVERIFIED"
        reason = "SHARED_ID"

    return StoredComparison(
        label=label,
        reason=reason,
        diffs_dead_band=diffs_dead,
        diffs_zero=diffs_zero_val,
    )


# ── T-8 Position construction ───────────────────────────────────────────────────


def _positions_for(
    strategy_name: str,
    params: Mapping[str, Any],
    raw_signal: pd.Series,
    threshold: float | None = None,
) -> pd.Series:
    """Discretise a raw signal with the entry rule of a configuration.

    An explicit threshold wins: it is the replay of a run that was built at 0
    whatever its parameters said. Otherwise a stored signal_threshold is
    replayed as it was applied, and every other configuration by the resolver.
    """
    constructor = PositionSignalConstructor()
    if threshold is not None:
        return constructor.build(raw_signal, threshold=float(threshold))
    rule = resolve_legacy_entry_rule(params)
    if rule is None:
        rule = resolve_entry_rule(strategy_name, params)
    return constructor.build(
        raw_signal,
        entry=rule.entry_long,
        exit=rule.exit,
        entry_short=rule.entry_short,
    )


# ── Executed positions (does not call _positions_for) ────────────────────────


def _executed_positions(
    asset: str,
    strategy_name: str,
    params: Mapping[str, Any],
    ohlcv: pd.DataFrame,
    config: Any,
    threshold: float,
) -> pd.Series:
    """Build positions directly via PositionSignalConstructor without _positions_for."""
    indicators, signal_gen = build_pipeline_components(
        strategy_name=strategy_name, parameters=dict(params), config=config
    )
    if indicators:
        feature_frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
    else:
        feature_frame = FeatureFrame(ohlcv, feature_specs=[], asset=asset)
    raw_signal = signal_gen.generate(feature_frame)
    positions = PositionSignalConstructor().build(
        raw_signal, threshold=float(threshold)
    )
    backtester = VectorizedBacktester(
        asset=asset,
        strategy_name=strategy_name,
        signal_name=signal_gen.name,
        config=config,
        parameters=dict(params),
    )
    result = backtester.run(positions, ohlcv)
    return result.positions


# ── Stored position reader ──────────────────────────────────────────────────


def _read_stored_positions(config: Any, run_name: str) -> pd.Series | None:
    """Return the stored position series for a run, or None on any failure."""
    try:
        paths = getattr(config, "paths", None)
        if paths is None:
            return None
        runs_dir = paths.get("runs")
        if runs_dir is None:
            return None
        path = Path(runs_dir) / run_name / "positions.parquet"
        if not path.is_file():
            return None
        return pd.read_parquet(path)["position"]
    except Exception:  # noqa: BLE001
        return None


# ── Legacy config expansion ─────────────────────────────────────────────────


def _expand_legacy(
    config_list: list,
    asset: str,
    strategy_name: str,
    ohlcv: pd.DataFrame,
    config: Any,
) -> list:
    """Expand legacy configs with run_names into entry-specific TrialConfigs."""
    result: list = []
    for trial_config in config_list:
        if not trial_config.legacy or not trial_config.run_names:
            result.append(trial_config)
            continue

        # Read stored positions once per distinct run name
        distinct_names = set(trial_config.run_names)
        stored_by_name: dict[str, pd.Series | None] = {}
        for name in distinct_names:
            stored_by_name[name] = _read_stored_positions(config, name)

        readable = {name: s for name, s in stored_by_name.items() if s is not None}

        # Compute both replays when at least one stored series is readable
        dead_band_replay: pd.Series | None = None
        zero_replay: pd.Series | None = None
        replay_error = False
        if readable:
            try:
                dead_band_replay = _executed_positions(
                    asset,
                    strategy_name,
                    trial_config.params,
                    ohlcv,
                    config,
                    float(trial_config.params["signal_threshold"]),
                )
                zero_replay = _executed_positions(
                    asset, strategy_name, trial_config.params, ohlcv, config, 0.0
                )
            except Exception:  # noqa: BLE001
                replay_error = True

        # Classify each occurrence in run_names
        rows_dead: list[tuple[str, str]] = []
        rows_zero: list[tuple[str, str]] = []

        for name in trial_config.run_names:
            series = stored_by_name.get(name)
            if series is None:
                lbl, rsn = "UNVERIFIED", "NO_ARTIFACT"
            elif replay_error or dead_band_replay is None:
                lbl, rsn = "UNVERIFIED", "NOT_REPLAYABLE"
            else:
                shared_id = name in trial_config.shared_names
                comparison = classify_stored_positions(
                    series,
                    dead_band_replay,
                    zero_replay,
                    asset=asset,
                    shared_id=shared_id,
                )
                lbl = comparison.label
                rsn = comparison.reason

            if lbl == "LABEL":
                rows_zero.append((lbl, rsn))
            else:
                rows_dead.append((lbl, rsn))

        # Build one TrialConfig per entry that has at least one row
        for entry, rows in (("dead_band", rows_dead), ("zero", rows_zero)):
            if not rows:
                continue
            legacy_classes: dict[str, int] = {}
            legacy_reasons: dict[str, int] = {}
            for lbl, rsn in rows:
                legacy_classes[lbl] = legacy_classes.get(lbl, 0) + 1
                if lbl == "UNVERIFIED" and rsn:
                    legacy_reasons[rsn] = legacy_reasons.get(rsn, 0) + 1

            new_key = (
                trial_config.key
                if entry == "dead_band"
                else trial_config.key + "|entry=zero"
            )
            result.append(
                TrialConfig(
                    params=trial_config.params,
                    key=new_key,
                    n_runs=len(rows),
                    legacy=True,
                    run_names=trial_config.run_names,
                    shared_names=trial_config.shared_names,
                    entry=entry,
                    legacy_classes=legacy_classes,
                    legacy_reasons=legacy_reasons,
                )
            )

    return result


# ── T-9 Backtest returns ─────────────────────────────────────────────────────────


def position_signal(
    asset: str,
    strategy_name: str,
    params: Mapping[str, Any],
    ohlcv: pd.DataFrame,
    config: Any,
    threshold: Any = None,
) -> tuple[str, pd.Series]:
    """Return the signal name and position series of one configuration.

    The series is the signal before the engine's one-bar lag.
    """
    indicators, signal_gen = build_pipeline_components(
        strategy_name=strategy_name, parameters=dict(params), config=config
    )
    if indicators:
        feature_frame = FeaturePipeline(indicators).compute(ohlcv, asset=asset)
    else:
        feature_frame = FeatureFrame(ohlcv, feature_specs=[], asset=asset)

    raw_signal = signal_gen.generate(feature_frame)
    used = complete_params(strategy_name, params, getattr(config, "strategies", None))
    return signal_gen.name, _positions_for(strategy_name, used, raw_signal, threshold)


def backtest_returns(
    asset: str,
    strategy_name: str,
    params: Mapping[str, Any],
    ohlcv: pd.DataFrame,
    config: Any,
    sizer: Any | None = None,
    threshold: Any = None,
) -> tuple[pd.Series, pd.Series]:
    """Run one configuration and return its daily returns and position series."""
    signal_name, positions = position_signal(
        asset, strategy_name, params, ohlcv, config, threshold
    )

    if sizer is not None:
        backtester = VectorizedBacktester(
            asset=asset,
            strategy_name=strategy_name,
            signal_name=signal_name,
            config=config,
            parameters=dict(params),
            sizer=sizer,
        )
    else:
        backtester = VectorizedBacktester(
            asset=asset,
            strategy_name=strategy_name,
            signal_name=signal_name,
            config=config,
            parameters=dict(params),
        )

    result = backtester.run(positions, ohlcv)
    returns = result.equity_curve.pct_change().dropna()
    return returns, positions


# ── T-10 Trial-set evaluation ────────────────────────────────────────────────────


@dataclass(frozen=True)
class TrialResult:
    """One evaluated configuration within a trial set."""

    key: str
    params: Mapping[str, Any]
    n_runs: int
    legacy: bool
    sharpe: float | None
    position_hash: str
    duplicate_of: str | None
    flat: bool
    entry: str = "dead_band"
    legacy_classes: Mapping = field(default_factory=dict)
    legacy_reasons: Mapping = field(default_factory=dict)


@dataclass(frozen=True)
class TrialSet:
    """The full evaluated trial set for one (asset, strategy) pair."""

    asset: str
    strategy_name: str
    tested_key: str
    tested_in_registry: bool
    trials: list
    invalid: list
    n_trials_raw: int
    n_trials_distinct: int
    n_trials_unique: int
    n_trials_effective: int
    n_trials_invalid: int
    n_trials_legacy: int
    trial_sharpe_std: float | None
    eigenvalues: list
    returns: Any


def _sharpe(returns: pd.Series, annual_factor: float) -> tuple[float | None, bool]:
    """Return the annualised Sharpe and the flat flag for a return series."""
    clean = returns.dropna()
    length = len(clean)
    if length < 4:
        return None, True
    std = float(clean.std(ddof=1))
    if not (std > 0.0):
        return None, True
    mean = float(clean.mean())
    return float(math.sqrt(annual_factor) * mean / std), False


def _position_hash(positions: pd.Series) -> str:
    """SHA-256 of the hashed position values, ignoring the index."""
    hashed = pd.util.hash_pandas_object(positions, index=False).to_numpy().tobytes()
    return hashlib.sha256(hashed).hexdigest()


def evaluate_trials(
    asset: str,
    strategy_name: str,
    configs: Any,
    tested_params: Mapping[str, Any],
    ohlcv: pd.DataFrame,
    config: Any,
    invalid: Any = (),
    n_runs_raw: int = 0,
    sizer: Any | None = None,
    annual_factor: float = 252.0,
) -> TrialSet:
    """Evaluate every configuration plus the tested one into a trial set."""
    tested_key = config_key(tested_params)
    config_list = list(configs)
    existing_keys = {item.key for item in config_list}
    tested_in_registry = tested_key in existing_keys

    pending = list(config_list)
    if not tested_in_registry:
        pending.append(
            TrialConfig(
                params=dict(tested_params),
                key=tested_key,
                n_runs=0,
                legacy=_is_legacy(tested_params),
            )
        )

    pending = _expand_legacy(pending, asset, strategy_name, ohlcv, config)

    pending.sort(key=lambda item: item.key)

    invalid_entries = [
        InvalidConfig(
            params=entry.params,
            key=entry.key,
            n_runs=entry.n_runs,
            reason=entry.reason,
        )
        for entry in invalid
    ]

    results: list[TrialResult] = []
    returns_by_key: dict[str, pd.Series] = {}
    first_key_for_hash: dict[str, str] = {}
    tested_returns: Any = None

    for trial in pending:
        # Entry "zero" is evaluated with threshold 0.0; every other entry as normal
        trial_threshold = 0.0 if trial.entry == "zero" else None
        try:
            trial_returns, positions = backtest_returns(
                asset,
                strategy_name,
                trial.params,
                ohlcv,
                config,
                sizer=sizer,
                threshold=trial_threshold,
            )
        except Exception as exc:  # noqa: BLE001
            if trial.key == tested_key:
                raise
            invalid_entries.append(
                InvalidConfig(
                    params=trial.params,
                    key=trial.key,
                    n_runs=trial.n_runs,
                    reason=f"evaluation_failed:{type(exc).__name__}",
                )
            )
            continue

        sharpe, flat = _sharpe(trial_returns, annual_factor)
        position_hash = _position_hash(positions)
        duplicate_of = first_key_for_hash.get(position_hash)
        if duplicate_of is None:
            first_key_for_hash[position_hash] = trial.key

        results.append(
            TrialResult(
                key=trial.key,
                params=trial.params,
                n_runs=trial.n_runs,
                legacy=trial.legacy,
                sharpe=sharpe,
                position_hash=position_hash,
                duplicate_of=duplicate_of,
                flat=flat,
                entry=trial.entry,
                legacy_classes=dict(trial.legacy_classes),
                legacy_reasons=dict(trial.legacy_reasons),
            )
        )
        returns_by_key[trial.key] = trial_returns
        if trial.key == tested_key:
            tested_returns = trial_returns

    n_trials_distinct = len(results)
    unique_results = [item for item in results if item.duplicate_of is None]
    n_trials_unique = len(unique_results)
    n_trials_invalid = len(invalid_entries)
    n_trials_legacy = sum(1 for item in results if item.legacy)

    if n_trials_unique >= 2:
        sharpe_values = [
            0.0 if (item.flat or item.sharpe is None) else item.sharpe
            for item in unique_results
        ]
        trial_sharpe_std = float(np.std(sharpe_values, ddof=1))
    else:
        trial_sharpe_std = None

    unique_non_flat = [item for item in unique_results if not item.flat]
    unique_flat_exists = any(item.flat for item in unique_results)
    if len(unique_non_flat) >= 2:
        series = [returns_by_key[item.key] for item in unique_non_flat]
        common = series[0].index
        for other in series[1:]:
            common = common.intersection(other.index)
        matrix = np.column_stack([other.reindex(common).to_numpy() for other in series])
        corr = np.corrcoef(matrix, rowvar=False)
        eigenvalues = [float(value) for value in np.linalg.eigvalsh(corr)]
        effective = effective_trials(eigenvalues)
        if unique_flat_exists:
            effective += 1
        effective = min(effective, n_trials_unique)
        effective = max(effective, 1)
        n_trials_effective = effective
    else:
        eigenvalues = []
        n_trials_effective = n_trials_unique

    invalid_entries.sort(key=lambda item: item.key)

    return TrialSet(
        asset=asset,
        strategy_name=strategy_name,
        tested_key=tested_key,
        tested_in_registry=tested_in_registry,
        trials=results,
        invalid=invalid_entries,
        n_trials_raw=n_runs_raw,
        n_trials_distinct=n_trials_distinct,
        n_trials_unique=n_trials_unique,
        n_trials_effective=n_trials_effective,
        n_trials_invalid=n_trials_invalid,
        n_trials_legacy=n_trials_legacy,
        trial_sharpe_std=trial_sharpe_std,
        eigenvalues=eigenvalues,
        returns=tested_returns,
    )


# ── T-11 Manifest ────────────────────────────────────────────────────────────────


def _sanitize(obj: Any) -> Any:
    """Recursively replace NaN and inf with null and cast numpy scalars."""
    if isinstance(obj, dict):
        return {key: _sanitize(value) for key, value in obj.items()}
    if isinstance(obj, list | tuple):
        return [_sanitize(value) for value in obj]
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, float | np.floating):
        value = float(obj)
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    return obj


def _manifest_hash(manifest: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON encoding of a manifest without its hash."""
    payload = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def seal_manifest(manifest: Mapping[str, Any]) -> dict:
    """Clean a manifest for JSON and stamp its self-hash."""
    cleaned = _sanitize(dict(manifest))
    if not isinstance(cleaned, dict):
        raise TypeError("sanitized manifest must be a dict")
    result: dict[str, Any] = cleaned
    result["manifest_sha256"] = _manifest_hash(result)
    return result


def trial_costs(config: Any, asset: str) -> dict[str, float]:
    """Return the cost inputs the backtesting engine reads for one asset.

    The names and the configuration entries are the ones the engine uses to
    build its cost model and to size a contract.
    """
    return {
        "default_commission_usd": float(config.costs["default_commission_usd"]),
        "default_slippage_ticks": float(config.costs["default_slippage_ticks"]),
        "tick_value": float(config.assets[asset]["tick_value"]),
        "contract_multiplier": float(config.assets[asset]["contract_multiplier"]),
    }


def describe_sizer(sizer: Any, config: Any) -> dict[str, Any]:
    """Describe the position sizer a backtest uses, as a plain dictionary.

    None stands for the engine's default fixed-notional sizer built from the
    configuration. The sizing classes expose no description of their own, so
    the notional and the volatility-scaling limits are read from their
    attributes.
    """
    from src.backtesting.sizing import (  # noqa: PLC0415
        FixedNotionalSizer,
        VolatilityScaledSizer,
    )

    if sizer is None:
        return {
            "class": "FixedNotionalSizer",
            "notional_usd": float(config.sizing["fixed_notional_usd"]),
            "source": "engine default",
        }
    if isinstance(sizer, FixedNotionalSizer):
        return {
            "class": "FixedNotionalSizer",
            "notional_usd": float(sizer._notional_usd),
            "source": "argument",
        }
    if isinstance(sizer, VolatilityScaledSizer):
        max_notional = sizer._max_notional
        return {
            "class": "VolatilityScaledSizer",
            "target_annual_vol": float(sizer.target_annual_vol),
            "lookback_days": int(sizer.lookback_days),
            "vol_floor": float(sizer._vol_floor),
            "min_notional": float(sizer._min_notional),
            "max_notional": None if max_notional is None else float(max_notional),
            "source": "argument",
        }
    return {"class": type(sizer).__name__, "source": "argument"}


def _tested_statistics(
    returns: Any, annual_factor: float, sr_benchmark: float
) -> dict[str, Any] | None:
    """Summarise the tested configuration's returns for a later recomputation.

    Rows that are NaN are dropped first. The Sharpe ratio, its standard error,
    the probabilistic Sharpe ratio against zero and the deflated Sharpe ratio
    against sr_benchmark follow from these values with plain arithmetic.
    """
    if returns is None:
        return None
    clean = returns.dropna()
    sharpe, _flat = _sharpe(clean, annual_factor)
    return {
        "n_returns": int(len(clean)),
        "sharpe": sharpe,
        "skewness": float(clean.skew()),
        "excess_kurtosis": float(clean.kurtosis()),
        "sharpe_se": sharpe_se(clean, annual_factor),
        "psr": probabilistic_sharpe_ratio(
            clean, sr_benchmark=0.0, annual_factor=annual_factor
        ),
        "dsr": probabilistic_sharpe_ratio(
            clean, sr_benchmark=sr_benchmark, annual_factor=annual_factor
        ),
    }


def build_trial_manifest(
    trial_set: TrialSet,
    window: Mapping[str, Any],
    costs: Any,
    sizer: Any,
    code_sha: str,
    dirty: bool,
    annual_factor: float,
    catalog_checked: bool,
    dsr_method: str,
    sr_benchmark: float,
) -> dict:
    """Assemble the trial-set manifest and stamp its self-hash."""
    sizer_repr: Any
    if sizer is None:
        sizer_repr = "default"
    elif isinstance(sizer, str):
        sizer_repr = sizer
    elif isinstance(sizer, Mapping):
        sizer_repr = dict(sizer)
    else:
        sizer_repr = type(sizer).__name__

    trials_sorted = sorted(trial_set.trials, key=lambda item: item.key)
    trials_payload = [
        {
            "key": item.key,
            "params": dict(item.params),
            "n_runs": item.n_runs,
            "sharpe": item.sharpe,
            "position_hash": item.position_hash,
            "legacy": item.legacy,
            "duplicate_of": item.duplicate_of,
            "flat": item.flat,
            "entry": item.entry,
            "legacy_classes": dict(item.legacy_classes),
            "legacy_reasons": dict(item.legacy_reasons),
        }
        for item in trials_sorted
    ]

    invalid_sorted = sorted(trial_set.invalid, key=lambda item: item.key)
    invalid_payload = [
        {
            "key": item.key,
            "params": dict(item.params),
            "n_runs": item.n_runs,
            "reason": item.reason,
        }
        for item in invalid_sorted
    ]

    manifest = {
        "schema": "trial_set/1",
        "asset": trial_set.asset,
        "strategy_name": trial_set.strategy_name,
        "tested_config": trial_set.tested_key,
        "tested_in_registry": trial_set.tested_in_registry,
        "window": dict(window),
        "costs": costs,
        "sizer": sizer_repr,
        "annual_factor": annual_factor,
        "catalog_checked": catalog_checked,
        "counts": {
            "raw": trial_set.n_trials_raw,
            "distinct": trial_set.n_trials_distinct,
            "unique": trial_set.n_trials_unique,
            "effective": trial_set.n_trials_effective,
            "invalid": trial_set.n_trials_invalid,
            "legacy": trial_set.n_trials_legacy,
        },
        "trial_sharpe_std": trial_set.trial_sharpe_std,
        "eigenvalues": list(trial_set.eigenvalues),
        "sr_benchmark": sr_benchmark,
        "dsr_method": dsr_method,
        "tested": _tested_statistics(trial_set.returns, annual_factor, sr_benchmark),
        "trials": trials_payload,
        "invalid": invalid_payload,
        "code_sha": code_sha,
        "dirty": dirty,
    }

    return seal_manifest(manifest)


def write_trial_set(manifest: Mapping[str, Any], directory: Any) -> tuple[Path, str]:
    """Write the manifest to directory/trial_set.json and return path and hash."""
    directory = Path(directory)
    path = directory / "trial_set.json"
    path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return path, manifest["manifest_sha256"]
