"""Readiness: whether what a profile names is there on this machine, for
`make profile-validate`.

`devcontainer_config.profile_ready.check` puts every question a push would put to this
machine, the keychain for each secret, the git credential helper and `gh` for each
account and `aws` for the exported session, and reports every item that is missing with
the command that fixes it, so a machine is repaired in one pass. The cases run it over
`FakeMac`, the Mac of the push suites, which answers each command with a sentinel
generated for the run, so a case can say where a value may appear: nowhere. A case that
needs a keychain state `FakeMac` does not say, an empty password or a read the keychain
refuses, puts the `FakeKeychain` of the `creds-init` suites in its place. They run the
command too, in-process through `cli.main`, for what it prints and its exit code.

The suites that run the real make target over stand-in commands are in
`tests/test_profile_make_targets.py`.
"""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest
from command_wait_support import (
    COMMAND_TIMEOUT_VARIABLE,
    answer_deadline_seconds,
    assert_not_ended_by_the_deadline,
    deadline_seconds,
)
from devcontainer_config import hostcreds, profile_ready, profile_select
from devcontainer_config.hostcreds import CredentialSpec
from devcontainer_config.repo import PROJECT_NAME
from executable_support import MISSING_TOOL_ERRORS
from gitfixtures import commit_text, generated_root, init_repo, run_cli
from keychain_support import (
    ITEM_NOT_FOUND_MESSAGE,
    READ_REFUSED_MESSAGE,
    READ_REFUSED_STATUS,
    STORED_PASSWORDS,
    FakeKeychain,
)
from profile_push_support import Edit, FakeMac, a_mac, profile_of, sentinel
from profile_ready_support import (
    NOT_UTF8,
    MacStubs,
    stock_the_fixture_profile,
)
from profile_select_support import (
    PROFILES_VARIABLE,
    profile_file,
    profiles_repo,
    valid_documents,
)
from profile_support import changed, fixture_document

PROFILE = "demo"

# Every item the fixture profile asks this machine for, in the order a push resolves
# them.
ALL_ITEMS = (
    "secret EXAMPLE_API_TOKEN",
    "secret ZAI_API_KEY",
    "git credentials of personal-user",
    "git credentials of work-user",
    "gh sign-in personal-user",
    "gh sign-in work-user",
    "aws export example-dev",
)

TOKEN_SERVICE = f"devcontainer/{PROJECT_NAME}/EXAMPLE_API_TOKEN"
TOKEN_ITEM, ZAI_ITEM = ALL_ITEMS[:2]
ZAI_SERVICE = "example-service"
ZAI_ACCOUNT = "personal-user"

# What a person does about a keychain that would not answer, whether it refused the read
# or nobody answered its prompt: `make creds-init` cannot do either.
UNANSWERED_FIX = (
    "unlock the keychain or allow the access, then run make profile-validate "
    f"PROFILE={PROFILE} again"
)


def _mac() -> tuple[FakeMac, Mapping[str, str]]:
    """The Mac of the push suites, with the keychain items named for the pinned
    project."""
    return a_mac(keychain_project=PROJECT_NAME)


def _check(mac: FakeMac, *edits: Edit) -> profile_ready.Readiness:
    return profile_ready.check(profile_of(*edits), mac, committed=True)


def _missing(readiness: profile_ready.Readiness) -> dict[str, profile_ready.Missing]:
    return {missing.item: missing for missing in readiness.missing}


def _keychain_specs() -> list[CredentialSpec]:
    """The keychain secrets of the fixture profile, in the order of a push."""
    return [
        spec
        for spec in hostcreds.specs_from_profile(profile_of(), PROJECT_NAME)
        if spec.source == hostcreds.SOURCE_KEYCHAIN
    ]


# ---------------------------------------------------------------------------
# what is asked, and what is found
# ---------------------------------------------------------------------------


def test_a_machine_that_has_everything_the_profile_names_is_ready() -> None:
    mac, _ = _mac()

    readiness = _check(mac)

    assert readiness.ok
    assert readiness.ready == ALL_ITEMS
    assert readiness.missing == ()
    assert readiness.missing_lines() == ()
    assert readiness.ready_lines() == tuple(f"READY {item}" for item in ALL_ITEMS)


