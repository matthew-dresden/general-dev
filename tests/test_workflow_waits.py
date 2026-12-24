"""Every wait in a workflow is readiness detection, never a fixed pause.

The project standard is that nothing waits on a clock: a step that has to wait for
something blocks on a signal that the thing is ready, bounded by a deadline that
configuration can change, and fails with a clear message when the deadline passes.
Three kinds of test hold the workflows to that.

- A contract test fails on any `sleep` command in any `run` step of any workflow,
  listed from the directory, so a workflow added later is covered with no second
  edit.
- The two steps that used to pause between probes are run for real, as Actions runs
  `shell: bash`, against stub tools on `PATH`: `integration.yml` waits for the sshd
  fixture to report that it listens, and `azure-e2e.yml` waits for each resource
  provider's registration to finish. Neither reaches a container engine, a cloud or a
  network, so what they do on success, on a missing signal, on a deadline and on a
  failing tool is checked on every run of the suite, including for the Azure workflow,
  which runs only on manual dispatch against a real subscription. Where the `az` CLI is
  installed, the Azure step's commands are also handed to it, logged out, to show that
  its arguments parse; what a subscription answers stays for the live run.
- Each step's deadline is read from a repository variable, with a default.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from workflow_steps import (
    link_real_tool,
    run_script,
    run_steps,
    step_named,
    workflow_names,
    write_stub,
)

# ---------------------------------------------------------------------------
# No workflow pauses on a clock
# ---------------------------------------------------------------------------

_SLEEP_COMMAND = re.compile(r"(^|[;&|(`]|\$\(|\s)sleep(\s|$)")


def _commands(script: str) -> list[str]:
    """The script's lines with whole-line comments dropped."""
    return [line for line in script.splitlines() if not line.lstrip().startswith("#")]


@pytest.mark.parametrize("name", workflow_names())
def test_no_run_step_calls_sleep(name: str) -> None:
    offending = [
        f"{job}: {step.get('name', step['run'])!r}: {line.strip()!r}"
        for job, step in run_steps(name)
        for line in _commands(step["run"])
        if _SLEEP_COMMAND.search(line)
    ]
    assert not offending, (
        f"{name} pauses on a clock instead of detecting readiness: {offending}"
    )


@pytest.mark.parametrize(
    "line",
    [
        "sleep 1",
        "  sleep 15",
        "do sleep 1; done",
        "cmd && sleep 2",
        "x=$(sleep 3)",
    ],
)
def test_the_sleep_pattern_matches_each_way_a_script_can_call_it(line: str) -> None:
    assert _SLEEP_COMMAND.search(line)


@pytest.mark.parametrize(
    "line",
    [
        "echo asleep",
        "sleeping_beauty",
        "make sleep-target",
        "# sleep 1 is not run",
    ],
)
def test_the_sleep_pattern_ignores_words_that_merely_contain_it(line: str) -> None:
    assert not _SLEEP_COMMAND.search("\n".join(_commands(line)))


# ---------------------------------------------------------------------------
# integration.yml: wait for the sshd fixture to listen
# ---------------------------------------------------------------------------

_INTEGRATION = "integration.yml"
_SSH_STEP = "Wait for the ssh port and trust the host key"
_LISTENING = "Server listening on 0.0.0.0 port 22."
_HOST_KEY = (
    "[127.0.0.1]:2222 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleHostKeyForTheTest"
)

_DOCKER_STUB = """\
echo "docker $*" >> "$STUB_LOG"
case "$1 $2" in
  "logs --follow")
    if [ -n "${STUB_BLOCK:-}" ]; then exec tail -f /dev/null; fi
    cat "$STUB_STREAM"
    ;;
  "ps -a") echo "STATE-OF-THE-CONTAINERS" ;;
  "logs ssh-engine-ci") echo "LOGS-OF-THE-CONTAINER" ;;
esac
"""

_KEYSCAN_STUB = """\
echo "ssh-keyscan $*" >> "$STUB_LOG"
cat "$STUB_KEYS"
exit "${STUB_KEYSCAN_EXIT:-0}"
"""


