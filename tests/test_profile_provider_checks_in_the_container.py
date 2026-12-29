"""`make verify-container` checks that the container user's login shell exports the key
a Claude provider reads, and that the exported AWS session of a Bedrock profile has not
expired.

A push writes `~/.hostcreds/<NAME>.env` and the startup block that postCreate appends to
`~/.bashrc` and `~/.zshenv` sources it, so a `PASS` of the file check says the file is
there and not that a shell exports what is in it. The three providers that read a key
(`anthropic-api-key`, `zai`, `openrouter`) fail at the first request when the variable
their `apiKeyHelper` prints is not set, and a `bedrock` profile fails when the session
in its fragment has run out, which the fragment itself answers with one line on a
login's standard error and no export. These cases pin each way the two checks end.

The login shell here is real. A container in a folder (`tests/profile_push_support.py`)
hands `bash -lic` and `zsh -lic` to the real shell over the startup files that
`install_startup` writes, the real startup block among them, and the fragments are the
ones a push writes, so what a case reads is what the block exports under that shell. The
key of each case is generated for the run and searched for in every line, log, command
line and answer.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from devcontainer_config import hostcreds
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.profile_checks import fragment_path
from devcontainer_config.profile_state import ContainerRunner
from gd_kit.profile import Profile
from profile_push_support import (
    SHIPPED_TEMPLATES,
    CheckAnswering,
    FakeContainer,
    FakeMac,
    ToolsOnPath,
    ToolStandingIn,
    VerifyReported,
    a_container,
    a_failing_tool,
    a_mac,
    a_profile_using,
    bash_before_4,
    install_startup,
    module,
    profile_of,
    push_profile,
    said_in,
    sentinel,
    verify_profile,
)
from profile_support import TEMPLATES, fixture_document, profile_module
from push_wire_support import Wire, profile_on_disk, run_profile_command

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "PROFILE_PROVIDER_CHECKS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

PROVIDER_SECRETS: Mapping[str, str] = profile_module("model").PROVIDER_SECRETS
KEY_PROVIDERS = tuple(PROVIDER_SECRETS)
SHELLS = ("bash", "zsh")

AWS_PROFILE = "example-dev"
NAME = "demo"
FRAGMENT = ".hostcreds/aws-export-example-dev.env"
SHOWN_FRAGMENT = f"~/{FRAGMENT}"
VERIFY = "profile-verify"
PUSH = "profile-push"

# The name each check gives its script, which is how a case finds its command.
KEY_SCRIPT = "login-shell-key-check"
SESSION_SCRIPT = "session-expiry-check"

# What each check says when it cannot run, and the status of each way it cannot.
NO_LOGIN_SHELL = "could not be checked: the container user has no login shell"
NOT_UNDERSTOOD = "could not be checked: the container's answer was not understood"
NO_KEY_TOOL = "could not be checked: the container lacks getent, id, cut or sh"
NO_LOGIN_SHELL_STATUS = 21
KEY_TOOL_STATUS = 41
SHELL_STATUS = 42
SHELL_DID_NOT_RUN = (
    f"could not be checked (the check exited {SHELL_STATUS}): the login shell did not "
    "run the probe to its end"
)
SESSION_TOOLS = ("date", "awk", "tr", "cmp")
NO_SESSION_TOOL = "could not be checked: the container lacks date, awk, tr or cmp"
SESSION_TOOL_STATUS = 51
AWK_STATUS = 56
CLOCK_STATUS = 57
NOT_A_FILE = f"could not be checked: {SHOWN_FRAGMENT} is not a readable file"
NO_EXPIRY_LINE = (
    f"could not be checked: {SHOWN_FRAGMENT} has no expiry line, so when the session "
    "ends is not known"
)
SEVERAL_EXPIRY_LINES = (
    f"could not be checked: {SHOWN_FRAGMENT} has more than one expiry line"
)
BAD_EPOCH = (
    f"could not be checked: the expiry line of {SHOWN_FRAGMENT} holds no epoch this "
    "check can read"
)
AWK_FAILED = (
    f"could not be checked (the check exited {AWK_STATUS}): awk failed in the container"
)
DATE_FAILED = (
    f"could not be checked (the check exited {CLOCK_STATUS}): date failed in the "
    "container"
)
EXPIRED = (
    f"the session in {SHOWN_FRAGMENT} has expired: run make push-creds "
    f"PROFILE={NAME} to replace it"
)

# The most an epoch the fragment's renderer can write has: the last second of year 9999.
FAR_FUTURE = int(datetime.max.replace(microsecond=0, tzinfo=UTC).timestamp())


def _key_item(variable: str) -> str:
    return f"login shell exports {variable}"


def _session_item(aws_profile: str = AWS_PROFILE) -> str:
    return f"aws export {aws_profile} unexpired"


def _not_set(variable: str, provider: str) -> str:
    return (
        f"{variable} is not set in the container user's login shell, which the "
        f"{provider} provider reads as its key"
    )


def _outcome(report: VerifyReported, item: str) -> str | None:
    """None when `item` passed, and its problem when it failed.

    The item is in the report once, as a pass or as a failure, or this fails.
    """
    failed = [found.problem for found in report.findings if found.item == item]
    asked = len(failed) + report.passed.count(item)
    assert asked == 1, f"{item!r} is in the report {asked} times: {report.lines()}"
    return failed[0] if failed else None


def _absent(report: VerifyReported, item: str) -> bool:
    """True when the report says nothing of `item`, as a pass or as a failure."""
    return item not in report.passed and item not in [
        found.item for found in report.findings
    ]


@dataclass(frozen=True)
class World:
    """A profile pushed into a container, the Mac that answered, and the key it was
    given."""

    profile: Profile
    container: FakeContainer
    mac: FakeMac
    key: str


def _world(
    root: Path,
    provider: str,
    *,
    login_shell: str = "bash",
    block: bool = True,
    noise: Sequence[str] = (),
    after: Sequence[str] = (),
    environment: dict[str, str] | None = None,
) -> World:
    """`provider`'s profile, pushed into a container whose startup files are those of
    `login_shell`, with the startup block unless `block` is False, and the shell of
    `after` run once the block has exported what it exports."""
    key = sentinel("provider-key")
    mac, values = a_mac(with_any_service=key)
    container = a_container(
        root, values, login_shell=login_shell, environment=environment
    )
    install_startup(container, block=block, noise=noise, after=after)
    profile = a_profile_using(provider)
    push_profile(profile, container, mac, templates_dir=SHIPPED_TEMPLATES)
    return World(profile, container, mac, key)


def _verify(world: World, container: ContainerRunner | None = None) -> VerifyReported:
    """What `verify` finds in the world's container, or in `container` that stands in
    for it."""
    return verify_profile(
        world.profile,
        world.container if container is None else container,
        templates_dir=SHIPPED_TEMPLATES,
    )


def _variable(provider: str) -> str:
    return PROVIDER_SECRETS[provider]


def _secret_fragment(provider: str) -> str:
    return f".hostcreds/{_variable(provider)}.env"


# ---------------------------------------------------------------------------
# a provider that reads a key: the login shell exports it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("provider", KEY_PROVIDERS)
def test_a_key_the_login_shell_exports_passes(
    tmp_path: Path, provider: str, shell: str
) -> None:
    world = _world(tmp_path, provider, login_shell=shell)

    report = _verify(world)

    assert _outcome(report, _key_item(_variable(provider))) is None
    assert f"PASS {_key_item(_variable(provider))}" in report.lines()
    assert report.ok, report.lines()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("provider", KEY_PROVIDERS)
def test_a_key_no_login_shell_exports_is_a_finding_naming_the_variable_and_provider(
    tmp_path: Path, provider: str, shell: str
) -> None:
    """The fragment is in the container and the startup block that sources it is not,
    which is a container whose postCreate never ran."""
    world = _world(tmp_path, provider, login_shell=shell, block=False)
    assert world.container.path(_secret_fragment(provider)).is_file()

    report = _verify(world)

    problem = _outcome(report, _key_item(_variable(provider)))
    assert problem == _not_set(_variable(provider), provider)
    assert f"FAIL {_key_item(_variable(provider))}: {problem}" in report.lines()
    assert world.key not in "\n".join(report.lines())


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("provider", KEY_PROVIDERS)
def test_a_key_that_is_exported_empty_is_a_finding(
    tmp_path: Path, provider: str, shell: str
) -> None:
    """A file that is not empty and exports nothing is what a `printenv` would print a
    blank line for."""
    world = _world(tmp_path, provider, login_shell=shell)
    world.container.write(
        _secret_fragment(provider), f"export {_variable(provider)}=''\n"
    )

    report = _verify(world)

    assert _outcome(report, _key_item(_variable(provider))) == _not_set(
        _variable(provider), provider
    )


def test_a_key_that_only_a_shell_that_is_not_a_login_one_has_is_a_finding(
    tmp_path: Path,
) -> None:
    """`BASH_ENV`, which `shell.env` is named in, is read by a `bash -c` and not by a
    login shell, so a key set there reaches a plain exec and not a person's terminal."""
    variable = _variable("zai")
    environment = {"BASH_ENV": str(tmp_path / "home" / ".bash-env")}
    world = _world(tmp_path, "zai", block=False, environment=environment)
    world.container.write(".bash-env", f"export {variable}='{world.key}'\n")
    bash = shutil.which("bash")
    assert bash is not None
    seen_by_a_plain_exec = world.container([bash, "-c", f'[ -n "${{{variable}:-}}" ]'])
    assert seen_by_a_plain_exec.returncode == 0, "the case does not export the key"

    report = _verify(world)

    assert _outcome(report, _key_item(variable)) == _not_set(variable, "zai")


