"""`make ci-git-credentials`: the git sign-in of a CI runner, made from a token read on
stdin.

A push writes the container's `~/.git-credentials` from what the machine's credential
helper says for each account of the profile (`gitcreds.resolve_profile_accounts`). A CI
runner has no keychain and no helper, so a job that builds a profile has to sign git in
first. The target does that from one token, read on standard input and written to one
place: the credential file git's `store` helper reads. These cases plant a sentinel
token and then look at every place it could have gone:

- it is in `~/.git-credentials`, once for each account, and nowhere else under the home
  folder;
- it is on no command line, on no standard input but the target's own, and in no
  environment a command was given, for it was never typed into one;
- it is in no message, whatever the target refuses, and in no line the target prints.

The target also refuses to do anything but sign a fresh runner in: outside GitHub
Actions, or over a credential file that is already there, it fails and leaves every file
as it found it.

The module is imported when a case runs, never when the file is collected, and a case
fails naming it until it exists. The make cases run the real `make` and the real `git
credential fill`, with `HOME` in a folder of the test's own, so what they see is what a
runner would see.
"""

from __future__ import annotations

import errno
import importlib
import io
import os
import shutil
import stat
import subprocess
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import ModuleType

import pytest
from devcontainer_config import gitcreds, hostcreds
from devcontainer_config.profile_checks import git_usernames
from docker_stub import run
from executable_support import MISSING_TOOL_ERRORS
from gd_kit.profile import load_profile
from gd_kit.profile.render_git import CREDENTIALS_PATH, GITHUB_HOST
from gitfixtures import run_cli
from profile_select_support import PROFILES_VARIABLE, profiles_repo, valid_documents
from push_wire_support import ROOT, profile_on_disk
from test_makefile_contract import _phony_targets

_MODULE = "devcontainer_config.ci_signin"

# The variable GitHub Actions sets to "true" on a runner, and the one the workflow gives
# the token.
ACTIONS_VARIABLE = "GITHUB_ACTIONS"
CREDENTIAL_VARIABLE = "GITHUB_TOKEN"

# A value that cannot be mistaken for anything else in a file or a message, and that
# percent encoding leaves as it is, so a search for it finds the credential and nothing
# near it. It is made for the run, as a real token is.
SENTINEL = f"ghs_{uuid.uuid4().hex}"

STORE_HELPER_ARGV = ["git", "config", "--global", "credential.helper", "store"]


def signin_module() -> ModuleType:
    """`devcontainer_config.ci_signin`, imported now; the case fails naming it until
    then."""
    try:
        return importlib.import_module(_MODULE)
    except ModuleNotFoundError as error:
        if error.name != _MODULE:
            raise
        pytest.fail(f"{_MODULE} does not exist yet", pytrace=False)


class Recorder:
    """A runner that records each command it was given, and answers with a fixed
    status."""

    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.calls: list[tuple[list[str], str | None, Mapping[str, str] | None]] = []
        self._returncode = returncode
        self._stderr = stderr

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), stdin, env))
        return subprocess.CompletedProcess(
            list(argv), self._returncode, "", self._stderr
        )

    def everything_given(self) -> str:
        """Every word, standard input and environment value any command was given."""
        parts: list[str] = []
        for argv, stdin, env in self.calls:
            parts.extend(argv)
            parts.append(stdin or "")
            parts.extend((env or {}).values())
        return "\n".join(parts)


def _actions_environment(**extra: str) -> dict[str, str]:
    """What a runner's step has: the Actions flag, and the token the workflow gave the
    step."""
    return {ACTIONS_VARIABLE: "true", CREDENTIAL_VARIABLE: SENTINEL, **extra}


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    return home


def _files_holding(root: Path, text: str) -> list[str]:
    """The files under `root`, relative to it, whose content holds `text`."""
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and text.encode() in path.read_bytes()
    )


def _usernames(profile_file: Path) -> tuple[str, ...]:
    return git_usernames(load_profile(profile_file))


# ---------------------------------------------------------------------------
# the module: what it writes, and where the token goes
# ---------------------------------------------------------------------------


