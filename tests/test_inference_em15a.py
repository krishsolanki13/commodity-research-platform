"""Behaviour tests for the statistical inference surface.

Covers the expected-maximum standardized value, the Mertens (2002) Sharpe
standard error, the probabilistic Sharpe ratio, the dispersion-based deflated
Sharpe ratio, and the participation / effective-trials helpers. Every test
seeds numpy.random.default_rng with a named seed so results are deterministic,
and imports the names it exercises inside the test body so a missing name
fails only that test.
"""

from __future__ import annotations

import ast
import importlib
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_ANNUAL_FACTOR = 252.0


# ---------------------------------------------------------------------------
# Deterministic data builders (not the names under test)
# ---------------------------------------------------------------------------


def _skewed_returns() -> pd.Series:
    """Shifted-lognormal daily return series with a positive mean (T=1500)."""
    rng = np.random.default_rng(20261211)
    raw = rng.lognormal(mean=0.0, sigma=0.5, size=1500)
    shifted = raw * 0.01 - 0.01
    return pd.Series(shifted, dtype="float64")


def _normal_returns(seed: int = 20261211, n: int = 1000) -> pd.Series:
    """Deterministic iid normal daily return series with a small positive mean."""
    rng = np.random.default_rng(seed)
    return pd.Series(rng.normal(0.0005, 0.01, size=n), dtype="float64")


def _annualised_sharpe_rows(paths: np.ndarray) -> np.ndarray:
    """Per-row annualised Sharpe for a 2-D array of return paths."""
    mean = paths.mean(axis=1)
    std = paths.std(axis=1, ddof=1)
    return mean / std * math.sqrt(_ANNUAL_FACTOR)


# ---------------------------------------------------------------------------
# expected_max_z
# ---------------------------------------------------------------------------


def test_expected_max_z_reference_values() -> None:
    """expected_max_z returns the published values for N=10, 30, 50, 100."""
    from src.validation.inference import expected_max_z

    expected = {10: 1.5746, 30: 2.0734, 50: 2.2763, 100: 2.5306}
    for n, value in expected.items():
        assert expected_max_z(n) == pytest.approx(value, abs=1e-4)


def test_expected_max_z_at_41() -> None:
    """expected_max_z(41) equals the published value 2.1993."""
    from src.validation.inference import expected_max_z

    assert expected_max_z(41) == pytest.approx(2.1993, abs=1e-4)


def test_expected_max_z_one_trial_is_zero() -> None:
    """expected_max_z is 0.0 when there is at most one trial."""
    from src.validation.inference import expected_max_z

    assert expected_max_z(1) == 0.0
    assert expected_max_z(0) == 0.0


# ---------------------------------------------------------------------------
# sharpe_se
# ---------------------------------------------------------------------------


def test_sharpe_se_matches_independent_mertens() -> None:
    """sharpe_se equals the Mertens closed form recomputed on the same series."""
    from src.validation.inference import sharpe_se

    returns = _skewed_returns()
    t = len(returns)
    sr_p = float(returns.mean()) / float(returns.std(ddof=1))
    g3 = float(returns.skew())
    g4 = float(returns.kurtosis()) + 3.0

    expected = math.sqrt(_ANNUAL_FACTOR) * math.sqrt(
        (1.0 - g3 * sr_p + (g4 - 1.0) / 4.0 * sr_p**2) / (t - 1)
    )

    assert sharpe_se(returns) == pytest.approx(expected, rel=1e-12)


def test_sharpe_se_monte_carlo() -> None:
    """Mean sharpe_se tracks the empirical spread of annualised Sharpe estimates."""
    from src.validation.inference import sharpe_se

    rng = np.random.default_rng(20261212)
    daily_mean = 1.0 / math.sqrt(_ANNUAL_FACTOR) * 0.01
    paths = rng.normal(daily_mean, 0.01, size=(2000, 1000))

    sharpes = _annualised_sharpe_rows(paths)
    se_values = np.array([sharpe_se(pd.Series(row)) for row in paths])

    empirical_std = float(sharpes.std(ddof=1))
    mean_se = float(se_values.mean())

    assert abs(empirical_std - mean_se) / mean_se < 0.07


# ---------------------------------------------------------------------------
# probabilistic_sharpe_ratio
# ---------------------------------------------------------------------------


def test_psr_matches_independent_formula() -> None:
    """PSR against an annualised benchmark matches the per-period erfc form."""
    from src.validation.inference import probabilistic_sharpe_ratio

    returns = _skewed_returns()
    t = len(returns)
    sr_p = float(returns.mean()) / float(returns.std(ddof=1))
    g3 = float(returns.skew())
    g4 = float(returns.kurtosis()) + 3.0
    se_p = math.sqrt((1.0 - g3 * sr_p + (g4 - 1.0) / 4.0 * sr_p**2) / (t - 1))

    benchmark = 1.0
    z = (sr_p - benchmark / math.sqrt(_ANNUAL_FACTOR)) / se_p
    expected = 0.5 * math.erfc(-z / math.sqrt(2.0))

    assert probabilistic_sharpe_ratio(returns, benchmark) == pytest.approx(
        expected, rel=1e-12
    )


def test_psr_at_own_sharpe_is_half() -> None:
    """PSR benchmarked at the series' own annualised Sharpe is exactly 0.5."""
    from src.validation.inference import probabilistic_sharpe_ratio

    returns = _skewed_returns()
    sr_p = float(returns.mean()) / float(returns.std(ddof=1))
    own_annualised = sr_p * math.sqrt(_ANNUAL_FACTOR)

    assert probabilistic_sharpe_ratio(returns, own_annualised) == pytest.approx(
        0.5, abs=1e-12
    )


# ---------------------------------------------------------------------------
# dsr_result
# ---------------------------------------------------------------------------


