"""A claim a document makes about the code is read against the code that decides it.

`test_docs_say_what_the_code_does.py` pins sentences: one that is gone, one that has to
be there, one that is written in a single place. That keeps a document from saying the
old thing, and it cannot tell when the code moves and the sentence stays. Each case here
reads a fact out of the code, a constant, a message, the `make help` snapshot or the
Makefile, and holds the document to it, so the sentence and the code cannot part:

- the names a profile refuses beyond the reserved ones, and the limit of a GitHub user
  name that a credential line is told apart by;
- which tools a build needs and which `up` and `reopen` add, as `make help` lists them;
- the Node.js version the pinned devcontainer CLI declares, which names the version it
  is for;
- what `make status` and `make profile-list` print for a container built before
  profiles, which the upgrade section quotes, and the order the upgrade section removes
  things in;
- the flag the keychain store carries, the fix a missing item prints, the targets that
  accept an unsaved profile, the advice for a bare repository, and the line for an
  unreadable folder;
- the instance type the scaffold of an EC2 engine writes, which the sizing text names
  and quotes no price or ranking for, and the troubleshooting entry for a forward that
  ended on inactivity.
"""

from __future__ import annotations

import inspect
import re
import subprocess
from collections.abc import Sequence
from functools import cache
from pathlib import Path

import pytest
from devcontainer_config import (
    cli,
    hostcreds,
    instance_ops,
    profile_push,
    profile_ready,
    profile_select,
    profile_state,
    repo,
    workspace_guard,
)
from devcontainer_config.repo import find_root
from gd_kit.profile import fields
from gd_kit.profile.redaction import REDACTED
from gd_kit.profile.render_git import GITHUB_HOST
from gd_kit.profile.secret_entry import GITHUB_TOKEN_NAMES, RESERVED_SECRET_NAMES
from markdown_blocks import blocks, collapse
from sizing_text_support import prices_in, rankings_in
from test_allow_unsaved_targets import ACCEPT_AN_UNSAVED_PROFILE

_ROOT = find_root(Path(__file__).resolve().parent)
_SKILLS = ".agents/skills/"
_ENVIRONMENT_FILES = "docs/environment-files.md"
_ENVIRONMENT_SETUP = "docs/environment-setup.md"
_PROFILES = "docs/profiles.md"
_DEVCONTAINER = "docs/devcontainer.md"
_CONTAINER_SH = ".devcontainer/remote-docker/container.sh"
_REMOTE_DOCKER_README = ".devcontainer/remote-docker/README.md"
_REMOTE_INSTANCES = "remote-instances/README.md"
_HELP_SNAPSHOT = "tests/data/make-help.txt"

_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*$", re.MULTILINE)


@cache
def _text(relative: str) -> str:
    return (_ROOT / relative).read_text(encoding="utf-8")


def _collapsed(relative: str) -> str:
    return collapse(_text(relative))


def _section_source(relative: str, heading: str) -> str:
    """The text under `heading`, up to the next heading of the same or a higher
    level, with its line breaks kept."""
    text = _text(relative)
    start = re.search(
        rf"^(#{{1,6}})[ \t]+{re.escape(heading)}[ \t]*$", text, re.MULTILINE
    )
    assert start is not None, f"{relative} has no heading {heading!r}"
    level = len(start.group(1))
    later = re.search(rf"^#{{1,{level}}}[ \t]", text[start.end() :], re.MULTILINE)
    end = start.end() + later.start() if later else len(text)
    return text[start.end() : end]


def _section(relative: str, heading: str) -> str:
    """The text under `heading`, with its line breaks collapsed."""
    return collapse(_section_source(relative, heading))


def _backticked(text: str) -> set[str]:
    return set(re.findall(r"`([^`]+)`", text))


def _a_gh_without_no_revoke(
    argv: Sequence[str], stdin: str | None = None, *, root: bool = False
) -> subprocess.CompletedProcess[str]:
    """What a `gh` that has no `--no-revoke` answers to a command that carries it."""
    usage = "unknown flag: --no-revoke\n\nUsage:  gh auth logout [flags]\n"
    return subprocess.CompletedProcess(argv, 1, "", usage)


# ---------------------------------------------------------------------------
# What a profile refuses, and what a credential line is told apart by
# ---------------------------------------------------------------------------