def test_every_missing_item_is_listed_in_the_order_a_push_resolves_them() -> None:
    mac, _ = _mac()
    mac.keychain.clear()
    mac.git.pop("work-user")
    mac.gh.clear()
    mac.aws.clear()

    readiness = _check(mac)

    assert not readiness.ok
    assert [missing.item for missing in readiness.missing] == [
        "secret EXAMPLE_API_TOKEN",
        "secret ZAI_API_KEY",
        "git credentials of work-user",
        "gh sign-in personal-user",
        "gh sign-in work-user",
        "aws export example-dev",
    ]
    assert readiness.ready == ("git credentials of personal-user",)


def test_each_missing_item_names_its_problem_and_the_command_that_fixes_it() -> None:
    mac, _ = _mac()
    mac.keychain.clear()
    mac.git.pop("work-user")
    mac.gh.pop("work-user")
    mac.aws.clear()

    found = _missing(_check(mac))

    assert found["secret EXAMPLE_API_TOKEN"].fix == f"make creds-init PROFILE={PROFILE}"
    assert found["secret ZAI_API_KEY"].fix == f"make creds-init PROFILE={PROFILE}"
    assert f'service "{TOKEN_SERVICE}"' in found["secret EXAMPLE_API_TOKEN"].problem
    assert "account" not in found["secret EXAMPLE_API_TOKEN"].problem
    assert 'service "example-service", account "personal-user"' in (
        found["secret ZAI_API_KEY"].problem
    )
    for item in ("git credentials of work-user", "gh sign-in work-user"):
        assert (
            found[item].fix
            == "gh auth login --hostname github.com, signing in as work-user"
        )
    assert "github.com" in found["git credentials of work-user"].problem
    assert found["aws export example-dev"].fix == "aws sso login --profile example-dev"
    assert found["secret ZAI_API_KEY"].line == (
        f"MISSING secret ZAI_API_KEY: {found['secret ZAI_API_KEY'].problem}. "
        f"Fix: make creds-init PROFILE={PROFILE}"
    )


def test_a_profile_that_does_not_sign_gh_in_asks_nothing_of_gh() -> None:
    mac, _ = _mac()
    mac.gh.clear()

    readiness = _check(mac, (("github", "gh"), False))

    assert readiness.ok
    assert not [item for item in readiness.ready if item.startswith("gh sign-in")]
    assert not [call for call in mac.calls if call.argv[0] == "gh"]


def test_a_profile_that_exports_no_session_asks_nothing_of_aws() -> None:
    mac, _ = _mac()
    mac.aws.clear()

    readiness = _check(mac, (("aws", "export"), []))

    assert readiness.ok
    assert not [item for item in readiness.ready if item.startswith("aws export")]
    assert not [call for call in mac.calls if call.argv[0] == "aws"]


def test_a_profile_with_no_secret_asks_nothing_of_the_keychain() -> None:
    mac, _ = _mac()

    readiness = _check(mac, (("secrets",), {}))

    assert readiness.ok
    assert not [call for call in mac.calls if call.argv[0] == "security"]


def test_the_account_a_route_names_is_asked_for_once_after_the_default() -> None:
    probes = profile_ready.probes(profile_of(), committed=True)

    git_items = [
        probe.item for probe in probes if probe.item.startswith("git credentials of")
    ]
    assert git_items == [
        "git credentials of personal-user",
        "git credentials of work-user",
    ]


# ---------------------------------------------------------------------------
# a value is never read out loud
# ---------------------------------------------------------------------------


def test_each_keychain_item_is_read_with_the_argv_the_push_reads_it_with() -> None:
    mac, _ = _mac()

    _check(mac)

    read = [call.argv for call in mac.calls if call.argv[0] == "security"]
    assert read == [hostcreds.keychain_find_argv(spec) for spec in _keychain_specs()]
    lookups = [
        ("security", "find-generic-password", "-s", TOKEN_SERVICE),
        ("security", "find-generic-password", "-s", ZAI_SERVICE, "-a", ZAI_ACCOUNT),
    ]
    assert [tuple(word for word in argv if word != "-w") for argv in read] == lookups
    assert [argv.count("-w") for argv in read] == [1, 1], (
        "the read flag is the one change from asking whether an item is there"
    )