def test_dsr_benchmark_is_in_sharpe_units() -> None:
    """A supplied trial dispersion scales expected_max_z into the benchmark."""
    from src.validation.inference import dsr_result, expected_max_z

    returns = _normal_returns()
    result = dsr_result(returns, 10, trial_sharpe_std=0.5)

    assert result.sr_benchmark == pytest.approx(0.5 * expected_max_z(10), abs=1e-12)
    assert result.sr_benchmark == pytest.approx(0.7873, abs=1e-3)
    assert result.method == "trial_dispersion"


def test_dsr_null_approx_method() -> None:
    """Without a trial dispersion the benchmark uses the Sharpe standard error."""
    from src.validation.inference import dsr_result, expected_max_z, sharpe_se

    returns = _normal_returns()
    result = dsr_result(returns, 10)

    assert result.method == "null_approx"
    assert result.sr_benchmark == pytest.approx(
        sharpe_se(returns) * expected_max_z(10), rel=1e-12
    )


def test_dsr_n1_equals_psr_zero() -> None:
    """A single trial gives a zero benchmark and a DSR equal to PSR(0)."""
    from src.validation.inference import dsr_result, probabilistic_sharpe_ratio

    returns = _normal_returns()
    result = dsr_result(returns, 1)

    assert result.sr_benchmark == pytest.approx(0.0, abs=1e-12)
    assert result.dsr == pytest.approx(
        probabilistic_sharpe_ratio(returns, 0.0), abs=1e-12
    )


def test_dsr_rejects_selection_noise() -> None:
    """Best-of-many pure-noise selection is flagged insignificant in most sims."""
    from src.validation.inference import dsr_result

    rng = np.random.default_rng(20261213)
    n_sims = 300
    below = 0
    for _ in range(n_sims):
        paths = rng.normal(0.0, 0.01, size=(50, 1008))
        sharpes = _annualised_sharpe_rows(paths)
        best_idx = int(np.argmax(sharpes))
        sigma_sr = float(sharpes.std(ddof=1))
        best = pd.Series(paths[best_idx])
        result = dsr_result(best, 50, trial_sharpe_std=sigma_sr)
        if result.dsr < 0.95:
            below += 1

    assert below >= 0.9 * n_sims


def test_dsr_accepts_real_edge() -> None:
    """A genuine edge among noise trials is flagged significant in most sims."""
    from src.validation.inference import dsr_result

    rng = np.random.default_rng(20261214)
    n_sims = 300
    edge_mean = 1.5 / math.sqrt(_ANNUAL_FACTOR) * 0.01
    above = 0
    for _ in range(n_sims):
        paths = rng.normal(0.0, 0.01, size=(10, 4032))
        paths[0] = paths[0] + edge_mean
        sharpes = _annualised_sharpe_rows(paths)
        sigma_sr = float(sharpes.std(ddof=1))
        edge = pd.Series(paths[0])
        result = dsr_result(edge, 10, trial_sharpe_std=sigma_sr)
        if result.dsr > 0.95:
            above += 1

    assert above >= 0.9 * n_sims


# ---------------------------------------------------------------------------
# participation_ratio / effective_trials
# ---------------------------------------------------------------------------


def test_participation_ratio_known_cases() -> None:
    """Participation and effective-trial counts match closed-form expectations."""
    from src.validation.inference import effective_trials, participation_ratio

    assert participation_ratio([1, 1, 1, 1, 1]) == pytest.approx(5.0)
    assert participation_ratio([5, 0, 0, 0, 0]) == pytest.approx(1.0)
    assert participation_ratio([2.5, 2.5, 0, 0, 0]) == pytest.approx(2.0)
    assert effective_trials([1.2, 1.2, 1.2, 0.4]) == 4

    with pytest.raises(ValueError):
        participation_ratio([])
    with pytest.raises(ValueError):
        participation_ratio([-1.0])


# ---------------------------------------------------------------------------
# Module-level guarantees
# ---------------------------------------------------------------------------


def test_inference_module_has_no_scipy_import() -> None:
    """The inference module imports nothing from scipy."""
    source = Path("src/validation/inference.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] != "scipy"
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert module.split(".")[0] != "scipy"


def test_norm_ppf_docstring_names_acklam() -> None:
    """The inverse-normal helper documents the Acklam approximation."""
    from src.validation.inference import _norm_ppf

    doc = _norm_ppf.__doc__ or ""
    assert "Acklam" in doc
    assert "Beasley" not in doc


def test_expected_max_sharpe_alias_is_unscaled() -> None:
    """expected_max_sharpe returns the same unscaled value as expected_max_z."""
    from src.validation.inference import expected_max_sharpe, expected_max_z

    assert expected_max_sharpe(41) == expected_max_z(41)


def test_deflated_sharpe_ratio_matches_dsr_result() -> None:
    """The convenience deflated_sharpe_ratio returns the dsr_result DSR value."""
    from src.validation.inference import deflated_sharpe_ratio, dsr_result

    returns = _normal_returns()
    assert deflated_sharpe_ratio(returns, n_trials=50) == pytest.approx(
        dsr_result(returns, 50).dsr
    )


def test_research_scripts_keep_importable_names() -> None:
    """Every src.validation import in the research scripts still resolves."""
    script_dir = Path("scripts/research")
    scripts = sorted(script_dir.glob("*.py"))
    assert scripts, "expected research scripts to scan"

    for script in scripts:
        tree = ast.parse(script.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            module = node.module or ""
            if not module.startswith("src.validation"):
                continue
            imported = importlib.import_module(module)
            for alias in node.names:
                assert hasattr(
                    imported, alias.name
                ), f"{script.name}: {module} has no attribute {alias.name}"
