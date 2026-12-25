"""`gd_kit.githooks` names no consumer: the marker lines an earlier writer left in its
hooks are the caller's to give.

A hook an earlier release wrote carries that release's marker line, and the installer
upgrades such a hook instead of refusing it as a developer's own. The kit cannot know
which names earlier releases of a consumer used, so the caller passes the lines:
`install_hooks(..., earlier_markers=...)`, and `install --earlier-marker LINE`,
repeatable. A marker is one whole line and is compared as a whole line, so another
tool's line, an indented copy or a line with anything added is still a developer's own.
A marker that is empty, only whitespace or more than one line is refused before
anything is written, because it would match the blank lines of any hook or no line at
all. This repository's `make hooks-install` passes the one marker its own earlier
release wrote, as one argument.
"""

from __future__ import annotations

import inspect
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import generated_repository, hermetic_git_env
from test_githooks import CURRENT_MARKER, EARLIER_MARKER, import_githooks
from test_repo_tooling_targets import _dry_run_command

_TIMEOUT_ENV_VAR = "GITHOOKS_EARLIER_MARKERS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_INSTALL_TARGET = "hooks-install"
_HOOKS = ("pre-commit", "pre-push")

# A marker of a tool that is not this repository's earlier release.
_ANOTHER_MARKER = "# Written by acme.hookmgr; do not hand-edit."


def _hook_text(githooks: ModuleType, name: str, marker: str) -> str:
    """The hook as it would read if `marker` were its authorship line, plus a stale
    line so that it differs from what the install writes."""
    body = githooks.hook_body(name, install_target=_INSTALL_TARGET)
    return str(body).replace(CURRENT_MARKER, marker) + "# stale\n"


def _plant(root: Path, name: str, text: str) -> Path:
    hooks = root / ".git" / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    path = hooks / name
    path.write_text(text, encoding="utf-8")
    return path


def _install_argv(root: Path, *extra: str) -> list[str]:
    return ["install", "--root", str(root), "--install-target", _INSTALL_TARGET, *extra]


def _status(githooks: ModuleType, argv: list[str]) -> int:
    """The exit status of the command, whether `main` returns it or argparse raises
    it."""
    try:
        return int(githooks.main(argv))
    except SystemExit as stopped:
        assert isinstance(stopped.code, int)
        return stopped.code


def _no_hook_is_written(root: Path) -> bool:
    return not any((root / ".git" / "hooks" / name).exists() for name in _HOOKS)


# A marker that is not one non-blank line.
_NOT_ONE_LINE = [
    pytest.param("", id="empty"),
    pytest.param(" ", id="a-space"),
    pytest.param("\t", id="a-tab"),
    pytest.param("\n", id="a-line-break"),
    pytest.param("a\nb", id="two-lines"),
    pytest.param("a\n", id="a-trailing-line-break"),
    pytest.param("a\rb", id="a-carriage-return"),
    pytest.param("a\x0bb", id="a-vertical-tab"),
    pytest.param("a\u2028b", id="a-unicode-line-separator"),
]


# ---------------------------------------------------------------------------
# the library
# ---------------------------------------------------------------------------


def test_install_hooks_takes_the_earlier_markers_as_an_optional_keyword() -> None:
    githooks = import_githooks()

    parameters = inspect.signature(githooks.install_hooks).parameters

    assert "earlier_markers" in parameters
    assert parameters["earlier_markers"].kind is inspect.Parameter.KEYWORD_ONLY
    assert parameters["earlier_markers"].default == ()


@pytest.mark.parametrize("function", ["hook_body", "hooks_status"])
def test_a_function_that_only_renders_or_compares_takes_no_earlier_markers(
    function: str,
) -> None:
    githooks = import_githooks()

    parameters = inspect.signature(getattr(githooks, function)).parameters

    assert "earlier_markers" not in parameters


