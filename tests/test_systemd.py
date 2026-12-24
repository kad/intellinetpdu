"""The shipped systemd units are valid and stay locked down."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
UNITS = ROOT / "contrib" / "systemd"
SERVICES = ["intellinetpdu-exporter.service", "intellinetpdu-push.service"]
HARDENING = [
    "DynamicUser=yes",
    "CapabilityBoundingSet=",
    "AmbientCapabilities=",
    "NoNewPrivileges=yes",
    "ProtectSystem=strict",
    "ProtectHome=yes",
    "PrivateTmp=yes",
    "PrivateDevices=yes",
    "PrivateUsers=yes",
    "ProtectKernelTunables=yes",
    "ProtectKernelModules=yes",
    "ProtectKernelLogs=yes",
    "ProtectControlGroups=yes",
    "ProtectClock=yes",
    "ProtectHostname=yes",
    "ProtectProc=invisible",
    "ProcSubset=pid",
    "RestrictNamespaces=yes",
    "RestrictRealtime=yes",
    "RestrictSUIDSGID=yes",
    "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX",
    "LockPersonality=yes",
    "MemoryDenyWriteExecute=yes",
    "SystemCallArchitectures=native",
    "SystemCallFilter=@system-service",
    "SystemCallFilter=~@privileged @resources",
    "RemoveIPC=yes",
    "UMask=0077",
    "MemoryMax=128M",
    "TasksMax=64",
    "SocketBindDeny=any",
]
needs_systemd = pytest.mark.skipif(
    not shutil.which("systemd-analyze"), reason="systemd-analyze is not installed"
)


@pytest.mark.parametrize("service", SERVICES)
def test_every_hardening_directive_is_set(service):
    lines = (UNITS / service).read_text().splitlines()
    assert [directive for directive in HARDENING if directive not in lines] == []


def test_only_the_exporter_may_bind_its_port():
    exporter, push = [(UNITS / service).read_text() for service in SERVICES]
    assert "\nSocketBindAllow=tcp:16368\n" in exporter
    assert "\nSocketBindAllow=" not in push


@pytest.fixture
def runnable_units(tmp_path):
    """Copies whose ExecStart program exists on this machine."""
    for unit in UNITS.glob("intellinetpdu-*"):
        text = unit.read_text().replace("/usr/local/bin/intellinetpdu", "/usr/bin/true")
        (tmp_path / unit.name).write_text(text)
    return tmp_path


@needs_systemd
def test_units_verify(runnable_units):
    units = sorted(str(path) for path in runnable_units.iterdir())
    result = subprocess.run(["systemd-analyze", "verify", *units], capture_output=True, text=True)
    ours = [line for line in result.stderr.splitlines() if "intellinetpdu" in line]
    assert (result.returncode, ours) == (0, [])


@needs_systemd
@pytest.mark.parametrize("service", SERVICES)
def test_exposure_stays_low(runnable_units, service):
    command = ["systemd-analyze", "security", "--offline=true", "--threshold=20"]
    result = subprocess.run(
        [*command, str(runnable_units / service)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout[-2000:]


def test_env_example_is_not_ignored_by_git():
    path = "contrib/systemd/export.env.example"
    assert (ROOT / path).exists()
    assert subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT).returncode == 1


def test_examples_use_no_private_addresses():
    for path in UNITS.glob("*.example"):
        assert not re.search(r"\b(10|192\.168)\.\d+\.\d+", path.read_text()), path


@pytest.mark.parametrize("service", SERVICES)
def test_units_read_the_config_through_a_credential(service):
    text = (UNITS / service).read_text()
    lines = text.splitlines()
    assert "LoadCredential=config.toml:/etc/intellinetpdu/config.toml" in lines
    (start,) = [line for line in lines if line.startswith("ExecStart=")]
    assert "--config %d/config.toml" in start
    assert "pdus.toml" not in text
    assert "EnvironmentFile=-/etc/intellinetpdu/export.env" in lines


def test_config_example_loads_with_its_credentials(tmp_path):
    from intellinetpdu import userconfig

    (tmp_path / "rack2-password").write_text("x")
    config = tmp_path / "config.toml"
    config.write_text((UNITS / "config.toml.example").read_text())
    config.chmod(0o600)
    loaded = userconfig.load(str(config), None)
    assert [target.name for target in loaded.targets] == ["rack1", "rack2"]
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in loaded.settings
    assert loaded.warning is None