def test_a_bash_older_than_4_is_refused_and_the_message_says_which_one_was_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer of the key check travels on a descriptor the login shell is handed,
    and bash 3.2, the one that macOS ships, closes it under `-lic`, so every case of
    `bash` here would fail with a message about the check and not about the machine."""
    folder = tmp_path / "old-bash"
    folder.mkdir()
    old = folder / "bash"
    old.write_text("#!/bin/sh\nprintf '3\\n'\n", encoding="utf-8")
    old.chmod(0o755)
    _, values = a_mac()
    monkeypatch.setenv("PATH", str(folder))

    with pytest.raises(AssertionError) as raised:
        a_container(tmp_path / "root", values, login_shell="bash")

    said = str(raised.value)
    assert str(old) in said, "the message does not say which bash it found"
    assert "3" in said
    assert "first on PATH" in said


def test_the_login_shell_the_check_starts_is_an_interactive_one(
    tmp_path: Path,
) -> None:
    """The startup block is the end of `~/.bashrc`, and a `~/.bashrc` stops at its first
    lines for a shell that is not interactive, as a stock Ubuntu one does. A login shell
    that was not interactive would never reach the block, so the check starts it as
    `userEnvProbe: loginInteractiveShell` does."""
    variable = _variable("zai")
    world = _world(tmp_path, "zai", login_shell="bash")
    bash = shutil.which("bash")
    assert bash is not None
    not_interactive = world.container([bash, "-lc", f'[ -n "${{{variable}:-}}" ]'])
    interactive = world.container([bash, "-lic", f'[ -n "${{{variable}:-}}" ]'])
    assert not_interactive.returncode != 0, "the block is read by a login that is not"
    assert interactive.returncode == 0, "the block is not read by an interactive login"

    assert _outcome(_verify(world), _key_item(variable)) is None


NOISE = (
    "ZAI_API_KEY",
    "set",
    "ZAI_API_KEY is set",
    "unset",
    "exported ZAI_API_KEY",
    "found ZAI_API_KEY",
)


@pytest.mark.parametrize("shell", SHELLS)
def test_what_a_login_shell_prints_is_not_read_as_the_key_being_set(
    tmp_path: Path, shell: str
) -> None:
    """A message of the day or a notice from a profile script comes out of the shell
    before the probe's own answer, and the name of the variable and the word `set` in
    it say nothing."""
    world = _world(tmp_path, "zai", login_shell=shell, block=False, noise=NOISE)

    report = _verify(world)

    assert _outcome(report, _key_item("ZAI_API_KEY")) == _not_set("ZAI_API_KEY", "zai")


@pytest.mark.parametrize("shell", SHELLS)
def test_a_key_the_login_shell_exports_passes_whatever_the_login_prints(
    tmp_path: Path, shell: str
) -> None:
    world = _world(tmp_path, "zai", login_shell=shell, noise=NOISE)

    assert _outcome(_verify(world), _key_item("ZAI_API_KEY")) is None


def test_a_login_shell_that_prints_the_answer_itself_does_not_answer(
    tmp_path: Path,
) -> None:
    """A shell that prints `set` and ends well without running the probe leaves the
    check with no answer, which is never a pass."""
    world = _world(tmp_path, "zai", block=False)
    shell = world.container.root / "bin" / "talkative-shell"
    shell.write_text("#!/bin/sh\necho set\necho ZAI_API_KEY\n", encoding="utf-8")
    shell.chmod(0o700)
    getent = world.container.root / "bin" / "getent"
    getent.write_text(
        f'#!/bin/sh\nprintf \'%s:x:1000:1000::/home/%s:{shell}\\n\' "$2" "$2"\n',
        encoding="utf-8",
    )

    report = _verify(world)

    assert _outcome(report, _key_item("ZAI_API_KEY")) == NOT_UNDERSTOOD


@pytest.mark.parametrize("login", ["/bin/false", "/usr/bin/true"])
def test_a_login_shell_that_ends_without_an_answer_is_not_a_pass(
    tmp_path: Path, login: str
) -> None:
    world = _world(tmp_path, "zai", block=False)
    getent = world.container.root / "bin" / "getent"
    getent.write_text(
        f'#!/bin/sh\nprintf \'%s:x:1000:1000::/home/%s:{login}\\n\' "$2" "$2"\n',
        encoding="utf-8",
    )

    report = _verify(world)

    expected = SHELL_DID_NOT_RUN if login == "/bin/false" else NOT_UNDERSTOOD
    assert _outcome(report, _key_item("ZAI_API_KEY")) == expected


# ---------------------------------------------------------------------------
# where a finding goes, and when the check says nothing
# ---------------------------------------------------------------------------


def test_a_key_that_is_not_exported_is_one_that_only_a_rebuild_applies(
    tmp_path: Path,
) -> None:
    """The fragment is in the container, so a push has nothing to add: what is missing
    is the startup block, which postCreate writes when the container is built."""
    world = _world(tmp_path, "zai", block=False)

    report = _verify(world)

    item = _key_item("ZAI_API_KEY")
    assert [found.item for found in report.findings] == [item]
    assert report.findings[0].rebuild
    assert report.remedy_lines(NAME) == (
        f"For {item}: only a rebuild applies it, then check again:",
        f"  make rebuild PROFILE={NAME}",
        f"  make verify-container PROFILE={NAME}",
    )


@pytest.mark.parametrize("damage", ["missing", "empty", "mode"])
@pytest.mark.parametrize("provider", KEY_PROVIDERS)
def test_a_key_whose_file_check_failed_is_not_a_second_finding(
    tmp_path: Path, provider: str, damage: str
) -> None:
    """A fragment that is missing, empty or of the wrong mode is one finding, the
    file's, and a push fixes it. The shell's answer about the same file would be a
    second finding with a remedy that does not apply."""
    world = _world(tmp_path, provider, block=False)
    path = world.container.path(_secret_fragment(provider))
    if damage == "missing":
        path.unlink()
    elif damage == "empty":
        path.write_text("", encoding="utf-8")
    else:
        path.chmod(0o644)

    report = _verify(world)

    item = f"secret {_variable(provider)}"
    assert [found.item for found in report.findings] == [item]
    assert _absent(report, _key_item(_variable(provider)))
    assert report.remedy_lines(NAME) == (
        f"For {item}: push the profile again, then check again:",
        f"  make push-creds PROFILE={NAME}",
        f"  make verify-container PROFILE={NAME}",
    )


def test_a_file_that_is_not_the_keys_own_leaves_the_key_finding_in_the_report(
    tmp_path: Path,
) -> None:
    """The check of a fragment is left out only when the file check of that same
    fragment failed. A different file that is gone does not hide it."""
    world = _world(tmp_path, "zai", block=False)
    world.container.path(".git-credentials").unlink()

    report = _verify(world)

    items = [found.item for found in report.findings]
    assert module("profile_checks").ITEM_GIT_CREDENTIALS in items, items
    assert _key_item("ZAI_API_KEY") in items, items


def test_a_file_that_is_not_the_sessions_own_leaves_the_session_finding_in_the_report(
    tmp_path: Path,
) -> None:
    world = _bedrock_world(tmp_path)
    _ends_at(world, _now() - 3600)
    world.container.path(".git-credentials").unlink()

    report = _verify(world)

    items = [found.item for found in report.findings]
    assert module("profile_checks").ITEM_GIT_CREDENTIALS in items, items
    assert _session_item() in items, items


def test_the_providers_that_read_a_key_are_the_three_the_page_names() -> None:
    """The cases of a key provider are built from the table of the code, so a table that
    came out empty would leave them with nothing to run and nothing to fail."""
    assert sorted(KEY_PROVIDERS) == ["anthropic-api-key", "openrouter", "zai"]


@pytest.mark.parametrize("ending", ["", "exit 3"], ids=["the shell goes on", "it ends"])
@pytest.mark.parametrize("shell", SHELLS)
def test_a_key_that_a_startup_script_prints_itself_reaches_no_finding(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, shell: str, ending: str
) -> None:
    """A startup script that echoes its environment puts the key on the shell's standard
    output and on its standard error. Neither is read, and a shell that ends there is a
    check that could not run, whose sentence holds no word of what the shell said."""
    world = _world(
        tmp_path,
        "zai",
        login_shell=shell,
        after=['echo "$ZAI_API_KEY"', 'echo "$ZAI_API_KEY" >&2', ending],
    )
    caplog.set_level(logging.DEBUG)

    report = _verify(world)

    outcome = _outcome(report, _key_item("ZAI_API_KEY"))
    assert outcome == (SHELL_DID_NOT_RUN if ending else None)
    heard = "\n".join(
        [*report.lines(), *report.remedy_lines(NAME), repr(report), caplog.text]
    )
    assert not said_in({"the key": world.key}, heard)


# What a script ends with and prints, and the sentence of it: every way a check can end
# in a finding other than the one its question is asked for.
KEY_COULD_NOT_BE_CHECKED = [
    (NO_LOGIN_SHELL_STATUS, "", NO_LOGIN_SHELL),
    (KEY_TOOL_STATUS, "", NO_KEY_TOOL),
    (SHELL_STATUS, "", SHELL_DID_NOT_RUN),
    (0, "soon\n", NOT_UNDERSTOOD),
    (7, "", "could not be checked (the check exited 7)"),
    # A program that says what a pass says and then ends badly is not a pass.
    (7, "set\n", "could not be checked (the check exited 7)"),
]
SESSION_COULD_NOT_BE_CHECKED = [
    (NO_LOGIN_SHELL_STATUS, "", "could not be checked (the check exited 21)"),
    (SESSION_TOOL_STATUS, "", NO_SESSION_TOOL),
    (52, "", NOT_A_FILE),
    (53, "", NO_EXPIRY_LINE),
    (54, "", SEVERAL_EXPIRY_LINES),
    (55, "", BAD_EPOCH),
    (AWK_STATUS, "", AWK_FAILED),
    (CLOCK_STATUS, "", DATE_FAILED),
    (0, "soon\n", NOT_UNDERSTOOD),
    (7, "", "could not be checked (the check exited 7)"),
    (7, "epoch 100\nnow 50\n", "could not be checked (the check exited 7)"),
    # The one word that passes a fragment with no expiry is that word, whole, and
    # nothing else with it.
    (0, "static", NOT_UNDERSTOOD),
    (0, "static\nepoch 100\nnow 50\n", NOT_UNDERSTOOD),
    (58, "", "could not be checked (the check exited 58)"),
    (58, "static\n", "could not be checked (the check exited 58)"),
]


@pytest.mark.parametrize(
    ("status", "answer", "sentence"),
    KEY_COULD_NOT_BE_CHECKED,
    ids=[sentence for _, _, sentence in KEY_COULD_NOT_BE_CHECKED],
)
def test_a_key_check_that_could_not_be_made_is_one_that_only_a_rebuild_applies(
    tmp_path: Path, status: int, answer: str, sentence: str
) -> None:
    """Whichever way the check could not be made, the fragment is in the container and
    a push has nothing to write for it: what is missing is in the image or in what the
    container was built with."""
    world = _world(tmp_path, "zai")

    report = _verify(world, CheckAnswering(world.container, KEY_SCRIPT, status, answer))

    item = _key_item("ZAI_API_KEY")
    assert _outcome(report, item) == sentence
    assert [found.rebuild for found in report.findings] == [True]
    assert report.remedy_lines(NAME) == (
        f"For {item}: only a rebuild applies it, then check again:",
        f"  make rebuild PROFILE={NAME}",
        f"  make verify-container PROFILE={NAME}",
    )


@pytest.mark.parametrize(
    ("status", "answer", "sentence"),
    SESSION_COULD_NOT_BE_CHECKED,
    ids=[sentence for _, _, sentence in SESSION_COULD_NOT_BE_CHECKED],
)
def test_a_session_check_that_could_not_be_made_is_one_that_a_push_writes_again(
    tmp_path: Path, status: int, answer: str, sentence: str
) -> None:
    """A push writes the fragment whole from the session this machine holds, which is
    what most of these ways of ending are about, and its group is the one the checks of
    the other files are in."""
    world = _bedrock_world(tmp_path)

    report = _verify(
        world, CheckAnswering(world.container, SESSION_SCRIPT, status, answer)
    )

    item = _session_item()
    assert _outcome(report, item) == sentence
    assert [found.rebuild for found in report.findings] == [False]
    assert report.remedy_lines(NAME) == (
        f"For {item}: push the profile again, then check again:",
        f"  make push-creds PROFILE={NAME}",
        f"  make verify-container PROFILE={NAME}",
    )


def test_a_provider_that_reads_no_key_and_no_session_adds_no_check(
    tmp_path: Path,
) -> None:
    """The default provider signs in interactively, and a profile always names one, so
    there is no profile that names none. The fixture profile still declares
    `ZAI_API_KEY` and exports an AWS session, and neither is a check of its own when no
    provider reads it, so the report holds what it held before the checks existed."""
    profile = profile_of()
    assert profile.claude.provider == profile_module("model").CLAUDE_PROVIDERS[0]
    mac, values = a_mac()
    container = a_container(tmp_path, values, login_shell="bash")
    install_startup(container)
    push_profile(profile, container, mac)
    checks = module("profile_checks")
    settings = module("profile_push").settings_for(profile, TEMPLATES)
    declared, _ = checks.run_checks(
        checks.declared_checks(profile, settings), container
    )
    tokens, _ = checks.run_checks(
        module("profile_tokens").token_checks(profile), container
    )
    bundles, _ = checks.run_checks(checks.bundle_checks(profile), container)

    report = verify_profile(profile, container)

    assert report.passed == (*declared, *tokens, *bundles)
    assert report.ok, report.lines()


@pytest.mark.parametrize("provider", [*KEY_PROVIDERS, "bedrock"])
def test_a_provider_that_reads_a_key_or_a_session_adds_exactly_one_check(
    tmp_path: Path, provider: str
) -> None:
    world = _world(tmp_path, provider)
    default = profile_of()
    plain_mac, plain_values = a_mac()
    plain = a_container(tmp_path / "plain", plain_values)
    push_profile(default, plain, plain_mac)
    baseline = set(verify_profile(default, plain).passed)

    added = set(_verify(world).passed) - baseline

    expected = (
        _session_item() if provider == "bedrock" else _key_item(_variable(provider))
    )
    assert expected in added
    assert {
        item for item in added if item.startswith(("login shell", "aws export"))
    } == {expected}


# ---------------------------------------------------------------------------
# the key never leaves the container
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("exported", [True, False], ids=["exported", "not exported"])
def test_no_value_reaches_a_line_a_log_a_command_line_or_a_tools_answer(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    shell: str,
    exported: bool,
) -> None:
    world = _world(tmp_path, "zai", login_shell=shell, block=exported)
    caplog.set_level(logging.DEBUG)
    before = len(world.container.calls)

    report = _verify(world)

    ran = world.container.calls[before:]
    keyed = [call for call in ran if call.argv[3:4] == (KEY_SCRIPT,)]
    assert len(keyed) == 1, "the check did not run"
    heard = "\n".join(
        [
            *report.lines(),
            *report.remedy_lines(NAME),
            repr(report),
            caplog.text,
            *(
                " ".join(call.argv) + (call.stdin or "") + call.stdout + call.stderr
                for call in ran
            ),
        ]
    )
    assert not said_in({"the key": world.key}, heard)
    assert "ZAI_API_KEY" in " ".join(keyed[0].argv), "the check names the variable"


def test_the_check_prints_neither_the_variable_nor_a_helper_that_would(
    tmp_path: Path,
) -> None:
    """The shell is asked whether the variable is set, with a test and not an echo, and
    `printenv` is the helper of the provider's template and not of this check."""
    world = _world(tmp_path, "zai")
    before = len(world.container.calls)

    _verify(world)

    program = " ".join(
        " ".join(call.argv)
        for call in world.container.calls[before:]
        if call.argv[3:4] == (KEY_SCRIPT,)
    )
    assert program
    assert "printenv" not in program
    assert not re.search(r"(echo|printf)[^\n]*\$\{?value", program)
    assert not re.search(r"(echo|printf)[^\n]*\$\{?ZAI_API_KEY", program)


