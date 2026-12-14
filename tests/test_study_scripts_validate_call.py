"""The research study scripts must not hand a trial count to the validator."""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1] / "scripts" / "research"


def _offending_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    lines: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "validate"
            and any(keyword.arg == "n_trials" for keyword in node.keywords)
        ):
            lines.append(node.lineno)
    return lines


def test_no_study_script_passes_n_trials_to_validate() -> None:
    files = sorted(_ROOT.rglob("*.py"))
    assert files, "no study script found under scripts/research"
    found = {path.name: _offending_calls(path) for path in files}
    assert {name: lines for name, lines in found.items() if lines} == {}
