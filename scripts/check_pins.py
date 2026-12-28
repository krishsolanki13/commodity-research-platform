#!/usr/bin/env python
"""Fail if an installed package is not pinned in the constraints file.

pip installs with -c constraints.txt, but it does not complain about a package
that the file leaves out: it takes the newest version, and two installs can then
differ. This check compares what is installed with the file.

The installer's own tools and the project itself have no pin and are skipped.

Usage:
    python scripts/check_pins.py [constraints.txt]

Exit codes: 0 every package is pinned, 1 a pin is missing or differs, 2 the file
is absent or holds a line that is not a pin.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path

UNPINNED = frozenset({"commodity-research", "pip", "setuptools", "wheel"})
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.!+_-]+)$")


def normalise(name: str) -> str:
    """Return a package name in its canonical form."""
    return re.sub(r"[-_.]+", "-", name).lower()


def read_pins(text: str) -> dict[str, str]:
    """Return the pinned version of each package.

    Raises:
        ValueError: For a line that is not name==version, such as a path, a URL
            or an editable install, or for a package that is listed twice.
    """
    pins: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#")[0].strip()
        if not line:
            continue
        match = _PIN.match(line)
        if match is None:
            raise ValueError(f"line {number} is not name==version: {line}")
        name = normalise(match.group(1))
        if name in pins:
            raise ValueError(f"line {number}: {name} is pinned twice")
        pins[name] = match.group(2)
    return pins


def problems(installed: Mapping[str, str], pins: Mapping[str, str]) -> list[str]:
    """Name every installed package without a pin or at another version."""
    found = []
    for name, version in sorted(installed.items()):
        if name in UNPINNED:
            continue
        if name not in pins:
            found.append(f"{name}=={version} is installed and has no pin")
        elif pins[name] != version:
            found.append(f"{name}=={version} is installed, the pin is {pins[name]}")
    return found


def installed_packages() -> dict[str, str]:
    """Return the version of every installed distribution."""
    return {
        normalise(item.metadata["Name"]): item.version
        for item in metadata.distributions()
    }


def main(argv: list[str]) -> int:
    path = Path(argv[0] if argv else "constraints.txt")
    try:
        pins = read_pins(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"ERROR: {path}: {exc}", file=sys.stderr)
        return 2
    installed = installed_packages()
    found = problems(installed, pins)
    for line in found:
        print(line)
    print(
        f"{len(installed)} packages installed, {len(pins)} pins, {len(found)} problems"
    )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