def test_a_hook_carrying_an_earlier_marker_the_caller_gives_is_upgraded(
    tmp_path: Path,
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    hook = _plant(
        root, "pre-commit", _hook_text(githooks, "pre-commit", EARLIER_MARKER)
    )

    written = githooks.install_hooks(
        root, install_target=_INSTALL_TARGET, earlier_markers=(EARLIER_MARKER,)
    )

    assert hook in written
    assert hook.read_text(encoding="utf-8") == githooks.hook_body(
        "pre-commit", install_target=_INSTALL_TARGET
    )
    assert (root / ".git" / "hooks" / "pre-push").is_file()


def test_the_kit_alone_does_not_know_the_marker_an_earlier_release_wrote(
    tmp_path: Path,
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    text = _hook_text(githooks, "pre-commit", EARLIER_MARKER)
    hook = _plant(root, "pre-commit", text)

    with pytest.raises(githooks.GitHooksError, match="not written by gd_kit.githooks"):
        githooks.install_hooks(root, install_target=_INSTALL_TARGET)

    assert hook.read_text(encoding="utf-8") == text
    assert not (root / ".git" / "hooks" / "pre-push").exists()


def test_a_hook_with_a_marker_the_caller_did_not_give_is_a_developers_own(
    tmp_path: Path,
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    text = _hook_text(githooks, "pre-commit", _ANOTHER_MARKER)
    hook = _plant(root, "pre-commit", text)

    with pytest.raises(githooks.GitHooksError, match="not written by gd_kit.githooks"):
        githooks.install_hooks(
            root, install_target=_INSTALL_TARGET, earlier_markers=(EARLIER_MARKER,)
        )

    assert hook.read_text(encoding="utf-8") == text


def test_every_earlier_marker_the_caller_gives_is_recognized(tmp_path: Path) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    planted = {
        "pre-commit": _plant(
            root, "pre-commit", _hook_text(githooks, "pre-commit", EARLIER_MARKER)
        ),
        "pre-push": _plant(
            root, "pre-push", _hook_text(githooks, "pre-push", _ANOTHER_MARKER)
        ),
    }

    githooks.install_hooks(
        root,
        install_target=_INSTALL_TARGET,
        earlier_markers=(EARLIER_MARKER, _ANOTHER_MARKER),
    )

    for name, hook in planted.items():
        assert hook.read_text(encoding="utf-8") == githooks.hook_body(
            name, install_target=_INSTALL_TARGET
        )


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(f"{EARLIER_MARKER} Extra.", id="trailing-text"),
        pytest.param(f"{EARLIER_MARKER} ", id="trailing-space"),
        pytest.param(f"    {EARLIER_MARKER}", id="indented"),
        pytest.param(f"\t{EARLIER_MARKER}", id="tab-indented"),
        pytest.param(EARLIER_MARKER.lower(), id="lowercase"),
        pytest.param(EARLIER_MARKER.removesuffix("."), id="no-full-stop"),
    ],
)
def test_an_earlier_marker_is_compared_as_a_whole_line(
    tmp_path: Path, line: str
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    text = f"#!/usr/bin/env sh\n{line}\nexec make hooks-run\n"
    hook = _plant(root, "pre-commit", text)

    with pytest.raises(githooks.GitHooksError, match="not written by gd_kit.githooks"):
        githooks.install_hooks(
            root, install_target=_INSTALL_TARGET, earlier_markers=(EARLIER_MARKER,)
        )

    assert hook.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("marker", _NOT_ONE_LINE)
def test_a_marker_that_is_not_one_non_blank_line_is_refused_before_anything_is_written(
    tmp_path: Path, marker: str
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    with pytest.raises(githooks.GitHooksError) as raised:
        githooks.install_hooks(
            root,
            install_target=_INSTALL_TARGET,
            earlier_markers=(EARLIER_MARKER, marker),
        )

    message = str(raised.value)
    assert message.startswith("ERROR:")
    assert "earlier marker" in message
    assert "`earlier_markers`" in message
    assert "`--earlier-marker`" in message
    assert _no_hook_is_written(root)


def test_one_string_is_not_a_tuple_of_markers_and_is_refused(tmp_path: Path) -> None:
    """A string is a sequence of one-character lines, each of them a marker.

    The string has no whitespace, so each of its characters would pass as a marker of
    its own: only the refusal of the string itself keeps them out.
    """
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    one_string = "#written-by-an-earlier-writer"

    with pytest.raises(githooks.GitHooksError, match="earlier marker"):
        githooks.install_hooks(
            root, install_target=_INSTALL_TARGET, earlier_markers=one_string
        )

    assert _no_hook_is_written(root)


def _raised_by(call: Callable[[], object]) -> Exception:
    """What `call` raises; a call that raises nothing fails the test on an assertion."""
    try:
        call()
    except Exception as error:
        return error
    raise AssertionError("nothing was raised")


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda: [EARLIER_MARKER], id="a-list"),
        pytest.param(lambda: None, id="none"),
        pytest.param(lambda: (line for line in (EARLIER_MARKER,)), id="a-generator"),
        pytest.param(lambda: {EARLIER_MARKER}, id="a-set"),
    ],
)
def test_earlier_markers_that_are_not_a_tuple_are_refused_before_anything_is_written(
    tmp_path: Path, make: Callable[[], object]
) -> None:
    """Anything but a tuple is refused, one read only once included: the check of the
    markers would use it up and the install would then know none of them."""
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    given = make()

    error = _raised_by(
        lambda: githooks.install_hooks(
            root, install_target=_INSTALL_TARGET, earlier_markers=given
        )
    )

    assert isinstance(error, githooks.GitHooksError), repr(error)
    message = str(error)
    assert message.startswith("ERROR: earlier markers must be a tuple of lines")
    assert type(given).__name__ in message
    assert "`earlier_markers`" in message
    assert _no_hook_is_written(root)


