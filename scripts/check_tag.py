"""Fail unless the given git tag is "v" + the version in pyproject.toml."""

import sys
import tomllib
from pathlib import Path

project = Path(__file__).parent.parent / "pyproject.toml"
expected = "v" + tomllib.loads(project.read_text())["project"]["version"]
tag = sys.argv[1] if len(sys.argv) > 1 else ""
if tag != expected:
    sys.exit(f"tag {tag!r} does not match the version in pyproject.toml ({expected})")