def test_the_names_a_profile_refuses_beyond_the_reserved_ones_are_the_loaders_own() -> (
    None
):
    sentence = re.search(
        r"A profile refuses \w+ more, (.*?):", _collapsed(_ENVIRONMENT_FILES)
    )
    assert sentence is not None, (
        f"{_ENVIRONMENT_FILES} no longer says 'A profile refuses ... more'"
    )

    documented = _backticked(sentence.group(1))

    assert documented == set(GITHUB_TOKEN_NAMES)
    assert not documented & set(RESERVED_SECRET_NAMES), (
        "the two names are the ones beyond the reserved list, so the list above them "
        "must not "
        "hold them as well"
    )


def test_the_user_name_limit_the_push_documents_is_the_grammars_own() -> None:
    push = _collapsed(_PROFILES)
    fits = re.search(r"A user part of (\d+) characters or fewer that fits", push)
    token = re.search(r"a GitHub token is (\d+) characters or more", push)
    assert fits is not None, f"{_PROFILES} no longer states the limit of a user part"
    assert token is not None, f"{_PROFILES} no longer says how long a GitHub token is"

    limit = fields._GITHUB_MAX_LENGTH

    assert int(fits.group(1)) == limit
    assert int(token.group(1)) == limit + 1


def test_the_collector_reads_the_host_the_push_documents() -> None:
    assert f"`{GITHUB_HOST}`" in _collapsed(_PROFILES)
    assert GITHUB_HOST.replace(".", r"\.") in profile_state.COLLECT_SCRIPT, (
        "the script that reads the credential file no longer names the host the "
        "document says "
        "it reads"
    )


def test_sign_out_the_document_names_is_the_command_and_error_the_push_has() -> None:
    """The push signs an account out with `--no-revoke`, and a `gh` that lacks the flag
    fails the step. The behavior is run in tests/test_profile_push_signout.py; this test
    keeps the command and the quoted error in the document to what the push builds and
    says."""
    section = _section(_PROFILES, "Signing an account out")
    step = profile_push.GhLogout(GITHUB_HOST, "<account>").prepare(
        profile_push.Context(
            mac=_a_gh_without_no_revoke, container=_a_gh_without_no_revoke
        )
    )

    with pytest.raises(profile_push.PushError) as refused:
        profile_push.run_step(step, _a_gh_without_no_revoke)

    assert " ".join(step.argv) in section
    assert str(refused.value) in section


def test_the_one_step_the_documents_say_the_push_withholds_is_the_one_it_marks() -> (
    None
):
    """A failed step quotes the first line of its error, shown as the marker when it has
    the shape of a credential, and the `gh` sign-in is the one step that quotes nothing.
    The behavior is run in tests/test_profile_push_secret_stderr.py; this test keeps the
    document to the code on which step is withheld, the command it runs and the marker
    a line is replaced by."""
    section = _section(_PROFILES, "Pushing a profile")
    marked = re.findall(
        r"\btool_may_echo_value=True\b", inspect.getsource(profile_push)
    )

    assert len(marked) == 1, "the push marks more than one step, or none"
    assert "tool_may_echo_value=True" in inspect.getsource(profile_push.GhLogin), (
        "the step the push marks is not the sign-in the document names"
    )
    assert " ".join(profile_push._GH_LOGIN[:4]) in section
    assert "the only step" in section
    assert REDACTED in section
    assert "first line of its standard error" in section


# ---------------------------------------------------------------------------
# What a build needs, and what `up` and `reopen` add
# ---------------------------------------------------------------------------


def _requirements(target_words: str) -> str:
    """The requirements `make help` lists for the targets whose row starts with
    `target_words`."""
    for line in _text(_HELP_SNAPSHOT).splitlines():
        if line.startswith(f"  {target_words} "):
            return line[2 + len(target_words) :].strip()
    raise AssertionError(
        f"{_HELP_SNAPSHOT} has no PREREQUISITES row for {target_words!r}"
    )


def test_make_help_lists_no_jq_for_a_build_and_jq_for_up_and_reopen() -> None:
    assert "jq" not in _requirements("build and rebuild")
    assert _requirements("up and reopen").startswith("jq")