@pytest.mark.parametrize(
    "marker",
    [
        pytest.param(None, id="none"),
        pytest.param(b"# Written by an earlier writer", id="bytes"),
        pytest.param(7, id="an-int"),
    ],
)
def test_an_earlier_marker_that_is_not_a_string_is_refused_before_anything_is_written(
    tmp_path: Path, marker: object
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    error = _raised_by(
        lambda: githooks.install_hooks(
            root,
            install_target=_INSTALL_TARGET,
            earlier_markers=(EARLIER_MARKER, marker),
        )
    )

    assert isinstance(error, githooks.GitHooksError), repr(error)
    message = str(error)
    assert message.startswith("ERROR:")
    assert f"earlier marker {marker!r} is not a string" in message
    assert "`earlier_markers`" in message
    assert _no_hook_is_written(root)


def test_the_refusal_of_a_hook_it_did_not_write_points_at_the_earlier_marker_option(
    tmp_path: Path,
) -> None:
    """A developer's own hook and one an earlier writer left behind read the same to the
    installer, so the refusal says how to tell it the second."""
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    _plant(root, "pre-commit", _hook_text(githooks, "pre-commit", EARLIER_MARKER))

    with pytest.raises(githooks.GitHooksError) as raised:
        githooks.install_hooks(root, install_target=_INSTALL_TARGET)

    message = str(raised.value)
    assert "not written by gd_kit.githooks" in message
    assert "`earlier_markers`" in message
    assert "`--earlier-marker`" in message


def test_a_hook_carrying_an_earlier_marker_reads_as_drift_in_the_check(
    tmp_path: Path,
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    for name in _HOOKS:
        _plant(root, name, _hook_text(githooks, name, EARLIER_MARKER))

    status = githooks.hooks_status(root, install_target=_INSTALL_TARGET)

    assert status == {name: False for name in _HOOKS}


# ---------------------------------------------------------------------------
# the command
# ---------------------------------------------------------------------------


def test_the_option_upgrades_a_hook_that_carries_the_marker_it_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    hook = _plant(
        root, "pre-commit", _hook_text(githooks, "pre-commit", EARLIER_MARKER)
    )

    status = _status(githooks, _install_argv(root, "--earlier-marker", EARLIER_MARKER))

    captured = capsys.readouterr()
    assert status == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [f"installed .git/hooks/{n}" for n in _HOOKS]
    assert hook.read_text(encoding="utf-8") == githooks.hook_body(
        "pre-commit", install_target=_INSTALL_TARGET
    )


def test_the_option_repeats_once_for_each_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    planted = {
        "pre-commit": _plant(
            root, "pre-commit", _hook_text(githooks, "pre-commit", EARLIER_MARKER)
        ),
        "pre-push": _plant(
            root, "pre-push", _hook_text(githooks, "pre-push", _ANOTHER_MARKER)
        ),
    }

    status = _status(
        githooks,
        _install_argv(
            root,
            "--earlier-marker",
            EARLIER_MARKER,
            "--earlier-marker",
            _ANOTHER_MARKER,
        ),
    )

    capsys.readouterr()
    assert status == 0
    for name, hook in planted.items():
        assert hook.read_text(encoding="utf-8") == githooks.hook_body(
            name, install_target=_INSTALL_TARGET
        )


def test_without_the_option_the_earlier_marker_is_refused_with_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)
    text = _hook_text(githooks, "pre-commit", EARLIER_MARKER)
    hook = _plant(root, "pre-commit", text)

    status = _status(githooks, _install_argv(root))

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR:")
    assert "not written by gd_kit.githooks" in captured.err
    assert hook.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("marker", _NOT_ONE_LINE)
def test_a_marker_that_is_not_one_line_is_refused_from_the_command_line_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], marker: str
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    status = _status(githooks, _install_argv(root, f"--earlier-marker={marker}"))

    captured = capsys.readouterr()
    assert status == 2
    assert captured.out == ""
    assert captured.err.startswith("ERROR:")
    assert "earlier marker" in captured.err
    assert "`--earlier-marker`" in captured.err
    assert _no_hook_is_written(root)


