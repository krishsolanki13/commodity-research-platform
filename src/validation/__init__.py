"""Statistical validation module for the Commodity Systematic Research Platform.

Implements:
  - Walk-forward out-of-sample testing with embargo periods
  - Sharpe ratio standard errors (Mertens 2002 approximation)
  - Probabilistic Sharpe Ratio (PSR)
  - Deflated Sharpe Ratio (DSR) with a trial-set multiple-testing correction
  - A trial registry and trial-set evaluation over the tracking store

References:
    Bailey, D.H. & López de Prado, M. (2012). The Sharpe Ratio
    Efficient Frontier. Journal of Risk, 15(2), 3-44.
"""

from src.validation.inference import (
    DSRResult,
    deflated_sharpe_ratio,
    dsr_result,
    effective_trials,
    expected_max_sharpe,
    expected_max_z,
    participation_ratio,
    probabilistic_sharpe_ratio,
    sharpe_se,
)
from src.validation.trials import (
    ParamBound,
    RegistryRead,
    StrategyBounds,
    TrialConfig,
    TrialRegistry,
    config_key,
    evaluate_trials,
    write_trial_set,
)
from src.validation.walk_forward import WalkForwardValidator

__all__ = [
    "WalkForwardValidator",
    "sharpe_se",
    "probabilistic_sharpe_ratio",
    "deflated_sharpe_ratio",
    "expected_max_sharpe",
    "expected_max_z",
    "dsr_result",
    "DSRResult",
    "participation_ratio",
    "effective_trials",
    "TrialRegistry",
    "TrialConfig",
    "RegistryRead",
    "StrategyBounds",
    "ParamBound",
    "evaluate_trials",
    "config_key",
    "write_trial_set",
]