@pytest.mark.parametrize(
    ("relative", "pattern"),
    [
        ("README.md", r"`up` and `reopen` also need `jq`; a build alone does not"),
        (_ENVIRONMENT_FILES, r"A build needs no `jq`\. `up` and `reopen` need it"),
        (
            ".devcontainer/remote-docker/README.md",
            r"`make up PROFILE=<name>` and `make reopen PROFILE=<name>` also need `jq`",
        ),
        (
            _ENVIRONMENT_SETUP,
            r"Needed by: `make up PROFILE=<name>` and `make reopen PROFILE=<name>`",
        ),
    ],
)
def test_the_documents_say_which_targets_need_jq_as_make_help_does(
    relative: str, pattern: str
) -> None:
    assert re.search(pattern, _collapsed(relative)), (
        f"{relative} does not say {pattern!r}"
    )


def test_container_page_says_what_pre_push_runs_as_the_target_help_row_does() -> None:
    """The help row of `hooks-run-push` is the source: lint, the pushed-range secrets
    scan, then the test and coverage steps CI runs. The page names the same steps in the
    same order."""
    row = next(
        line
        for line in _text(_HELP_SNAPSHOT).splitlines()
        if "make hooks-run-push" in line
    )
    for step in ("lint", "pushed-range secrets scan", "test and coverage"):
        assert step in row, (
            f"the help row of hooks-run-push no longer names {step!r}: {row}"
        )
    (bullet,) = [
        block
        for block in blocks(_text(_DEVCONTAINER))
        if block.startswith("- **pre-push** execs `make hooks-run-push`")
    ]
    anchors = (
        "`lint`",
        "every commit in the pushed range",
        "`make test`",
        "`make coverage`",
    )

    positions = [bullet.find(anchor) for anchor in anchors]

    assert -1 not in positions, (
        f"the bullet does not name every step of the target: {bullet}"
    )
    assert positions == sorted(positions), (
        f"the bullet names the steps out of order: {bullet}"
    )
    assert "CI runs" in bullet, "it does not say whose set of steps the last two are"


def test_the_build_prerequisites_the_documents_list_are_the_ones_make_help_lists() -> (
    None
):
    tools = _requirements("build and rebuild")
    for tool in ("devcontainer CLI", "git", "python3"):
        assert tool in tools, f"`make help` no longer lists {tool} for a build"
    readme = _collapsed("README.md")
    build_line = re.search(
        r"for `build` and `rebuild` additionally (.*?)\. `up`", readme
    )
    assert build_line is not None, "README.md no longer lists what a build adds"
    assert "jq" not in build_line.group(1)
    assert "python3" in build_line.group(1)
    assert "devcontainer CLI" in build_line.group(1)


# ---------------------------------------------------------------------------
# The devcontainer CLI the Makefile pins, and the Node.js it declares
# ---------------------------------------------------------------------------


def _pinned_cli_version() -> str:
    match = re.search(
        r"^DEVCONTAINER_CLI_VERSION\s*:=\s*(\S+)\s*$", _text("Makefile"), re.MULTILINE
    )
    assert match is not None, "the Makefile no longer pins DEVCONTAINER_CLI_VERSION"
    return match.group(1)


def test_the_node_requirement_names_the_version_of_the_cli_the_makefile_pins() -> None:
    prerequisites = _section(_ENVIRONMENT_SETUP, "Prerequisites")
    stated = re.search(
        r"version (\d+\.\d+\.\d+) of the CLI, which the Makefile pins, declares that "
        r"it needs Node\.js (\d+\.\d+) or later \(`npm view "
        r"@devcontainers/cli@(\d+\.\d+\.\d+) engines`",
        prerequisites,
    )
    assert stated is not None, (
        f"{_ENVIRONMENT_SETUP} no longer states the Node.js requirement"
    )

    pin = _pinned_cli_version()

    assert stated.group(1) == pin == stated.group(3), (
        f"the Makefile pins version {pin}, and the Node.js requirement is written for "
        f"{stated.group(1)}: check what the new version declares and rewrite the "
        "sentence"
    )


