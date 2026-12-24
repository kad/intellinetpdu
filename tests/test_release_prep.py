"""`make release-prep`, run in a scratch repository with a stand-in for uv."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

MAKEFILE = Path(__file__).parent.parent / "Makefile"

pytestmark = pytest.mark.skipif(
    not (shutil.which("make") and shutil.which("git")), reason="needs make and git"
)

# Logs every call; `run pytest` fails when FAIL_TESTS is set.
FAKE_UV = """#!/bin/sh
echo "$*" >> "$UV_LOG"
case "$*" in
  "run pytest") test -z "$FAIL_TESTS" ;;
  "version --short") echo 0.2.0 ;;
esac
"""


@pytest.fixture
def prepare(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copy(MAKEFILE, repo / "Makefile")
    (repo / "pyproject.toml").write_text('version = "0.1.0"\n')
    git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "start"]):
        subprocess.run([*git, *command], check=True)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "uv").write_text(FAKE_UV)
    (tools / "uv").chmod(0o755)
    log = tmp_path / "uv.log"

    def run(*arguments, **environment):
        # Under `make release-prep BUMP=...` the outer make exports BUMP and its flags.
        env = {
            k: v
            for k, v in os.environ.items()
            if k != "BUMP" and not k.startswith(("MAKE", "MFLAGS"))
        }
        env |= {"PATH": f"{tools}{os.pathsep}{env['PATH']}", "UV_LOG": str(log)} | environment
        result = subprocess.run(
            ["make", "release-prep", *arguments], cwd=repo, env=env, capture_output=True, text=True
        )
        calls = log.read_text().splitlines() if log.exists() else []
        return result, calls

    run.repo = repo
    return run


def bumps(calls):
    return [call for call in calls if call.startswith("version --bump")]


def test_checks_then_bumps_and_prints_the_next_steps(prepare):
    result, calls = prepare("BUMP=minor")
    assert result.returncode == 0, result.stderr
    assert calls.index("run pytest") < calls.index("version --bump minor")
    assert "git tag v0.2.0" in result.stdout
    assert "git push origin v0.2.0" in result.stdout


@pytest.mark.parametrize("arguments", [[], ["BUMP=huge"], ["BUMP=minor major"]])
def test_needs_a_known_bump(prepare, arguments):
    result, calls = prepare(*arguments)
    assert result.returncode != 0
    assert "BUMP=" in result.stdout + result.stderr
    assert calls == []


def test_refuses_uncommitted_changes(prepare):
    (prepare.repo / "pyproject.toml").write_text('version = "0.1.0"\n# edited\n')
    result, calls = prepare("BUMP=patch")
    assert result.returncode != 0
    assert calls == []


def test_untracked_files_do_not_block(prepare):
    (prepare.repo / "notes.txt").write_text("x")
    result, calls = prepare("BUMP=patch")
    assert result.returncode == 0, result.stderr
    assert bumps(calls) == ["version --bump patch"]


def test_a_failing_check_leaves_the_version_alone(prepare):
    result, calls = prepare("BUMP=patch", FAIL_TESTS="1")
    assert result.returncode != 0
    assert bumps(calls) == []
