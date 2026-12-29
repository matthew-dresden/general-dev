"""`make profile-init`, `make profile-validate` and `make profile-list`: the profile
targets.

A developer meets a profile through three targets that need no container: `profile-init`
writes a new profile as a copy of an existing one, `profile-validate` checks that what a
profile names is there on this machine, and `profile-list` shows every profile with the
state of its container. These cases run the real `make` over the real Makefile, the way
a developer does, so what they observe is what a target prints and whether it fails,
which is all make passes on: it turns the failure of any recipe into its own exit status
of 2 and prints the command's code in its `Error N` line (`docs/gd-kit.md#commands`), so
a case reads the code of the command from that line.

Two kinds of stand-in sit first on PATH and no run reaches a real engine, keychain,
credential helper, `gh` sign-in or AWS session:

- `profile_ready_support.MacStubs` for `security`, `git credential fill`, `gh` and
  `aws`, each of which answers what the case said is present and prints a planted value
  on standard output for everything it answers, so a case that finds the value in no
  output is a case about what the target prints;
- `docker_stub.StubKit` for `docker`, which says which containers an engine holds.

The profiles repository is a real git repository under `tmp_path`, with the C1a fixture
profile in it (`profile_select_support.profiles_repo`).
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Mapping
from pathlib import Path

import pytest
from build_support import command_status
from docker_stub import StubKit, run
from gitfixtures import import_cli
from profile_ready_support import (
    ACCOUNTS,
    API_KEY,
    AWS_PROFILE,
    ZAI,
    ZAI_ACCOUNT,
    ZAI_SERVICE,
    MacStubs,
    stock_the_fixture_profile,
)
from profile_select_support import (
    PINNED_PROJECT_NAME,
    PROFILES_VARIABLE,
    profile_file,
    profiles_repo,
    valid_documents,
)
from profile_support import changed, fixture_document
from test_help_snapshot import (
    MAKE_HELP_FIXTURE,
    _normalize_make_help_output,
    _remote_docker_context_value,
    _run_make_help,
)

_ROOT = Path(__file__).resolve().parents[1]

# The profile the cases read from and the one they make, and the profile every case
# about readiness is about.
SOURCE = "source"
NEW = "fresh"
PROFILE = "demo"

# What the fixture profile declares is in `profile_ready_support`; the service of its
# first secret is named for the project.
TOKEN_SERVICE = f"devcontainer/{PINNED_PROJECT_NAME}/{API_KEY}"

# The make targets this unit adds, and the section of `make help` they belong to.
NEW_TARGETS = ("profile-init", "profile-validate", "profile-list")


def _make(
    environment: Mapping[str, str], *arguments: str
) -> subprocess.CompletedProcess[str]:
    """`make <arguments>` over this repository, in exactly `environment`."""
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    return run(
        [make, "--no-print-directory", "-C", str(_ROOT), *arguments],
        environment,
        cwd=_ROOT,
    )


def _tree(root: Path) -> set[str]:
    """Every path under `root` outside `.git`, relative to it."""
    return {
        str(path.relative_to(root))
        for path in root.rglob("*")
        if ".git" not in path.relative_to(root).parts
    }


# ---------------------------------------------------------------------------
# profile-init
# ---------------------------------------------------------------------------


def _init(
    stubs: MacStubs, root: Path, name: str, source: str
) -> subprocess.CompletedProcess[str]:
    """`make profile-init PROFILE=<name> FROM=<source>` against the profiles repository
    `root`."""
    environment = stubs.environment(**{PROFILES_VARIABLE: str(root)})
    return _make(environment, "profile-init", f"PROFILE={name}", f"FROM={source}")


def test_profile_init_copies_from_and_names_the_new_folder(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(SOURCE))
    original = profile_file(root, SOURCE).read_bytes()

    done = _init(MacStubs(tmp_path), root, NEW, SOURCE)

    assert done.returncode == 0, done.stderr
    created = profile_file(root, NEW)
    assert created.read_bytes() == original, (
        "the new profile is a copy of the one it came from"
    )
    assert profile_file(root, SOURCE).read_bytes() == original
    assert sorted(path.name for path in created.parent.iterdir()) == ["profile.json"]
    assert str(created) in done.stdout, "the output names the file it wrote"
    assert f"feat({NEW}): add the profile" in done.stdout, (
        "the output names the next step"
    )
    assert done.stderr == ""


# A reserved name, a name outside the grammar, and each form that would leave the folder
# or hold a separator: none of them may reach the file system.
BAD_NAMES = ("repo", "Bad_Name", "UPPER", "-leading", "a b", "a/b", "../escape", "")


def test_profile_init_refuses_an_existing_name_and_a_bad_name(tmp_path: Path) -> None:
    existing = changed(fixture_document(), (("github", "gh"), False))
    root = profiles_repo(tmp_path, {**valid_documents(SOURCE), NEW: existing})
    before = profile_file(root, NEW).read_bytes()
    tree = _tree(root)
    stubs = MacStubs(tmp_path)

    taken = _init(stubs, root, NEW, SOURCE)

    assert command_status(taken) == 1
    assert f"'{NEW}'" in taken.stderr
    assert "already exists" in taken.stderr
    assert taken.stdout == ""
    assert profile_file(root, NEW).read_bytes() == before, (
        "an existing profile is never replaced"
    )
    assert _tree(root) == tree
    for name in BAD_NAMES:
        refused = _init(stubs, root, name, SOURCE)

        assert command_status(refused) == 1, f"{name!r} was not refused"
        assert "PROFILE" in refused.stderr, (
            f"{name!r} was refused without naming the variable"
        )
        assert refused.stdout == "", f"{name!r} printed a result"
        assert _tree(root) == tree, (
            f"{name!r} wrote something, outside the folder included"
        )


def test_profile_init_output_validates_and_holds_names_only(tmp_path: Path) -> None:
    stubs = MacStubs(tmp_path)
    value = f"sentinel-{uuid.uuid4().hex}"
    stubs.keychain_has(TOKEN_SERVICE, None, value)
    stubs.keychain_has(ZAI_SERVICE, ZAI_ACCOUNT, value)
    root = profiles_repo(tmp_path, valid_documents(SOURCE))

    done = _init(stubs, root, NEW, SOURCE)

    assert done.returncode == 0, done.stderr
    created = profile_file(root, NEW)
    checked = _make(stubs.environment(PROFILE_FILE=str(created)), "profile-check")
    assert checked.returncode == 0, checked.stderr
    assert checked.stdout == f"approved: {NEW}\n"
    document = json.loads(created.read_text(encoding="utf-8"))
    assert document == json.loads(
        profile_file(root, SOURCE).read_text(encoding="utf-8")
    )
    for name, entry in document["secrets"].items():
        assert set(entry) <= {"source", "service", "account"}, (
            f"{name} holds more than labels"
        )
    assert value not in created.read_text(encoding="utf-8")
    assert value not in done.stdout + done.stderr
    assert stubs.calls() == [], "writing a profile asks this machine for nothing"


# ---------------------------------------------------------------------------
# profile-validate
# ---------------------------------------------------------------------------


_stock = functools.partial(stock_the_fixture_profile, token_service=TOKEN_SERVICE)


def _validate(tmp_path: Path, stubs: MacStubs) -> subprocess.CompletedProcess[str]:
    """`make profile-validate PROFILE=demo`, over a profiles repository holding it."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    environment = stubs.environment(**{PROFILES_VARIABLE: str(root)})
    return _make(environment, "profile-validate", f"PROFILE={PROFILE}")