def test_the_node_version_is_stated_in_the_runbook_and_nowhere_else() -> None:
    holders = sorted(
        relative
        for relative in (
            "README.md",
            *sorted(
                path.relative_to(_ROOT).as_posix()
                for path in (_ROOT / "docs").glob("*.md")
            ),
            ".devcontainer/remote-docker/README.md",
            *sorted(
                path.relative_to(_ROOT).as_posix()
                for path in (_ROOT / _SKILLS).glob("*/SKILL.md")
            ),
        )
        if re.search(r"Node\.js 22\.12|22\.12", _collapsed(relative))
    )

    assert holders == [_ENVIRONMENT_SETUP], (
        f"the Node.js version is stated in {holders}: state it once, in the runbook, "
        "and link"
    )


# ---------------------------------------------------------------------------
# An upgrade from a release before profiles
# ---------------------------------------------------------------------------


def test_the_upgrade_section_quotes_what_the_code_prints_for_an_old_container() -> None:
    section = _section(_ENVIRONMENT_SETUP, "Upgrading from before profiles")
    status_line = re.search(r"none, built before profiles", _text(_CONTAINER_SH))
    assert status_line is not None, (
        f"{_CONTAINER_SH} no longer prints the old-container profile"
    )

    assert status_line.group(0) in section
    assert f"`{profile_select.UNKNOWN_PROFILE}`" in section


def test_the_upgrade_section_says_which_engine_the_targets_reach() -> None:
    """`make list-leftovers` addresses one engine, the one the active docker context
    names, so the sweep that reaches every other engine is ALL=1, and the section says
    so where it first says what the inventory finds."""
    section = _section(_ENVIRONMENT_SETUP, "Upgrading from before profiles")

    assert "`make list-leftovers`" in section
    assert "`make list-leftovers ALL=1` sweeps every engine" in section
    assert "`make clean-leftovers ALL=1 CONFIRM=destroy`" in section
    # A container of another project name is never removed by the target, so the row
    # carries the command that removes it, aimed at the engine the inventory found it
    # on, and the sentence says so.
    assert "`docker --context <context> rm -f <container>`" in section
    # The sentence is stated once, where the first of the docker commands is.
    assert section.index("sweeps every engine") < section.index("docker --context")


def test_the_documents_say_a_push_removes_a_credential_line_for_another_host() -> None:
    """The push writes `~/.git-credentials` whole from the profile's accounts and the
    collector reads `github.com` lines only, so a line for another host is removed and
    never listed. The behavior is run in tests/test_profile_state_names.py; this test
    keeps the two places that state it to that one claim."""
    writes = _section(_PROFILES, "What a push writes")
    reading = _section(_PROFILES, "Pushing a profile")

    assert "written whole from the profile's accounts" in writes
    assert "removed by a push" in writes
    assert "`profile-diff` does not list that removal" in writes
    assert "a push removes it" in reading
    assert "(#what-a-push-writes)" in reading


def test_the_upgrade_section_removes_the_old_container_before_its_volume() -> None:
    section = _section(_ENVIRONMENT_SETUP, "Upgrading from before profiles")

    container = section.index("rm -f <container>")
    volume = section.index("`docker volume rm <volume>`")

    assert container < volume, (
        "docker does not remove a volume that a container still mounts"
    )
    assert "stopped or not" in section


# ---------------------------------------------------------------------------
# The keychain store, and the fix a missing item prints
# ---------------------------------------------------------------------------


def test_the_flag_the_documents_name_is_the_one_the_keychain_store_carries() -> None:
    stated = re.search(r"`add-generic-password (-\w)`", _collapsed(_ENVIRONMENT_FILES))
    assert stated is not None, (
        f"{_ENVIRONMENT_FILES} no longer names the store command's flag"
    )

    assert stated.group(1) == cli._KEYCHAIN_UPDATE_FLAG


def test_the_documents_quote_the_failure_a_refused_keychain_read_prints() -> None:
    quoted = "reading <NAME> from the keychain failed (status N)"
    assert quoted in _collapsed(_ENVIRONMENT_FILES), (
        f"{_ENVIRONMENT_FILES} no longer quotes it"
    )

    printed = cli._keychain_read_failed_message(
        "<NAME>", 36, "make creds-init PROFILE=demo"
    )

    assert quoted.replace("(status N)", "(status 36)") in printed.splitlines()[0]