@pytest.mark.parametrize("complete", [True, False], ids=["ready", "not ready"])
def test_no_value_reaches_a_result_a_line_or_a_command_line(complete: bool) -> None:
    mac, values = _mac()
    if not complete:
        mac.keychain.pop(TOKEN_SERVICE)
        mac.gh.pop("work-user")
    sentinels = list(values.values())

    readiness = _check(mac)

    assert readiness.ok is complete
    shown = "\n".join(
        [
            repr(readiness),
            *readiness.ready_lines(),
            *readiness.missing_lines(),
            mac.argv_text(),
        ]
    )
    assert mac.calls, "the Mac was asked, so it had values to answer with"
    for value in sentinels:
        assert value not in shown


def test_what_the_helpers_say_is_never_repeated() -> None:
    """A helper's message may quote a command's output, so a line holds its own words
    only."""
    mac, values = _mac()
    leaking = _LeakyMac(mac, values["git-work-user"])

    readiness = profile_ready.check(profile_of(), leaking, committed=True)

    assert "git credentials of work-user" in _missing(readiness)
    shown = "\n".join([repr(readiness), *readiness.missing_lines()])
    assert values["git-work-user"] not in shown
    assert "leaked" not in shown


class _LeakyMac:
    """A Mac whose git helper fails with a message that quotes a secret, as a broken one
    might."""

    def __init__(self, mac: FakeMac, secret: str) -> None:
        self._mac = mac
        self._secret = secret

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if tuple(argv[:3]) == ("git", "credential", "fill") and "work-user" in (
            stdin or ""
        ):
            return subprocess.CompletedProcess(
                argv, 128, "", f"leaked password={self._secret} in an error\n"
            )
        return self._mac(argv, stdin, env=env)


# ---------------------------------------------------------------------------
# an item is ready exactly when a push would resolve it
# ---------------------------------------------------------------------------

# What the keychain says of the first secret of the fixture profile, in each state the
# check tells apart: it holds a password, it holds an empty one, it holds no item, and
# it would not answer the read.
KEYCHAIN_STATES = ("present", "empty", "missing", "refused")


class _KeychainOf:
    """The Mac of the push suites with a `FakeKeychain` for its keychain: `security`
    goes to the keychain and every other command to the Mac."""

    def __init__(self, keychain: FakeKeychain) -> None:
        self.mac, self.values = _mac()
        self.keychain = keychain

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == "security":
            return self.keychain(argv, stdin, env=env)
        return self.mac(argv, stdin, env=env)

    def argv_text(self) -> str:
        """Every command line either of them was given."""
        return "\n".join([self.mac.argv_text(), self.keychain.argv_text()])


def _keychain_in(state: str) -> tuple[FakeKeychain, tuple[str, ...]]:
    """A keychain whose first secret is in `state` and whose second holds a password,
    and the texts no output may hold: each password it holds, and what a failed read
    prints."""
    token = sentinel("keychain-token")
    zai = sentinel("keychain-zai")
    keychain = FakeKeychain()
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = zai
    if state in ("present", "refused"):
        keychain.items[(TOKEN_SERVICE, None)] = token
    if state == "empty":
        keychain.items[(TOKEN_SERVICE, None)] = ""
    if state == "refused":
        keychain.read_fails[TOKEN_SERVICE] = READ_REFUSED_STATUS
    return keychain, (token, zai, READ_REFUSED_MESSAGE, ITEM_NOT_FOUND_MESSAGE)


@pytest.mark.parametrize(
    ("item", "key", "where"),
    [
        (TOKEN_ITEM, (TOKEN_SERVICE, None), f'service "{TOKEN_SERVICE}"'),
        (
            ZAI_ITEM,
            (ZAI_SERVICE, ZAI_ACCOUNT),
            f'service "{ZAI_SERVICE}", account "{ZAI_ACCOUNT}"',
        ),
    ],
    ids=["no account", "an account"],
)
def test_an_item_whose_password_is_empty_is_not_ready(
    item: str, key: tuple[str, str | None], where: str
) -> None:
    keychain, _ = _keychain_in("present")
    keychain.items[key] = ""

    readiness = profile_ready.check(profile_of(), _KeychainOf(keychain), committed=True)

    found = _missing(readiness)
    assert list(found) == [item]
    assert found[item].problem == (
        f"the keychain item with {where} holds an empty password"
    )
    assert found[item].fix == f"make creds-init PROFILE={PROFILE}"
    assert readiness.ready == tuple(other for other in ALL_ITEMS if other != item)


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "not committed"])
def test_an_empty_item_is_repaired_the_way_a_missing_one_is(committed: bool) -> None:
    keychain, _ = _keychain_in("empty")
    keychain.items.pop((ZAI_SERVICE, ZAI_ACCOUNT))

    readiness = profile_ready.check(
        profile_of(), _KeychainOf(keychain), committed=committed
    )

    found = _missing(readiness)
    assert set(found) == {TOKEN_ITEM, ZAI_ITEM}
    fix = profile_ready.creds_init_fix(PROFILE, committed=committed)
    assert found[TOKEN_ITEM].fix == fix
    assert found[ZAI_ITEM].fix == fix


