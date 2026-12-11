"""Print the dependencies from pyproject.toml, one per line (pip -r format).

    python3 tools/pyproject_deps.py [extra ...]    # e.g. dev

The image installs the dependencies only: the app is not a package, its code is
copied in as-is. Standard library only, so it runs before anything is installed.
"""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def dependencies(extras: list[str], path: Path = PYPROJECT) -> list[str]:
    project = tomllib.loads(path.read_text())["project"]
    deps = list(project["dependencies"])
    for extra in extras:
        deps += project["optional-dependencies"][extra]
    return deps


if __name__ == "__main__":
    print("\n".join(dependencies(sys.argv[1:])))