def _missing(done: subprocess.CompletedProcess[str]) -> dict[str, str]:
    """The `MISSING <item>: ...` lines on standard error, by item."""
    found: dict[str, str] = {}
    for line in done.stderr.splitlines():
        match = re.match(r"MISSING (.+?): ", line)
        if match is not None:
            found[match.group(1)] = line
    return found


def test_profile_validate_lists_every_missing_keychain_item_with_its_fix_and_exits_1(
    tmp_path: Path,
) -> None:
    stubs = MacStubs(tmp_path)
    _stock(stubs, keychain=False)

    done = _validate(tmp_path, stubs)

    assert command_status(done) == 1
    missing = _missing(done)
    assert list(missing) == [f"secret {API_KEY}", f"secret {ZAI}"], (
        "every missing item, in order"
    )
    for line in missing.values():
        assert f"make creds-init PROFILE={PROFILE}" in line
    assert "approved" not in done.stdout
    probes = [call.argv for call in stubs.calls("security")]
    assert probes == [
        ("find-generic-password", "-w", "-s", TOKEN_SERVICE),
        ("find-generic-password", "-w", "-s", ZAI_SERVICE, "-a", ZAI_ACCOUNT),
    ], "each item is read the way a push reads it, by its own service and account"


@pytest.mark.parametrize(
    ("missing_from", "item"),
    [("gh", "gh sign-in work-user"), ("git", "git credentials of work-user")],
    ids=["gh", "git"],
)
def test_profile_validate_names_an_account_that_is_not_signed_in(
    tmp_path: Path, missing_from: str, item: str
) -> None:
    stubs = MacStubs(tmp_path)
    signed_in = tuple(name for name in ACCOUNTS if name != "work-user")
    _stock(
        stubs,
        gh=signed_in if missing_from == "gh" else ACCOUNTS,
        git=signed_in if missing_from == "git" else ACCOUNTS,
    )

    done = _validate(tmp_path, stubs)

    assert command_status(done) == 1
    missing = _missing(done)
    assert list(missing) == [item], (
        "the account that is not signed in, and nothing else"
    )
    assert "gh auth login" in missing[item]
    assert "approved" not in done.stdout