@pytest.mark.parametrize(
    ("stored", "resolves"),
    [
        pytest.param(stored, resolves, id=label)
        for stored, resolves, label in STORED_PASSWORDS
    ],
)
def test_an_item_is_ready_exactly_when_the_push_resolves_it(
    stored: str, resolves: bool
) -> None:
    """The keychain adds one newline to what it prints, and a push removes that one and
    nothing else, so a password of a newline or a space is a password."""
    keychain = FakeKeychain()
    keychain.items[(TOKEN_SERVICE, None)] = stored
    spec = _keychain_specs()[0]
    [probe] = [
        probe
        for probe in profile_ready.probes(profile_of(), committed=True)
        if probe.item == TOKEN_ITEM
    ]

    try:
        hostcreds.resolve_keychain(spec, keychain)
    except hostcreds.ResolutionError:
        pushed = False
    else:
        pushed = True

    assert pushed is resolves, "the push's rule is the one this case pins"
    assert (probe.ask(keychain) is None) is pushed


def test_a_read_the_keychain_refuses_is_not_ready_and_gives_the_cause() -> None:
    keychain, hidden = _keychain_in("refused")
    runner = _KeychainOf(keychain)

    readiness = profile_ready.check(profile_of(), runner, committed=True)

    found = _missing(readiness)
    assert list(found) == [TOKEN_ITEM]
    assert found[TOKEN_ITEM].problem == (
        f'the keychain would not say whether the item with service "{TOKEN_SERVICE}" '
        f"is there (status {READ_REFUSED_STATUS}; a locked keychain or an access "
        "prompt that was denied can do that)"
    )
    assert found[TOKEN_ITEM].fix == UNANSWERED_FIX, (
        "creds-init cannot unlock a keychain or answer a prompt"
    )
    assert TOKEN_ITEM not in readiness.ready
    for text in hidden:
        assert text not in "\n".join(readiness.missing_lines())


def test_a_missing_item_keeps_the_line_it_has_always_had() -> None:
    readiness = profile_ready.check(
        profile_of(), _KeychainOf(FakeKeychain()), committed=True
    )

    found = _missing(readiness)
    assert found[TOKEN_ITEM].problem == (
        f'the keychain holds no item with service "{TOKEN_SERVICE}"'
    )
    assert found[ZAI_ITEM].problem == (
        f'the keychain holds no item with service "{ZAI_SERVICE}", '
        f'account "{ZAI_ACCOUNT}"'
    )
    for item in (TOKEN_ITEM, ZAI_ITEM):
        assert found[item].fix == f"make creds-init PROFILE={PROFILE}"


@pytest.mark.parametrize("state", KEYCHAIN_STATES)
def test_no_value_reaches_a_result_or_a_command_line_whatever_the_keychain_says(
    state: str,
) -> None:
    keychain, hidden = _keychain_in(state)
    runner = _KeychainOf(keychain)

    readiness = profile_ready.check(profile_of(), runner, committed=True)

    assert readiness.ok is (state == "present")
    shown = "\n".join(
        [
            repr(readiness),
            *readiness.ready_lines(),
            *readiness.missing_lines(),
            runner.argv_text(),
        ]
    )
    assert keychain.calls, "the keychain was asked, so it had values to answer with"
    for text in (*hidden, *runner.values.values()):
        assert text not in shown