def test_the_credential_file_holds_the_token_once_for_each_account_of_the_profile(
    tmp_path: Path,
) -> None:
    signin = signin_module()
    profile_file = profile_on_disk(tmp_path)
    profile = load_profile(profile_file)
    home = _home(tmp_path)

    done = signin.sign_in(
        profile, SENTINEL, home=home, environ=_actions_environment(), runner=Recorder()
    )

    expected = gitcreds.render_credentials(
        GITHUB_HOST,
        [gitcreds.Account(name, SENTINEL) for name in _usernames(profile_file)],
    )
    target = home / CREDENTIALS_PATH
    assert target.read_text(encoding="utf-8") == expected
    assert target.read_text(encoding="utf-8").count(SENTINEL) == len(
        _usernames(profile_file)
    )
    assert done.path == target
    assert done.usernames == _usernames(profile_file)


def test_the_credential_file_is_private_to_the_runner_user(tmp_path: Path) -> None:
    signin = signin_module()
    home = _home(tmp_path)

    signin.sign_in(
        load_profile(profile_on_disk(tmp_path)),
        SENTINEL,
        home=home,
        environ=_actions_environment(),
        runner=Recorder(),
    )

    assert stat.S_IMODE((home / CREDENTIALS_PATH).stat().st_mode) == 0o600


def test_git_is_pointed_at_the_store_and_no_command_was_given_the_token(
    tmp_path: Path,
) -> None:
    signin = signin_module()
    runner = Recorder()

    signin.sign_in(
        load_profile(profile_on_disk(tmp_path)),
        SENTINEL,
        home=_home(tmp_path),
        environ=_actions_environment(),
        runner=runner,
    )

    assert [argv for argv, _stdin, _env in runner.calls] == [STORE_HELPER_ARGV]
    assert SENTINEL not in runner.everything_given()


@pytest.mark.parametrize(
    "environ",
    [
        pytest.param({}, id="no-flag"),
        pytest.param({ACTIONS_VARIABLE: "false"}, id="flag-false"),
        pytest.param({ACTIONS_VARIABLE: "True"}, id="flag-not-lowercase-true"),
        pytest.param({ACTIONS_VARIABLE: ""}, id="flag-empty"),
    ],
)
def test_it_refuses_outside_github_actions_and_changes_nothing(
    tmp_path: Path, environ: dict[str, str]
) -> None:
    signin = signin_module()
    home = _home(tmp_path)
    runner = Recorder()

    with pytest.raises(signin.SignInError) as refused:
        signin.sign_in(
            load_profile(profile_on_disk(tmp_path)),
            SENTINEL,
            home=home,
            environ={**environ, CREDENTIAL_VARIABLE: SENTINEL},
            runner=runner,
        )

    assert ACTIONS_VARIABLE in str(refused.value)
    assert SENTINEL not in str(refused.value)
    assert list(home.iterdir()) == []
    assert runner.calls == []


def test_it_never_overwrites_a_credential_file_that_is_already_there(
    tmp_path: Path,
) -> None:
    signin = signin_module()
    home = _home(tmp_path)
    existing = home / CREDENTIALS_PATH
    existing.write_bytes(b"https://someone:their-own-secret@example.org\n")
    before = existing.read_bytes()
    runner = Recorder()

    with pytest.raises(signin.SignInError) as refused:
        signin.sign_in(
            load_profile(profile_on_disk(tmp_path)),
            SENTINEL,
            home=home,
            environ=_actions_environment(),
            runner=runner,
        )

    assert CREDENTIALS_PATH in str(refused.value)
    assert SENTINEL not in str(refused.value)
    assert existing.read_bytes() == before
    assert runner.calls == []


@pytest.mark.parametrize(
    "token",
    [
        pytest.param("", id="empty"),
        pytest.param(f"{SENTINEL} {SENTINEL}", id="two-words"),
        pytest.param(f"{SENTINEL}\n{SENTINEL}", id="two-lines"),
        pytest.param(f"{SENTINEL}\t", id="tab"),
        pytest.param(f"{SENTINEL}\n", id="trailing-newline-not-stripped-here"),
        # One word to a pattern that splits on white space, and not printable: a
        # terminal control sequence, a NUL, a zero width space (which no eye sees) and
        # DEL.
        pytest.param(f"{SENTINEL}\x1b[31m", id="escape-sequence"),
        pytest.param(f"{SENTINEL}\x00", id="nul"),
        pytest.param(f"{SENTINEL}\u200b", id="zero-width-space"),
        pytest.param(f"{SENTINEL}\x7f", id="delete"),
    ],
)
def test_it_refuses_a_token_not_one_word_of_printable_characters_and_says_nothing_of_it(
    tmp_path: Path, token: str
) -> None:
    signin = signin_module()
    home = _home(tmp_path)
    runner = Recorder()

    with pytest.raises(signin.SignInError) as refused:
        signin.sign_in(
            load_profile(profile_on_disk(tmp_path)),
            token,
            home=home,
            environ=_actions_environment(),
            runner=runner,
        )

    assert SENTINEL not in str(refused.value)
    assert list(home.iterdir()) == []
    assert runner.calls == []