def test_profile_validate_names_an_exported_aws_session_that_has_expired(
    tmp_path: Path,
) -> None:
    stubs = MacStubs(tmp_path)
    _stock(stubs, aws=False)

    done = _validate(tmp_path, stubs)

    assert command_status(done) == 1
    missing = _missing(done)
    assert list(missing) == [f"aws export {AWS_PROFILE}"]
    assert (
        f"aws sso login --profile {AWS_PROFILE}" in missing[f"aws export {AWS_PROFILE}"]
    )


def test_profile_validate_prints_approved_and_exits_0_when_everything_is_present(
    tmp_path: Path,
) -> None:
    stubs = MacStubs(tmp_path)
    _stock(stubs)

    done = _validate(tmp_path, stubs)

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[-1] == f"approved: {PROFILE}"
    assert done.stderr == ""


@pytest.mark.parametrize("keychain", [True, False], ids=["ready", "not ready"])
def test_profile_validate_never_prints_a_value(tmp_path: Path, keychain: bool) -> None:
    stubs = MacStubs(tmp_path)
    planted = _stock(stubs, keychain=keychain)

    done = _validate(tmp_path, stubs)

    assert (done.returncode == 0) is keychain
    assert planted, "the case planted values for the stand-ins to print"
    for value in planted:
        assert value not in done.stdout, "a value reached standard output"
        assert value not in done.stderr, "a value reached standard error"
        assert value not in stubs.argv_text(), "a value rode a command line"
    assert stubs.calls("security"), (
        "the keychain was asked, so the stand-in had a value to print"
    )
    assert all("-w" in call.argv for call in stubs.calls("security")), (
        "an item is read as a push reads it, and what it holds stays in memory"
    )


def test_profile_validate_does_not_approve_an_item_whose_password_is_empty(
    tmp_path: Path,
) -> None:
    """The item is there and its value is an empty line, which the push refuses."""
    stubs = MacStubs(tmp_path)
    planted = _stock(stubs, keychain=False)
    planted.append(f"sentinel-keychain-zai-{uuid.uuid4().hex}")
    stubs.keychain_has(TOKEN_SERVICE, None, "")
    stubs.keychain_has(ZAI_SERVICE, ZAI_ACCOUNT, planted[-1])

    done = _validate(tmp_path, stubs)

    assert command_status(done) == 1
    missing = _missing(done)
    assert list(missing) == [f"secret {API_KEY}"], "the empty item, and nothing else"
    assert f"make creds-init PROFILE={PROFILE}" in missing[f"secret {API_KEY}"]
    assert "empty password" in missing[f"secret {API_KEY}"]
    assert f"READY secret {API_KEY}" not in done.stdout.splitlines()
    assert "approved" not in done.stdout
    for value in planted:
        assert value not in done.stdout + done.stderr + stubs.argv_text()


