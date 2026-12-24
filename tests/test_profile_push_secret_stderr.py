"""What a failed step of the push says, and that it never says a value.

A step that fails names its item and its exit status and quotes the first line of the
container's stderr, or the marker of a withheld text when that line has the shape of a
credential. One step does not quote it: a tool may echo what it was given and
nothing in the push can tell whether this one did, so the `gh` sign-in, whose
`gh auth login --with-token` is given the token, reports its item and its exit status
and no message at all.

Every other step runs the push's own script or a command that is given no value, so the
first line of its stderr is shown. For the write of a credential fragment and of the
git credentials file that holds only because `WRITE_SCRIPT` reads its standard input
with one `cat`, which copies it to a file, so what the script says on stderr is a path,
a mode or an error and never a value. The cases that run the script for real, under
five ways it can fail and with a check that sees the value in any form, are the proof
for the script. The push also relies on `docker exec`, the daemon and the container's
`sh` and tools never printing standard input, which no test runs: a container that made
the script print its input would put the value in the message.

The push has four sources of a value: a keychain fragment, an exported AWS session
fragment, the git credentials file and the `gh` sign-in. The sweep fails every kind of
step of one plan for real, with `gh` replaced by a tool that says what it was given, and
looks for every planted value in the message, the logs, the output and the exception.
"""

from __future__ import annotations

import base64
import logging
import re
import stat
import subprocess
import textwrap
import traceback
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from gd_kit import secrets_scan
from gd_kit.profile.redaction import REDACTED
from gd_kit.profile.render_git import account_identity_path
from profile_push_support import (
    PROJECT,
    FakeContainer,
    a_container,
    a_mac,
    module,
    profile_of,
    said_in,
    sentinel,
)
from profile_support import TEMPLATES

FAILED_EXIT = 7
ECHO = "echoed-from-stdin:"
PERMISSION_DENIED = (
    "sh: 1: cannot create /home/vscode/.hostcreds/EXAMPLE.tmp: Permission denied"
)
LATER_LINE = "a line after the first, which is never quoted"

# What the push is asked to take away, so its plan holds a step of every kind.
GONE_ACCOUNT = "gone-user"
GONE_SECRET = "GONE_SECRET"
GONE_AWS = "gone-aws"

# A `gh` that fails the way a tool that echoes what it was given does: it says its
# standard input first, and says so when it was given none.
ECHOING_GH = (
    "#!/bin/sh\n"
    'given="$(cat)"\n'
    "printf 'gh: %s\\n' \"${given:-nothing was given}\" >&2\n"
    f"exit {FAILED_EXIT}\n"
)

Chosen = Callable[[tuple[str, ...]], bool]
Said = Callable[[str], str]


class _FailingWith:
    """A container whose chosen command fails with `said(stdin)` on stderr and whose
    every other command runs for real."""

    def __init__(self, inner: FakeContainer, chosen: Chosen, said: Said) -> None:
        self.inner = inner
        self.chosen = chosen
        self.said = said

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        if self.chosen(command):
            return subprocess.CompletedProcess(
                list(command), FAILED_EXIT, "", self.said(stdin or "")
            )
        return self.inner(argv, stdin, root=root)


def _write_to(path: str) -> Chosen:
    """The command that writes `path`, which is relative to the home folder or
    absolute."""
    return lambda argv: argv[3:5] == ("write", path)


def _sign_in(argv: tuple[str, ...]) -> bool:
    return argv[:3] == ("gh", "auth", "login")


def _failed_push(
    tmp_path: Path, chosen: Chosen, said: Said
) -> tuple[str, Mapping[str, str]]:
    """The message of a push whose chosen command fails, and every value the Mac
    answered with."""
    push = module("profile_push")
    mac, values = a_mac()
    container = _FailingWith(a_container(tmp_path, values), chosen, said)

    with pytest.raises(push.PushError) as raised:
        push.push(
            profile_of(),
            templates_dir=TEMPLATES,
            keychain_project=PROJECT,
            container=container,
            mac=mac,
        )

    return str(raised.value), values


# The writes whose stderr is shown: three carry a value, and the last carries none.
WRITES = [
    pytest.param(
        _write_to(".hostcreds/EXAMPLE_API_TOKEN.env"),
        "secret EXAMPLE_API_TOKEN",
        id="keychain",
    ),
    pytest.param(
        _write_to(".hostcreds/aws-export-example-dev.env"),
        "aws export example-dev",
        id="aws-session",
    ),
    pytest.param(
        _write_to(".git-credentials"), "git credentials file", id="git-credentials"
    ),
    pytest.param(
        _write_to(".config/git/config"), "git credential config", id="no-value"
    ),
]

