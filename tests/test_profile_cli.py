"""`python3 -m gd_kit.profile validate <profile.json>`: approve a profile or list every
problem.

A profiles repository runs this in CI over each profile it holds, so the command is the
contract: exit 0 and one `approved: <name>` line when the profile is valid, exit 1 and
one `ERROR:` line per problem when it is not, and exit 2 when the command cannot run: a
command line that is wrong (argparse's own code), a path the environment does not
supply, or a file that cannot be read. A file that is read and is not valid, JSON that
does not parse included, is a profile with a problem and exits 1.
"""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from profile_support import (
    FIXTURE,
    FIXTURE_NAME,
    changed,
    fixture_document,
    profile_module,
    write_profile,
)

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "PROFILE_CLI_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0


def _run_main(*argv: str) -> int:
    return int(profile_module("cli").main(list(argv)))


def test_a_valid_profile_prints_approved_with_its_name_and_exits_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = _run_main("validate", str(FIXTURE))

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == f"approved: {FIXTURE_NAME}\n"
    assert captured.err == ""


def test_the_approval_line_is_one_function_a_caller_that_adds_checks_prints_too(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`profile-validate` checks this machine as well and prints the same line when all
    is well."""
    profile = profile_module().load_profile(FIXTURE)
    cli = profile_module("cli")

    _run_main("validate", str(FIXTURE))

    assert cli.approval(profile) == f"approved: {FIXTURE_NAME}"
    assert capsys.readouterr().out == cli.approval(profile) + "\n"


def test_an_invalid_profile_prints_every_problem_and_exits_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = changed(
        fixture_document(),
        (("schema",), 2),
        (("github", "default"), "nobody"),
        (("claude", "provider"), "magic"),
    )
    path = write_profile(tmp_path, document)

    code = _run_main("validate", str(path))

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    lines = captured.err.splitlines()
    assert len(lines) >= 3
    assert all(line.startswith("ERROR: ") for line in lines)
    assert all(str(path) in line for line in lines)
    for needle in ("schema", "github.default", "claude.provider"):
        assert any(needle in line for line in lines), needle


def test_the_lines_are_exactly_the_problems_of_the_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = profile_module()
    path = write_profile(tmp_path, changed(fixture_document(), (("schema",), 2)))
    with pytest.raises(module.ProfileError) as raised:
        module.load_profile(path)

    _run_main("validate", str(path))

    assert capsys.readouterr().err.splitlines() == str(raised.value).splitlines()


def test_a_missing_file_is_an_error_line_and_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _run_main("validate", str(tmp_path / "demo" / "profile.json"))

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR: ")
    assert "cannot read" in captured.err


def test_a_folder_in_place_of_the_file_is_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "demo").mkdir()

    code = _run_main("validate", str(tmp_path / "demo"))

    assert code == 2
    assert "cannot read the file" in capsys.readouterr().err


def test_a_file_that_is_not_text_is_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_bytes(b'{"schema": \xff\xfe}')

    code = _run_main("validate", str(path))

    assert code == 2
    assert "UTF-8" in capsys.readouterr().err


def test_a_file_that_is_not_json_is_a_problem_with_its_content_and_exit_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "demo" / "profile.json"
    path.parent.mkdir()
    path.write_text("{ not json", encoding="utf-8")

    code = _run_main("validate", str(path))

    assert code == 1
    assert "not valid JSON" in capsys.readouterr().err


def test_the_library_says_which_kind_of_failure_it_was(tmp_path: Path) -> None:
    module = profile_module()

    with pytest.raises(module.UnreadableProfileError) as unreadable:
        module.load_profile(tmp_path / "demo" / "profile.json")
    invalid = write_profile(tmp_path, changed(fixture_document(), (("schema",), 2)))
    with pytest.raises(module.ProfileError) as refused:
        module.load_profile(invalid)

    assert isinstance(unreadable.value, module.ProfileError)
    assert not isinstance(refused.value, module.UnreadableProfileError)


def test_validating_twice_prints_the_same_thing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_profile(tmp_path, changed(fixture_document(), (("schema",), 2)))

    _run_main("validate", str(path))
    first = capsys.readouterr()
    _run_main("validate", str(path))
    second = capsys.readouterr()

    assert first == second


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["validate"],
        ["approve", "x"],
        ["validate", "a", "b"],
        ["--help-me"],
        ["validate", "a", "--path-env", "X"],
    ],
    ids=[
        "nothing",
        "no-path",
        "unknown-command",
        "two-paths",
        "unknown-option",
        "path-and-path-env",
    ],
)
def test_a_wrong_command_line_exits_two_with_argparses_message(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        _run_main(*argv)

    assert raised.value.code == 2
    assert capsys.readouterr().err


def test_main_reads_the_process_arguments_when_given_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["profile", "validate", str(FIXTURE)])

    assert profile_module("cli").main() == 0
    assert capsys.readouterr().out == f"approved: {FIXTURE_NAME}\n"


def test_running_the_package_as_a_module_runs_the_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["gd_kit.profile", "validate", str(FIXTURE)])

    with pytest.raises(SystemExit) as raised:
        runpy.run_module("gd_kit.profile", run_name="__main__")

    assert raised.value.code == 0
    assert capsys.readouterr().out == f"approved: {FIXTURE_NAME}\n"


def _python_m(path: Path) -> subprocess.CompletedProcess[str]:
    source = find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit" / "src"
    return subprocess.run(
        [sys.executable, "-m", "gd_kit.profile", "validate", str(path)],
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def test_the_documented_command_works_in_a_fresh_interpreter() -> None:
    done = _python_m(FIXTURE)

    assert done.returncode == 0, done.stderr
    assert done.stdout == f"approved: {FIXTURE_NAME}\n"


def test_the_documented_command_exits_one_on_an_invalid_profile_in_a_fresh_interpreter(
    tmp_path: Path,
) -> None:
    done = _python_m(
        write_profile(tmp_path, changed(fixture_document(), (("schema",), 2)))
    )

    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.startswith("ERROR: ")


# ---------------------------------------------------------------------------
# the path from the environment
# ---------------------------------------------------------------------------


def _variable() -> str:
    return f"PROFILE_UNDER_TEST_{uuid.uuid4().hex.upper()}"


def test_the_path_can_come_from_an_environment_variable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    name = _variable()

    code = profile_module("cli").main(
        ["validate", "--path-env", name], env={name: str(FIXTURE)}
    )

    assert code == 0
    assert capsys.readouterr().out == f"approved: {FIXTURE_NAME}\n"


def test_a_variable_that_is_not_set_is_exit_two_and_named(
    capsys: pytest.CaptureFixture[str],
) -> None:
    name = _variable()

    code = profile_module("cli").main(["validate", "--path-env", name], env={})

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err == f"ERROR: the environment variable {name} is not set\n"


@pytest.mark.parametrize("value", ["", "   "])
def test_a_variable_that_is_empty_is_exit_two_and_named(
    value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    name = _variable()

    code = profile_module("cli").main(
        ["validate", "--path-env", name], env={name: value}
    )

    captured = capsys.readouterr()
    assert code == 2
    assert captured.err == f"ERROR: the environment variable {name} is empty\n"


def test_a_variable_that_names_a_missing_file_is_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    name = _variable()
    path = tmp_path / "demo" / "profile.json"

    code = profile_module("cli").main(
        ["validate", "--path-env", name], env={name: str(path)}
    )

    assert code == 2
    assert "cannot read the file" in capsys.readouterr().err


def test_main_reads_the_process_environment_when_given_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    name = _variable()
    monkeypatch.setenv(name, str(FIXTURE))

    assert profile_module("cli").main(["validate", "--path-env", name]) == 0
    assert capsys.readouterr().out == f"approved: {FIXTURE_NAME}\n"


def test_the_documented_variable_form_exits_two_in_a_fresh_interpreter() -> None:
    source = find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit" / "src"

    done = subprocess.run(
        [sys.executable, "-m", "gd_kit.profile", "validate", "--path-env", _variable()],
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    assert done.returncode == 2
    assert done.stderr.startswith("ERROR: the environment variable ")