# ---------------------------------------------------------------------------
# profile-list
# ---------------------------------------------------------------------------

_PS_ROW = "\t".join(["{name}", "{state}", "image", "2 hours", "{profile}", "{ref}"])


def test_profile_list_shows_every_profile_and_its_state(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha", "beta", "gamma"))
    kit = StubKit(tmp_path)
    kit.docker.answer(
        "ps",
        "-a",
        stdout="".join(
            _PS_ROW.format(name=name, state=state, profile=profile, ref=ref) + "\n"
            for name, state, profile, ref in [
                ("general-dev-alpha", "running", "alpha", "profiles/alpha/v1.0.0"),
                ("general-dev-old", "exited", "", ""),
            ]
        ),
    )
    environment = kit.environment(
        LOCAL_DOCKER_CONTEXT="stub-local", **{PROFILES_VARIABLE: str(root)}
    )

    done = _make(environment, "profile-list")

    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert re.match(
        r"^PROFILE\s+STATE\s+ENGINE\s+CONTAINER\s+REF\s+VOLUMES\s*$", lines[0]
    )
    expected = [
        r"alpha\s+running\s+local\s+general-dev-alpha\s+profiles/alpha/v1\.0\.0\s+"
        r"general-dev-alpha general-dev-alpha-claude vscode-server-general-dev-alpha "
        r"vscode-extensions-cache-general-dev-alpha",
        r"beta\s+absent\s+-\s+-\s+-\s+"
        r"general-dev-beta general-dev-beta-claude vscode-server-general-dev-beta "
        r"vscode-extensions-cache-general-dev-beta",
        r"gamma\s+absent\s+-\s+-\s+-\s+"
        r"general-dev-gamma general-dev-gamma-claude vscode-server-general-dev-gamma "
        r"vscode-extensions-cache-general-dev-gamma",
        r"-\s+unknown profile\s+local\s+general-dev-old\s+-\s+-",
    ]
    for pattern in expected:
        assert [line for line in lines if re.match(rf"^{pattern}\s*$", line)], (
            f"no line matches {pattern!r} in:\n{done.stdout}"
        )
    assert "3 profile(s)" in lines[-1]
    assert [call.line for call in kit.docker.calls() if "ps" in call.argv], (
        "the engine was asked"
    )


# ---------------------------------------------------------------------------
# make help
# ---------------------------------------------------------------------------


def test_help_snapshot_matches_the_regenerated_golden() -> None:
    raw = _run_make_help(_ROOT)
    remote_context = _remote_docker_context_value(
        _ROOT / ".devcontainer" / "remote-docker" / "config.env"
    )
    live = _normalize_make_help_output(
        raw,
        repo_dir=_ROOT.name,
        remote_context=remote_context,
    )
    golden = MAKE_HELP_FIXTURE.read_text(encoding="utf-8")

    assert live == golden, (
        "tests/data/make-help.txt is regenerated from the live `make help`"
    )
    for target in NEW_TARGETS:
        rows = [
            line for line in golden.splitlines() if line.startswith(f"  make {target} ")
        ]
        assert len(rows) == 1, f"the golden advertises make {target} exactly once"
        assert " host " in rows[0], (
            f"make {target} runs on this machine and touches no engine"
        )
    assert (
        golden.index("PROFILES")
        < min(golden.index(f"make {target}") for target in NEW_TARGETS)
        < golden.index("OPTIONS")
    ), "the three targets sit in the PROFILES section"
    environment = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "")}
    for target in NEW_TARGETS:
        assert _make(environment, "-n", target).returncode == 0, (
            f"make has no target {target}"
        )


def test_the_descriptions_of_the_check_say_an_item_must_hold_a_password() -> None:
    """An item whose password is empty is not ready, so a description that says the
    machine must have "a keychain item" says less than the check asks."""
    golden = MAKE_HELP_FIXTURE.read_text(encoding="utf-8")
    [row] = [
        line
        for line in golden.splitlines()
        if line.startswith("  make profile-validate ")
    ]

    assert "keychain passwords" in row
    assert (
        "a keychain item that holds a password for each secret"
        in import_cli()._PROFILE_VALIDATE_DESCRIPTION
    )