class _SshFixture:
    """A temp HOME, stub `docker` and `ssh-keyscan`, and the files their answers come
    from."""

    def __init__(self, root: Path, *, stream: str, keys: str) -> None:
        self.home = root / "home"
        (self.home / ".ssh").mkdir(parents=True)
        self.stubs = root / "stubs"
        self.log = root / "calls.log"
        self.log.write_text("", encoding="utf-8")
        (root / "stream").write_text(stream, encoding="utf-8")
        (root / "keys").write_text(keys, encoding="utf-8")
        write_stub(self.stubs, "docker", _DOCKER_STUB)
        write_stub(self.stubs, "ssh-keyscan", _KEYSCAN_STUB)
        if not link_real_tool(self.stubs, "timeout") and not _link_gnu_timeout(
            self.stubs
        ):
            pytest.skip("GNU timeout is not installed, and the step under test runs it")
        self.env = {
            "STUB_LOG": str(self.log),
            "STUB_STREAM": str(root / "stream"),
            "STUB_KEYS": str(root / "keys"),
            "SSH_READY_TIMEOUT_SECONDS": "60",
        }

    @property
    def known_hosts(self) -> Path:
        return self.home / ".ssh" / "known_hosts"

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        step = step_named(_INTEGRATION, _SSH_STEP)
        return run_script(
            step, stubs=self.stubs, home=self.home, env={**self.env, **env}
        )


def _link_gnu_timeout(stubs: Path) -> bool:
    """On a machine that installs GNU coreutils with a `g` prefix, link it as
    `timeout`."""
    found = shutil.which("gtimeout")
    if found is None:
        return False
    (stubs / "timeout").symlink_to(found)
    return True


@pytest.fixture
def ssh(tmp_path: Path) -> _SshFixture:
    return _SshFixture(
        tmp_path,
        stream=f"starting\n{_LISTENING}\nServer listening on :: port 22.\n",
        keys=_HOST_KEY + "\n",
    )


def test_the_ssh_step_trusts_the_host_key_once_sshd_reports_listening(
    ssh: _SshFixture,
) -> None:
    done = ssh.run()
    assert done.returncode == 0, done.stderr
    assert done.stdout == "ssh port ready\n"
    assert ssh.known_hosts.read_text(encoding="utf-8") == _HOST_KEY + "\n"
    assert ssh.calls() == [
        "docker logs --follow ssh-engine-ci",
        "ssh-keyscan -T 60 -p 2222 127.0.0.1",
    ]


def test_the_ssh_step_adds_to_the_known_hosts_it_finds(ssh: _SshFixture) -> None:
    ssh.known_hosts.write_text("existing host key\n", encoding="utf-8")
    assert ssh.run().returncode == 0
    assert (
        ssh.known_hosts.read_text(encoding="utf-8")
        == f"existing host key\n{_HOST_KEY}\n"
    )


def test_the_ssh_step_fails_with_the_fixtures_state_when_the_log_ends_without_listening(
    tmp_path: Path,
) -> None:
    ssh = _SshFixture(tmp_path, stream="entrypoint failed\n", keys=_HOST_KEY + "\n")
    done = ssh.run()
    assert done.returncode == 1
    assert done.stderr == (
        "the sshd container did not report listening within 60s, or its log ended "
        "first\n"
    )
    assert "STATE-OF-THE-CONTAINERS" in done.stdout
    assert "LOGS-OF-THE-CONTAINER" in done.stdout
    assert not ssh.known_hosts.exists()
    assert not any(call.startswith("ssh-keyscan") for call in ssh.calls())


def test_the_ssh_step_gives_up_at_its_deadline_when_the_log_never_answers(
    ssh: _SshFixture,
) -> None:
    started = time.monotonic()
    done = ssh.run(STUB_BLOCK="1", SSH_READY_TIMEOUT_SECONDS="1")
    assert done.returncode == 1
    assert "did not report listening within 1s" in done.stderr
    assert time.monotonic() - started < 20, "the deadline did not end the wait"
    assert not ssh.known_hosts.exists()


def test_the_ssh_step_does_not_report_ready_when_it_cannot_record_the_host_key(
    ssh: _SshFixture,
) -> None:
    (ssh.home / ".ssh").rmdir()
    done = ssh.run()
    assert done.returncode != 0
    assert "ssh port ready" not in done.stdout