# ---------------------------------------------------------------------------
# a check that cannot run says so, and never passes
# ---------------------------------------------------------------------------


def _the_key_check_of(world: World, runner: ContainerRunner) -> str | None:
    report = _verify(world, runner)
    return _outcome(report, _key_item("ZAI_API_KEY"))


@pytest.mark.parametrize("status", [1, 2])
@pytest.mark.parametrize("tool", ["getent", "id", "cut"])
def test_a_tool_that_fails_is_a_check_that_could_not_run_and_never_a_pass(
    tmp_path: Path, tool: str, status: int
) -> None:
    world = _world(tmp_path, "zai")

    outcome = _the_key_check_of(
        world, ToolStandingIn(world.container, KEY_SCRIPT, tool, a_failing_tool(status))
    )

    assert outcome == NO_LOGIN_SHELL


def _a_sh_that_fails_for_the_probe(status: int) -> str:
    """A `sh` that is the real one for everything but the probe's own program, which it
    ends with `status`, so the shell that the check starts fails inside the login."""
    return (
        "#!/bin/sh\n"
        'case "$2" in *\'eval "value=\'*) echo failed >&2; '
        f"exit {status} ;; esac\n"
        'exec /bin/sh "$@"\n'
    )


@pytest.mark.parametrize("status", [1, 2, 7])
def test_a_child_shell_that_fails_is_a_probe_the_login_did_not_run_to_its_end(
    tmp_path: Path, status: int
) -> None:
    world = _world(tmp_path, "zai")

    outcome = _the_key_check_of(
        world,
        ToolStandingIn(
            world.container, KEY_SCRIPT, "sh", _a_sh_that_fails_for_the_probe(status)
        ),
    )

    assert outcome == SHELL_DID_NOT_RUN


def test_a_child_shell_that_ends_well_and_says_nothing_is_not_a_pass(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path, "zai")

    outcome = _the_key_check_of(
        world,
        ToolStandingIn(
            world.container, KEY_SCRIPT, "sh", _a_sh_that_fails_for_the_probe(0)
        ),
    )

    assert outcome == NOT_UNDERSTOOD


@pytest.mark.parametrize("tool", ["getent", "id", "cut"])
def test_a_container_that_lacks_a_tool_of_the_key_check_says_which_it_needs(
    tmp_path: Path, tool: str
) -> None:
    """The check looks for its tools first. A `cut` that is not there would otherwise
    read as a user with no login shell, and the person would be told the wrong thing."""
    world = _world(tmp_path, "zai")
    folder = tmp_path / f"path-without-{tool}"
    folder.mkdir()
    for name in ("sh", "id", "cut"):
        found = shutil.which(name)
        assert found is not None, name
        (folder / name).symlink_to(found)
    (folder / "getent").symlink_to(world.container.root / "bin" / "getent")
    (folder / tool).unlink()

    outcome = _the_key_check_of(world, ToolsOnPath(world.container, KEY_SCRIPT, folder))

    assert outcome == NO_KEY_TOOL


@pytest.mark.parametrize("tool", ["grep", "sed", "awk", "printenv", "env"])
def test_the_key_check_needs_no_tool_but_getent_id_cut_and_sh(
    tmp_path: Path, tool: str
) -> None:
    """A tool the check does not run cannot end it, so one that fails changes nothing
    here."""
    world = _world(tmp_path, "zai")

    outcome = _the_key_check_of(
        world, ToolStandingIn(world.container, KEY_SCRIPT, tool, a_failing_tool(2))
    )

    assert outcome is None


@pytest.mark.parametrize(
    ("returncode", "stdout", "problem"),
    [
        (21, "", NO_LOGIN_SHELL),
        (KEY_TOOL_STATUS, "", NO_KEY_TOOL),
        (SHELL_STATUS, "", SHELL_DID_NOT_RUN),
        (7, "", "could not be checked (the check exited 7)"),
        (1, "set\n", "could not be checked (the check exited 1)"),
        (127, "", "could not be checked (the check exited 127)"),
        (0, "", NOT_UNDERSTOOD),
        (0, "set", NOT_UNDERSTOOD),
        (0, " set\n", NOT_UNDERSTOOD),
        (0, "set\n\n", NOT_UNDERSTOOD),
        (0, "set\nset\n", NOT_UNDERSTOOD),
        (0, "unset\nset\n", NOT_UNDERSTOOD),
        (0, "Set\n", NOT_UNDERSTOOD),
        (0, "yes\n", NOT_UNDERSTOOD),
        (0, "ZAI_API_KEY\n", NOT_UNDERSTOOD),
    ],
)
def test_an_answer_that_is_not_exactly_set_or_unset_is_not_understood(
    tmp_path: Path, returncode: int, stdout: str, problem: str
) -> None:
    world = _world(tmp_path, "zai")

    outcome = _the_key_check_of(
        world, CheckAnswering(world.container, KEY_SCRIPT, returncode, stdout)
    )

    assert outcome == problem


def test_the_two_words_the_check_understands_are_set_and_unset(
    tmp_path: Path,
) -> None:
    world = _world(tmp_path, "zai")

    said_set = _the_key_check_of(
        world, CheckAnswering(world.container, KEY_SCRIPT, 0, "set\n")
    )
    said_unset = _the_key_check_of(
        world, CheckAnswering(world.container, KEY_SCRIPT, 0, "unset\n")
    )

    assert said_set is None
    assert said_unset == _not_set("ZAI_API_KEY", "zai")


# ---------------------------------------------------------------------------
# Bedrock: the exported session has not expired
# ---------------------------------------------------------------------------


def _bedrock_world(root: Path, shell: str | None = None) -> World:
    """A Bedrock profile pushed into a container, whose startup files are those of
    `shell` when a case names one."""
    mac, values = a_mac()
    container = a_container(root, values, login_shell=shell)
    if shell is not None:
        install_startup(container)
    profile = a_profile_using("bedrock")
    push_profile(profile, container, mac, templates_dir=SHIPPED_TEMPLATES)
    return World(profile, container, mac, values["aws-secret"])


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat()


def _cli_output(
    *,
    version: bool = True,
    token: bool = True,
    expires_at: str | None = None,
    key: str | None = None,
    secret: str | None = None,
    session: str | None = None,
    pretty: bool = True,
) -> str:
    """What `aws configure export-credentials` prints, with generated values unless a
    value is given: the document indented on several lines, as aws-cli 2 prints it, or
    on one line when `pretty` is False. A static access key has neither a session token
    nor an expiration, and `Version` is there unless `version` is False."""
    document: dict[str, object] = {}
    if version:
        document["Version"] = 1
    document["AccessKeyId"] = sentinel("session-key") if key is None else key
    document["SecretAccessKey"] = (
        sentinel("session-secret") if secret is None else secret
    )
    if token:
        document["SessionToken"] = (
            sentinel("session-token") if session is None else session
        )
    if expires_at is not None:
        document["Expiration"] = expires_at
    return json.dumps(document, indent=2 if pretty else None) + "\n"


