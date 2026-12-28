"""The one place that imports MLflow and points it at a store.

Every call path takes the module or a client from here, so nothing is written
to MLflow's own default store in the working folder. Two environment variables
are set before MLflow is imported, because it reads them at that moment: usage
reporting is off, and the file store is allowed.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.core.config import Config


def _prepare_environment() -> None:
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    # MLflow 3 asks for this before it opens a file store. A set value wins.
    os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")


_prepare_environment()


def tracking(config: Config) -> Any:
    """Return the mlflow module, set to the configured store.

    Raises:
        ImportError: If mlflow is not installed.
    """
    _prepare_environment()
    import mlflow  # noqa: PLC0415

    mlflow.set_tracking_uri(config.mlflow_tracking_uri)
    return mlflow


def tracking_client(uri: str) -> Any:
    """Return an MLflow client for one store. The default store is not touched."""
    _prepare_environment()
    from mlflow.tracking import MlflowClient  # noqa: PLC0415

    return MlflowClient(tracking_uri=uri)


def active_runs_only() -> Any:
    """The view type that leaves deleted runs out of a search."""
    from mlflow.entities import ViewType  # noqa: PLC0415

    return ViewType.ACTIVE_ONLY
