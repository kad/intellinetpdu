"""The files a release publishes are named after the version and are usable as they are."""

import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
PYZ = f"intellinetpdu-{VERSION}.pyz"
BUNDLE = f"intellinetpdu-{VERSION}-linux-systemd"

pytestmark = pytest.mark.skipif(
    not (shutil.which("make") and shutil.which("uv")), reason="make and uv are needed"
)


@pytest.fixture(scope="module")
def dist(tmp_path_factory):
    out = tmp_path_factory.mktemp("release")
    command = ["make", "systemd-tarball", f"DIST={out / 'dist'}", f"BUILD={out / 'build'}"]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]
    return out / "dist"


@pytest.fixture(scope="module")
def unpacked(dist, tmp_path_factory):
    out = tmp_path_factory.mktemp("unpacked")
    with tarfile.open(dist / f"{BUNDLE}.tar.gz") as archive:
        assert {(m.uid, m.gid) for m in archive.getmembers()} == {(0, 0)}
        archive.extractall(out, filter="data")
    return out / BUNDLE


def test_zipapp_is_versioned_and_runs(dist):
    result = subprocess.run(
        [sys.executable, dist / PYZ, "export", "--help"], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_tarball_holds_what_a_host_needs(unpacked):
    assert sorted(path.name for path in unpacked.iterdir()) == sorted(
        [
            "INSTALL.md",
            "LICENSE",
            "export.env.example",
            "intellinetpdu-exporter.service",
            "intellinetpdu-push.service",
            "intellinetpdu-push.timer",
            "config.toml.example",
            PYZ,
        ]
    )
    assert (unpacked / PYZ).stat().st_mode & 0o111


def test_install_commands_match_the_tarball(unpacked):
    text = (unpacked / "INSTALL.md").read_text()
    commands = [line for line in text.splitlines() if re.match(r"sudo (install|cp) ", line)]
    sources = [
        word
        for line in commands
        for word in line.split()[2:-1]
        if not word.startswith(("-", "/")) and not word.isdigit()
    ]
    assert sources
    assert [source for source in sources if not list(unpacked.glob(source))] == []
