"""MLflow utilities for the validation module.

Reads distinct configuration counts from MLflow experiments to support the
Deflated Sharpe Ratio's multiple-testing correction. The counting logic lives
in :mod:`src.validation.trials`; this file is a thin wrapper kept for existing
callers.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def get_trial_count(asset: str, strategy_name: str) -> int:
    """Return the number of distinct configurations for this asset and strategy.

    Kept for existing callers. The value feeds the Deflated Sharpe Ratio as the
    number of effectively independent trials. Returns 1 on any failure so that
    no multiple-testing correction is applied when the store cannot be read.
    """
    try:
        from src.core.config import Config  # noqa: PLC0415
        from src.validation.trials import TrialRegistry  # noqa: PLC0415

        registry = TrialRegistry(Config.load("config/"))
        configs = registry.read(asset, strategy_name).configs
        count = max(1, len(configs))
        logger.info(
            "MLflow distinct configurations for %s / %s: %d",
            asset,
            strategy_name,
            count,
        )
        return count
    except Exception as exc:  # noqa: BLE001
        logger.warning("MLflow trial count unavailable (%s) — using 1", exc)
        return 1
