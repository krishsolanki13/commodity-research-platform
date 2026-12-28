#!/usr/bin/env python
"""Fail if the frontend types do not match the API.

frontend/src/api/schema.d.ts is generated from the OpenAPI document of the API.
This check writes the document of the current code, generates the types with the
openapi-typescript version that frontend/package-lock.json pins, and compares the
result with the committed file. It changes no file of the repository.

Usage (after `npm ci` in frontend/):
    python scripts/check_api_schema.py [--schema FILE] [--generator COMMAND]

Update the committed file with `make types` while the API is running.
Exit codes: 0 equal, 1 different, 2 the check could not run (the API does not
import, or the generator is missing or failed).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "frontend" / "src" / "api" / "schema.d.ts"
GENERATOR = ROOT / "frontend" / "node_modules" / ".bin" / "openapi-typescript"
MAX_LINES = 80


def write_openapi(target: Path) -> None:
    """Write the OpenAPI document of the application to a file."""
    os.chdir(ROOT)  # the application reads config/ below the working folder
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from api.main import create_app

    target.write_text(json.dumps(create_app().openapi()), encoding="utf-8")


def generate_types(generator: str, document: Path, target: Path) -> None:
    """Run the generator on an OpenAPI document.

    Raises:
        RuntimeError: If the generator is missing or does not succeed.
    """
    command = shutil.which(generator)
    if command is None:
        raise RuntimeError(f"{generator} not found; run `npm ci` in frontend/ first")
    done = subprocess.run(
        [command, str(document), "-o", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 or not target.is_file():
        raise RuntimeError(f"the generator failed: {done.stderr.strip()}")


def difference(committed: str, fresh: str) -> list[str]:
    """Return a unified diff, empty if the texts are equal."""
    return list(
        difflib.unified_diff(
            committed.splitlines(),
            fresh.splitlines(),
            "committed schema.d.ts",
            "generated from the API",
            lineterm="",
        )
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Compare the API with its types")
    parser.add_argument("--schema", type=Path, default=SCHEMA)
    parser.add_argument("--generator", default=str(GENERATOR))
    args = parser.parse_args(argv)
    schema, generator = args.schema.resolve(), args.generator
    with tempfile.TemporaryDirectory() as folder:
        document = Path(folder) / "openapi.json"
        types = Path(folder) / "schema.d.ts"
        # Any failure here must not look like a difference, which is exit code 1
        try:
            write_openapi(document)
            generate_types(generator, document, types)
        except Exception as exc:
            print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        lines = difference(
            schema.read_text(encoding="utf-8"), types.read_text(encoding="utf-8")
        )
    if not lines:
        print("The committed types match the API.")
        return 0
    changed = sum(line[:1] in "+-" and line[:3] not in ("+++", "---") for line in lines)
    print("\n".join(lines[:MAX_LINES]))
    print(f"\n{schema.name} is out of date: {changed} lines differ. Run `make types`.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
