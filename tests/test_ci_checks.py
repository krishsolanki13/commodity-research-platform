"""The two checks that CI runs beside the linters can fail."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# -- Pins ----------------------------------------------------------------------


@pytest.fixture
def pins() -> ModuleType:
    return _load("check_pins")


def test_an_installed_package_without_a_pin_fails(
    pins: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Failing input: a constraints file from which one line was removed."""
    installed = {"pandas": "2.3.3", "typing-extensions": "4.15.0", "pip": "23.1.2"}
    monkeypatch.setattr(pins, "installed_packages", lambda: installed)
    path = tmp_path / "constraints.txt"
    path.write_text("pandas==2.3.3\nTyping_Extensions==4.15.0\n", encoding="utf-8")
    assert pins.main([str(path)]) == 0
    path.write_text("Typing_Extensions==4.15.0\n", encoding="utf-8")
    assert pins.main([str(path)]) == 1
    assert "pandas==2.3.3 is installed and has no pin" in capsys.readouterr().out
    path.write_text("pandas==2.3.2\ntyping-extensions==4.15.0\n", encoding="utf-8")
    assert pins.main([str(path)]) == 1
    assert "the pin is 2.3.2" in capsys.readouterr().out


@pytest.mark.parametrize(
    "line",
    [
        "-e .",
        "pandas>=2.0",
        "tool @ file:///srv/tool",
        "https://example.org/tool.whl",
        "pandas==2.3.3\npandas==2.3.2",
    ],
)
def test_a_line_that_is_not_one_pin_is_refused(
    pins: ModuleType, tmp_path: Path, line: str
) -> None:
    path = tmp_path / "constraints.txt"
    path.write_text(f"{line}\n", encoding="utf-8")
    assert pins.main([str(path)]) == 2
    assert pins.main([str(tmp_path / "absent.txt")]) == 2


# -- Schema --------------------------------------------------------------------


def test_a_schema_that_does_not_match_the_api_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Failing input: a renamed response field. The generator is a stand-in."""
    from api.main import create_app

    check = _load("check_api_schema")
    renamed = {"bar_count": "bar_count"}

    def generate(_generator: str, document: Path, target: Path) -> None:
        text = json.dumps(json.loads(document.read_text(encoding="utf-8")), indent=1)
        for old, new in renamed.items():
            text = text.replace(f'"{old}"', f'"{new}"')
        target.write_text(text, encoding="utf-8")

    monkeypatch.setattr(check, "generate_types", generate)
    committed = tmp_path / "schema.d.ts"
    committed.write_text(json.dumps(create_app().openapi(), indent=1), encoding="utf-8")
    assert check.main(["--schema", str(committed)]) == 0
    renamed["bar_count"] = "n_bars"
    assert check.main(["--schema", str(committed)]) == 1
    printed = capsys.readouterr().out
    assert "n_bars" in printed and "is out of date" in printed


def test_a_missing_generator_is_an_error_and_not_a_pass(tmp_path: Path) -> None:
    check = _load("check_api_schema")
    assert check.main(["--generator", str(tmp_path / "absent")]) == 2


def test_an_api_that_does_not_start_is_not_reported_as_a_difference(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Failing input: an import error in the API. Exit code 1 means a difference."""
    check = _load("check_api_schema")

    def broken(_target: Path) -> None:
        raise ImportError("no module named example")

    monkeypatch.setattr(check, "write_openapi", broken)
    assert check.main([]) == 2
    assert "ImportError: no module named example" in capsys.readouterr().err