def test_the_documents_quote_what_a_store_that_leaves_an_empty_password_prints() -> (
    None
):
    quoted = "<NAME> was stored, but the keychain still answers with an empty password"
    assert quoted in _collapsed(_ENVIRONMENT_FILES), (
        f"{_ENVIRONMENT_FILES} no longer quotes it"
    )

    spec = hostcreds.CredentialSpec(
        "<NAME>",
        hostcreds.SOURCE_KEYCHAIN,
        {hostcreds.KEYCHAIN_SERVICE_LABEL: "a-service"},
    )
    printed = cli._empty_item_under_another_account_message(
        spec, "make creds-init PROFILE=demo"
    )

    assert printed.splitlines()[0] == f"ERROR: {quoted}"


@pytest.mark.parametrize(
    "relative",
    [
        _ENVIRONMENT_SETUP,
        _PROFILES,
        ".agents/skills/gd-profile-doctor/SKILL.md",
    ],
)
def test_the_documents_say_that_an_uncommitted_profile_is_committed_before_creds_init(
    relative: str,
) -> None:
    fix = profile_ready.creds_init_fix("demo", committed=False)
    assert fix.startswith("commit ") and fix.endswith("make creds-init PROFILE=demo"), (
        fix
    )

    text = _collapsed(relative)

    assert re.search(r"say[s]? to commit the (?:profile )?folder first", text), (
        f"{relative} does not say that the fix line asks for a commit first"
    )


def test_a_committed_profile_is_given_the_plain_command_the_documents_name() -> None:
    assert (
        profile_ready.creds_init_fix("demo", committed=True)
        == "make creds-init PROFILE=demo"
    )


# ---------------------------------------------------------------------------
# Which targets accept a profile that is not saved
# ---------------------------------------------------------------------------


def test_every_target_the_selection_section_says_accepts_an_unsaved_profile_does() -> (
    None
):
    section = _collapsed(_PROFILES)
    sentence = re.search(
        r"The make targets that build or push nothing from the file pass it: (.*?)\. "
        r"The ones that",
        section,
    )
    assert sentence is not None, (
        f"{_PROFILES} no longer lists the targets that pass --allow-unsaved"
    )

    named = {
        name
        for name in _backticked(sentence.group(1))
        if re.fullmatch(r"[a-z-]+", name)
    }

    assert named == {"creds-init", "stop", "exec", "verify-container", "profile-diff"}
    assert named <= set(ACCEPT_AN_UNSAVED_PROFILE)


# ---------------------------------------------------------------------------
# What the guard and the selection print
# ---------------------------------------------------------------------------


def test_the_advice_for_a_bare_repository_says_what_the_documents_say() -> None:
    advice = " ".join(workspace_guard._unchecked("/workspace/bare").details)

    assert "look at it by hand" in advice
    assert "ALLOW_UNPUSHED=1 skips" in advice
    for relative in (_DEVCONTAINER, ".agents/skills/gd-container-lifecycle/SKILL.md"):
        text = _collapsed(relative)
        assert "look at it by hand" in text
        assert "`ALLOW_UNPUSHED=1` skips the guard" in text


@pytest.mark.parametrize("variable", workspace_guard.SETTING_ENV_VARS)
def test_each_setting_of_the_guard_is_named_in_the_documents_that_describe_it(
    variable: str,
) -> None:
    """The variables the starting command hands the container are the ones the guard
    reads, and a variable that is added there is added to both documents."""
    for relative in (_DEVCONTAINER, _ENVIRONMENT_FILES):
        assert f"`{variable}`" in _collapsed(relative), (
            f"{relative} does not name {variable}"
        )


@pytest.mark.parametrize(
    "constant", ["DEFAULT_GIT_TIMEOUT_SECONDS", "DEFAULT_REPORT_LIMIT"]
)
def test_the_default_the_documents_point_at_is_a_constant_of_the_guard(
    constant: str,
) -> None:
    assert isinstance(getattr(workspace_guard, constant), int)
    assert f"`{constant}` in `workspace_guard.py`" in _collapsed(_DEVCONTAINER)
    assert f"Default: `{constant}`" in _collapsed(_ENVIRONMENT_FILES)


def test_line_for_unreadable_folder_is_the_one_the_selection_section_quotes() -> None:
    error = profile_select._unreadable(
        Path("/profiles-root"), PermissionError(13, "Permission")
    )

    assert str(error).startswith("ERROR: cannot read /profiles-root: Permission")
    assert "`ERROR: cannot read <folder>: <reason>`" in _collapsed(_PROFILES)


