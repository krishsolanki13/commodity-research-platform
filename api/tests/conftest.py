from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient


# --- EM15 test isolation (EM15-0): see tests/isolation_support.py ---
def _load_isolation_support() -> ModuleType:
    name = "_em15_isolation_support"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[2] / "tests" / "isolation_support.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_isolation = _load_isolation_support()
_isolation.install()


def pytest_configure(config: pytest.Config) -> None:
    _isolation.register_guard(config)


from api.main import create_app  # noqa: E402


@pytest.fixture
def client() -> TestClient:
    """Fresh TestClient per test. Uses create_app() factory for isolation."""
    return TestClient(create_app())
