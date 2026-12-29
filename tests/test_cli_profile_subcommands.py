"""The profile subcommands of `devcontainer_config.cli`: the names, the resolve,
the init, the override, the lock subset, the legacy scan, and the profile
listing's summary line.

Each handler is the thin end of one library (`profile_select`, `profile_init`,
`override_config`, `feature_lockfile`, `legacy`), and each reads the process
environment the way the make targets pass it. The cases here set that
environment, run `cli.main` the way a recipe does, and pin what it prints: a
caller that reads the lines reads exactly the answer, nothing is printed
unless the whole answer was made, and a refusal is the library's own message
on stderr with its own exit.
"""

from __future__ import annotations

import io
import json
import subprocess
import uuid
from pathlib import Path

import pytest
from build_support import REPO_CONFIG_DIR, WORKSPACES_ROOT, base_configuration
from devcontainer_config import legacy, override_config
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from gitfixtures import generated_root, init_repo
from profile_select_support import (
    PROFILE,
    PROFILES_VARIABLE,
    profiles_repo,
    valid_documents,
)
from profile_support import fixture_document, write_profile

# The bound of every git command this file starts, the same discipline the
# suites it shares its fixtures with apply.
_TIMEOUT_ENV_VAR = "CLI_PROFILE_SUBCOMMANDS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _run(
    monkeypatch: pytest.MonkeyPatch,
    cwd: Path,
    args: list[str],
    stdin: str | None = None,
) -> int:
    """`cli.main` with cwd at `cwd` and, when given, stdin holding `stdin`."""
    import importlib

    cli = importlib.import_module("devcontainer_config.cli")
    monkeypatch.chdir(cwd)
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as raised:
        cli.main(args)
    code = raised.value.code
    if not isinstance(code, int):
        raise AssertionError(f"cli.main exited with a non-integer code: {code!r}")
    return code


def test_profile_names_prints_every_name_sorted_once_per_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents("beta", "alpha"))
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))

    assert _run(monkeypatch, tmp_path, ["profile-names"]) == 0
    assert capsys.readouterr().out == "alpha\nbeta\n"


def test_profile_names_needs_the_variable_and_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(PROFILES_VARIABLE, raising=False)

    assert _run(monkeypatch, tmp_path, ["profile-names"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert PROFILES_VARIABLE in captured.err


def test_profile_resolve_prints_the_keys_a_build_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))
    monkeypatch.setenv("PROFILE", PROFILE)
    monkeypatch.setenv("ENGINE", "local")
    monkeypatch.setenv("ALLOW_UNSAVED", "1")

    assert _run(monkeypatch, tmp_path, ["profile-resolve", "--allow-unsaved"]) == 0
    printed = capsys.readouterr().out
    assert printed.endswith("\n")
    assert f"PROFILE={PROFILE}" in printed


def test_profile_init_writes_the_copy_and_names_the_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    new = f"beta-{uuid.uuid4().hex[:6]}"
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))
    monkeypatch.setenv("PROFILE", new)
    monkeypatch.setenv("FROM", PROFILE)

    assert _run(monkeypatch, tmp_path, ["profile-init"]) == 0
    printed = capsys.readouterr().out
    written = root / "profiles" / new / "profile.json"
    assert written.is_file()
    assert f"created {written}, a copy of the profile {PROFILE}" in printed
    assert f"make profile-validate PROFILE={new}" in printed