def _rendered(profile: Profile, printed: str) -> str:
    """The fragment of the profile's exported AWS profile that a push writes when the
    CLI prints `printed`: the output goes through the resolver and the renderer."""
    (spec,) = (
        spec
        for spec in hostcreds.specs_from_profile(profile, "demo-project")
        if spec.source == hostcreds.SOURCE_AWS_EXPORT
    )

    def runner(
        argv: Sequence[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 0, printed, "")

    credential = hostcreds.resolve_aws_export(spec, runner)
    return hostcreds.render_env_fragment(credential, profile.name)


def _fragment(
    profile: Profile,
    expires_at: str | None,
    *,
    token: bool = True,
    version: bool = True,
    pretty: bool = True,
) -> str:
    """The fragment the renderer writes for the session of the profile's exported AWS
    profile, which ends at `expires_at`, or never when that is None, with a session
    token unless `token` is False, from the output of the CLI."""
    return _rendered(
        profile,
        _cli_output(version=version, token=token, expires_at=expires_at, pretty=pretty),
    )


def _static_key_fragment(
    profile: Profile, *, version: bool = True, pretty: bool = True
) -> str:
    """The fragment of a long-lived access key, which has no `Expiration` and no session
    token: the renderer writes the exports with no guard around them."""
    return _fragment(profile, None, token=False, version=version, pretty=pretty)


def _ends_at(world: World, epoch: int) -> None:
    world.container.write(FRAGMENT, _fragment(world.profile, _iso(epoch)))


def _a_clock_at(epoch: int) -> str:
    """A `date` that says it is `epoch`, whatever the machine's clock says."""
    return f"#!/bin/sh\nprintf '%s\\n' {epoch}\n"


def _session(world: World, runner: ContainerRunner | None = None) -> str | None:
    return _outcome(_verify(world, runner), _session_item())


def _now() -> int:
    return int(time.time())


def test_an_unexpired_session_passes(tmp_path: Path) -> None:
    world = _bedrock_world(tmp_path)

    report = _verify(world)

    assert _outcome(report, _session_item()) is None
    assert f"PASS {_session_item()}" in report.lines()
    assert report.ok, report.lines()


def test_an_expired_session_is_a_finding_with_the_profile_the_fragment_and_the_refresh(
    tmp_path: Path,
) -> None:
    world = _bedrock_world(tmp_path)
    _ends_at(world, _now() - 3600)

    report = _verify(world)

    assert _outcome(report, _session_item()) == EXPIRED
    assert f"FAIL {_session_item()}: {EXPIRED}" in report.lines()
    assert "aws-export-example-dev.env" in EXPIRED
    assert f"make push-creds PROFILE={NAME}" in EXPIRED


def test_an_expired_session_is_one_that_a_push_replaces(tmp_path: Path) -> None:
    world = _bedrock_world(tmp_path)
    _ends_at(world, _now() - 3600)

    report = _verify(world)

    assert [found.item for found in report.findings] == [_session_item()]
    assert not report.findings[0].rebuild
    assert report.remedy_lines(NAME) == (
        f"For {_session_item()}: push the profile again, then check again:",
        f"  make push-creds PROFILE={NAME}",
        f"  make verify-container PROFILE={NAME}",
    )


def test_a_push_replaces_an_expired_session_and_the_check_passes_again(
    tmp_path: Path,
) -> None:
    world = _bedrock_world(tmp_path)
    _ends_at(world, _now() - 3600)
    assert _session(world) == EXPIRED

    push_profile(
        world.profile, world.container, world.mac, templates_dir=SHIPPED_TEMPLATES
    )

    assert _session(world) is None


def test_a_session_that_ends_in_the_far_future_is_unexpired(tmp_path: Path) -> None:
    world = _bedrock_world(tmp_path)
    _ends_at(world, FAR_FUTURE)
    assert f"-lt {FAR_FUTURE} ]" in world.container.read(FRAGMENT)

    assert _session(world) is None


@pytest.mark.parametrize(
    ("offset", "expired"),
    [(-2, False), (-1, False), (0, True), (1, True), (2, True)],
    ids=["two before", "one before", "at the epoch", "one after", "two after"],
)
def test_a_session_is_unexpired_before_its_epoch_and_expired_from_it_on(
    tmp_path: Path, offset: int, expired: bool
) -> None:
    """The fragment's guard runs its exports while the clock is strictly below the
    epoch, so the check says the session has ended at the epoch and after it. The
    clock is a stand-in `date`, so the second is exact. The fragment is read here and
    not sourced."""
    world = _bedrock_world(tmp_path)
    epoch = _now() + 10_000
    _ends_at(world, epoch)

    outcome = _session(
        world,
        ToolStandingIn(
            world.container, SESSION_SCRIPT, "date", _a_clock_at(epoch + offset)
        ),
    )

    assert outcome == (EXPIRED if expired else None)


@pytest.mark.parametrize(
    ("ends_in", "clock_in", "expired"),
    [(100_000_000, 200_000_000, True), (-100_000_000, -200_000_000, False)],
    ids=["clock is past a far epoch", "clock is before a past epoch"],
)
def test_the_container_clock_decides_and_this_machines_does_not(
    tmp_path: Path, ends_in: int, clock_in: int, expired: bool
) -> None:
    """This machine's clock is at `_now()`. An epoch that is in its future is expired
    for a container whose clock is later still, and one in its past is not for a clock
    earlier still."""
    world = _bedrock_world(tmp_path)
    now = _now()
    _ends_at(world, now + ends_in)

    outcome = _session(
        world,
        ToolStandingIn(
            world.container, SESSION_SCRIPT, "date", _a_clock_at(now + clock_in)
        ),
    )

    assert outcome == (EXPIRED if expired else None)


ACCESS = f"export {hostcreds.AWS_ACCESS_KEY_ID_VAR}="
SECRET = f"export {hostcreds.AWS_SECRET_ACCESS_KEY_VAR}="
RAW_DOCUMENT = f"export {hostcreds.AWS_EXPORT_NAME_PREFIX}"
# The name of the variable that holds the raw document of the session of `AWS_PROFILE`,
# one of the names the renderer writes. The hand edits that test the shape of an export
# use it, so that a name is not what refuses them.
DOCUMENT = hostcreds.aws_export_name(AWS_PROFILE)


def _without_lines(text: str, start: str) -> str:
    return "".join(
        line for line in text.splitlines(keepends=True) if not line.startswith(start)
    )


def _cut_after(text: str, marker: str, extra: int) -> str:
    """`text` up to `extra` characters past the end of the first `marker`, which is
    before the end of it when `extra` is negative."""
    return text[: text.index(marker) + len(marker) + extra]


def _with_an_empty_secret(profile: Profile) -> str:
    text = _static_key_fragment(profile)
    line = next(line for line in text.splitlines() if line.startswith(SECRET))
    return text.replace(line, f"{SECRET}''")


# What a fragment with no expiry line can be besides the fragment of a long-lived key,
# each built from the real renderer's text and damaged in one way.
NOT_A_LONG_LIVED_KEY: dict[str, Callable[[Profile], str]] = {
    "a session token and no guard": lambda profile: _fragment(profile, None),
    "no secret line": lambda profile: _without_lines(
        _static_key_fragment(profile), SECRET
    ),
    "no access key line": lambda profile: _without_lines(
        _static_key_fragment(profile), ACCESS
    ),
    "an access key line that is indented": lambda profile: _static_key_fragment(
        profile
    ).replace(ACCESS, f"  {ACCESS}"),
    "an empty secret": lambda profile: _with_an_empty_secret(profile),
    "a line that opens an if": lambda profile: (
        _static_key_fragment(profile)
        + 'if [ "$(date +%s)" -lt 5000000000 ] && true; then\n'
    ),
    "an indented line that opens an if": lambda profile: (
        _static_key_fragment(profile) + '  if [ "$(date +%s)" -lt 5000000000 ]; then\n'
    ),
    "an else and a fi": lambda profile: _static_key_fragment(profile) + "else\nfi\n",
    "a guard that lost its line": lambda profile: _without_lines(
        _fragment(profile, _iso(_now() + 10_000)), "if [ "
    ),
    "a file with nothing in it": lambda profile: "",
    "cut inside the access key": lambda profile: _cut_after(
        _static_key_fragment(profile), f"{ACCESS}'", 3
    ),
    "cut inside the name of the secret line": lambda profile: _cut_after(
        _static_key_fragment(profile), SECRET, -5
    ),
    "cut after the quote that opens the secret": lambda profile: _cut_after(
        _static_key_fragment(profile), f"{SECRET}'", 0
    ),
    "cut inside the secret": lambda profile: _cut_after(
        _static_key_fragment(profile), f"{SECRET}'", 3
    ),
    "cut inside the line of the whole document": lambda profile: _cut_after(
        _static_key_fragment(profile), RAW_DOCUMENT, 40
    ),
    "cut after the quote that opens the whole document": lambda profile: _cut_after(
        _static_key_fragment(profile), "='{", -1
    ),
}


def _run_session_check(world: World) -> str | None:
    """What the session check says of the fragment as it is, without the file check
    that comes before it."""
    (check,) = module("profile_provider").provider_checks(world.profile)
    answer: str | None = check.run(world.container)
    return answer


@pytest.mark.parametrize("shell", SHELLS)
def test_a_long_lived_key_has_no_end_so_the_session_check_passes(
    tmp_path: Path, shell: str
) -> None:
    """The fragment of a long-lived access key exports the key and its secret, and
    nothing stops them, since the key has no end. The login shell exports them, and
    there is nothing to compare with the clock."""
    world = _bedrock_world(tmp_path, shell)
    text = _static_key_fragment(world.profile)
    world.container.write(FRAGMENT, text)
    path = shutil.which(shell)
    assert path is not None
    exported = world.container(
        [
            path,
            "-lic",
            '[ -n "${AWS_ACCESS_KEY_ID:-}" ] && [ -n "${AWS_SECRET_ACCESS_KEY:-}" ]'
            ' && [ -z "${AWS_SESSION_TOKEN:-}" ]',
        ]
    )
    assert exported.returncode == 0, "the login shell does not export the key"

    report = _verify(world)

    assert _outcome(report, _session_item()) is None
    assert f"PASS {_session_item()}" in report.lines()
    held = {
        name: found[1]
        for name in (ACCESS, SECRET)
        if (found := re.search(rf"^{re.escape(name)}'([^']+)'$", text, re.MULTILINE))
    }
    assert len(held) == 2
    assert not said_in(held, "\n".join([*report.lines(), repr(report)]))


@pytest.mark.parametrize("shell", SHELLS)
def test_a_session_token_that_nothing_ends_is_not_a_long_lived_key(
    tmp_path: Path, shell: str
) -> None:
    """A session token is a credential that ends, so a fragment that exports one with no
    guard around it lost something, and the login shell exports it for as long as the
    file is there."""
    world = _bedrock_world(tmp_path, shell)
    world.container.write(FRAGMENT, _fragment(world.profile, None))
    path = shutil.which(shell)
    assert path is not None
    exported = world.container(
        [path, "-lic", '[ -n "${AWS_SESSION_TOKEN:-}" ]'],
    )
    assert exported.returncode == 0, "the case does not export a session token"

    assert _run_session_check(world) == NO_EXPIRY_LINE


@pytest.mark.parametrize("case", list(NOT_A_LONG_LIVED_KEY))
def test_a_fragment_with_no_expiry_line_that_is_not_a_long_lived_key_is_not_a_pass(
    tmp_path: Path, case: str
) -> None:
    """The shape the renderer writes for a long-lived key is the one fragment with no
    expiry line that passes. A fragment that lost its guard, lost a line, or was cut
    short looks like it in part and is not it."""
    world = _bedrock_world(tmp_path)
    world.container.write(FRAGMENT, NOT_A_LONG_LIVED_KEY[case](world.profile))

    assert _run_session_check(world) == NO_EXPIRY_LINE


def test_a_fragment_with_only_its_marker_has_no_expiry_line(tmp_path: Path) -> None:
    world = _bedrock_world(tmp_path)
    world.container.write(FRAGMENT, hostcreds.FRAGMENT_MARKER + "\n")

    assert _session(world) == NO_EXPIRY_LINE


def test_a_line_that_looks_like_the_guard_but_is_not_one_is_not_one(
    tmp_path: Path,
) -> None:
    world = _bedrock_world(tmp_path)
    guard = f"-lt {_now() + 10_000}"
    world.container.write(
        FRAGMENT,
        _fragment(world.profile, None)
        + f'# if [ "$(date +%s)" {guard} ]; then\n'
        + f'  if [ "$(date +%s)" {guard} ]; then\n'
        + f'if [ "$(date +%s)" {guard} ] && true; then\n',
    )

    assert _session(world) == NO_EXPIRY_LINE


def test_a_fragment_with_two_expiry_lines_could_not_be_checked(tmp_path: Path) -> None:
    world = _bedrock_world(tmp_path)
    text = world.container.read(FRAGMENT)
    guard = next(line for line in text.splitlines() if line.startswith("if [ "))
    world.container.write(FRAGMENT, text + guard + "\n")

    assert _session(world) == SEVERAL_EXPIRY_LINES


@pytest.mark.parametrize(
    "epoch",
    [
        "abc",
        "12abc34",
        "-5",
        "+5",
        "1.5",
        "0x10",
        "1e9",
        "",
        " ",
        " 5",
        "5 5",
        "9" * 13,
        "9" * 40,
    ],
)
def test_an_epoch_that_is_not_a_number_of_the_bounded_size_could_not_be_checked(
    tmp_path: Path, epoch: str
) -> None:
    world = _bedrock_world(tmp_path)
    text = world.container.read(FRAGMENT)
    original = re.search(r"-lt (\d+) \]", text)
    assert original is not None
    world.container.write(
        FRAGMENT, text.replace(f"-lt {original[1]} ]", f"-lt {epoch} ]")
    )

    assert _session(world) == BAD_EPOCH


@pytest.mark.parametrize("damage", ["missing", "empty", "mode"])
def test_a_session_whose_file_check_failed_is_not_a_second_finding(
    tmp_path: Path, damage: str
) -> None:
    world = _bedrock_world(tmp_path)
    path = world.container.path(FRAGMENT)
    if damage == "missing":
        path.unlink()
    elif damage == "empty":
        path.write_text("", encoding="utf-8")
    else:
        path.chmod(0o644)

    report = _verify(world)

    assert [found.item for found in report.findings] == [f"aws export {AWS_PROFILE}"]
    assert _absent(report, _session_item())


def test_a_fragment_that_is_not_a_file_could_not_be_checked(tmp_path: Path) -> None:
    """The file check is the one that says so, and the session check is skipped after
    it. Run on its own, the check does not read a folder as a fragment."""
    world = _bedrock_world(tmp_path)
    path = world.container.path(FRAGMENT)
    path.unlink()
    path.mkdir()
    checks = module("profile_provider").provider_checks(world.profile)

    problems = [check.run(world.container) for check in checks]

    assert problems == [NOT_A_FILE]


@pytest.mark.parametrize("status", [1, 2])
def test_a_clock_that_fails_is_a_session_that_could_not_be_checked(
    tmp_path: Path, status: int
) -> None:
    world = _bedrock_world(tmp_path)

    outcome = _session(
        world,
        ToolStandingIn(world.container, SESSION_SCRIPT, "date", a_failing_tool(status)),
    )

    assert outcome == DATE_FAILED


@pytest.mark.parametrize("said", ["soon", "", "12 34", "-1", "9" * 13, "1.5"])
def test_a_clock_that_says_something_that_is_not_an_epoch_is_not_understood(
    tmp_path: Path, said: str
) -> None:
    world = _bedrock_world(tmp_path)

    outcome = _session(
        world,
        ToolStandingIn(
            world.container,
            SESSION_SCRIPT,
            "date",
            f"#!/bin/sh\nprintf '%s\\n' {json.dumps(said)}\n",
        ),
    )

    assert outcome == NOT_UNDERSTOOD


@pytest.mark.parametrize("status", [1, 2])
def test_an_awk_that_fails_is_a_session_that_could_not_be_checked(
    tmp_path: Path, status: int
) -> None:
    world = _bedrock_world(tmp_path)

    outcome = _session(
        world,
        ToolStandingIn(world.container, SESSION_SCRIPT, "awk", a_failing_tool(status)),
    )

    assert outcome == AWK_FAILED


@pytest.mark.parametrize("answer", ["", "soon\n", "123 456\n", "-5\n"])
def test_an_awk_that_ends_well_and_answers_wrongly_is_not_a_pass(
    tmp_path: Path, answer: str
) -> None:
    world = _bedrock_world(tmp_path)
    lying = f"#!/bin/sh\nprintf '%s' {json.dumps(answer)}\nexit 0\n"

    outcome = _session(
        world, ToolStandingIn(world.container, SESSION_SCRIPT, "awk", lying)
    )

    assert outcome == NOT_UNDERSTOOD


@pytest.mark.parametrize("tool", SESSION_TOOLS)
def test_a_container_that_lacks_a_tool_of_the_session_check_says_which_it_needs(
    tmp_path: Path, tool: str
) -> None:
    world = _bedrock_world(tmp_path)
    folder = tmp_path / f"path-without-{tool}"
    folder.mkdir()
    for name in ("sh", *SESSION_TOOLS):
        found = shutil.which(name)
        assert found is not None, name
        if name != tool:
            (folder / name).symlink_to(found)

    outcome = _session(world, ToolsOnPath(world.container, SESSION_SCRIPT, folder))

    assert outcome == NO_SESSION_TOOL


@pytest.mark.parametrize("tool", ["grep", "sed", "sort", "cut", "printenv"])
def test_the_session_check_needs_no_tool_but_date_awk_tr_and_cmp(
    tmp_path: Path, tool: str
) -> None:
    world = _bedrock_world(tmp_path)
    _ends_at(world, _now() - 3600)

    outcome = _session(
        world,
        ToolStandingIn(world.container, SESSION_SCRIPT, tool, a_failing_tool(2)),
    )

    assert outcome == EXPIRED


@pytest.mark.parametrize("status", [1, 2])
@pytest.mark.parametrize("tool", ["tr", "cmp"])
def test_a_tool_that_compares_the_bytes_and_fails_is_never_a_pass(
    tmp_path: Path, tool: str, status: int
) -> None:
    """The file is compared with itself less the two bytes the reader cannot hold, so a
    `cmp` that fails is a file that was not compared and a `tr` that fails leaves
    nothing to compare it with. Neither lets the fragment be read."""
    world = _bedrock_world(tmp_path)
    _ends_at(world, _now() + 10_000)

    outcome = _session(
        world,
        ToolStandingIn(world.container, SESSION_SCRIPT, tool, a_failing_tool(status)),
    )

    assert outcome == NO_EXPIRY_LINE


@pytest.mark.parametrize(
    ("returncode", "stdout", "problem"),
    [
        (SESSION_TOOL_STATUS, "", NO_SESSION_TOOL),
        (52, "", NOT_A_FILE),
        (53, "", NO_EXPIRY_LINE),
        (54, "", SEVERAL_EXPIRY_LINES),
        (55, "", BAD_EPOCH),
        (AWK_STATUS, "", AWK_FAILED),
        (CLOCK_STATUS, "", DATE_FAILED),
        (7, "", "could not be checked (the check exited 7)"),
        (1, "epoch 5\nnow 4\n", "could not be checked (the check exited 1)"),
        (0, "", NOT_UNDERSTOOD),
        (0, "epoch 5\n", NOT_UNDERSTOOD),
        (0, "now 4\nepoch 5\n", NOT_UNDERSTOOD),
        (0, "epoch 5\nnow 4", NOT_UNDERSTOOD),
        (0, "epoch 5\nnow 4\n\n", NOT_UNDERSTOOD),
        (0, "epoch 5\nnow 4\nnow 4\n", NOT_UNDERSTOOD),
        (0, "epoch 5 \nnow 4\n", NOT_UNDERSTOOD),
        (0, "epoch -5\nnow 4\n", NOT_UNDERSTOOD),
        (0, "epoch 5\nnow x\n", NOT_UNDERSTOOD),
        (0, "epoch " + "9" * 13 + "\nnow 4\n", NOT_UNDERSTOOD),
        (0, "epoch 5\nnow " + "9" * 13 + "\n", NOT_UNDERSTOOD),
    ],
)
def test_an_answer_that_is_not_the_two_lines_of_digits_is_not_understood(
    tmp_path: Path, returncode: int, stdout: str, problem: str
) -> None:
    world = _bedrock_world(tmp_path)

    outcome = _session(
        world, CheckAnswering(world.container, SESSION_SCRIPT, returncode, stdout)
    )

    assert outcome == problem


def test_the_two_lines_the_session_check_understands_are_the_epoch_and_the_clock(
    tmp_path: Path,
) -> None:
    world = _bedrock_world(tmp_path)

    unexpired = _session(
        world, CheckAnswering(world.container, SESSION_SCRIPT, 0, "epoch 5\nnow 4\n")
    )
    expired = _session(
        world, CheckAnswering(world.container, SESSION_SCRIPT, 0, "epoch 5\nnow 5\n")
    )

    assert unexpired is None
    assert expired == EXPIRED


def test_a_fragment_with_no_expiry_passes_on_the_word_static_and_nothing_else(
    tmp_path: Path,
) -> None:
    world = _bedrock_world(tmp_path)

    passes = _session(
        world, CheckAnswering(world.container, SESSION_SCRIPT, 0, "static\n")
    )

    assert passes is None


def test_no_value_of_the_session_reaches_a_line_a_log_a_command_line_or_an_answer(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    world = _bedrock_world(tmp_path)
    values = {
        name: world.mac.aws[AWS_PROFILE][place]
        for place, name in enumerate(("key", "secret", "token"))
    }
    caplog.set_level(logging.DEBUG)
    before = len(world.container.calls)

    for expired in (False, True):
        if expired:
            _ends_at(world, _now() - 3600)
        report = _verify(world)
        ran = world.container.calls[before:]
        heard = "\n".join(
            [
                *report.lines(),
                *report.remedy_lines(NAME),
                repr(report),
                caplog.text,
                *(
                    " ".join(call.argv) + (call.stdin or "") + call.stdout + call.stderr
                    for call in ran
                ),
            ]
        )
        assert not said_in(values, heard)
        assert [call for call in ran if call.argv[3:4] == (SESSION_SCRIPT,)]


# ---------------------------------------------------------------------------
# a fragment is understood only when all of it parses
# ---------------------------------------------------------------------------

# How the CLI can print the document of a long-lived key, as (indented, with Version):
# on several lines as aws-cli 2 prints it, or on one line, each with and without
# `Version`. The renderer exports the document whole, so the line that holds it is as
# many lines as the CLI printed.
CLI_SHAPES: dict[str, tuple[bool, bool]] = {
    "indented, with Version": (True, True),
    "indented, without Version": (True, False),
    "on one line, with Version": (False, True),
    "on one line, without Version": (False, False),
}

# The shells that read a fragment: the bash on PATH, zsh, and the bash 3.2 that macOS
# ships where this machine has it. A file is read the same by a login shell or not.
SOURCING_SHELLS = ["bash", "zsh", *(["bash-3"] if bash_before_4() else [])]

# Values that the renderer has to quote for the shell, which every shell exports back
# exactly: each of the characters that a quoted value can break out with, a value that
# is the escape of a quote, values with a newline in them, and values that are white
# space only, which a shell takes as set and not empty and so does the check.
HOSTILE_VALUES = {
    "a quote": "ab'cd",
    "a dollar": "$HOME${x}$(id)",
    "a backtick": "`id`x",
    "an equals sign": "a=b==",
    "a backslash": "back\\slash\\",
    "a double quote": 'q"uote',
    "spaces, a semicolon and a hash": "a b ; # c",
    "only a quote": "'",
    "two quotes": "''",
    "the escape of a quote": "a'\\''b",
    "a newline": "line\nbreak",
    "a trailing newline": "end\n",
    "a single space": " ",
    "only a newline": "\n",
}


def _the_shell(name: str) -> str:
    found = bash_before_4() if name == "bash-3" else shutil.which(name)
    assert found is not None, f"{name!r} is not on this machine"
    return found


def _sourced_cleanly(
    shell: str,
    text: str,
    folder: Path,
    *,
    exported: Mapping[str, str],
    unset: Sequence[str] = (),
) -> bool:
    """True when `shell` sources `text` with status 0 and nothing on standard error, and
    then exports exactly the values in `exported`, byte for byte, and none of `unset`.
    The values are compared inside the shell, so none is printed."""
    folder.mkdir(parents=True, exist_ok=True)
    fragment = folder / "fragment.env"
    fragment.write_text(text, encoding="utf-8")
    errors = folder / "errors"
    conditions = ['. "$1" 2> "$2"', '[ ! -s "$2" ]']
    for name, value in exported.items():
        expected = folder / f"expect-{name}"
        expected.write_text(value, encoding="utf-8")
        conditions.append(
            f'printf %s "${{{name}:-}}" | cmp -s - {shlex.quote(str(expected))}'
        )
    conditions += [f'[ -z "${{{name}:-}}" ]' for name in unset]
    done = subprocess.run(
        [
            _the_shell(shell),
            "-c",
            " && ".join(conditions),
            "sourcing",
            str(fragment),
            str(errors),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env={"HOME": str(folder), "PATH": os.environ["PATH"]},
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    return done.returncode == 0


@dataclass(frozen=True)
class RealFragment:
    """A fragment the renderer wrote from the CLI's own output, the values a shell
    exports from it, and the offsets at which a cut of it is itself a whole fragment."""

    text: str
    exported: Mapping[str, str]
    unset: tuple[str, ...]
    whole: frozenset[int]


def _exports(key: str, secret: str, token: str | None = None) -> dict[str, str]:
    exported = {
        hostcreds.AWS_ACCESS_KEY_ID_VAR: key,
        hostcreds.AWS_SECRET_ACCESS_KEY_VAR: secret,
    }
    if token is not None:
        exported[hostcreds.AWS_SESSION_TOKEN_VAR] = token
    return exported


def _real_fragment(profile: Profile, kind: str) -> RealFragment:
    """The indented document of a `kind` of credential, a long-lived key or a session
    that ends well after this runs, rendered by the code a push runs."""
    key, secret = sentinel("key"), sentinel("secret")
    if kind == "long-lived key":
        text = _rendered(profile, _cli_output(token=False, key=key, secret=secret))
        # Cut after the exports of the key, a file of nothing else is whole too: the
        # document that the renderer adds after them is not needed for a key to export.
        after_the_secret = text.index("\n", text.index(SECRET)) + 1
        return RealFragment(
            text,
            _exports(key, secret),
            (hostcreds.AWS_SESSION_TOKEN_VAR,),
            frozenset({after_the_secret, len(text)}),
        )
    token = sentinel("token")
    text = _rendered(
        profile,
        _cli_output(
            token=True,
            key=key,
            secret=secret,
            session=token,
            expires_at=_iso(_now() + 100_000),
        ),
    )
    return RealFragment(text, _exports(key, secret, token), (), frozenset({len(text)}))


class Home:
    """A bedrock profile's session check run against a home folder on this machine, with
    nothing between the check and the commands it runs: the cases that read a fragment
    hundreds of times pay for the check and not for a container around it. The commands
    are the real `sh`, `awk`, `date`, `tr` and `wc`. The profile is the fixture's, whose
    AWS profile is `example-dev`, unless a case gives another."""

    def __init__(self, root: Path, profile: Profile | None = None) -> None:
        self.root = root
        self.profile = a_profile_using("bedrock") if profile is None else profile
        bedrock = self.profile.claude.bedrock
        assert bedrock is not None
        self.path = fragment_path(
            hostcreds.aws_export_fragment_filename(bedrock.aws_profile)
        )
        (root / self.path).parent.mkdir(parents=True, exist_ok=True)
        (self._check,) = module("profile_provider").provider_checks(self.profile)

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(argv),
            input="" if stdin is None else stdin,
            capture_output=True,
            text=True,
            env={"HOME": str(self.root), "PATH": os.environ["PATH"]},
            check=False,
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        )

    def says(self, text: str) -> str | None:
        """What the session check says of a fragment holding `text`: None for a pass."""
        (self.root / self.path).write_text(text, encoding="utf-8")
        answer: str | None = self._check.run(self)
        return answer


@pytest.mark.parametrize("shape", list(CLI_SHAPES))
def test_the_fragment_of_a_long_lived_key_that_the_cli_prints_passes(
    tmp_path: Path, shape: str
) -> None:
    """The renderer exports the document the CLI printed under the name of the session,
    on as many lines as the CLI printed it, and nothing else of the fragment depends on
    that. The fragment of a long-lived key passes on every shape of the document."""
    pretty, version = CLI_SHAPES[shape]
    home = Home(tmp_path / "home")
    text = _static_key_fragment(home.profile, version=version, pretty=pretty)
    on_several_lines = "='{\n" in text
    assert on_several_lines == pretty, shape

    verdict = home.says(text)

    assert verdict is None, f"{shape}: {verdict}"


@pytest.mark.parametrize("shape", list(CLI_SHAPES))
def test_what_the_check_passes_for_a_long_lived_key_is_what_every_shell_exports(
    tmp_path: Path, shape: str
) -> None:
    key, secret = sentinel("key"), sentinel("secret")
    pretty, version = CLI_SHAPES[shape]
    home = Home(tmp_path / "home")
    text = _rendered(
        home.profile,
        _cli_output(
            token=False, key=key, secret=secret, version=version, pretty=pretty
        ),
    )

    verdict = home.says(text)

    assert verdict is None, f"{shape}: {verdict}"
    for shell in SOURCING_SHELLS:
        clean = _sourced_cleanly(
            shell,
            text,
            tmp_path / "shell",
            exported=_exports(key, secret),
            unset=[hostcreds.AWS_SESSION_TOKEN_VAR],
        )
        assert clean, f"{shell} does not export what the check passed: {shape}"


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
@pytest.mark.parametrize(
    "value", list(HOSTILE_VALUES.values()), ids=list(HOSTILE_VALUES)
)
def test_a_value_that_has_to_be_quoted_passes_and_every_shell_exports_it_exactly(
    tmp_path: Path, kind: str, value: str
) -> None:
    home = Home(tmp_path / "home")
    token = None if kind == "long-lived key" else value + "T"
    text = _rendered(
        home.profile,
        _cli_output(
            token=token is not None,
            key=value,
            secret=value + value,
            session=token,
            expires_at=None if token is None else _iso(_now() + 100_000),
        ),
    )

    verdict = home.says(text)

    assert verdict is None, f"{kind}: {verdict}"
    for shell in SOURCING_SHELLS:
        clean = _sourced_cleanly(
            shell,
            text,
            tmp_path / "shell",
            exported=_exports(value, value + value, token),
            unset=[] if token is not None else [hostcreds.AWS_SESSION_TOKEN_VAR],
        )
        assert clean, f"{shell} does not export what the check passed: {kind}"


CUT_CHUNKS = 6


@pytest.mark.parametrize("chunk", range(CUT_CHUNKS))
@pytest.mark.parametrize("kind", ["long-lived key", "session"])
def test_a_cut_at_any_byte_of_a_real_fragment_passes_only_where_it_is_a_whole_file(
    tmp_path: Path, kind: str, chunk: int
) -> None:
    """A fragment that was cut short is not a fragment, wherever it was cut: the cut
    that stays a whole file is the one after the exports of a key and the whole text."""
    home = Home(tmp_path / "home")
    real = _real_fragment(home.profile, kind)
    offsets = range(chunk, len(real.text) + 1, CUT_CHUNKS)
    passed = [offset for offset in offsets if home.says(real.text[:offset]) is None]

    assert passed == [offset for offset in offsets if offset in real.whole]


def _boundaries(text: str) -> list[int]:
    """The offsets at which a cut is the likeliest to read as a whole file: either side
    of every quote and every newline, and through the word `export` and the character
    after it."""
    offsets = {0, len(text)}
    for place, character in enumerate(text):
        if character in "'\n":
            offsets.update({place, place + 1})
    for found in re.finditer("export", text):
        offsets.update(range(found.start(), found.end() + 2))
    return sorted(offset for offset in offsets if offset <= len(text))


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
def test_a_cut_that_a_real_shell_does_not_source_cleanly_is_never_a_pass(
    tmp_path: Path, kind: str
) -> None:
    """The oracle is every real shell on this machine: a cut that any of them reports
    an error for, or that leaves a variable of the fragment not exported, is one the
    check has to refuse. The cuts are the ones around quotes, newlines and `export`."""
    home = Home(tmp_path / "home")
    real = _real_fragment(home.profile, kind)
    passed: set[int] = set()
    unclean: set[int] = set()
    offsets = _boundaries(real.text)
    for offset in offsets:
        cut = real.text[:offset]
        if home.says(cut) is None:
            passed.add(offset)
        if not all(
            _sourced_cleanly(
                shell,
                cut,
                tmp_path / "shell",
                exported=real.exported,
                unset=real.unset,
            )
            for shell in SOURCING_SHELLS
        ):
            unclean.add(offset)

    assert unclean, "no cut of the sample is one a shell dislikes"
    assert not passed & unclean
    assert passed <= real.whole


# What a hand edit of a fragment can add: each line is one the renderer never writes,
# and each leaves the key exported, a token exported, or the shell failing, in a way
# that a pattern for a few lines does not see.
HAND_EDITS: dict[str, Callable[[str], str]] = {
    "an assignment that is not exported": lambda text: text + "AWS_SESSION_TOKEN='x'\n",
    "an unset of the key": lambda text: text + "unset AWS_ACCESS_KEY_ID\n",
    "an exit": lambda text: text + "exit 1\n",
    "a return": lambda text: text + "return 1\n",
    "a command that fails": lambda text: text + "false\n",
    "a command with a substitution": lambda text: text + "echo $(date)\n",
    "an export with two spaces": lambda text: text + "export  AWS_SESSION_TOKEN='x'\n",
    "an export of two names": lambda text: (
        text + f"export {DOCUMENT}=1 AWS_SESSION_TOKEN='x'\n"
    ),
    "a declare": lambda text: text + "declare -x AWS_SESSION_TOKEN='x'\n",
    "a command after a closed export": lambda text: (
        text + f"export {DOCUMENT}='x'; exit 1\n"
    ),
    "a closed export that opens an if": lambda text: (
        text + f"export {DOCUMENT}='x' && if true; then\n"
    ),
    "a name that starts with a digit": lambda text: text + "export 1FOO='x'\n",
    "a name with a dash": lambda text: text + "export FOO-BAR='x'\n",
    "an export with no value": lambda text: text + f"export {DOCUMENT}\n",
    "an unquoted value": lambda text: text + f"export {DOCUMENT}=bar\n",
    "a double quoted value": lambda text: text + f'export {DOCUMENT}="bar"\n',
    "an indented export": lambda text: text + f"  export {DOCUMENT}='x'\n",
    "an export of another name": lambda text: text + "export FOO='x'\n",
    "the path emptied after the fragment": lambda text: text + "export PATH=''\n",
    "the path emptied before the fragment": lambda text: "export PATH=''\n" + text,
    "a startup file named for bash": lambda text: text + "export BASH_ENV='x'\n",
    "a command named for the prompt": lambda text: text + "export PROMPT_COMMAND='x'\n",
    "the document of another AWS profile": lambda text: (
        text + f"export {hostcreds.aws_export_name('other-dev')}='x'\n"
    ),
    "an indented comment": lambda text: text + "  # x\n",
    "a tab before a comment": lambda text: text + "\t# x\n",
    "a line of spaces": lambda text: text + "  \n",
    "a last line that is the start of the word export": lambda text: text + "exp",
    "a last line that is the word export": lambda text: text + "export",
    "a last line that is the word export and a space": lambda text: text + "export ",
    "a last line that is the word export and a newline": lambda text: text + "export\n",
    "no newline at the end": lambda text: text[:-1],
    "line endings of a carriage return and a newline": lambda text: text.replace(
        "\n", "\r\n"
    ),
    "a carriage return in a value": lambda text: text.replace(
        f"{ACCESS}'", f"{ACCESS}'\r", 1
    ),
    "a byte that is not text before the fragment": lambda text: "\x01" + text,
    "a byte that is not text inside the fragment": lambda text: text.replace(
        "\n", "\n\x01", 3
    ),
    "a byte that is not text in a value": lambda text: text.replace(
        f"{ACCESS}'", f"{ACCESS}'\x01", 1
    ),
    "a lone byte that is not text at the end": lambda text: text + "\x01",
    "a byte that is not text before the last newline": lambda text: (
        text[:-1] + "\x01\n"
    ),
    "a byte that is not text and then an unset of the key": lambda text: (
        text + "\x01unset AWS_ACCESS_KEY_ID\n"
    ),
    "a NUL byte at the end": lambda text: text + "\0",
    "a NUL byte before the fragment": lambda text: "\0" + text,
    "a NUL byte inside the fragment": lambda text: text.replace("\n", "\n\0", 3),
    "a NUL byte in a value": lambda text: text.replace(f"{ACCESS}'", f"{ACCESS}'\0", 1),
    "a NUL byte before the last newline": lambda text: text[:-1] + "\0\n",
    "a NUL byte and then an unset of the key": lambda text: (
        text + "\0unset AWS_ACCESS_KEY_ID\n"
    ),
    "a NUL byte and then an exit": lambda text: text + "\0exit 1\n",
    "the key exported by its name alone": lambda text: (
        text + f"export {hostcreds.AWS_ACCESS_KEY_ID_VAR}\n"
    ),
    "the secret exported by its name alone": lambda text: (
        text + f"export {hostcreds.AWS_SECRET_ACCESS_KEY_VAR}\n"
    ),
    "the key exported with an equals sign and no value": lambda text: (
        text + f"{ACCESS}\n"
    ),
}


def _notice_of(text: str) -> str:
    """The line of a session's fragment that prints the notice, with its newline."""
    return next(
        line for line in text.splitlines(keepends=True) if line.startswith("  printf ")
    )


# What can be done to the guard of a session, which is one block the renderer writes.
SESSION_EDITS: dict[str, Callable[[str], str]] = {
    "no else": lambda text: text.replace("\nelse\n", "\n", 1),
    "no fi": lambda text: text.removesuffix("fi\n"),
    "an indented fi": lambda text: text.removesuffix("fi\n") + "  fi\n",
    "no notice": lambda text: text.replace(_notice_of(text), ""),
    "two notices": lambda text: text.removesuffix("fi\n") + _notice_of(text) + "fi\n",
    "a notice that says something else": lambda text: text.replace(
        " expired;", " gone;"
    ),
    "a notice of another profile": lambda text: text.replace(
        f"PROFILE={NAME}", "PROFILE=other"
    ),
    "a command before the else": lambda text: text.replace(
        "\nelse\n", "\n  exit 1\nelse\n"
    ),
    "a command after the notice": lambda text: (
        text.removesuffix("fi\n") + "  return 1\nfi\n"
    ),
    "a blank line in the block": lambda text: text.replace("\nelse\n", "\n\nelse\n"),
    "an export that is indented four spaces": lambda text: text.replace(
        "\n  export AWS_ACCESS_KEY_ID", "\n    export AWS_ACCESS_KEY_ID"
    ),
}

# What can be done to a fragment with no guard that is still a file of exports.
STATIC_EDITS: dict[str, Callable[[str], str]] = {
    "an export of a session token": lambda text: (
        text + f"export {hostcreds.AWS_SESSION_TOKEN_VAR}='x'\n"
    ),
    "an export of the key with no value after it": lambda text: (
        text + f"export {hostcreds.AWS_ACCESS_KEY_ID_VAR}=''\n"
    ),
    "an export of the secret with no value after it": lambda text: (
        text + f"export {hostcreds.AWS_SECRET_ACCESS_KEY_VAR}=''\n"
    ),
}


INDENT = hostcreds.EXPIRY_GUARD_INDENT
KEY_VAR = hostcreds.AWS_ACCESS_KEY_ID_VAR
SECRET_VAR = hostcreds.AWS_SECRET_ACCESS_KEY_VAR
TOKEN_VAR = hostcreds.AWS_SESSION_TOKEN_VAR


def _block_bounds(text: str) -> tuple[int, int]:
    """The offsets of the exports of the block in a session's fragment: from the end of
    the line that opens it to the start of the line `else`."""
    opens = text.index(f"{hostcreds.EXPIRY_GUARD_AFTER}\n")
    start = opens + len(hostcreds.EXPIRY_GUARD_AFTER) + 1
    end = text.index(f"\n{hostcreds.EXPIRY_GUARD_ELSE}\n") + 1
    return start, end


def _block_holding(text: str, exports: str) -> str:
    """`text` with `exports` as the whole of what the block exports."""
    start, end = _block_bounds(text)
    return text[:start] + exports + text[end:]


def _block_line(text: str, variable: str) -> str:
    """The line of the block that exports `variable`, with its newline."""
    return next(
        line
        for line in text.splitlines(keepends=True)
        if line.startswith(f"{INDENT}export {variable}='")
    )


def _only(*variables: str) -> Callable[[str], str]:
    """The block with the exports of `variables` and no other."""
    return lambda text: _block_holding(
        text, "".join(_block_line(text, variable) for variable in variables)
    )


def _empty_in_the_block(*variables: str) -> Callable[[str], str]:
    """The block with the exports of `variables` given no value."""

    def edit(text: str) -> str:
        for variable in variables:
            text = text.replace(
                _block_line(text, variable), f"{INDENT}export {variable}=''\n"
            )
        return text

    return edit


def _empty_after_the_block(variable: str) -> Callable[[str], str]:
    """The fragment followed by an export that gives `variable` no value."""
    return lambda text: text + f"export {variable}=''\n"


def _an_empty_block_with_the_key_and_its_secret(*, after: bool) -> Callable[[str], str]:
    """The block with nothing in it, and the key and its secret as exports of their own,
    after the block or before it. A shell stops reading a file at a `then` that `else`
    follows at once, so what comes after it is not exported and what comes before it
    is, with an error."""

    def edit(text: str) -> str:
        lifted = "".join(
            _block_line(text, variable).removeprefix(INDENT)
            for variable in (KEY_VAR, SECRET_VAR)
        )
        emptied = _block_holding(text, "")
        if after:
            return emptied + lifted
        guard = emptied.index(hostcreds.EXPIRY_GUARD_BEFORE)
        return emptied[:guard] + lifted + emptied[guard:]

    return edit


# What the block of a session has to export for a shell to make a session of it: the
# key and its secret with a value, and a token with a value when one is exported at
# all. Each is the real block edited so that no shell exports that, which the fragment
# of a long-lived key is refused for as well.
SESSION_KEY_EDITS: dict[str, Callable[[str], str]] = {
    "a block that exports nothing": lambda text: _block_holding(text, ""),
    "a block that exports another name only": lambda text: _block_holding(
        text, f"{INDENT}export FOO='x'\n"
    ),
    "a block that exports the key only": _only(KEY_VAR),
    "a block that exports the secret only": _only(SECRET_VAR),
    "a block that exports the token only": _only(TOKEN_VAR),
    "a block that exports the key and the token": _only(KEY_VAR, TOKEN_VAR),
    "a block that exports the secret and the token": _only(SECRET_VAR, TOKEN_VAR),
    "a block that exports an empty key": _empty_in_the_block(KEY_VAR),
    "a block that exports an empty secret": _empty_in_the_block(SECRET_VAR),
    "a block that exports an empty token": _empty_in_the_block(TOKEN_VAR),
    "a block that exports an empty key and an empty secret": _empty_in_the_block(
        KEY_VAR, SECRET_VAR
    ),
    "the key emptied after the block": _empty_after_the_block(KEY_VAR),
    "the secret emptied after the block": _empty_after_the_block(SECRET_VAR),
    "the token emptied after the block": _empty_after_the_block(TOKEN_VAR),
    "an empty block and the key and its secret after it": (
        _an_empty_block_with_the_key_and_its_secret(after=True)
    ),
    "the key and its secret before an empty block": (
        _an_empty_block_with_the_key_and_its_secret(after=False)
    ),
}


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
@pytest.mark.parametrize("edit", list(HAND_EDITS))
def test_a_line_the_renderer_never_writes_is_a_fragment_that_is_not_understood(
    tmp_path: Path, kind: str, edit: str
) -> None:
    home = Home(tmp_path / "home")
    edited = HAND_EDITS[edit](_real_fragment(home.profile, kind).text)

    verdict = home.says(edited)

    assert verdict == NO_EXPIRY_LINE, f"{kind}, {edit}: {verdict}"


@pytest.mark.parametrize("edit", list(SESSION_EDITS))
def test_a_guard_that_is_not_the_block_the_renderer_writes_is_not_understood(
    tmp_path: Path, edit: str
) -> None:
    home = Home(tmp_path / "home")
    text = _real_fragment(home.profile, "session").text
    edited = SESSION_EDITS[edit](text)
    changed = edited != text
    assert changed, f"{edit}: the edit changed nothing"

    verdict = home.says(edited)

    assert verdict == NO_EXPIRY_LINE, f"{edit}: {verdict}"


@pytest.mark.parametrize("edit", list(STATIC_EDITS))
def test_a_fragment_with_no_guard_that_is_not_the_exports_of_a_key_is_not_a_pass(
    tmp_path: Path, edit: str
) -> None:
    home = Home(tmp_path / "home")
    text = _real_fragment(home.profile, "long-lived key").text

    verdict = home.says(STATIC_EDITS[edit](text))

    assert verdict == NO_EXPIRY_LINE, f"{edit}: {verdict}"


@pytest.mark.parametrize("edit", list(SESSION_KEY_EDITS))
def test_a_block_that_does_not_export_the_session_is_not_a_pass(
    tmp_path: Path, edit: str
) -> None:
    """The block of a session is understood by its lines and passes by what it exports,
    as the fragment of a long-lived key does. Each edit leaves a block of the right
    lines whose exports no shell makes a session of, and so none may be a pass."""
    home = Home(tmp_path / "home")
    real = _real_fragment(home.profile, "session")
    edited = SESSION_KEY_EDITS[edit](real.text)
    changed = edited != real.text
    assert changed, f"{edit}: the edit changed nothing"
    backed = [
        shell
        for shell in SOURCING_SHELLS
        if _sourced_cleanly(shell, edited, tmp_path / "shell", exported=real.exported)
    ]
    assert not backed, f"{edit}: {backed} export the session after all"

    verdict = home.says(edited)

    assert verdict == NO_EXPIRY_LINE, f"{edit}: {verdict}"


def test_a_session_with_an_expiry_and_no_token_passes_and_every_shell_exports_it(
    tmp_path: Path,
) -> None:
    """The CLI prints an expiry with no session token for a key of a role that ends: the
    block exports the key and its secret, and the key rule asks for no token."""
    key, secret = sentinel("key"), sentinel("secret")
    home = Home(tmp_path / "home")
    text = _rendered(
        home.profile,
        _cli_output(
            token=False, key=key, secret=secret, expires_at=_iso(_now() + 100_000)
        ),
    )
    has_a_token = f"export {TOKEN_VAR}=" in text
    assert not has_a_token

    verdict = home.says(text)

    assert verdict is None, verdict
    for shell in SOURCING_SHELLS:
        clean = _sourced_cleanly(
            shell,
            text,
            tmp_path / "shell",
            exported=_exports(key, secret),
            unset=[TOKEN_VAR],
        )
        assert clean, f"{shell} does not export what the check passed"


def _passes_that_a_shell_does_not_back(
    home: Home, real: RealFragment, variants: Iterable[tuple[str, str]], folder: Path
) -> tuple[list[str], list[str]]:
    """The names of the `variants` of a real fragment that the check passes, and, among
    them, the names of those that a shell does not back. A pass is backed when bash, the
    bash 3.2 of this machine and zsh each source the bytes with status 0 and nothing on
    standard error, and export the key and its secret, byte for byte, and the token
    while the variant still exports one."""
    passed: list[str] = []
    not_backed: list[str] = []
    for name, edited in variants:
        if home.says(edited) is not None:
            continue
        passed.append(name)
        exported = {
            variable: value
            for variable, value in real.exported.items()
            if variable in (KEY_VAR, SECRET_VAR) or f"export {variable}='" in edited
        }
        unset = [
            *(variable for variable in real.exported if variable not in exported),
            *real.unset,
        ]
        if not all(
            _sourced_cleanly(shell, edited, folder, exported=exported, unset=unset)
            for shell in SOURCING_SHELLS
        ):
            not_backed.append(name)
    return passed, not_backed


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
def test_no_line_taken_out_of_a_real_fragment_is_a_pass_that_a_shell_does_not_back(
    tmp_path: Path, kind: str
) -> None:
    """Each line of a real fragment is taken out in turn: a comment, the guard, an
    export, a line of the document. A fragment that still passes is one every shell
    sources cleanly and exports the key and its secret with, and the token while its
    line is there, byte for byte."""
    home = Home(tmp_path / "home")
    real = _real_fragment(home.profile, kind)
    lines = real.text.splitlines(keepends=True)
    variants = [
        (f"line {number}", "".join(lines[:number] + lines[number + 1 :]))
        for number in range(len(lines))
    ]

    passed, not_backed = _passes_that_a_shell_does_not_back(
        home, real, variants, tmp_path / "shell"
    )

    assert passed, "no line can be taken out of the sample and leave a pass"
    assert not_backed == [], f"{kind}: {not_backed}"


def _structure_variants(text: str) -> Iterator[tuple[str, str]]:
    """Each line of `text` taken out, repeated, swapped with the next, moved to the end
    and moved to the start, one change at a time."""
    lines = text.splitlines(keepends=True)
    for number, line in enumerate(lines):
        rest = lines[:number] + lines[number + 1 :]
        yield f"line {number} taken out", "".join(rest)
        yield (
            f"line {number} repeated",
            "".join([*lines[: number + 1], line, *lines[number + 1 :]]),
        )
        if number + 1 < len(lines):
            swapped = list(lines)
            swapped[number], swapped[number + 1] = lines[number + 1], line
            yield f"line {number} swapped with the next", "".join(swapped)
        yield f"line {number} moved to the end", "".join([*rest, line])
        yield f"line {number} moved to the start", "".join([line, *rest])


def _hoisted_variants(text: str) -> Iterator[tuple[str, str]]:
    """The exports of a session's block lifted out of it, to the end of the file and to
    before the block, which leaves a block with nothing in it."""
    start, end = _block_bounds(text)
    lifted = "".join(
        line.removeprefix(INDENT) if line.startswith(f"{INDENT}export ") else line
        for line in text[start:end].splitlines(keepends=True)
    )
    emptied = text[:start] + text[end:]
    guard = emptied.index(hostcreds.EXPIRY_GUARD_BEFORE)
    yield "the exports lifted to the end of the file", emptied + lifted
    yield (
        "the exports lifted to before the block",
        emptied[:guard] + lifted + emptied[guard:],
    )


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
def test_no_change_of_the_structure_of_a_fragment_is_a_pass_a_shell_does_not_back(
    tmp_path: Path, kind: str
) -> None:
    """The class of a wrong pass is a fragment the renderer never writes that the reader
    still passes, so each line of a real fragment is taken out, repeated, swapped with
    the next, moved to the end and moved to the start, and the exports of a session's
    block are lifted out of it. A variant that passes is one every shell sources with
    status 0 and nothing on standard error, and exports the key and its secret, and the
    token while it exports one, from."""
    home = Home(tmp_path / "home")
    real = _real_fragment(home.profile, kind)
    variants = list(_structure_variants(real.text))
    if kind == "session":
        variants += list(_hoisted_variants(real.text))

    passed, not_backed = _passes_that_a_shell_does_not_back(
        home, real, variants, tmp_path / "shell"
    )

    assert passed, "no variant of the sample passes"
    assert len(passed) < len(variants), "every variant of the sample passes"
    assert not_backed == [], f"{kind}: {not_backed}"


@pytest.mark.parametrize(
    ("kind", "variable"),
    [
        ("long-lived key", KEY_VAR),
        ("long-lived key", SECRET_VAR),
        ("session", KEY_VAR),
        ("session", SECRET_VAR),
        ("session", TOKEN_VAR),
    ],
)
def test_an_empty_export_followed_by_an_export_of_the_same_name_is_a_pass(
    tmp_path: Path, kind: str, variable: str
) -> None:
    """The last export of a name is the one a shell ends with, so one with no value that
    a valid one follows is not a fragment without that variable."""
    home = Home(tmp_path / "home")
    real = _real_fragment(home.profile, kind)
    line = next(
        line
        for line in real.text.splitlines(keepends=True)
        if line.lstrip(" ").startswith(f"export {variable}='")
    )
    indent = line[: len(line) - len(line.lstrip(" "))]
    edited = real.text.replace(line, f"{indent}export {variable}=''\n{line}")
    changed = edited != real.text
    assert changed, f"{variable}: the edit changed nothing"

    verdict = home.says(edited)

    assert verdict is None, f"{kind}, {variable}: {verdict}"
    for shell in SOURCING_SHELLS:
        clean = _sourced_cleanly(
            shell, edited, tmp_path / "shell", exported=real.exported, unset=real.unset
        )
        assert clean, f"{shell} does not export what the check passed: {variable}"


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
@pytest.mark.parametrize("byte", ["\0", "\x01"], ids=["NUL", "SOH"])
def test_a_byte_the_reader_cannot_hold_is_never_a_pass_wherever_it_is(
    tmp_path: Path, kind: str, byte: str
) -> None:
    """A NUL byte ends the record of some `awk` and an SOH byte ends the record of the
    reader, so what follows either is hidden from the verdict and still run by a shell.
    The byte goes in at each place a cut is likeliest to read as a whole file: either
    side of every quote and newline, and through the word `export`."""
    home = Home(tmp_path / "home")
    text = _real_fragment(home.profile, kind).text
    passed = [
        offset
        for offset in _boundaries(text)
        if home.says(text[:offset] + byte + text[offset:]) is None
    ]

    assert passed == [], f"{kind}: a pass with the byte at {passed}"


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
def test_comments_and_blank_lines_are_part_of_a_fragment_that_is_understood(
    tmp_path: Path, kind: str
) -> None:
    """A comment with a quote in it is a comment, and a blank line is nothing: a person
    who annotates the file has not damaged it."""
    home = Home(tmp_path / "home")
    real = _real_fragment(home.profile, kind)
    text = "# a note\n\n" + real.text + "\n# it's a note with a quote\n\n"

    verdict = home.says(text)

    assert verdict is None, f"{kind}: {verdict}"
    for shell in SOURCING_SHELLS:
        clean = _sourced_cleanly(
            shell, text, tmp_path / "shell", exported=real.exported, unset=real.unset
        )
        assert clean, f"{shell} does not export what the check passed: {kind}"


def test_a_notice_that_belongs_to_the_profile_is_the_one_the_check_looks_for(
    tmp_path: Path,
) -> None:
    """The block is the one `render_env_fragment` writes for the profile that is being
    checked, so the notice is the one that names its refresh command."""
    home = Home(tmp_path / "home")
    text = _real_fragment(home.profile, "session").text
    names_the_profile = f"PROFILE={NAME}" in text
    assert names_the_profile

    verdict = home.says(text)

    assert verdict is None, verdict


# The names of AWS profiles with what a name of letters alone does not have: a digit, a
# dash, a dot and an upper case letter. The raw document of the session is exported
# under `AWS_EXPORT_<NAME>` with each of those but a digit made an underscore, and the
# notice of the block names it.
AWS_NAMES = ["prod-1", "a.b", "Prod_X9"]


def _profile_with_aws(name: str) -> Profile:
    """The fixture's bedrock profile, whose exported AWS profile is `name`."""
    dev = fixture_document()["aws"]["profiles"]["example-dev"]
    return profile_of(
        (
            ("claude",),
            {
                "provider": "bedrock",
                "bedrock": {"aws_profile": name, "region": "us-east-1"},
            },
        ),
        (("secrets",), {}),
        (("aws", "profiles"), {name: dev}),
        (("aws", "export"), [name]),
    )


@pytest.mark.parametrize("kind", ["long-lived key", "session"])
@pytest.mark.parametrize("name", AWS_NAMES)
def test_an_aws_profile_with_a_digit_or_punctuation_in_its_name_passes_end_to_end(
    tmp_path: Path, name: str, kind: str
) -> None:
    """The fragment is rendered for the profile by the code a push runs and read by the
    check of that profile, so the name the renderer writes is the name the reader
    takes: letters, digits and underscores."""
    home = Home(tmp_path / "home", _profile_with_aws(name))
    real = _real_fragment(home.profile, kind)
    variable = hostcreds.aws_export_name(name)
    exports_it = f"export {variable}='" in real.text
    assert exports_it, f"{name}: the fragment does not export {variable}"

    verdict = home.says(real.text)

    assert verdict is None, f"{name}, {kind}: {verdict}"
    for shell in SOURCING_SHELLS:
        clean = _sourced_cleanly(
            shell,
            real.text,
            tmp_path / "shell",
            exported=real.exported,
            unset=real.unset,
        )
        assert clean, f"{shell} does not export what the check passed: {name}"


def test_a_fragment_written_for_another_aws_profile_is_not_understood(
    tmp_path: Path,
) -> None:
    """The notice of the block names the exported session, so a fragment of another AWS
    profile that was put in the file of this one is not the block this check reads."""
    home = Home(tmp_path / "home")
    other = Home(tmp_path / "other", _profile_with_aws("other-dev"))
    text = _real_fragment(other.profile, "session").text
    own = other.says(text)
    assert own is None, f"the fragment is not one that its own profile passes: {own}"

    verdict = home.says(text)

    assert verdict == NO_EXPIRY_LINE, verdict


def test_a_line_that_reads_as_the_expiry_line_inside_a_value_is_one_more_expiry_line(
    tmp_path: Path,
) -> None:
    """The reader counts the lines that read as the expiry line before it parses, so one
    that is inside a quoted value is one of them. No value the CLI prints holds one."""
    home = Home(tmp_path / "home")
    epoch = _now() + 10_000
    guard = f"{hostcreds.EXPIRY_GUARD_BEFORE}{epoch}{hostcreds.EXPIRY_GUARD_AFTER}"
    text = _rendered(
        home.profile,
        _cli_output(key=f"a\n{guard}\nb", expires_at=_iso(_now() + 100_000)),
    )

    verdict = home.says(text)

    assert verdict == SEVERAL_EXPIRY_LINES, verdict


# The words that the program which reads the fragment answers with, and what each is.
AWK_ANSWERS = [
    ("static\n", None),
    ("several\n", SEVERAL_EXPIRY_LINES),
    ("bad-epoch\n", BAD_EPOCH),
    ("not-understood\n", NO_EXPIRY_LINE),
    (f"guarded {FAR_FUTURE}\n", None),
    ("guarded 5\n", EXPIRED),
    ("guarded abc\n", NOT_UNDERSTOOD),
    ("guarded\n", NOT_UNDERSTOOD),
    ("guarded  5\n", NOT_UNDERSTOOD),
    ("guarded 5 5\n", NOT_UNDERSTOOD),
    ("static extra\n", NOT_UNDERSTOOD),
    ("static static\n", NOT_UNDERSTOOD),
    ("Static\n", NOT_UNDERSTOOD),
    (" static\n", NOT_UNDERSTOOD),
    ("several static\n", NOT_UNDERSTOOD),
    ("0\n", NOT_UNDERSTOOD),
    ("", NOT_UNDERSTOOD),
]


@pytest.mark.parametrize(("answer", "problem"), AWK_ANSWERS)
def test_the_word_the_reader_of_the_fragment_prints_is_what_decides(
    tmp_path: Path, answer: str, problem: str | None
) -> None:
    """The verdict is the word the program printed, and any other output is an answer
    that is not understood: no status stands for a pass."""
    world = _bedrock_world(tmp_path)
    program = f"#!/bin/sh\nprintf '%s' {shlex.quote(answer)}\nexit 0\n"

    outcome = _session(
        world, ToolStandingIn(world.container, SESSION_SCRIPT, "awk", program)
    )

    assert outcome == problem


@pytest.mark.parametrize("printed", ["", "static\n", "guarded 99999999999\n"])
@pytest.mark.parametrize("status", [1, 2, 58, 255])
def test_a_reader_of_the_fragment_that_fails_is_a_failure_whatever_it_printed(
    tmp_path: Path, status: int, printed: str
) -> None:
    """A program that exits with a status has failed, and the word it printed before it
    did is no answer: a status of 58 that no longer means anything is no pass."""
    world = _bedrock_world(tmp_path)
    program = f"#!/bin/sh\nprintf '%s' {shlex.quote(printed)}\nexit {status}\n"

    outcome = _session(
        world, ToolStandingIn(world.container, SESSION_SCRIPT, "awk", program)
    )

    assert outcome == AWK_FAILED


# ---------------------------------------------------------------------------
# the whole command
# ---------------------------------------------------------------------------


def _wired(
    root: Path,
    edits: tuple[tuple[tuple[str, ...], object], ...],
    *,
    login_shell: str,
    block: bool = True,
) -> tuple[Wire, Path, str]:
    """A container with the startup files of `login_shell` and a Mac behind one wire,
    and the profile on disk, `demo`, that the commands are given; the key is the third
    item."""
    key = sentinel("provider-key")
    mac, values = a_mac(keychain_project="general-dev", with_any_service=key)
    container = a_container(root / "container", values, login_shell=login_shell)
    install_startup(container, block=block)
    return Wire(container, mac), profile_on_disk(root, *edits, name=NAME), key


ZAI = ((("claude",), {"provider": "zai"}),)
BEDROCK = (
    (
        ("claude",),
        {
            "provider": "bedrock",
            "bedrock": {"aws_profile": AWS_PROFILE, "region": "us-east-1"},
        },
    ),
)


def test_the_command_prints_a_pass_for_a_key_the_login_shell_exports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wire, profile, _ = _wired(tmp_path, ZAI, login_shell="bash")
    run_profile_command(monkeypatch, capsys, wire, PUSH, profile_file=profile)

    code, out, err = run_profile_command(
        monkeypatch, capsys, wire, VERIFY, profile_file=profile
    )

    assert code == 0, err
    assert f"PASS {_key_item('ZAI_API_KEY')}" in out.splitlines()
    assert err == ""


def test_the_command_says_a_rebuild_applies_a_key_that_is_not_exported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wire, profile, key = _wired(tmp_path, ZAI, login_shell="zsh", block=False)
    run_profile_command(monkeypatch, capsys, wire, PUSH, profile_file=profile)

    code, out, err = run_profile_command(
        monkeypatch, capsys, wire, VERIFY, profile_file=profile
    )

    item = _key_item("ZAI_API_KEY")
    assert code == 1
    assert err.splitlines() == [
        f"FAIL {item}: {_not_set('ZAI_API_KEY', 'zai')}",
        "1 check failed",
        f"For {item}: only a rebuild applies it, then check again:",
        f"  make rebuild PROFILE={NAME}",
        f"  make verify-container PROFILE={NAME}",
    ]
    assert item not in out
    assert not said_in({"the key": key}, out + err)


def test_the_command_says_a_push_replaces_an_expired_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wire, profile, _ = _wired(tmp_path, BEDROCK, login_shell="bash")
    run_profile_command(monkeypatch, capsys, wire, PUSH, profile_file=profile)
    parsed = profile_module().load_profile(profile)
    wire.container.write(FRAGMENT, _fragment(parsed, _iso(_now() - 3600)))

    code, out, err = run_profile_command(
        monkeypatch, capsys, wire, VERIFY, profile_file=profile
    )

    item = _session_item()
    assert code == 1
    assert err.splitlines() == [
        f"FAIL {item}: {EXPIRED}",
        "1 check failed",
        f"For {item}: push the profile again, then check again:",
        f"  make push-creds PROFILE={NAME}",
        f"  make verify-container PROFILE={NAME}",
    ]
    assert item not in out


def test_the_command_prints_a_pass_for_a_session_that_has_not_expired(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wire, profile, _ = _wired(tmp_path, BEDROCK, login_shell="bash")
    run_profile_command(monkeypatch, capsys, wire, PUSH, profile_file=profile)

    code, out, err = run_profile_command(
        monkeypatch, capsys, wire, VERIFY, profile_file=profile
    )

    assert code == 0, err
    assert f"PASS {_session_item()}" in out.splitlines()


def test_a_bedrock_profile_that_names_no_aws_profile_is_refused_before_any_check() -> (
    None
):
    """The session check is built from the AWS profile the profile names: one
    that uses bedrock and names none has no fragment to ask about, so the
    refusal comes before any container is asked anything. The parser refuses
    the shape at read time, so the model object is built here, as a caller
    holding the model directly would hold it."""
    import dataclasses

    provider_checks = module("profile_provider")
    parsed = profile_of(
        (
            ("claude",),
            {
                "provider": "bedrock",
                "bedrock": {"aws_profile": "example-dev", "region": "us-east-1"},
            },
        ),
        (("secrets",), {}),
    )
    without_bedrock = dataclasses.replace(
        parsed, claude=dataclasses.replace(parsed.claude, bedrock=None)
    )

    with pytest.raises(ValueError, match="names no AWS profile for it"):
        provider_checks.provider_checks(without_bedrock)
