"""Tests for devcontainer_config.cli: the `lint-secrets --range` and

`hooks-pre-push` entry points (E2-F1-S2-T1, E2-F2-S1-T1).

`tests/test_lint_secrets_cli.py` already covers the `lint-secrets` command's staged-mode
behavior in full (E2-F1-S1-T2). This file covers what E2-F1-S2-T1 added to the CLI (the
`--range <a>..<b>` flag, its mutual exclusivity with `--staged`, and its help text --
spec Section 4.1.2, AC-DOC-002) and what E2-F2-S1-T1 adds on top: the `hooks-pre-push`
subcommand that wraps `gd_kit.githooks`. The install and the drift check are the kit's
own commands, which `make hooks-install` and `make hooks-check` run, so
`tests/test_githooks_cli.py` and `tests/test_hooks_check_target.py` cover them and this
module carries neither.

The `devcontainer_config` import is deferred into function bodies (via
`import_cli` / `import_secrets`), for the same reason documented in
`tests/test_lint_secrets_cli.py`: the TDD RED gate stashes this unit's
production-source files and re-runs a single named test node, and a
module-level `from devcontainer_config.cli import ...` would fail
COLLECTION for the whole file instead of failing the one test for the real
reason.

Every fixture repository here is a real, disposable git repository created
under `tmp_path` by shelling out to the actual `git` binary. No
credential-shaped literal is ever stored pre-assembled: a positive sample is
built at run time from `gd_kit.secrets_scan.SAMPLE_PREFIXES` plus a
`uuid.uuid4()` suffix, the same discipline every other test file in this
suite documents.

Every one of those primitives lives in `tests/gitfixtures.py` (shared with
`tests/test_secrets_range.py` and `tests/test_lint_secrets_cli.py`) rather
than being redefined here; see that module's docstring for why. `run_cli`
does not feed anything to stdin, so `_run_cli_with_stdin` below is a local,
minimal variant used only by the `hooks-pre-push` tests, which need to feed
git's own pre-push stdin contract; it stays local rather than joining
`gitfixtures.py` because that file is outside this task's Changes Manifest.
"""

from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from gitfixtures import (
    commit_text,
    credential_line,
    generated_root,
    import_cli,
    init_repo,
    rev_parse,
    run_cli,
)
from markdown_blocks import collapse

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "CONFIG_CLI_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

if TYPE_CHECKING:
    pass


def _run_cli_with_stdin(
    monkeypatch: pytest.MonkeyPatch, root: Path, args: list[str], stdin_text: str
) -> int:
    """Like `gitfixtures.run_cli`, but also feeds `stdin_text` to `cli.main` via
    stdin."""
    cli = import_cli()
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
    with pytest.raises(SystemExit) as exc_info:
        cli.main(args)
    code = exc_info.value.code
    if not isinstance(code, int):
        raise AssertionError(f"cli.main exited with a non-integer code: {code!r}")
    return code


def test_range_flag_reports_finding_attributed_to_commit_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-FUNC-001 / AC-FUNC-006: `--range` scans the named range and exits 1 on a
    finding."""
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    base_commit = rev_parse(root, "HEAD")
    line = credential_line()
    commit_text(root, "src/config.py", line, "add credential")
    credential_commit = rev_parse(root, "HEAD")

    exit_code = run_cli(
        monkeypatch, root, ["lint-secrets", "--range", f"{base_commit}..HEAD"]
    )

    out = capsys.readouterr().out
    assert exit_code == 1
    assert credential_commit in out
    assert "src/config.py:1" in out
    assert "AWS access key identifier" in out
    assert "The value is in history, so removing it now is not enough." in out


def test_range_with_no_commits_exits_zero_and_reports_zero_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-TEST-006 / AC-FUNC-006: an empty range exits 0 and says zero commits were
    scanned."""
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    head = rev_parse(root, "HEAD")

    exit_code = run_cli(
        monkeypatch, root, ["lint-secrets", "--range", f"{head}..{head}"]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "commits scanned: 0" in out


def test_range_and_staged_flags_are_mutually_exclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-FUNC-007: `--range` combined with `--staged` fails naming the conflict."""
    root = generated_root(tmp_path)
    init_repo(root)

    exit_code = run_cli(
        monkeypatch, root, ["lint-secrets", "--staged", "--range", "main..HEAD"]
    )

    err = capsys.readouterr().err
    assert exit_code != 0
    assert "--range" in err
    assert "--staged" in err


def test_range_help_states_every_commit_scanned_and_why_tip_insufficient(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-DOC-002: the `--range` help text states every commit is scanned, and why."""
    cli = import_cli()

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["lint-secrets", "--help"])

    out = capsys.readouterr().out
    normalized = collapse(out.lower())
    assert exc_info.value.code == 0
    assert "every commit" in normalized
    # A bare "tip" substring would still pass if the causal clause explaining
    # why the tip alone is insufficient were deleted; assert the fuller
    # phrase from _LINT_SECRETS_RANGE_HELP so that clause cannot be dropped
    # without this test noticing. argparse wraps its help text, so the
    # comparison text is whitespace-normalized first.
    assert "removed later, which still reaches the remote in history" in normalized


def test_hooks_pre_push_reports_finding_attributed_to_commit_and_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-FUNC-004 / AC-FUNC-005: `hooks-pre-push` scans a derived range and exits 1."""
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    base_commit = rev_parse(root, "HEAD")
    line = credential_line()
    commit_text(root, "src/config.py", line, "add credential")
    tip_commit = rev_parse(root, "HEAD")
    stdin_text = f"refs/heads/feature {tip_commit} refs/heads/feature {base_commit}\n"

    exit_code = _run_cli_with_stdin(monkeypatch, root, ["hooks-pre-push"], stdin_text)

    out = capsys.readouterr().out
    assert exit_code == 1
    assert tip_commit in out
    assert "src/config.py:1" in out


def test_hooks_pre_push_exits_zero_when_pushed_range_is_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-FUNC-005: `hooks-pre-push` exits 0 when the derived range has no findings."""
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "README.md", "base\n", "base commit")
    head = rev_parse(root, "HEAD")
    stdin_text = f"refs/heads/main {head} refs/heads/main {head}\n"

    exit_code = _run_cli_with_stdin(monkeypatch, root, ["hooks-pre-push"], stdin_text)

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "commits scanned: 0" in out