def test_profile_init_refuses_a_name_that_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))
    monkeypatch.setenv("PROFILE", PROFILE)
    monkeypatch.setenv("FROM", PROFILE)

    assert _run(monkeypatch, tmp_path, ["profile-init"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "already exists" in captured.err
    assert "never replaces" in captured.err


def test_profile_override_prints_the_whole_override_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The handler is a pipe: the settings arguments and the configuration on
    stdin go to `override_from`, and its whole output is printed, ended by
    the newline the library put there, with nothing around it."""
    profiles = tmp_path / "profiles"
    profile_file = write_profile(profiles, fixture_document(), PROFILE)
    stdin_text = json.dumps(base_configuration())
    arguments = [
        f"PROFILE_FILE={profile_file}",
        "PROFILE_REF=profiles/demo/v1.0.0",
        "ENGINE_KIND=local",
        f"CONFIG_DIR={REPO_CONFIG_DIR}",
        f"CONTAINER_WORKSPACES_ROOT={WORKSPACES_ROOT}",
    ]

    assert (
        _run(monkeypatch, tmp_path, ["profile-override", *arguments], stdin_text) == 0
    )
    assert capsys.readouterr().out == override_config.override_from(
        arguments, stdin_text
    )


def test_profile_override_prints_nothing_when_the_settings_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stdin_text = json.dumps(base_configuration())

    assert (
        _run(monkeypatch, tmp_path, ["profile-override", "MOON=is-not-one"], stdin_text)
        == 1
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "MOON" in captured.err


def test_lock_subset_writes_the_features_the_override_resolves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    union = tmp_path / "devcontainer-lock.json"
    union.write_text(
        json.dumps(
            {
                "features": {
                    "first": {"version": "1.0.0", "digest": "a" * 64},
                    "second": {"version": "2.0.0", "digest": "b" * 64},
                }
            }
        ),
        encoding="utf-8",
    )
    override = tmp_path / "override.json"
    override.write_text(json.dumps({"features": {"first": {}}}), encoding="utf-8")
    out = tmp_path / "subset-lock.json"

    assert (
        _run(
            monkeypatch,
            tmp_path,
            [
                "lock-subset",
                "--union",
                str(union),
                "--override",
                str(override),
                "--out",
                str(out),
            ],
        )
        == 0
    )
    assert capsys.readouterr().out == ""
    written = json.loads(out.read_text(encoding="utf-8"))
    assert list(written["features"]) == ["first"]


def test_lock_subset_refuses_a_feature_the_lock_does_not_hold_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    union = tmp_path / "devcontainer-lock.json"
    union.write_text(
        json.dumps({"features": {"first": {"version": "1.0.0", "digest": "a" * 64}}}),
        encoding="utf-8",
    )
    override = tmp_path / "override.json"
    override.write_text(
        json.dumps({"features": {"first": {}, "gone": {}}}), encoding="utf-8"
    )
    out = tmp_path / "subset-lock.json"

    assert (
        _run(
            monkeypatch,
            tmp_path,
            [
                "lock-subset",
                "--union",
                str(union),
                "--override",
                str(override),
                "--out",
                str(out),
            ],
        )
        == 1
    )
    captured = capsys.readouterr()
    assert not out.exists()
    assert "gone" in captured.err


def test_lint_legacy_private_files_passes_a_clean_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)

    assert _run(monkeypatch, root, ["lint-legacy-private-files"]) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_lint_legacy_private_files_fails_naming_each_file_and_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every file the registry names that the checkout holds is one stderr
    finding with the command that deletes it, and the exit is 1, which is how
    `make lint` fails on it."""
    root = generated_root(tmp_path)
    init_repo(root)
    for name in legacy.LEGACY_PRIVATE_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")

    assert _run(monkeypatch, root, ["lint-legacy-private-files"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    for name in legacy.LEGACY_PRIVATE_FILES:
        assert name in captured.err
        assert f"rm {name}" in captured.err


def test_the_profile_listing_names_the_probe_errors_in_its_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An engine that cannot answer is one row, not an abort, and the summary
    says how many engines failed while the exit reports them."""
    import subprocess

    containers = __import__("importlib").import_module("devcontainer_config.containers")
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
            "https://github.com/example/widgets.git",
        ],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    (root / "remote-instances").mkdir(exist_ok=True)
    instance = f"down-{uuid.uuid4().hex[:6]}"
    directory = root / "remote-instances" / instance
    directory.mkdir()
    (directory / "terragrunt.hcl").write_text(
        f'inputs = {{\n  instance_name = "{instance}"\n}}\n', encoding="utf-8"
    )
    profiles_root = tmp_path / "profiles-repo"
    profiles_root.mkdir()
    profiles = profiles_repo(profiles_root, valid_documents(PROFILE))
    monkeypatch.setenv(PROFILES_VARIABLE, str(profiles))

    def ok(stdout: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout)

    def refused(stderr: str) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr=stderr
        )

    queue = [
        ok(""),  # the local engine's ps
        refused("error during connect: the forward is not open"),  # the instance
    ]

    def runner(argv: object, stdin: object, **_kwargs: object) -> object:
        del stdin
        assert queue, f"the stand-in was invoked with no queued answer: {argv!r}"
        return queue.pop(0)

    monkeypatch.setattr(containers, "subprocess_runner", runner)

    assert _run(monkeypatch, root, ["profile-list", "--local-context", "local"]) == 1
    captured = capsys.readouterr()
    printed = captured.out
    assert "1 profile(s)" in printed, captured.err
    assert "1 with probe errors" in printed
    assert instance in printed