# ---------------------------------------------------------------------------
# What becomes of the volume a build made
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "was removed",
        "was kept",
        "was left as it is",
    ],
)
def test_each_outcome_the_devcontainer_page_lists_for_an_unfinished_volume_is_a_message(
    message: str,
) -> None:
    assert message in _text(_CONTAINER_SH), (
        f"{_CONTAINER_SH} no longer says that a volume {message}, which "
        f"{_DEVCONTAINER} lists "
        "as one of what becomes of the volume a build made"
    )


# ---------------------------------------------------------------------------
# What the sizing text of an EC2 engine states
# ---------------------------------------------------------------------------

_SIZING_HEADING = "Sizing: the default instance type"
_AWS_ON_DEMAND_PRICES = "https://aws.amazon.com/ec2/pricing/on-demand/"
_MEASURED_BUILD = "t4g.medium"


def _comment_above(source: str, assignment: str) -> str:
    """The comment lines that sit directly above the line starting `assignment`."""
    found = re.search(rf"((?:^#.*\n)+){re.escape(assignment)}", source, re.MULTILINE)
    assert found is not None, f"no comment sits above {assignment!r}"
    return collapse(found.group(1))


def _sizing_texts() -> dict[str, str]:
    return {
        f"the Sizing section of {_REMOTE_INSTANCES}": _section(
            _REMOTE_INSTANCES, _SIZING_HEADING
        ),
        "the comment above DEFAULT_INSTANCE_TYPE": _comment_above(
            inspect.getsource(instance_ops), "DEFAULT_INSTANCE_TYPE = "
        ),
    }


@pytest.mark.parametrize("where", list(_sizing_texts()))
def test_the_sizing_text_quotes_no_price_and_ranks_no_instance_type(
    where: str,
) -> None:
    text = _sizing_texts()[where]

    assert not prices_in(text), (
        f"{where} quotes a price, which goes stale: point at {_AWS_ON_DEMAND_PRICES}"
    )
    assert not rankings_in(text), (
        f"{where} ranks an instance type, which nothing here measured"
    )


def test_the_sizing_section_names_the_type_the_scaffold_writes() -> None:
    section = _section(_REMOTE_INSTANCES, _SIZING_HEADING)

    assert f'instance_type = "{instance_ops.DEFAULT_INSTANCE_TYPE}"' in section


def test_the_sizing_section_points_at_the_aws_price_page() -> None:
    assert _AWS_ON_DEMAND_PRICES in _section(_REMOTE_INSTANCES, _SIZING_HEADING)


def test_the_sizing_section_states_the_measured_build_and_no_size_that_fails() -> None:
    section = _section(_REMOTE_INSTANCES, _SIZING_HEADING)

    assert re.search(
        rf"`{re.escape(_MEASURED_BUILD)}`[^.]*4 GiB[^.]*out-of-memory", section
    ), f"the Sizing section does not state the build on a 4 GiB {_MEASURED_BUILD}"
    assert not re.search(r"\bOOM\b", section), (
        "the Sizing section says a size runs out of memory, which no record measures"
    )


# ---------------------------------------------------------------------------
# What the troubleshooting entry says about a forward that ended on inactivity
# ---------------------------------------------------------------------------

_INACTIVITY_MESSAGE = "session timed out due to inactivity"
_UNREACHABLE_TITLE = "A remote target reports the engine unreachable"
_UNREACHABLE_ENTRY = f"- **{_UNREACHABLE_TITLE}"
_REFRESH = "make connect-refresh INSTANCE=<name>"
_VERIFY = "make verify-container PROFILE=<name>"


def _troubleshooting_entry(relative: str, opening: str) -> str:
    """The one top-level item of the Troubleshooting section that opens with
    `opening`, with its nested items."""
    entries = [
        block
        for block in blocks(_section_source(relative, "Troubleshooting"))
        if block.startswith(opening)
    ]
    assert len(entries) == 1, f"{relative} has {len(entries)} entries of {opening!r}"
    return entries[0]