# What a tool says when it fails with the token it was given: the token, and the token
# changed so that no comparison of the push with a value it holds would recognize it.
TOOL_SAYS = [
    pytest.param(lambda given: f"{ECHO} {given.strip()}\n", id="the-token"),
    pytest.param(
        lambda given: f"{ECHO} {given.strip()[::-1]}\n", id="the-token-reversed"
    ),
]


@pytest.mark.parametrize(("chosen", "item"), WRITES)
def test_a_failed_write_quotes_the_first_line_of_what_the_script_said(
    tmp_path: Path, chosen: Chosen, item: str
) -> None:
    message, values = _failed_push(
        tmp_path, chosen, lambda _: f"{PERMISSION_DENIED}\n{LATER_LINE}\n"
    )

    assert message == f"{item} failed (exit {FAILED_EXIT}): {PERMISSION_DENIED}"
    assert not said_in(values, message)


def _a_github_token() -> str:
    """A string the GitHub token detector matches, built for this case and never
    stored."""
    prefix = secrets_scan.SAMPLE_PREFIXES["github-token"][0]
    return f"{prefix}{uuid.uuid4().hex}{uuid.uuid4().hex[:8]}"


@pytest.mark.parametrize(("chosen", "item"), WRITES)
@pytest.mark.parametrize(
    "looks_like_a_credential",
    [pytest.param(True, id="a-credential"), pytest.param(False, id="an-error")],
)
def test_a_first_line_in_the_shape_of_a_credential_is_redacted_and_another_quoted(
    tmp_path: Path, chosen: Chosen, item: str, looks_like_a_credential: bool
) -> None:
    token = _a_github_token()
    first = f"error: {token}" if looks_like_a_credential else PERMISSION_DENIED

    message, _ = _failed_push(tmp_path, chosen, lambda _: f"{first}\n{LATER_LINE}\n")

    shown = REDACTED if looks_like_a_credential else PERMISSION_DENIED
    assert message == f"{item} failed (exit {FAILED_EXIT}): {shown}"
    assert token not in message


@pytest.mark.parametrize("said", TOOL_SAYS)
def test_a_failed_gh_sign_in_reports_its_item_and_exit_status_only(
    tmp_path: Path, said: Said
) -> None:
    message, values = _failed_push(tmp_path, _sign_in, said)

    assert re.fullmatch(rf"gh sign-in \S+ failed \(exit {FAILED_EXIT}\)", message), (
        "the sign-in's tool may echo the token, so nothing of what it said is quoted"
    )
    assert ECHO not in message
    assert not said_in(values, message)


class _Kind(NamedTuple):
    """One kind of step of a plan: which steps are of it, whether a value is on their
    standard input, and whether the command is a tool that may echo the value."""

    name: str
    selects: Callable[[Any], bool]
    carries_a_value: bool
    tool_may_echo_value: bool


FRAGMENTS = ".hostcreds/"
AWS_FRAGMENTS = ".hostcreds/aws-export-"
GIT_CREDENTIALS = ".git-credentials"


def _writing(selects: Callable[[str], bool]) -> Callable[[Any], bool]:
    """The write steps whose target path `selects`."""
    return lambda step: step.argv[3:4] == ("write",) and selects(step.argv[4])


def _is_keychain_fragment(path: str) -> bool:
    return path.startswith(FRAGMENTS) and not path.startswith(AWS_FRAGMENTS)


def _is_aws_fragment(path: str) -> bool:
    return path.startswith(AWS_FRAGMENTS)


def _is_git_credentials(path: str) -> bool:
    return path == GIT_CREDENTIALS


def _holds_no_value(path: str) -> bool:
    return not (
        _is_keychain_fragment(path)
        or _is_aws_fragment(path)
        or _is_git_credentials(path)
    )


def _running(*words: str) -> Callable[[Any], bool]:
    """The steps whose command line starts with `words`."""
    return lambda step: step.argv[: len(words)] == words


def _for_script(name: str) -> Callable[[Any], bool]:
    """The steps that run one of the push's own scripts, which names itself `name`."""
    return lambda step: step.argv[3:4] == (name,)


