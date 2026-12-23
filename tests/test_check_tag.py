"""The release tag must match the package version."""

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def check(*arguments):
    command = [sys.executable, str(ROOT / "scripts" / "check_tag.py"), *arguments]
    return subprocess.run(command, capture_output=True, text=True).returncode


def test_matching_tag():
    assert check(f"v{VERSION}") == 0


@pytest.mark.parametrize("arguments", [("v9.9.9",), (VERSION,), ("",), ()])
def test_other_tags_are_refused(arguments):
    assert check(*arguments) == 1