@pytest.mark.parametrize(
    ("text", "token"),
    [
        pytest.param(f"{SENTINEL}\n", SENTINEL, id="one-newline-stripped"),
        pytest.param(SENTINEL, SENTINEL, id="no-newline"),
        pytest.param(
            f"{SENTINEL}\n\n", f"{SENTINEL}\n", id="only-one-newline-stripped"
        ),
        pytest.param("", "", id="empty"),
    ],
)
def test_the_token_is_what_stdin_holds_less_one_trailing_newline(
    text: str, token: str
) -> None:
    assert signin_module().read_token(io.StringIO(text)) == token


def test_a_failed_git_config_leaves_no_credential_file_and_says_nothing_of_the_token(
    tmp_path: Path,
) -> None:
    signin = signin_module()
    home = _home(tmp_path)
    runner = Recorder(returncode=1, stderr="fatal: could not lock config file")

    with pytest.raises(signin.SignInError) as refused:
        signin.sign_in(
            load_profile(profile_on_disk(tmp_path)),
            SENTINEL,
            home=home,
            environ=_actions_environment(),
            runner=runner,
        )

    assert "could not lock config file" in str(refused.value)
    assert SENTINEL not in str(refused.value)
    assert list(home.iterdir()) == []


def _runner_without_git(
    missing: Callable[[str], Exception],
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A runner for a machine with no git: it raises what a runner raises for a program
    that is not there."""

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        raise missing(argv[0])

    return runner


@pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)
def test_a_runner_with_no_git_is_refused_naming_git_and_leaves_no_credential_file(
    tmp_path: Path, missing: Callable[[str], Exception]
) -> None:
    signin = signin_module()
    home = _home(tmp_path)

    with pytest.raises(signin.SignInError) as refused:
        signin.sign_in(
            load_profile(profile_on_disk(tmp_path)),
            SENTINEL,
            home=home,
            environ=_actions_environment(),
            runner=_runner_without_git(missing),
        )

    assert "git is not on PATH" in str(refused.value)
    assert SENTINEL not in str(refused.value)
    assert list(home.iterdir()) == []


def test_a_home_folder_that_is_not_there_is_refused_naming_the_file_and_runs_nothing(
    tmp_path: Path,
) -> None:
    signin = signin_module()
    home = tmp_path / "no-such-home"
    runner = Recorder()

    with pytest.raises(signin.SignInError) as refused:
        signin.sign_in(
            load_profile(profile_on_disk(tmp_path)),
            SENTINEL,
            home=home,
            environ=_actions_environment(),
            runner=runner,
        )

    assert f"cannot create {home / CREDENTIALS_PATH}" in str(refused.value)
    assert SENTINEL not in str(refused.value)
    assert runner.calls == []


def test_a_credential_file_that_cannot_be_written_is_removed_and_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signin = signin_module()
    home = _home(tmp_path)
    runner = Recorder()

    def a_full_disk(
        descriptor: int, *_arguments: str, **_options: str
    ) -> io.TextIOWrapper:
        os.close(descriptor)
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(os, "fdopen", a_full_disk)

    with pytest.raises(signin.SignInError) as refused:
        signin.sign_in(
            load_profile(profile_on_disk(tmp_path)),
            SENTINEL,
            home=home,
            environ=_actions_environment(),
            runner=runner,
        )

    assert os.strerror(errno.ENOSPC) in str(refused.value)
    assert SENTINEL not in str(refused.value)
    assert list(home.iterdir()) == []
    assert runner.calls == []


# ---------------------------------------------------------------------------
# the command: stdin in, a path and names out
# ---------------------------------------------------------------------------


def _cli(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    profile_file: Path,
    *,
    stdin: str,
    on_actions: bool = True,
) -> int:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(CREDENTIAL_VARIABLE, SENTINEL)
    if on_actions:
        monkeypatch.setenv(ACTIONS_VARIABLE, "true")
    else:
        monkeypatch.delenv(ACTIONS_VARIABLE, raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return run_cli(
        monkeypatch, ROOT, ["ci-git-credentials", "--profile-file", str(profile_file)]
    )


def test_the_command_reads_the_token_on_stdin_and_prints_only_the_path_and_the_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signin_module()
    profile_file = profile_on_disk(tmp_path)
    home = _home(tmp_path)
    runner = Recorder()
    monkeypatch.setattr(hostcreds, "subprocess_runner", runner)

    code = _cli(monkeypatch, home, profile_file, stdin=f"{SENTINEL}\n")

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert SENTINEL not in captured.out + captured.err
    assert str(home / CREDENTIALS_PATH) in captured.out
    for username in _usernames(profile_file):
        assert username in captured.out
    assert _files_holding(home, SENTINEL) == [CREDENTIALS_PATH]
    assert SENTINEL not in runner.everything_given()


def test_the_command_refuses_outside_github_actions_with_an_error_and_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    signin_module()
    home = _home(tmp_path)
    monkeypatch.setattr(hostcreds, "subprocess_runner", Recorder())

    code = _cli(
        monkeypatch,
        home,
        profile_on_disk(tmp_path),
        stdin=f"{SENTINEL}\n",
        on_actions=False,
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.startswith("ERROR:")
    assert ACTIONS_VARIABLE in captured.err
    assert SENTINEL not in captured.out + captured.err
    assert list(home.iterdir()) == []


# ---------------------------------------------------------------------------
# make: the real target over a real profiles repository, a real git, a home of its own
# ---------------------------------------------------------------------------


def _git_available() -> str:
    git = shutil.which("git")
    assert git is not None, (
        "git must be installed on the machine running this test suite"
    )
    return git


def _runner_environment(
    home: Path, profiles: Path | None, **extra: str
) -> dict[str, str]:
    """The environment of one step on a runner: its home, its PATH and what the case
    adds.

    Git is configured by the home folder alone, so nothing of the session decides what
    it does.
    """
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        **extra,
    }
    if profiles is not None:
        environment[PROFILES_VARIABLE] = str(profiles)
    return environment


def _make_sign_in(
    environment: Mapping[str, str], *arguments: str, stdin: str
) -> subprocess.CompletedProcess[str]:
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    return run(
        [
            make,
            "--no-print-directory",
            "-C",
            str(ROOT),
            "ci-git-credentials",
            *arguments,
        ],
        environment,
        cwd=ROOT,
        stdin=stdin,
    )


def test_make_signs_git_in_so_that_git_credential_fill_answers_with_the_token(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents("demo"))
    profile_file = root / "profiles" / "demo" / "profile.json"
    home = _home(tmp_path)
    environment = _runner_environment(
        home, root, **{ACTIONS_VARIABLE: "true", CREDENTIAL_VARIABLE: SENTINEL}
    )

    done = _make_sign_in(environment, "PROFILE=demo", stdin=f"{SENTINEL}\n")

    assert done.returncode == 0, done.stderr
    assert SENTINEL not in done.stdout + done.stderr
    assert _files_holding(home, SENTINEL) == [CREDENTIALS_PATH]
    default = _usernames(profile_file)[0]
    answered = run(
        [_git_available(), "credential", "fill"],
        _runner_environment(home, None),
        cwd=home,
        stdin=f"protocol=https\nhost={GITHUB_HOST}\nusername={default}\n\n",
    )
    assert answered.returncode == 0, answered.stderr
    assert f"password={SENTINEL}" in answered.stdout.splitlines()
    assert f"username={default}" in answered.stdout.splitlines()


def test_make_refuses_outside_github_actions_and_writes_nothing(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("demo"))
    home = _home(tmp_path)

    done = _make_sign_in(
        _runner_environment(home, root, **{CREDENTIAL_VARIABLE: SENTINEL}),
        "PROFILE=demo",
        stdin=f"{SENTINEL}\n",
    )

    assert done.returncode != 0
    assert ACTIONS_VARIABLE in done.stderr
    assert SENTINEL not in done.stdout + done.stderr
    assert list(home.iterdir()) == []


def test_the_target_is_phony_so_a_file_of_its_name_cannot_turn_it_into_a_no_op() -> (
    None
):
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "ci-git-credentials" in _phony_targets(makefile)


def test_make_refuses_without_a_profile_and_writes_nothing(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("demo"))
    home = _home(tmp_path)

    done = _make_sign_in(
        _runner_environment(
            home, root, **{ACTIONS_VARIABLE: "true", CREDENTIAL_VARIABLE: SENTINEL}
        ),
        stdin=f"{SENTINEL}\n",
    )

    assert done.returncode != 0
    assert "PROFILE" in done.stderr
    assert SENTINEL not in done.stdout + done.stderr
    assert list(home.iterdir()) == []