def test_the_entry_for_an_unreachable_engine_says_an_idle_forward_ended() -> None:
    entry = _troubleshooting_entry(_ENVIRONMENT_SETUP, _UNREACHABLE_ENTRY)

    assert f'"{_INACTIVITY_MESSAGE}"' in entry
    assert f"`{_VERIFY}` reports the engine unreachable" in entry
    assert "The instance is not at fault" in entry
    assert _REFRESH in entry


def test_the_entry_names_the_aws_preference_that_sets_the_idle_limit() -> None:
    entry = _troubleshooting_entry(_ENVIRONMENT_SETUP, _UNREACHABLE_ENTRY)

    assert (
        "https://docs.aws.amazon.com/systems-manager/latest/userguide/"
        "session-preferences-timeout.html" in entry
    )
    assert not re.search(r"\b\d+ minutes\b", entry), (
        "the entry states a duration, which AWS documents and an account may change"
    )


def test_the_remote_docker_troubleshooting_list_sends_an_idle_end_to_the_entry() -> (
    None
):
    entries = [
        block
        for block in blocks(_section_source(_REMOTE_DOCKER_README, "Troubleshooting"))
        if _INACTIVITY_MESSAGE in block
    ]

    assert len(entries) == 1, f"{_REMOTE_DOCKER_README} has {len(entries)} such entries"
    assert f"`{_VERIFY}` reports the engine unreachable" in entries[0]
    assert _REFRESH in entries[0]
    assert "(../../docs/environment-setup.md#troubleshooting)" in entries[0]
    assert f'"{_UNREACHABLE_TITLE}"' in entries[0], (
        "the link lands on the section, so the bullet names the entry to look for"
    )


# ---------------------------------------------------------------------------
# The volumes a profile owns, and what a clean removes (issue #108)
# ---------------------------------------------------------------------------

# The retired static names: bare, with no profile in them, so no profile's
# container can be told from another's by the volumes it mounts.
_SHARED_VOLUME_NAMES = frozenset(
    {"vscode-server-general-dev", "vscode-extensions-cache-general-dev"}
)


def test_the_naming_bullet_names_all_four_volumes_of_a_profile() -> None:
    """The document that says every container has volumes of its own names the four
    the profile owns, the two VS Code ones with the workspace and Claude ones, and the
    patterns it prints are the functions' own outputs with `<name>` in the profile's
    place."""
    naming = _section(_DEVCONTAINER, "One container for each profile")

    for pattern in (
        repo.workspace_volume("<name>"),
        repo.claude_volume("<name>"),
        repo.vscode_server_volume("<name>"),
        repo.vscode_extensions_volume("<name>"),
    ):
        assert pattern in naming, f"the naming bullet names {pattern}"


def test_the_clean_list_names_the_two_vscode_volumes_of_the_profile() -> None:
    """The document that says what a clean removes lists the volumes exactly: the
    profile's two VS Code volumes are removed with the workspace and Claude ones."""
    removes = _section(_DEVCONTAINER, "A volume with no container")

    assert "vscode-server-general-dev-<name>" in removes
    assert "vscode-extensions-cache-general-dev-<name>" in removes


@pytest.mark.parametrize(
    "claim",
    (
        "the shared pair of the base configuration",
        "one pair for every profile on an engine",
        "shared by every profile on an engine",
        "identified by its mount point rather than its name",
    ),
)
def test_a_claim_that_the_vscode_volumes_are_shared_is_gone(claim: str) -> None:
    assert claim not in _collapsed(_DEVCONTAINER), (
        "the volumes are per profile now, and the document says so once"
    )


def test_no_document_names_a_bare_shared_volume() -> None:
    """The static names named no profile, so a document that still holds one tells
    the reader volumes exist that no profile owns and no target removes."""
    for relative in (_DEVCONTAINER, _PROFILES):
        held = _backticked(_collapsed(relative)) & _SHARED_VOLUME_NAMES

        assert held == set(), f"{relative} still names the shared pair: {sorted(held)}"


def test_the_profile_list_section_names_the_volumes_it_shows() -> None:
    listing = _section(_PROFILES, "Selecting a profile")

    assert "four volumes" in listing, (
        "the listing is documented as naming the volumes of each profile"
    )
    assert "one-container-for-each-profile" in listing, (
        "the names are stated once, where every profile's volumes are named"
    )