@pytest.mark.parametrize("state", KEYCHAIN_STATES)
def test_no_value_reaches_an_output_or_a_log_whatever_the_keychain_says(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    state: str,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    keychain, hidden = _keychain_in(state)
    runner = _KeychainOf(keychain)

    with caplog.at_level(logging.DEBUG):
        code, out, err = _validate(monkeypatch, capsys, root, runner)

    assert (code == 0) is (state == "present"), err
    shown = "\n".join([out, err, caplog.text, runner.argv_text()])
    for text in (*hidden, *runner.values.values()):
        assert text not in shown


def test_the_command_does_not_approve_a_secret_whose_password_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The item exists and its value is an empty line, which a push refuses."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    keychain, _ = _keychain_in("empty")

    code, out, err = _validate(monkeypatch, capsys, root, _KeychainOf(keychain))

    assert code == 1
    assert out.splitlines() == [f"READY {item}" for item in ALL_ITEMS[1:]]
    assert err.splitlines() == [
        f"MISSING {TOKEN_ITEM}: the keychain item with service "
        f'"{TOKEN_SERVICE}" holds an empty password. '
        f"Fix: make creds-init PROFILE={PROFILE}",
        f"1 item is missing, so this machine is not ready for the profile {PROFILE}",
    ]


# ---------------------------------------------------------------------------
# a keychain that never answers, and one that answers in bytes that are not text
# ---------------------------------------------------------------------------

# These cases run the production runner, `hostcreds.subprocess_runner`, over stand-ins
# of the four commands (`tests/profile_ready_support.py`) first on PATH, since the
# deadline of a command and the reading of its answer as text are the runner's.


def _a_machine_whose_first_secret_is_asked_of_a_stand_in(
    tmp_path: Path,
) -> tuple[MacStubs, list[str]]:
    """Stand-ins that answer for everything the fixture profile names but its first
    secret, and the values they answer with."""
    stubs = MacStubs(tmp_path)
    planted = stock_the_fixture_profile(
        stubs, token_service=TOKEN_SERVICE, keychain=False
    )
    zai = sentinel("keychain-zai")
    stubs.keychain_has(ZAI_SERVICE, ZAI_ACCOUNT, zai)
    return stubs, [*planted, zai]


def _did_not_answer(seconds: float) -> str:
    return (
        f'the keychain did not answer for the item with service "{TOKEN_SERVICE}" '
        f"within {seconds:g} seconds (set {COMMAND_TIMEOUT_VARIABLE} to wait longer)"
    )


def test_a_keychain_that_never_answers_is_not_ready_and_says_how_long_it_waited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stubs, planted = _a_machine_whose_first_secret_is_asked_of_a_stand_in(tmp_path)
    stubs.keychain_never_answers(TOKEN_SERVICE, None)
    seconds = stubs.on_path(monkeypatch, deadline=deadline_seconds())

    readiness = profile_ready.check(
        profile_of(), hostcreds.subprocess_runner, committed=True
    )

    found = _missing(readiness)
    assert list(found) == [TOKEN_ITEM]
    assert found[TOKEN_ITEM].problem == _did_not_answer(seconds)
    assert found[TOKEN_ITEM].fix == UNANSWERED_FIX, (
        "creds-init stores a value, and nothing is wrong with the value"
    )
    assert readiness.ready == ALL_ITEMS[1:], "the items after it are still asked"
    for value in planted:
        assert value not in repr(readiness) + stubs.argv_text()


def test_the_command_reports_a_keychain_that_never_answers_without_creds_init_advice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    stubs, planted = _a_machine_whose_first_secret_is_asked_of_a_stand_in(tmp_path)
    stubs.keychain_never_answers(TOKEN_SERVICE, None)
    seconds = stubs.on_path(monkeypatch, deadline=deadline_seconds())

    code, out, err = _validate(monkeypatch, capsys, root, hostcreds.subprocess_runner)

    assert code == 1
    assert out.splitlines() == [f"READY {item}" for item in ALL_ITEMS[1:]]
    assert err.splitlines() == [
        f"MISSING {TOKEN_ITEM}: {_did_not_answer(seconds)}. Fix: {UNANSWERED_FIX}",
        f"1 item is missing, so this machine is not ready for the profile {PROFILE}",
    ]
    assert "creds-init" not in err
    for value in planted:
        assert value not in out + err + stubs.argv_text()


def test_a_keychain_that_answers_in_bytes_that_are_not_text_is_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push reads the answer as UTF-8 and cannot read this one, so it is not ready,
    and the line says what the bytes were not as little as it says anything of them."""
    stubs, planted = _a_machine_whose_first_secret_is_asked_of_a_stand_in(tmp_path)
    stubs.keychain_answers_with(TOKEN_SERVICE, None, NOT_UTF8)
    seconds = stubs.on_path(monkeypatch, deadline=answer_deadline_seconds())

    readiness = profile_ready.check(
        profile_of(), hostcreds.subprocess_runner, committed=True
    )

    found = _missing(readiness)
    assert list(found) == [TOKEN_ITEM]
    assert_not_ended_by_the_deadline(found[TOKEN_ITEM].problem, seconds)
    assert found[TOKEN_ITEM].problem == (
        f'the keychain answered for the item with service "{TOKEN_SERVICE}" in text '
        "that is not UTF-8, which a push cannot read either"
    )
    assert found[TOKEN_ITEM].fix == UNANSWERED_FIX
    assert readiness.ready == ALL_ITEMS[1:], "the items after it are still asked"
    shown = "\n".join([repr(readiness), *readiness.missing_lines()])
    for hidden in (*planted, "0xff", "invalid start byte", "position"):
        assert hidden not in shown.lower()


# ---------------------------------------------------------------------------
# a command that is not there
# ---------------------------------------------------------------------------


class _WithoutCommand:
    """A Mac with one command not installed: asking for it raises, as a runner does.

    `missing` makes the error a runner raises for the program it was asked to start.
    """

    def __init__(
        self, mac: FakeMac, command: str, missing: Callable[[str], Exception]
    ) -> None:
        self._mac = mac
        self._command = command
        self._missing = missing

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == self._command:
            raise self._missing(self._command)
        return self._mac(argv, stdin, env=env)


@pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)
@pytest.mark.parametrize("command", ["security", "git", "gh", "aws"])
def test_a_command_that_is_not_installed_stops_the_check_naming_it(
    command: str, missing: Callable[[str], Exception]
) -> None:
    mac, _ = _mac()

    with pytest.raises(profile_ready.ReadinessError) as raised:
        profile_ready.check(
            profile_of(), _WithoutCommand(mac, command, missing), committed=True
        )

    assert f"'{command}' is not on PATH" in str(raised.value)
    assert "Install it" in str(raised.value)


# ---------------------------------------------------------------------------
# profile-validate, in-process
# ---------------------------------------------------------------------------


def _validate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path | None,
    mac: object,
    *,
    profile: str | None = PROFILE,
) -> tuple[int, str, str]:
    """`cli profile-validate` over `root`, with the Mac faked: the exit code, stdout and
    stderr."""
    monkeypatch.setattr("devcontainer_config.hostcreds.subprocess_runner", mac)
    directory = None if root is None else str(root)
    for variable, value in (("PROFILE", profile), (PROFILES_VARIABLE, directory)):
        if value is None:
            monkeypatch.delenv(variable, raising=False)
        else:
            monkeypatch.setenv(variable, value)
    code = run_cli(
        monkeypatch, Path(__file__).resolve().parents[1], ["profile-validate"]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_the_command_approves_a_profile_only_when_nothing_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    mac, _ = _mac()

    code, out, err = _validate(monkeypatch, capsys, root, mac)

    assert code == 0, err
    assert out.splitlines() == [
        *(f"READY {item}" for item in ALL_ITEMS),
        f"approved: {PROFILE}",
    ]
    assert err == ""


def test_the_command_lists_what_is_ready_and_what_is_missing_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    mac, _ = _mac()
    mac.keychain.clear()

    code, out, err = _validate(monkeypatch, capsys, root, mac)

    assert code == 1
    assert "approved" not in out
    assert out.splitlines() == [f"READY {item}" for item in ALL_ITEMS[2:]]
    lines = err.splitlines()
    assert [line.split(":")[0] for line in lines[:2]] == [
        "MISSING secret EXAMPLE_API_TOKEN",
        "MISSING secret ZAI_API_KEY",
    ]
    assert lines[2:] == [
        f"2 items are missing, so this machine is not ready for the profile {PROFILE}"
    ]


def test_one_missing_item_is_said_in_the_singular(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    mac, _ = _mac()
    mac.aws.clear()

    code, _, err = _validate(monkeypatch, capsys, root, mac)

    assert code == 1
    assert err.splitlines()[-1] == (
        f"1 item is missing, so this machine is not ready for the profile {PROFILE}"
    )


def test_a_profile_with_uncommitted_edits_is_checked_as_the_file_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    edited = changed(fixture_document(), (("github", "gh"), False))
    profile_file(root, PROFILE).write_text(
        json.dumps(edited, indent=2) + "\n", encoding="utf-8"
    )
    mac, _ = _mac()
    mac.gh.clear()

    code, out, err = _validate(monkeypatch, capsys, root, mac)

    assert code == 0, err
    assert out.splitlines()[-1] == f"approved: {PROFILE}"
    assert not [line for line in out.splitlines() if "gh sign-in" in line]


# ---------------------------------------------------------------------------
# the fix of a keychain item is one the selection accepts
# ---------------------------------------------------------------------------

FRESH = "fresh"


def _unsaved_profile(root: Path, name: str) -> str:
    """Write the valid profile `name` into `root` and leave it for git to find; its
    text."""
    text = json.dumps(valid_documents(name)[name], indent=2) + "\n"
    path = profile_file(root, name)
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return text


def _selected_as_creds_init_selects(root: Path, name: str) -> bool:
    """Whether the selection `make creds-init` makes lets `name` through.

    The target selects with `profile-resolve --allow-unsaved`, which the selection takes
    as `allow_unsaved`: it skips the guard of uncommitted and unpushed work and nothing
    else, so a folder that no commit touched is still refused.
    """
    try:
        profile_select.resolve(
            profiles_dir=str(root), profile=name, engine=None, allow_unsaved=True
        )
    except profile_select.ProfileSelectError:
        return False
    return True


def _fixes_of_the_secrets(err: str) -> list[str]:
    return [
        line.partition("Fix: ")[2]
        for line in err.splitlines()
        if line.startswith("MISSING secret")
    ]


def _a_repository_with_commits(tmp_path: Path) -> Path:
    return profiles_repo(tmp_path, valid_documents(PROFILE))


def _a_repository_with_no_commit(tmp_path: Path) -> Path:
    """What `docs/profiles.md` ("The first profile") has just made: a clone that holds
    nothing."""
    root = generated_root(tmp_path)
    init_repo(root)
    return root


@pytest.mark.parametrize(
    "make_repository",
    [_a_repository_with_commits, _a_repository_with_no_commit],
    ids=["a repository with commits", "a repository with no commit"],
)
def test_a_profile_no_commit_touched_is_told_to_be_committed_before_creds_init_is_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    make_repository: Callable[[Path], Path],
) -> None:
    """`make creds-init` selects the profile and refuses a folder that no commit
    touched, and no override changes that. A fix that names it for such a folder
    is a command that fails the same way, so the fix of a keychain item says to commit
    the folder first, and the command it names then runs."""
    root = make_repository(tmp_path)
    text = _unsaved_profile(root, FRESH)
    mac, _ = _mac()
    mac.keychain.clear()
    assert not _selected_as_creds_init_selects(root, FRESH), (
        "creds-init refuses this folder"
    )

    code, _, err = _validate(monkeypatch, capsys, root, mac, profile=FRESH)

    assert code == 1
    fixes = _fixes_of_the_secrets(err)
    assert len(fixes) == 2, err
    for fix in fixes:
        assert fix.startswith(f"commit profiles/{FRESH}/"), fix
        assert fix.endswith(f"make creds-init PROFILE={FRESH}"), fix
    commit_text(root, f"profiles/{FRESH}/profile.json", text, "add fresh")
    assert _selected_as_creds_init_selects(root, FRESH), (
        "the first step of the fix works"
    )
    _, _, err = _validate(monkeypatch, capsys, root, mac, profile=FRESH)
    assert _fixes_of_the_secrets(err) == [f"make creds-init PROFILE={FRESH}"] * 2


def test_a_profile_a_commit_touched_is_given_the_command_alone_whatever_its_files_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The selection `make creds-init` makes accepts a committed folder that has edits
    since, so nothing needs to come before the command."""
    root = _a_repository_with_commits(tmp_path)
    edited = changed(fixture_document(), (("github", "gh"), False))
    profile_file(root, PROFILE).write_text(
        json.dumps(edited, indent=2) + "\n", encoding="utf-8"
    )
    mac, _ = _mac()
    mac.keychain.clear()
    assert _selected_as_creds_init_selects(root, PROFILE)

    _, _, err = _validate(monkeypatch, capsys, root, mac)

    assert _fixes_of_the_secrets(err) == [f"make creds-init PROFILE={PROFILE}"] * 2


class _GitAnswers:
    """A git runner that answers each command with the next result it was given, and
    records it."""

    def __init__(self, *answers: tuple[int, str, str]) -> None:
        self._answers = list(answers)
        self.asked: list[tuple[str, ...]] = []

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.asked.append(tuple(argv))
        returncode, stdout, stderr = self._answers.pop(0)
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def test_the_folder_is_asked_about_with_plumbing_that_no_git_setting_changes(
    tmp_path: Path,
) -> None:
    """`git log` prints a signature before the hash when `log.showSignature` is set, and
    a commit is all this needs, so `rev-list` is what asks."""
    git = _GitAnswers((0, "a-commit\n", ""), (0, "a-commit\n", ""))

    committed = profile_ready.folder_is_committed(tmp_path, PROFILE, git)

    assert committed
    assert git.asked == [
        ("git", "-C", str(tmp_path), "rev-parse", "--verify", "--quiet", "HEAD"),
        (
            "git",
            "-C",
            str(tmp_path),
            "rev-list",
            "-1",
            "HEAD",
            "--",
            f"profiles/{PROFILE}/",
        ),
    ]


def test_a_repository_with_no_commit_is_not_asked_about_the_folder(
    tmp_path: Path,
) -> None:
    git = _GitAnswers((1, "", ""))

    assert not profile_ready.folder_is_committed(tmp_path, PROFILE, git)
    assert len(git.asked) == 1


def test_a_folder_that_no_commit_touched_is_not_committed(tmp_path: Path) -> None:
    git = _GitAnswers((0, "a-commit\n", ""), (0, "", ""))

    assert not profile_ready.folder_is_committed(tmp_path, PROFILE, git)


@pytest.mark.parametrize(
    "answers",
    [
        pytest.param(
            [(128, "", "fatal: not a git repository")], id="the revision is not read"
        ),
        pytest.param(
            [(0, "a-commit\n", ""), (128, "", "fatal: not a git repository")],
            id="the folder",
        ),
    ],
)
def test_a_git_that_cannot_read_the_repository_stops_the_check_with_what_it_said(
    tmp_path: Path, answers: list[tuple[int, str, str]]
) -> None:
    """Any status but the one a missing revision has is not "no commit": the fix would
    be a guess, and a guess that says to commit sends someone to a repository git cannot
    read."""
    with pytest.raises(profile_ready.ReadinessError) as raised:
        profile_ready.folder_is_committed(tmp_path, PROFILE, _GitAnswers(*answers))

    assert "fatal: not a git repository" in str(raised.value)
    assert "run the check again" in str(raised.value)


@pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)
def test_a_git_that_is_not_installed_stops_the_check_naming_it(
    tmp_path: Path, missing: Callable[[str], Exception]
) -> None:
    def gone(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        raise missing(argv[0])

    with pytest.raises(profile_ready.ReadinessError) as raised:
        profile_ready.folder_is_committed(tmp_path, PROFILE, gone)

    assert "git is not installed or not on PATH" in str(raised.value)
    assert "Install it" in str(raised.value)


def test_a_profile_that_is_not_valid_fails_with_every_problem_and_asks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = changed(
        fixture_document(), (("schema",), 2), (("github", "default"), "nobody")
    )
    root = profiles_repo(tmp_path, {PROFILE: broken})
    mac, _ = _mac()

    code, out, err = _validate(monkeypatch, capsys, root, mac)

    assert code == 1
    assert out == ""
    assert len([line for line in err.splitlines() if line.startswith("ERROR:")]) >= 2
    assert "github.default" in err
    assert mac.calls == [], (
        "an invalid profile is refused before this machine is asked anything"
    )


@pytest.mark.parametrize(
    ("with_root", "profile", "needle"),
    [
        (False, PROFILE, PROFILES_VARIABLE),
        (True, None, "PROFILE is not set"),
        (True, "nope", "nope"),
    ],
    ids=["no repository", "no profile", "unknown profile"],
)
def test_a_selection_that_cannot_be_used_fails_naming_it_and_asks_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    with_root: bool,
    profile: str | None,
    needle: str,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE)) if with_root else None
    mac, _ = _mac()

    code, out, err = _validate(monkeypatch, capsys, root, mac, profile=profile)

    assert code == 1
    assert out == ""
    assert needle in err
    assert mac.calls == []


@pytest.mark.parametrize(
    "missing", MISSING_TOOL_ERRORS.values(), ids=list(MISSING_TOOL_ERRORS)
)
def test_a_missing_command_fails_the_command_naming_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: Callable[[str], Exception],
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    mac, _ = _mac()

    code, out, err = _validate(
        monkeypatch, capsys, root, _WithoutCommand(mac, "security", missing)
    )

    assert code == 1
    assert out == ""
    assert "'security' is not on PATH" in err