# Every kind of step a plan holds. A step that none of them selects, or that two select,
# fails `test_every_step_of_the_plan_is_of_one_kind_the_sweep_runs`.
KINDS = [
    _Kind("keychain-fragment", _writing(_is_keychain_fragment), True, False),
    _Kind("aws-session-fragment", _writing(_is_aws_fragment), True, False),
    _Kind("git-credentials-file", _writing(_is_git_credentials), True, False),
    _Kind("gh-sign-in", _running("gh", "auth", "login"), True, True),
    _Kind("write-with-no-value", _writing(_holds_no_value), False, False),
    _Kind("gh-sign-out", _running("gh", "auth", "logout"), False, False),
    _Kind("set-mode", _for_script("chmod"), False, False),
    _Kind("remove", _for_script("remove"), False, False),
]


@dataclass(frozen=True)
class _Prepared:
    """The steps of one plan, ready to run, and the container and values behind them."""

    steps: tuple[Any, ...]
    container: FakeContainer
    values: Mapping[str, str]

    def step(self, item: str) -> Any:
        (found,) = [step for step in self.steps if step.item == item]
        return found


def _prepared(tmp_path: Path) -> _Prepared:
    """The prepared steps of a push into an empty container that also holds an account,
    a secret, an AWS session and a file the profile does not declare, so the plan signs
    out, writes every kind of file, signs in, sets a mode and removes."""
    push = module("profile_push")
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    settings = push.settings_for(profile, TEMPLATES)
    empty = module("profile_state").collect(profile, container, settings)
    observed = replace(
        empty,
        gh_accounts=empty.gh_accounts | {GONE_ACCOUNT},
        secrets=empty.secrets | {GONE_SECRET},
        aws_export=empty.aws_export | {GONE_AWS},
        files=empty.files | {account_identity_path(GONE_ACCOUNT)},
    )
    planned = push.plan(profile, observed, settings, PROJECT)
    steps = push.prepare(planned, push.Context(mac, container))
    return _Prepared(steps, container, values)


class _Recording:
    """A container that runs every command for real and keeps what each one said."""

    def __init__(self, inner: FakeContainer) -> None:
        self.inner = inner
        self.done: list[subprocess.CompletedProcess[str]] = []

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        done = self.inner(argv, stdin, root=root)
        self.done.append(done)
        return done


class _EveryStepFails(_Recording):
    """A container in which every step fails for real: the temporary file of a write
    and the target of a removal are folders, a mode is set on a file that is not there,
    and `gh` says what it was given and fails."""

    def __init__(self, inner: FakeContainer) -> None:
        super().__init__(inner)
        tool = inner.root / "bin" / "gh"
        tool.write_text(ECHOING_GH, encoding="utf-8")
        tool.chmod(stat.S_IRWXU)

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        if command[3:4] == ("write",):
            target = self.inner.path(command[4])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.with_name(f"{target.name}.tmp").mkdir(exist_ok=True)
        if command[3:4] == ("remove",):
            self.inner.path(command[4]).mkdir(parents=True, exist_ok=True)
        return super().__call__(argv, stdin, root=root)


def _fails(step: Any, container: _Recording) -> Exception:
    """The `PushError` of running `step` in `container`, which has to fail."""
    push = module("profile_push")
    with pytest.raises(push.PushError) as raised:
        push.run_step(step, container)
    error: Exception = raised.value
    return error


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0]


def _held_by(values: Mapping[str, str], text: str) -> list[str]:
    """The names of the planted values that `text` holds word for word, which is what
    is asked of a standard input and of the echo of a tool that repeats it as it is."""
    return [name for name, value in values.items() if value in text]


def test_every_step_of_the_plan_is_of_one_kind_the_sweep_runs(tmp_path: Path) -> None:
    prepared = _prepared(tmp_path)

    for step in prepared.steps:
        kinds = [kind.name for kind in KINDS if kind.selects(step)]
        assert len(kinds) == 1, f"{step.item} is of the kinds {kinds}"
    for name, value in prepared.values.items():
        assert any(value in (step.stdin or "") for step in prepared.steps), (
            f"the value {name} is on no step's standard input, so nothing plants it"
        )