@pytest.mark.parametrize(
    ("keys", "keyscan_exit"),
    [("", "0"), (_HOST_KEY + "\n", "1")],
    ids=["no-host-key", "keyscan-fails"],
)
def test_the_ssh_step_fails_with_the_fixtures_state_when_the_port_gives_no_host_key(
    tmp_path: Path, keys: str, keyscan_exit: str
) -> None:
    ssh = _SshFixture(tmp_path, stream=f"{_LISTENING}\n", keys=keys)
    done = ssh.run(STUB_KEYSCAN_EXIT=keyscan_exit)
    assert done.returncode == 1
    assert done.stderr == (
        "the sshd container reported listening but its port 2222 gave no host key\n"
    )
    assert "STATE-OF-THE-CONTAINERS" in done.stdout
    assert not ssh.known_hosts.exists()


def test_the_ssh_step_reads_its_deadline_from_a_repository_variable() -> None:
    step = step_named(_INTEGRATION, _SSH_STEP)
    assert step["env"] == {
        "SSH_READY_TIMEOUT_SECONDS": "${{ vars.SSH_READY_TIMEOUT_SECONDS || '60' }}"
    }


# ---------------------------------------------------------------------------
# azure-e2e.yml: wait for each resource provider to register
# ---------------------------------------------------------------------------

_AZURE = "azure-e2e.yml"
_AZURE_STEP = "Register the resource providers a fresh subscription needs"

_AZ_STUB = """\
echo "az $*" >> "$STUB_LOG"
namespace=""
previous=""
for argument in "$@"; do
  if [ "$previous" = "--namespace" ]; then namespace="$argument"; fi
  previous="$argument"
done
key="STUB_STATE_${namespace//./_}"
case "$1 $2" in
  "provider register")
    case " $* " in
      *" --wait "*) if [ -n "${STUB_WAIT_FAILS:-}" ]; then exit 1; fi ;;
    esac
    ;;
  "provider show") echo "${!key:-Registered}" ;;
esac
"""


class _AzureFixture:
    def __init__(self, root: Path) -> None:
        self.home = root / "home"
        self.home.mkdir()
        self.stubs = root / "stubs"
        self.log = root / "calls.log"
        self.log.write_text("", encoding="utf-8")
        write_stub(self.stubs, "az", _AZ_STUB)

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        step = step_named(_AZURE, _AZURE_STEP)
        return run_script(
            step,
            stubs=self.stubs,
            home=self.home,
            env={"STUB_LOG": str(self.log), **env},
        )


@pytest.fixture
def azure(tmp_path: Path) -> _AzureFixture:
    return _AzureFixture(tmp_path)


def _namespace(call: str) -> str:
    return call.split("--namespace ")[1].split()[0]


def test_the_azure_step_registers_waits_for_and_reads_back_every_provider(
    azure: _AzureFixture,
) -> None:
    done = azure.run()
    assert done.returncode == 0, done.stderr
    calls = azure.calls()
    count = len(calls) // 3
    assert count > 0 and len(calls) == 3 * count
    asked, waited, read = calls[:count], calls[count : 2 * count], calls[2 * count :]
    assert all(
        call.endswith("--output none") and "--wait" not in call for call in asked
    )
    assert all(call.endswith("--wait --output none") for call in waited)
    assert all(
        call.startswith("az provider show ")
        and call.endswith("--query registrationState --output tsv")
        for call in read
    )
    providers = [_namespace(call) for call in asked]
    assert len(set(providers)) == count
    assert [_namespace(call) for call in waited] == providers
    assert [_namespace(call) for call in read] == providers
    assert done.stdout.splitlines() == [
        f"{provider}: Registered" for provider in providers
    ]


def test_the_azure_step_fails_naming_each_provider_that_is_not_registered(
    azure: _AzureFixture,
) -> None:
    done = azure.run(
        STUB_STATE_Microsoft_Compute="Registering",
        STUB_STATE_Microsoft_Relay="NotRegistered",
    )
    assert done.returncode == 1
    assert "Microsoft.Compute: Registering" in done.stdout
    assert "Microsoft.Relay: NotRegistered" in done.stdout
    assert done.stderr == "2 resource provider(s) are not Registered\n"