def test_hooks_pre_push_scans_a_new_branch_the_remote_has_never_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC-FUNC-005: an all-zero remote id scans every commit reachable from the local
    tip."""
    root = generated_root(tmp_path)
    init_repo(root)
    line = credential_line()
    commit_text(root, "src/config.py", line, "root commit with credential")
    tip_commit = rev_parse(root, "HEAD")
    zero_sha = "0" * 40
    stdin_text = (
        f"refs/heads/new-branch {tip_commit} refs/heads/new-branch {zero_sha}\n"
    )

    exit_code = _run_cli_with_stdin(monkeypatch, root, ["hooks-pre-push"], stdin_text)

    out = capsys.readouterr().out
    assert exit_code == 1
    assert tip_commit in out
    assert "src/config.py:1" in out


# ---------------------------------------------------------------------------
# resolve-instance (spec Section 4.1.1, 9; E8-F1-S1-T1)
#
# The business-logic scenarios (all four resolution steps, all three edge
# cases, and the address-block content) are covered in
# tests/test_instances.py per this task's own Approach; the tests below
# cover only the argparse-level wiring `test_instances.py` does not:
# `--help` text, the `--local-backend-active` flag's presence, and that an
# invalid flag is rejected the same way every other subcommand's parser
# rejects one, matching the convention this file's other subcommand
# section (`lint-secrets`) already establishes above.
# ---------------------------------------------------------------------------


def test_resolve_instance_help_documents_local_backend_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = import_cli()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["resolve-instance", "--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "--local-backend-active" in out
    assert "spec Section 4.1.1" in out


def test_resolve_instance_rejects_an_unknown_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = import_cli()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["resolve-instance", "--no-such-flag"])

    assert exc_info.value.code == 2
    assert "resolve-instance" in capsys.readouterr().err


def test_resolve_instance_fails_fast_outside_a_git_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`resolve-instance` reuses `repo.find_root` (AC-FUNC-006's shared RepoError
    path)."""
    outside = generated_root(tmp_path)

    exit_code = run_cli(monkeypatch, outside, ["resolve-instance"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert str(outside) in captured.err


# ---------------------------------------------------------------------------
# hostcreds: shell-block and the keychain probe -- the postCreate startup-block render
# and the one builder of the keychain item a secret is read from. The push, the check
# and `creds-init` of a profile are `tests/test_profile_push_cli.py` and
# `tests/test_creds_init_profile.py`; the resolvers and renderers are
# `tests/test_hostcreds.py`.
# ---------------------------------------------------------------------------


def _import_hostcreds() -> ModuleType:
    """Import devcontainer_config.hostcreds from inside a function body.

    Deferred for the same reason `import_cli` is: a module-level import
    would fail collection for the whole file instead of failing the one
    test for the real reason under the TDD RED gate.
    """
    return importlib.import_module("devcontainer_config.hostcreds")


def test_keychain_find_argv_omits_the_account_only_when_the_spec_has_none() -> None:
    """The shared builder's exact shape for both account states: `-a`
    appears when the spec has an account and is omitted entirely
    otherwise (an empty `-a` matches a different item than none at all)."""
    hostcreds_module = _import_hostcreds()
    default_account_spec = hostcreds_module.CredentialSpec(
        name="API_TOKEN",
        source=hostcreds_module.SOURCE_KEYCHAIN,
        labels={"service": "devcontainer/t/API_TOKEN"},
    )
    assert hostcreds_module.keychain_find_argv(default_account_spec) == (
        "security",
        "find-generic-password",
        "-w",
        "-s",
        "devcontainer/t/API_TOKEN",
    )
    account_spec = hostcreds_module.CredentialSpec(
        name="API_TOKEN",
        source=hostcreds_module.SOURCE_KEYCHAIN,
        labels={"service": "svc.example/token", "account": "alice"},
    )
    assert hostcreds_module.keychain_find_argv(account_spec) == (
        "security",
        "find-generic-password",
        "-w",
        "-s",
        "svc.example/token",
        "-a",
        "alice",
    )


def test_shell_block_prints_the_startup_block_with_its_marker_first(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli = import_cli()
    hostcreds_module = _import_hostcreds()

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["shell-block"])

    out = capsys.readouterr().out
    assert exc_info.value.code == 0
    assert out == hostcreds_module.render_startup_block()
    assert out.splitlines()[0] == hostcreds_module.MARKER


def test_shell_block_module_invocation_prints_the_block_via_subprocess() -> None:
    """The exact invocation postCreate uses: `-m devcontainer_config.cli
    shell-block`."""
    repo_root = Path(__file__).resolve().parents[1]
    scripts_dir = repo_root / ".claude" / "plugins" / "devcontainer" / "scripts"
    kit_dir = repo_root / "packages" / "gd-kit" / "src"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(scripts_dir), str(kit_dir)])
    result = subprocess.run(
        [resolve_executable("python3"), "-m", "devcontainer_config.cli", "shell-block"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "# hostcreds-credential-startup-block"


# ---------------------------------------------------------------------------
# instance subcommands (spec Section 4.5, U2) -- the thin handlers over
# devcontainer_config.instance_ops that `make list-instances` and the
# instance-* make targets drive. The engine's own behavior is covered in
# tests/test_instance_ops.py; what this section pins is the wiring: argparse
# (a missing NAME exits 2 with usage), the subprocess_runner seam (read from
# the instance_ops module at call time so a queued fake substitutes
# cleanly), the instance-id shape refusal, and --json's single-object shape.
# No test here touches AWS, docker, a keychain or the network.
# ---------------------------------------------------------------------------


def _import_instance_ops() -> ModuleType:
    """Import devcontainer_config.instance_ops from inside a function body."""
    return importlib.import_module("devcontainer_config.instance_ops")


# The region the power and cleanup tests pass; a fixture value, not
# configuration (the functions under test take their region explicitly).
_INSTANCE_REGION = "us-east-1"


def _instance_ok(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


def _instance_err(
    stderr: str, *, returncode: int = 1
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout="", stderr=stderr
    )


class _InstanceFakeRunner:
    """A queued Runner double in the instance_ops shape: records, then pops.

    The same strict-queue discipline `tests/test_instance_ops.py`'s double
    applies: an invocation with no queued response fails the test instead of
    being answered with a default that would let an unexpected aws/docker
    call pass silently.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._queue: list[subprocess.CompletedProcess[str]] = []

    def queue(self, *results: subprocess.CompletedProcess[str]) -> None:
        self._queue.extend(results)

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(tuple(argv))
        assert self._queue, (
            f"_InstanceFakeRunner was invoked with no queued response: {tuple(argv)!r}"
        )
        return self._queue.pop(0)


@pytest.fixture()
def _instance_docker_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point DOCKER_CONFIG at a per-test directory.

    The id store and the certificate material both live under
    `instances.certs_dir(name)`, which honors DOCKER_CONFIG; keeping that on
    `tmp_path` away from the operator's real `~/.docker/certs`. A named
    fixture rather than autouse: the pre-existing suites in this file never
    read certificate paths, and they should not inherit an environment
    change they had no say in.
    """
    docker_config_dir = tmp_path / "docker-config"
    docker_config_dir.mkdir()
    monkeypatch.setenv("DOCKER_CONFIG", str(docker_config_dir))
    return docker_config_dir


def _instance_name(prefix: str = "inst") -> str:
    """A valid instance name unique per call."""
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _instance_id() -> str:
    """An i-prefixed, 17-hex instance-id-shaped value, generated per call."""
    return "i-" + uuid.uuid4().hex[:17]


def _git_root_with_origin(tmp_path: Path) -> Path:
    """A disposable git checkout whose origin slug `repo.repo_slug` can read.

    Every derivation in `instances` that names a docker context goes through
    `repo.repo_slug`, which reads `remote.origin.url`, so a bare repo is not
    enough for the handlers that touch one.
    """
    root = generated_root(tmp_path)
    init_repo(root)
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "remote",
            "add",
            "origin",
            "https://example.invalid/org/general-dev.git",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return root


@pytest.mark.parametrize(
    "argv",
    [
        ("instance-status",),
        ("instance-stop",),
        ("instance-start",),
        ("instance-cleanup",),
        ("instance-link",),
        ("instance-legacy-remove",),
    ],
)
def test_instance_commands_without_a_name_exit_two_with_usage(
    argv: list[str] | tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Missing NAME is a usage error: argparse prints usage and exits 2."""
    cli = import_cli()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(list(argv))

    assert exc_info.value.code == 2
    assert "usage" in capsys.readouterr().err.lower()


def test_instance_link_requires_an_instance_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = import_cli()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["instance-link", _instance_name()])

    assert exc_info.value.code == 2
    assert "usage" in capsys.readouterr().err.lower()


def test_instance_link_rejects_a_malformed_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A typo'd id would misdirect every power operation at once; refuse at exit 2."""
    cli = import_cli()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(
            ["instance-link", _instance_name(), "--instance-id", "not-an-instance-id"]
        )

    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err
    assert "i-" in err, "the refusal must show the expected shape"


def test_instance_link_records_the_id_in_the_per_instance_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    instance_id = _instance_id()

    exit_code = run_cli(
        monkeypatch, root, ["instance-link", name, "--instance-id", instance_id]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert instance_id in out
    assert instance_ops.recorded_id(root, name) == instance_id


def test_instance_init_delegates_to_scaffold_and_prints_its_guidance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The handler prints scaffold's messages verbatim and never calls Terragrunt."""
    root = _git_root_with_origin(tmp_path)
    # The scaffold appends its per-instance ignore entry to the checkout's
    # .gitignore below the committed per-instance block, so the scratch
    # checkout carries this repository's committed .gitignore, anchor and all.
    repo = importlib.import_module("devcontainer_config.repo")
    (root / ".gitignore").write_text(
        (repo.find_root(Path(__file__).resolve().parent) / ".gitignore").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    instance_ops = _import_instance_ops()
    name = _instance_name()
    ami_id = "ami-" + uuid.uuid4().hex
    runner = _InstanceFakeRunner()
    runner.queue(_instance_ok(f"{ami_id}\n"))  # the one SSM read scaffold makes
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(monkeypatch, root, ["instance-init", name])

    out = capsys.readouterr().out
    assert exit_code == 0
    scaffolded = root / "remote-instances" / name / "terragrunt.hcl"
    assert scaffolded.is_file()
    assert ami_id in scaffolded.read_text(encoding="utf-8")
    assert f"Deploy with: make instance-deploy INSTANCE={name}" in out
    assert len(runner.calls) == 1, "scaffold's only external call is the SSM AMI read"
    assert runner.calls[0][0] == "aws"


# An azure location fixture value, generated so no real region name is stored.
_AZURE_LOCATION = f"testlocation-{uuid.uuid4().hex[:6]}"


def test_instance_init_azure_cli_writes_the_azure_template_with_no_aws_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--cloud azure --location writes the azure template and issues no command:
    the azure scaffold pins no AMI and allocates CIDRs from files alone."""
    root = _git_root_with_origin(tmp_path)
    repo_module = importlib.import_module("devcontainer_config.repo")
    (root / ".gitignore").write_text(
        (
            repo_module.find_root(Path(__file__).resolve().parent) / ".gitignore"
        ).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()  # strict: any invocation fails the test
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch,
        root,
        ["instance-init", name, "--cloud", "azure", "--location", _AZURE_LOCATION],
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert runner.calls == [], "the azure scaffold must issue no command"
    scaffolded = root / "remote-instances" / name / "terragrunt.hcl"
    text = scaffolded.read_text(encoding="utf-8")
    assert "_envcommon/remote-azure.hcl" in text
    assert f'location = "{_AZURE_LOCATION}"' in text
    assert f'vm_size  = "{instance_ops.DEFAULT_AZURE_VM_SIZE}"' in text
    assert f"Deploy with: make instance-deploy INSTANCE={name}" in out


def test_instance_init_azure_cli_requires_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """--cloud azure without --location is refused naming the flag, writing nothing."""
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(monkeypatch, root, ["instance-init", name, "--cloud", "azure"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "--location" in captured.err
    assert runner.calls == []
    assert not (root / "remote-instances" / name).exists()


def test_instance_init_azure_cli_refuses_region_and_ami(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The EC2-only flags are refused under azure -- the region refusal names
    its azure equivalent (--location), the AMI refusal states there is no
    such input; neither flag reaches an aws call."""
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    cases = (
        (["--region", "us-east-1"], "--location"),
        (["--ami", "ami-" + uuid.uuid4().hex], "AMI"),
    )
    for extra, expected in cases:
        exit_code = run_cli(
            monkeypatch,
            root,
            [
                "instance-init",
                name,
                "--cloud",
                "azure",
                "--location",
                _AZURE_LOCATION,
                *extra,
            ],
        )
        captured = capsys.readouterr()
        assert exit_code == 1, f"{extra} must be refused under azure"
        assert expected in captured.err, f"{extra}: {captured.err}"

    assert runner.calls == []
    assert not (root / "remote-instances" / name).exists()


def test_instance_init_azure_cli_passes_an_explicit_vm_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_root_with_origin(tmp_path)
    repo_module = importlib.import_module("devcontainer_config.repo")
    (root / ".gitignore").write_text(
        (
            repo_module.find_root(Path(__file__).resolve().parent) / ".gitignore"
        ).read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch,
        root,
        [
            "instance-init",
            name,
            "--cloud",
            "azure",
            "--location",
            _AZURE_LOCATION,
            "--vm-size",
            "Standard_D4pls_v5",
        ],
    )

    assert exit_code == 0
    text = (root / "remote-instances" / name / "terragrunt.hcl").read_text(
        encoding="utf-8"
    )
    assert 'vm_size  = "Standard_D4pls_v5"' in text


def test_instance_init_cli_cloud_choices_are_ec2_azure_and_gcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Anything outside the three served clouds is a usage error at exit 2."""
    root = _git_root_with_origin(tmp_path)
    name = _instance_name()

    exit_code = run_cli(
        monkeypatch, root, ["instance-init", name, "--cloud", "alicloud"]
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "invalid choice" in captured.err
    assert not (root / "remote-instances" / name).exists()


def test_instance_init_help_names_the_cloud_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = import_cli()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["instance-init", "--help"])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    for flag in ("--cloud", "--location", "--vm-size", "--region", "--ami"):
        assert flag in out, f"{flag} is missing from instance-init's help"


def test_instance_stop_delegates_with_the_recorded_id_and_region(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    instance_id = _instance_id()
    instance_ops.link_id(root, name, instance_id)
    runner = _InstanceFakeRunner()
    runner.queue(_instance_ok("{}\n"))  # stop-instances
    runner.queue(_instance_ok("stopped\n"))  # first poll observes the target state
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch, root, ["instance-stop", name, "--region", _INSTANCE_REGION]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "is stopped" in out
    assert runner.calls[0] == (
        "aws",
        "ec2",
        "stop-instances",
        "--instance-ids",
        instance_id,
        "--region",
        _INSTANCE_REGION,
    )


def test_instance_start_delegates_with_the_recorded_id_and_region(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    """`instance-start` issues the start, waits for the power state and the
    SSM agent, and prints one completion line naming the instance."""
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    instance_id = _instance_id()
    instance_ops.link_id(root, name, instance_id)
    runner = _InstanceFakeRunner()
    runner.queue(_instance_ok("{}\n"))  # start-instances
    runner.queue(_instance_ok("running\n"))  # first poll observes the target state
    runner.queue(_instance_ok("Online\n"))  # the agent's ping status
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch, root, ["instance-start", name, "--region", _INSTANCE_REGION]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert f"'{name}'" in out
    assert "SSM agent" in out
    assert runner.calls[0] == (
        "aws",
        "ec2",
        "start-instances",
        "--instance-ids",
        instance_id,
        "--region",
        _INSTANCE_REGION,
    )


def test_instance_status_json_prints_one_object(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    """--json prints exactly one single-line object with the documented fields."""
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    directory = root / "remote-instances" / name
    directory.mkdir(parents=True)
    (directory / "terragrunt.hcl").write_text("# seeded\n", encoding="utf-8")
    runner = _InstanceFakeRunner()
    runner.queue(_instance_ok('{"Parameters": []}\n'))  # describe-parameters
    runner.queue(_instance_err("no such context: anything"))  # docker context inspect
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(monkeypatch, root, ["instance-status", name, "--json"])

    out_lines = capsys.readouterr().out.splitlines()
    assert exit_code == 0
    assert len(out_lines) == 1
    row = json.loads(out_lines[0])
    assert row["name"] == name
    assert row["directory"] is True
    assert row["params_present"] is False
    assert row["certs_present"] is False
    assert row["context_exists"] is False
    assert row["lookup_error"] is None


def test_instance_cleanup_delegates_and_prints_each_surface(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    parameter_name = f"/devcontainer/{name}/shell.env"
    context = instance_ops.instances.docker_context(root, name)
    # Seed the certificate-material directory so its removal (the recorded
    # instance-id file included) is exercised, not just the absent case.
    certs_dir = instance_ops.instances.certs_dir(name)
    certs_dir.mkdir(parents=True)
    (certs_dir / "client-cert.pem").write_text("# seeded\n", encoding="utf-8")
    runner = _InstanceFakeRunner()
    runner.queue(_instance_ok(json.dumps({"Parameters": [{"Name": parameter_name}]})))
    runner.queue(_instance_ok("{}\n"))  # delete-parameter
    runner.queue(_instance_ok("{}\n"))  # docker context inspect: exists
    runner.queue(_instance_ok("{}\n"))  # docker context rm
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch, root, ["instance-cleanup", name, "--region", _INSTANCE_REGION]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert parameter_name in out
    assert context in out
    assert "removed certificate directory" in out
    assert not certs_dir.exists()
    assert runner.calls[1] == (
        "aws",
        "ssm",
        "delete-parameter",
        "--name",
        parameter_name,
        "--region",
        _INSTANCE_REGION,
    )


def test_instance_cleanup_failure_exits_nonzero_with_the_cli_error_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    """CleanupError reaches main's dispatch: ERROR text on stderr, exit 1, no
    traceback."""
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()
    runner.queue(_instance_err("simulated SSM outage"))  # describe-parameters
    runner.queue(_instance_err("simulated docker outage"))  # docker context inspect
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch, root, ["instance-cleanup", name, "--region", _INSTANCE_REGION]
    )

    err = capsys.readouterr().err
    assert exit_code == 1
    assert "ERROR" in err
    assert name in err
    assert "Traceback" not in err


# ---------------------------------------------------------------------------
# azure-wait-agent (the cert-install readiness poll's cli surface) and the
# azure row's STATE column.
# ---------------------------------------------------------------------------


def _seed_azure_instance(
    root: Path, name: str, *, resource_group: str, vm_name: str, vault_name: str
) -> None:
    """The azure scaffold and the relay address record, from generated values."""
    instances = importlib.import_module("devcontainer_config.instances")
    directory = root / "remote-instances" / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "terragrunt.hcl").write_text(
        'include "envcommon" {\n'
        '  path = "${dirname(find_in_parent_folders("root-azure.hcl"))}'
        '/_envcommon/remote-azure.hcl"\n'
        "}\n"
        "\n"
        "inputs = {\n"
        f'  instance_name = "{name}"\n'
        '  location = "westeurope"\n'
        "}\n",
        encoding="utf-8",
    )
    instances.write_engine_address(
        root,
        name,
        {
            "vm_name": vm_name,
            "vm_resource_id": (
                f"/subscriptions/x/resourceGroups/{resource_group}"
                f"/providers/Microsoft.Compute/virtualMachines/{vm_name}"
            ),
            "resource_group": resource_group,
            "relay_namespace": f"gd-{uuid.uuid4().hex[:8]}.servicebus.windows.net",
            "hybrid_connection": f"gd-{uuid.uuid4().hex[:8]}",
            "vault_name": vault_name,
            "vault_uri": f"https://{vault_name}.vault.azure.net",
            "location": "westeurope",
        },
    )


def test_azure_wait_agent_polls_through_the_shared_helper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    """The subcommand reads the record's VM pair and runs the shared bounded
    poll on the production runner seam, printing the confirmed outcome."""
    transport = importlib.import_module("devcontainer_config.transport")
    hostprobe = importlib.import_module("devcontainer_config.hostprobe")
    root = _git_root_with_origin(tmp_path)
    name = _instance_name("azinst")
    resource_group, vm_name = (
        f"gd-rg-{uuid.uuid4().hex[:8]}",
        f"gd-vm-{uuid.uuid4().hex[:8]}",
    )
    _seed_azure_instance(
        root,
        name,
        resource_group=resource_group,
        vm_name=vm_name,
        vault_name="gd-vault",
    )
    seen_commands: list[tuple[str, ...]] = []

    def runner(command: Sequence[str], timeout_seconds: float | None) -> object:
        del timeout_seconds
        seen_commands.append(tuple(command))
        query = command[command.index("--query") + 1]
        value = "Ready\n" if "vmAgent" in query else "PowerState/running\n"
        return hostprobe.CommandResult(exit_code=0, stdout=value)

    monkeypatch.setattr(transport, "subprocess_command_runner", runner)

    exit_code = run_cli(monkeypatch, root, ["azure-wait-agent", name])

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "Ready" in out
    assert any(
        "--resource-group" in command
        and command[command.index("--resource-group") + 1] == resource_group
        and command[command.index("--name") + 1] == vm_name
        for command in seen_commands
    )


def test_azure_wait_agent_without_a_record_names_the_deploy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _git_root_with_origin(tmp_path)
    name = _instance_name("azinst")
    (root / "remote-instances" / name).mkdir(parents=True)

    exit_code = run_cli(monkeypatch, root, ["azure-wait-agent", name])

    assert exit_code == 1
    err = capsys.readouterr().err
    assert "engine-address.json" in err
    assert f"make instance-deploy INSTANCE={name}" in err


def test_azure_wait_agent_refuses_a_record_with_no_usable_vm_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A record that is there but carries no usable `resource_group` and
    `vm_name` is the half-written one a redeploy rewrites: nothing waits on
    a pair that names no VM."""
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    name = _instance_name("azinst")
    (root / "remote-instances" / name).mkdir(parents=True)
    instances_module.write_engine_address(root, name, {"relay_namespace": "gd-x"})

    exit_code = run_cli(monkeypatch, root, ["azure-wait-agent", name])

    assert exit_code == 1
    err = capsys.readouterr().err
    assert "resource_group" in err
    assert "vm_name" in err
    assert f"make instance-deploy INSTANCE={name}" in err


def test_instance_status_renders_the_azure_power_in_the_state_column(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    """The table's header and columns are the ones every kind shares; an
    azure row renders the VM power state in STATE and the record's VM name
    in ID, exactly where the EC2 row renders its own."""
    instance_ops = _import_instance_ops()
    root = _git_root_with_origin(tmp_path)
    name = _instance_name("azinst")
    resource_group, vm_name = (
        f"gd-rg-{uuid.uuid4().hex[:8]}",
        f"gd-vm-{uuid.uuid4().hex[:8]}",
    )
    _seed_azure_instance(
        root,
        name,
        resource_group=resource_group,
        vm_name=vm_name,
        vault_name="gd-vault",
    )
    certs = importlib.import_module("devcontainer_config.certs")
    runner = _InstanceFakeRunner()
    runner.queue(
        _instance_ok(json.dumps({"power": "VM running", "provisioning": "Succeeded"}))
    )
    for _ in certs.AZURE_PUBLISHABLE.values():
        runner.queue(_instance_ok("https://gd-vault.vault.azure.net/secrets/x\n"))
    runner.queue(_instance_err('context "nope": context not found'))
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(monkeypatch, root, ["instance-status", name])

    out = capsys.readouterr().out
    assert exit_code == 0
    header = out.splitlines()[0]
    assert header.split() == [
        "INSTANCE",
        "STATE",
        "ID",
        "PARAMS",
        "CERTS",
        "FORWARD",
        "CONTEXT",
    ]
    row = out.splitlines()[1].split()
    assert row[0] == name
    assert row[1] == "VM", "the STATE column renders the VM power state"
    assert row[2] == "running"
    assert row[3] == vm_name


def test_instance_status_renders_the_context_a_live_context_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    """A context the engine answers for is rendered by its own name and the
    port its record forwards, the row a context that is gone renders as
    `absent` and an unanswerable one renders as a dash."""
    instance_ops = _import_instance_ops()
    instances = importlib.import_module("devcontainer_config.instances")
    root = _git_root_with_origin(tmp_path)
    name = _instance_name()
    directory = root / "remote-instances" / name
    directory.mkdir(parents=True)
    (directory / "terragrunt.hcl").write_text("# seeded\n", encoding="utf-8")
    port = 50000 + uuid.uuid4().int % 4000
    runner = _InstanceFakeRunner()
    runner.queue(_instance_ok('{"Parameters": []}\n'))  # describe-parameters
    runner.queue(_instance_ok("{}\n"))  # docker context inspect: it is there
    runner.queue(
        _instance_ok(json.dumps({"docker": {"Host": f"tcp://127.0.0.1:{port}"}}))
    )  # the forwarded port read out of the same context
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(monkeypatch, root, ["instance-status", name])

    out = capsys.readouterr().out
    assert exit_code == 0
    row = out.splitlines()[1].split()
    assert row[-1] == instances.docker_context(root, name), (
        "the CONTEXT column names the context, not a dash"
    )
    assert str(port) in out, "the FORWARD column carries the port the record holds"


def test_instance_status_renders_an_unanswerable_context_as_a_dash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    _instance_docker_config: Path,
) -> None:
    """A docker the runner cannot start at all leaves the context question
    unanswered: the row renders a dash and the exit reports the probe."""
    from gd_kit.executables import ExecutableNotFoundError

    instance_ops = _import_instance_ops()
    root = _git_root_with_origin(tmp_path)
    name = _instance_name()
    directory = root / "remote-instances" / name
    directory.mkdir(parents=True)
    (directory / "terragrunt.hcl").write_text("# seeded\n", encoding="utf-8")

    def runner(argv: Sequence[str], stdin: str | None, **_kwargs: object) -> object:
        if "context" in tuple(argv) and "inspect" in tuple(argv):
            raise ExecutableNotFoundError("docker was not found on PATH")
        return _instance_ok('{"Parameters": []}\n')

    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(monkeypatch, root, ["instance-status", name])

    out = capsys.readouterr().out
    assert exit_code == 1, "an unanswerable probe is reported by the exit"
    row = out.splitlines()[1].split()
    assert row[-1] == "-", "the CONTEXT column renders the unanswerable probe as a dash"


# A gcp project id and zone, generated/constant so no real project is named.
_GCP_PROJECT_ID = f"proj-{uuid.uuid4().hex[:10]}"
_GCP_ZONE = "us-east1-b"


def _gitignore_seeded(root: Path) -> None:
    """Seed the scratch checkout's `.gitignore` with this repo's committed one.

    The scaffold appends its per-instance ignore entry below the committed
    per-instance block, so the scratch checkout carries the real anchor;
    the azure tests seed the same way.
    """
    repo_module = importlib.import_module("devcontainer_config.repo")
    (root / ".gitignore").write_text(
        (
            repo_module.find_root(Path(__file__).resolve().parent) / ".gitignore"
        ).read_text(encoding="utf-8"),
        encoding="utf-8",
    )


def test_instance_init_gcp_cli_writes_the_gcp_template_with_no_aws_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--cloud gcp --project --zone writes the gcp template and issues no command."""
    root = _git_root_with_origin(tmp_path)
    _gitignore_seeded(root)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()  # strict: any invocation fails the test
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch,
        root,
        [
            "instance-init",
            name,
            "--cloud",
            "gcp",
            "--project",
            _GCP_PROJECT_ID,
            "--zone",
            _GCP_ZONE,
        ],
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert runner.calls == [], "the gcp scaffold must issue no command"
    scaffolded = root / "remote-instances" / name / "terragrunt.hcl"
    text = scaffolded.read_text(encoding="utf-8")
    assert "_envcommon/remote-gcp.hcl" in text
    assert f'project_id = "{_GCP_PROJECT_ID}"' in text
    assert f'zone       = "{_GCP_ZONE}"' in text
    assert 'region = "us-east1"' in text
    assert f'vm_size = "{instance_ops.DEFAULT_GCP_VM_SIZE}"' in text
    assert f"Deploy with: make instance-deploy INSTANCE={name}" in out


def test_instance_init_gcp_cli_requires_project_and_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """--cloud gcp without --project or --zone is refused naming the flag."""
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    exit_code = run_cli(
        monkeypatch,
        root,
        ["instance-init", name, "--cloud", "gcp", "--zone", _GCP_ZONE],
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "--project" in captured.err
    assert runner.calls == []
    assert not (root / "remote-instances" / name).exists()

    exit_code = run_cli(
        monkeypatch,
        root,
        ["instance-init", name, "--cloud", "gcp", "--project", _GCP_PROJECT_ID],
    )
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "--zone" in captured.err
    assert not (root / "remote-instances" / name).exists()


def test_instance_init_gcp_cli_refuses_region_location_and_ami(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The other clouds' flags are refused under gcp, each naming its gcp way out."""
    root = _git_root_with_origin(tmp_path)
    instance_ops = _import_instance_ops()
    name = _instance_name()
    runner = _InstanceFakeRunner()
    monkeypatch.setattr(instance_ops, "subprocess_runner", runner)

    cases = (
        (["--region", "us-east-1"], "--zone"),
        (["--location", "westeurope"], "--zone"),
        (["--ami", "ami-" + uuid.uuid4().hex], "AMI"),
    )
    for extra, expected in cases:
        exit_code = run_cli(
            monkeypatch,
            root,
            [
                "instance-init",
                name,
                "--cloud",
                "gcp",
                "--project",
                _GCP_PROJECT_ID,
                "--zone",
                _GCP_ZONE,
                *extra,
            ],
        )
        captured = capsys.readouterr()
        assert exit_code == 1, f"{extra} must be refused under gcp"
        assert expected in captured.err, f"{extra}: {captured.err}"

    assert runner.calls == []
    assert not (root / "remote-instances" / name).exists()


def test_gcp_zone_prints_one_line_from_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`gcp-zone` prints the record's zone and nothing else.

    A missing record fails naming the deploy that writes it, the same
    refusal every other accessor on the record raises. The record's vault
    name, whose one shell print was removed with the store it addressed, has
    no subcommand any more: the accessor of it is covered by the removed
    command scan of `tests/test_manifest_removed.py`, and its TLS readers call
    the instances accessor directly.
    """
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )

    exit_code = run_cli(monkeypatch, root, ["gcp-zone", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "make instance-deploy INSTANCE=sandbox" in captured.err

    instances_module.write_engine_address(
        root,
        "sandbox",
        {
            "instance_name": "sandbox",
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT_ID,
            "region": "us-east1",
            "secrets_prefix": "sandbox",
            "state_bucket": "sandbox-state",
        },
    )
    exit_code = run_cli(monkeypatch, root, ["gcp-zone", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == f"{_GCP_ZONE}\n"


# ---------------------------------------------------------------------------
# The gcp accessors: gcp-project-id, gcp-secrets-prefix, gcp-applied-checksum.
# ---------------------------------------------------------------------------


def test_gcp_project_id_and_secrets_prefix_print_one_line_from_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`gcp-project-id` and `gcp-secrets-prefix` print the record's values and
    nothing else; a missing record names the deploy that writes it."""
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )

    for accessor in ("gcp-project-id", "gcp-secrets-prefix"):
        exit_code = run_cli(monkeypatch, root, [accessor, "sandbox"])
        captured = capsys.readouterr()
        assert exit_code == 1
        assert "make instance-deploy INSTANCE=sandbox" in captured.err

    instances_module.write_engine_address(
        root,
        "sandbox",
        {
            "instance_name": "sandbox",
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT_ID,
            "region": "us-east1",
            "secrets_prefix": "sandbox",
            "state_bucket": "gdstate-sandbox-deadbeef",
        },
    )
    exit_code = run_cli(monkeypatch, root, ["gcp-project-id", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == f"{_GCP_PROJECT_ID}\n"

    exit_code = run_cli(monkeypatch, root, ["gcp-secrets-prefix", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "sandbox\n"


def test_secrets_vault_prints_one_line_from_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`secrets-vault` prints the record's vault and nothing else; a missing
    record names the deploy that writes it, the same refusal every other
    accessor on the record raises."""
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )

    exit_code = run_cli(monkeypatch, root, ["secrets-vault", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "make instance-deploy INSTANCE=sandbox" in captured.err

    vault = f"gd-vault-{uuid.uuid4().hex[:8]}"
    instances_module.write_engine_address(
        root,
        "sandbox",
        {
            "vault_name": vault,
            "relay_namespace": "gd.servicebus.windows.net",
            "hybrid_connection": "gd-conn",
        },
    )
    exit_code = run_cli(monkeypatch, root, ["secrets-vault", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == f"{vault}\n"


def test_gcp_secrets_prefix_refuses_an_unsanitized_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A prefix the sanitizer does not accept back unchanged reads as the
    half-written record it is, naming the deploy that rewrites it."""
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )
    instances_module.write_engine_address(
        root,
        "sandbox",
        {
            "instance_name": "sandbox",
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT_ID,
            "region": "us-east1",
            "secrets_prefix": "Not_Sanitized",
            "state_bucket": "gdstate-sandbox-deadbeef",
        },
    )

    exit_code = run_cli(monkeypatch, root, ["gcp-secrets-prefix", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "secrets_prefix" in captured.err
    assert "make instance-deploy INSTANCE=sandbox" in captured.err


def test_gcp_secrets_prefix_refuses_a_prefix_with_no_sanitized_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A prefix the record check accepts but the sanitizer refuses (one that
    would begin with a digit) is the malformed record the round trip exists
    to catch, and names the redeploy that rewrites it."""
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )
    instances_module.write_engine_address(
        root,
        "sandbox",
        {
            "instance_name": "sandbox",
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT_ID,
            "region": "us-east1",
            "secrets_prefix": "1abc",
            "state_bucket": "gdstate-sandbox-deadbeef",
        },
    )

    exit_code = run_cli(monkeypatch, root, ["gcp-secrets-prefix", "sandbox"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "malformed 'secrets_prefix'" in captured.err
    assert "make instance-deploy INSTANCE=sandbox" in captured.err


def test_gcp_applied_checksum_waits_for_the_vm_to_confirm_the_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The accessor polls through `transport_gcp.wait_applied_checksum` on the
    production runner, and prints only the confirmed outcome."""
    from devcontainer_config import instance_ops as instance_ops_module
    from devcontainer_config import instances as instances_module
    from devcontainer_config import transport_gcp as transport_gcp_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )
    instances_module.write_engine_address(
        root,
        "sandbox",
        {
            "instance_name": "sandbox",
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT_ID,
            "region": "us-east1",
            "secrets_prefix": "sandbox",
            "state_bucket": "gdstate-sandbox-deadbeef",
        },
    )
    checksum = "a" * 64
    calls: list[tuple[str, ...]] = []

    def fake_runner(
        argv: list[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(tuple(argv))
        if "versions" in argv and "access" in argv:
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout=checksum, stderr=""
            )
        if "get-guest-attributes" in argv:
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout=f"{checksum}\n", stderr=""
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr(instance_ops_module, "subprocess_runner", fake_runner)
    monkeypatch.setattr(
        transport_gcp_module, "material_apply_timeout_seconds", lambda: 5.0
    )

    exit_code = run_cli(monkeypatch, root, ["gcp-applied-checksum", "sandbox"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == (
        "sandbox: the VM's applied TLS material matches the published checksum.\n"
    )
    assert any("versions" in call for call in calls), (
        "the secret read ran through gcloud"
    )
    assert any("get-guest-attributes" in call for call in calls), (
        "the attribute read ran through gcloud"
    )


def test_gcp_applied_checksum_surfaces_a_wait_failure_with_its_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from devcontainer_config import instance_ops as instance_ops_module
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )
    instances_module.write_engine_address(
        root,
        "sandbox",
        {
            "instance_name": "sandbox",
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT_ID,
            "region": "us-east1",
            "secrets_prefix": "sandbox",
            "state_bucket": "gdstate-sandbox-deadbeef",
        },
    )

    def failing_runner(
        argv: list[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="Your credentials have expired"
        )

    monkeypatch.setattr(instance_ops_module, "subprocess_runner", failing_runner)

    exit_code = run_cli(monkeypatch, root, ["gcp-applied-checksum", "sandbox"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "gcloud auth login" in captured.err


def test_instance_list_renders_a_gcp_engine_s_status_in_the_state_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The gcp kind's describe status answers the STATE column the azure
    power state answers for its own kind."""
    import json as json_module

    from devcontainer_config import instance_ops as instance_ops_module
    from devcontainer_config import instances as instances_module

    root = _git_root_with_origin(tmp_path)
    monkeypatch.setenv(
        instances_module.DOCKER_CONFIG_ENV_VAR, str(tmp_path / "docker-config")
    )
    name = "gcpvm"
    (root / "remote-instances" / name).mkdir(parents=True)
    (root / "remote-instances" / name / "terragrunt.hcl").write_text(
        'include {\n  path = find_in_parent_folders("_envcommon/remote-gcp.hcl")\n}\n',
        encoding="utf-8",
    )
    instances_module.write_engine_address(
        root,
        name,
        {
            "instance_name": name,
            "zone": _GCP_ZONE,
            "project_id": _GCP_PROJECT_ID,
            "region": "us-east1",
            "secrets_prefix": name,
            "state_bucket": f"gdstate-{name}-deadbeef",
        },
    )
    commands: list[tuple[str, ...]] = []

    def fake_runner(
        argv: list[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        commands.append(tuple(argv))
        if "compute" in argv and "describe" in argv:
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout="RUNNING\n", stderr=""
            )
        if "secrets" in argv and "describe" in argv:
            return subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="not found: 404."
            )
        if "context" in argv and "inspect" in argv:
            return subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="no such context: x"
            )
        raise AssertionError(f"unexpected command: {argv}")

    monkeypatch.setattr(instance_ops_module, "subprocess_runner", fake_runner)

    exit_code = run_cli(monkeypatch, root, ["instance-list"])

    captured = capsys.readouterr()
    assert exit_code == 0
    header = captured.out.splitlines()[0].split()
    assert header == [
        "INSTANCE",
        "STATE",
        "ID",
        "PARAMS",
        "CERTS",
        "FORWARD",
        "CONTEXT",
    ]
    row = captured.out.splitlines()[1].split()
    assert row[0] == name
    assert row[1] == "RUNNING", "the STATE column renders the gcp VM status"
    assert row[2] == name

    exit_code = run_cli(monkeypatch, root, ["instance-status", name, "--json"])
    payload = json_module.loads(capsys.readouterr().out)
    assert payload["gcp_state"] == "RUNNING"
    assert payload["azure_state"] is None
    assert payload["ec2_state"] is None