@pytest.mark.parametrize("kind", KINDS, ids=lambda kind: kind.name)
def test_a_failed_step_leaves_no_value_in_a_message_a_log_or_an_exception(
    tmp_path: Path,
    kind: _Kind,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    prepared = _prepared(tmp_path)
    chosen = [step for step in prepared.steps if kind.selects(step)]
    assert chosen, f"the plan holds no {kind.name} step"
    container = _EveryStepFails(prepared.container)

    for step in chosen:
        planted = _held_by(prepared.values, step.stdin or "")
        assert bool(planted) == kind.carries_a_value, (
            f"{step.item} holds the values {planted} on its standard input"
        )

        error = _fails(step, container)

        said = container.done[-1]
        status = f"{step.item} failed (exit {said.returncode})"
        assert said.returncode != 0 and said.stderr.strip()
        if kind.tool_may_echo_value:
            assert _held_by(prepared.values, said.stderr) == planted, (
                "the tool did say the token it was given, so only the push keeps it out"
            )
            assert str(error) == status
        else:
            assert not said_in(prepared.values, said.stderr)
            assert str(error) == f"{status}: {_first_line(said.stderr)}"
        heard = "\n".join(
            [
                str(error),
                repr(error),
                "".join(traceback.format_exception(error)),
                caplog.text,
                *capsys.readouterr(),
            ]
        )
        assert not said_in(prepared.values, heard)


SECRET_WRITES = [
    pytest.param("secret EXAMPLE_API_TOKEN", id="keychain"),
    pytest.param("aws export example-dev", id="aws-session"),
    pytest.param("git credentials file", id="git-credentials"),
]


@pytest.mark.parametrize("item", SECRET_WRITES)
def test_a_write_that_succeeds_prints_nothing_and_keeps_the_value_in_its_file(
    tmp_path: Path, item: str
) -> None:
    prepared = _prepared(tmp_path)
    step = prepared.step(item)

    done = prepared.container(step.argv, step.stdin, root=step.root)

    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    assert prepared.container.read(step.argv[4]) == step.stdin


# Each way the script can fail while it holds a value on its standard input. Every cause
# is one a file system or an argument produces for any user, so none needs a mode that
# root would ignore.


def _temporary_file_is_a_folder(container: FakeContainer, step: Any) -> Any:
    target = container.path(step.argv[4])
    target.parent.mkdir(parents=True, exist_ok=True)
    target.with_name(f"{target.name}.tmp").mkdir()
    return step


def _folder_is_a_file(container: FakeContainer, step: Any) -> Any:
    container.write("blocked", "")
    name = Path(step.argv[4]).name
    return replace(step, argv=(*step.argv[:4], f"blocked/{name}", *step.argv[5:]))


def _umask_is_refused(container: FakeContainer, step: Any) -> Any:
    return replace(step, argv=(*step.argv[:7], "not-an-umask"))


def _mode_is_refused(container: FakeContainer, step: Any) -> Any:
    return replace(step, argv=(*step.argv[:5], "not-a-mode", *step.argv[6:]))


def _arguments_are_missing(container: FakeContainer, step: Any) -> Any:
    return replace(step, argv=step.argv[:5])


CAUSES = [
    pytest.param(_temporary_file_is_a_folder, id="temporary-file-is-a-folder"),
    pytest.param(_folder_is_a_file, id="folder-is-a-file"),
    pytest.param(_umask_is_refused, id="umask-refused"),
    pytest.param(_mode_is_refused, id="mode-refused"),
    pytest.param(_arguments_are_missing, id="arguments-missing"),
]


@pytest.mark.parametrize("item", SECRET_WRITES)
@pytest.mark.parametrize("cause", CAUSES)
def test_a_write_that_fails_says_no_value_and_its_first_line_is_quoted(
    tmp_path: Path, item: str, cause: Callable[[FakeContainer, Any], Any]
) -> None:
    prepared = _prepared(tmp_path)
    step = cause(prepared.container, prepared.step(item))
    assert _held_by(prepared.values, step.stdin), "the value is on its standard input"
    container = _Recording(prepared.container)

    error = _fails(step, container)

    said = container.done[-1]
    assert said.returncode != 0 and said.stderr.strip(), (
        "the script failed, and said so"
    )
    assert not said_in(prepared.values, said.stderr), (
        "no line of the script's stderr says a value, in any form"
    )
    assert str(error) == (
        f"{item} failed (exit {said.returncode}): {_first_line(said.stderr)}"
    )


# The detector the real-script cases rest on is itself tested, since a detector that
# cannot fail proves nothing: it is fed a value in every form a command may say it, then
# the script is changed to print its input in two of those forms and has to be seen.


def _percent_encoded(value: str) -> str:
    return "".join(f"%{byte:02x}" for byte in value.encode())


def _random_tail(value: str) -> str:
    return value.rsplit("-", 1)[-1]


# A text with the value in it, as each form: every one is built here and not by the
# detector, so the two cannot share a mistake.
FORMS = [
    pytest.param(lambda value: value, id="as-it-is"),
    pytest.param(lambda value: value[::-1], id="reversed"),
    pytest.param(lambda value: value.upper(), id="upper-case"),
    pytest.param(_percent_encoded, id="percent-encoded"),
    pytest.param(lambda value: value.encode().hex(), id="hex"),
    pytest.param(lambda value: base64.b64encode(value.encode()).decode(), id="base64"),
    pytest.param(
        lambda value: base64.b64encode(b"x" + value.encode() + b"tail").decode(),
        id="base64-after-one-byte",
    ),
    pytest.param(
        lambda value: base64.b64encode(b"xy" + value.encode() + b"tail").decode(),
        id="base64-after-two-bytes",
    ),
    pytest.param(
        lambda value: "\n".join(
            textwrap.wrap(base64.b64encode(value.encode()).decode(), 76)
        ),
        id="base64-wrapped-over-lines",
    ),
    pytest.param(lambda value: f"{value[:20]}\n{value[20:]}", id="split-over-lines"),
    pytest.param(lambda value: _random_tail(value)[5:20], id="window-of-the-tail"),
    pytest.param(
        lambda value: _random_tail(value)[::-1][3:18], id="window-of-the-reversed-tail"
    ),
]

ORDINARY_ERRORS = [
    "sh: 1: cannot create /home/vscode/.hostcreds/EXAMPLE.tmp: Permission denied",
    "mkdir: cannot create directory '/home/vscode/.hostcreds': File exists",
    "chmod: invalid mode: 'not-a-mode'",
    "write: line 2: $4: unbound variable",
    "umask: Illegal number: not-an-umask",
    "cat: write error: No space left on device",
]


@pytest.mark.parametrize("form", FORMS)
def test_the_detector_sees_a_value_in_every_form_a_command_may_say_it(
    form: Callable[[str], str],
) -> None:
    values = {"planted": sentinel("detector"), "other": sentinel("other")}

    assert said_in(values, f"cannot write: {form(values['planted'])}\n") == ["planted"]


@pytest.mark.parametrize("line", ORDINARY_ERRORS)
def test_the_detector_says_nothing_of_an_ordinary_error(line: str) -> None:
    values = {"planted": sentinel("detector")}

    assert said_in(values, line) == []


def test_the_detector_refuses_a_value_too_short_to_tell_from_text() -> None:
    with pytest.raises(ValueError, match="too short"):
        said_in({"short": "abc"}, "an error that says abc")


# The script with one command added that prints the whole input in a form a verbatim
# check cannot see: base64 when the mode is refused, reversed when the folder cannot be
# made.
MUTANTS = [
    pytest.param(
        'chmod "$2" "$target.tmp"',
        'if ! chmod "$2" "$target.tmp" 2>/dev/null; then base64 < "$target.tmp" >&2; '
        'chmod "$2" "$target.tmp"; fi',
        _mode_is_refused,
        id="base64-when-the-mode-is-refused",
    ),
    pytest.param(
        'mkdir -p "$directory"',
        'mkdir -p "$directory" || { rev >&2; exit 1; }',
        _folder_is_a_file,
        id="reversed-when-the-folder-cannot-be-made",
    ),
]


@pytest.mark.parametrize("item", SECRET_WRITES)
@pytest.mark.parametrize(("old", "new", "cause"), MUTANTS)
def test_the_detector_sees_a_script_that_prints_its_input_in_another_form(
    tmp_path: Path,
    item: str,
    old: str,
    new: str,
    cause: Callable[[FakeContainer, Any], Any],
) -> None:
    script = module("profile_push").WRITE_SCRIPT
    assert script.count(old) == 1, f"the script has no single {old!r} to change"
    prepared = _prepared(tmp_path)
    step = cause(prepared.container, prepared.step(item))
    step = replace(
        step, argv=(*step.argv[:2], script.replace(old, new), *step.argv[3:])
    )
    container = _Recording(prepared.container)

    container(step.argv, step.stdin, root=step.root)

    said = container.done[-1].stderr
    assert said.strip()
    assert not _held_by(prepared.values, said), (
        "the script prints no copy as it is, so a check for one is blind to it"
    )
    assert said_in(prepared.values, said), "the detector sees what the script printed"