def test_the_check_command_takes_no_earlier_marker(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    githooks = import_githooks()
    root = generated_repository(tmp_path)

    status = _status(
        githooks,
        [
            "check",
            "--root",
            str(root),
            "--install-target",
            _INSTALL_TARGET,
            "--earlier-marker",
            EARLIER_MARKER,
        ],
    )

    assert status == 2
    assert "unrecognized arguments: --earlier-marker" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# this repository's make target
# ---------------------------------------------------------------------------


def test_the_install_target_passes_the_earlier_marker_as_one_argument() -> None:
    words = shlex.split(_dry_run_command(_INSTALL_TARGET))

    assert words[-2:] == ["--earlier-marker", EARLIER_MARKER]
    assert words.count("--earlier-marker") == 1


def _run_make(target: str, repository: Path) -> subprocess.CompletedProcess[str]:
    """The real recipe of `target` in a scratch repository, git configured by nothing
    but that repository.

    make runs in `repository`, so that is the checkout the module command acts on, and
    the two source folders the recipe puts on `PYTHONPATH` are named for it explicitly.
    """
    root = find_root(Path(__file__).resolve().parent)
    make = shutil.which("make")
    assert make is not None, "make must be installed on the machine running the suite"
    environment = hermetic_git_env(
        {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "")}
    )
    scripts = root / ".claude" / "plugins" / "devcontainer" / "scripts"
    kit = root / "packages" / "gd-kit" / "src"
    return subprocess.run(
        [
            make,
            "--no-print-directory",
            "-C",
            str(repository),
            "-f",
            str(root / "Makefile"),
            f"DEVCONTAINER_SCRIPTS_DIR={scripts}",
            f"GD_KIT_SRC_DIR={kit}",
            target,
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def test_make_hooks_install_upgrades_a_hook_the_earlier_release_wrote(
    tmp_path: Path,
) -> None:
    githooks = import_githooks()
    repository = generated_repository(tmp_path)
    hook = _plant(
        repository, "pre-commit", _hook_text(githooks, "pre-commit", EARLIER_MARKER)
    )

    installed = _run_make("hooks-install", repository)
    checked = _run_make("hooks-check", repository)

    assert installed.returncode == 0, installed.stderr
    assert hook.read_text(encoding="utf-8") == githooks.hook_body(
        "pre-commit", install_target=_INSTALL_TARGET
    )
    assert checked.returncode == 0, checked.stderr
    assert checked.stdout.splitlines() == [f"{name}: match" for name in _HOOKS]