def test_the_azure_step_stops_at_once_when_a_wait_fails(azure: _AzureFixture) -> None:
    done = azure.run(STUB_WAIT_FAILS="1")
    assert done.returncode != 0
    assert not any(call.startswith("az provider show") for call in azure.calls())


# The stubs above prove what the step does with the answers `az` gives. They cannot show
# that the arguments are ones `az` accepts, which only the real CLI knows, and the live
# workflow runs against a subscription on manual dispatch only. So each distinct `az`
# command the step issues is also handed to the installed CLI, logged out and in an
# empty config, and the check is that the CLI gets as far as wanting a login: an
# argument error ends `az` with status 2, a missing login with status 1. The step
# otherwise runs against the stub, so it completes.
_AZ_TIMEOUT_ENV_VAR = "AZURE_STEP_TEST_TIMEOUT_SECONDS"
_AZ_DEFAULT_TIMEOUT_SECONDS = 120.0
_AZ_ARGUMENT_ERROR_STATUS = 2

_AZ_PARSE_SHIM = (
    """\
echo "az $*" >> "$STUB_LOG"
shape="$(printf '%s ' "$@" | sed -E 's/--namespace [^ ]+/--namespace NS/' """
    # The two literals are one text: the second starts in the middle of the line above.
    """| cksum | cut -d' ' -f1)"
if [ ! -e "$STUB_SHAPES/$shape" ]; then
  status=0
  "$REAL_AZ" "$@" > "$STUB_LOG.real" 2>&1 || status=$?
  if [ "$status" -eq 2 ]; then
    echo "the installed az rejected its arguments: $*" >&2
    cat "$STUB_LOG.real" >&2
    exit 2
  fi
  : > "$STUB_SHAPES/$shape"
fi
if [ "$1 $2" = "provider show" ]; then echo Registered; fi
"""
)


def _real_az() -> str:
    found = shutil.which("az")
    if found is None:
        pytest.skip(
            "the az CLI is not installed, and this check hands it the step's commands"
        )
    return found


def _az_timeout() -> float:
    return read_positive_seconds(_AZ_TIMEOUT_ENV_VAR, _AZ_DEFAULT_TIMEOUT_SECONDS)


def test_the_installed_az_rejects_an_unknown_flag_with_the_status_the_check_relies_on(
    tmp_path: Path,
) -> None:
    done = subprocess.run(
        [
            _real_az(),
            "provider",
            "register",
            "--namespace",
            "Microsoft.Storage",
            "--no-such-flag",
        ],
        env={**os.environ, "AZURE_CONFIG_DIR": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=_az_timeout(),
        check=False,
    )
    assert done.returncode == _AZ_ARGUMENT_ERROR_STATUS, done.stderr


def test_every_az_command_the_azure_step_issues_parses_under_the_installed_cli(
    tmp_path: Path,
) -> None:
    real_az = _real_az()
    shapes = tmp_path / "shapes"
    shapes.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    stubs = tmp_path / "stubs"
    write_stub(stubs, "az", _AZ_PARSE_SHIM)
    home = tmp_path / "home"
    home.mkdir()
    done = run_script(
        step_named(_AZURE, _AZURE_STEP),
        stubs=stubs,
        home=home,
        env={
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "AZURE_CONFIG_DIR": str(tmp_path / "azure"),
            "REAL_AZ": real_az,
            "STUB_LOG": str(log),
            "STUB_SHAPES": str(shapes),
        },
        deadline_seconds=_az_timeout(),
    )
    assert done.returncode == 0, done.stderr
    # register, register --wait, and the read-back: three shapes of command, each parsed
    # once.
    assert len(list(shapes.iterdir())) == 3, log.read_text(encoding="utf-8")


def test_the_azure_step_is_bounded_by_a_deadline_a_repository_variable_can_change() -> (
    None
):
    step = step_named(_AZURE, _AZURE_STEP)
    assert step["timeout-minutes"] == (
        "${{ fromJSON(vars.AZURE_PROVIDER_REGISTRATION_TIMEOUT_MINUTES || '15') }}"
    )
