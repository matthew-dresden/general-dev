"""Every command that reads the URL of origin refuses an unsafe one, before anything is
made.

A password in the URL of origin is refused (`docs/devcontainer.md`, A pinned
`tool_ref`), and so are a URL that starts with `-`, a character that is not printable
ASCII anywhere in it, a port that is not a number and an address with no scheme and a
`:` before its `@`, by the rule that `tests/test_origin_password.py` holds to a table.
These cases run the real `make` and `container.sh` over a disposable checkout with
stand-ins for `docker`, `devcontainer` and `code` (`tests/build_support.py`), once for
each path that reads origin: a build and a rebuild, pinned and not, on the local engine
and on a remote one, and a reopen and an `up` of a pinned profile. Each refusal ends
with exit status 1, names the problem and the fix, makes nothing on the engine, asks no
resolver, and leaves no part of the user-info in the output of the run or in any
argument or standard input of any process the run started. A user name alone, and a user
name with an empty password, are not refused.

The readers themselves are held to one: `container.sh` reads origin in one function, and
that function applies the rule, so a command added later cannot read it unchecked.
"""

from __future__ import annotations

import ast
import re
import shlex
import subprocess
from pathlib import Path

import pytest
from build_support import TOOL_RESOLVE, Build, engine_changes
from conftest import _function_body
from docker_stub import command_timeout
from gd_kit.executables import resolve_executable
from origin_password_cases import (
    BRACKETS,
    CASES,
    FIX,
    INSTEAD_OF,
    INSTEAD_OF_LINE,
    LOGIN,
    NO_CREDENTIALS_LINE,
    OPTION,
    PORT,
    PROBLEM,
    UNUSABLE,
    Case,
    holds_no_part_of_the_user_info,
    made_for_the_run,
)
from profile_select_support import git
from test_container_lifecycle import a_container
from test_origin_password_hosts import credential_helper_that_logs, hosts_asked
from test_profile_build_pinned import (
    ORIGIN_HOST_AND_PATH,
    REF,
    _a_container_whose_workspace_the_export_names,
    _a_stopped_container_whose_workspace_the_export_names,
    _no_engine_change_was_made,
    _reads,
)
from test_profile_build_remote import RemoteBuild

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_READER = "rdc_origin_url"
_RULE = "rdc_refuse_origin"

# What stands before the host of origin and is no password, which no path refuses as
# one.
A_USER_NAME_ALONE = "{user}"
A_USER_NAME_AND_A_COLON = "{user}:"


def _origin_url(userinfo: str) -> tuple[str, str, str]:
    """An https origin with `userinfo` before the host: the URL, and the user name and
    password made for this run, which the user-info is filled from."""
    user, secret = made_for_the_run()
    return (
        f"https://{userinfo.format(user=user, secret=secret)}@{ORIGIN_HOST_AND_PATH}",
        user,
        secret,
    )


def _origin_of(build: Build, userinfo: str) -> tuple[str, str]:
    """Give the checkout of `build` the origin that `userinfo` makes: the user name and
    password."""
    url, user, secret = _origin_url(userinfo)
    verb = "set-url" if "origin" in git(build.root, "remote").split() else "add"
    git(build.root, "remote", verb, "origin", url)
    return user, secret


def _was_refused(
    done: subprocess.CompletedProcess[str],
    user: str,
    secret: str,
    *,
    through_make: bool = True,
    problem: str = PROBLEM,
) -> None:
    """The run ended with exit status 1 and said what is wrong and what to run, and said
    nothing of the user-info. `make` reports a failed recipe as its own status 2 and
    names the recipe's: the script's 1 is the `Error 1` it prints."""
    if through_make:
        assert done.returncode == 2 and "Error 1\n" in done.stderr, done.stderr[-800:]
    else:
        assert done.returncode == 1, done.stderr[-800:]
    assert problem in done.stderr, done.stderr
    assert FIX in done.stderr, done.stderr
    holds_no_part_of_the_user_info(done.stdout + done.stderr, user, secret)


def _nothing_was_told(build: Build, user: str, secret: str) -> None:
    """No stand-in was given any part of the user-info, in an argument or on standard
    input."""
    stands = (build.kit.docker, build.kit.devcontainer, build.kit.code)
    for stand in stands:
        for call in stand.calls():
            holds_no_part_of_the_user_info(
                f"{call.line}\n{call.stdin or ''}\n{dict(call.files)}", user, secret
            )
    for answered in build.python.calls():
        holds_no_part_of_the_user_info(
            f"{answered.line}\n{answered.stdin or ''}", user, secret
        )


def _refused_with_nothing_made(
    build: Build,
    done: subprocess.CompletedProcess[str],
    user: str,
    secret: str,
    *,
    problem: str = PROBLEM,
) -> None:
    _was_refused(done, user, secret, problem=problem)
    _no_engine_change_was_made(build)
    assert build.python.calls(TOOL_RESOLVE) == [], "the resolver was not asked"
    _nothing_was_told(build, user, secret)


# ---------------------------------------------------------------------------
# the local engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned build", "an unpinned build"]
)
def test_a_local_build_refuses_a_password_in_origin_before_anything_is_made(
    tmp_path: Path, tool_ref: str | None
) -> None:
    """An unpinned local build clones this checkout, and still reads origin to name the
    remote of the clone, so a password there is refused before the first volume is
    made."""
    build = Build(tmp_path, tool_ref=tool_ref)
    user, secret = _origin_of(build, "{user}:{secret}")

    done = build.make("build")

    _refused_with_nothing_made(build, done, user, secret)


@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned rebuild", "an unpinned rebuild"]
)
def test_a_rebuild_refuses_a_password_in_origin_before_it_removes_anything(
    tmp_path: Path, tool_ref: str | None
) -> None:
    build = Build(tmp_path, tool_ref=tool_ref)
    a_container(build)
    user, secret = _origin_of(build, "{user}:{secret}")

    done = build.make("rebuild")

    _refused_with_nothing_made(build, done, user, secret)


def test_reopen_of_a_pinned_profile_refuses_a_password_in_origin_before_it_resolves(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    _a_container_whose_workspace_the_export_names(build)
    user, secret = _origin_of(build, "{user}:{secret}")

    done = build.make("reopen", SKIP_VSCODE_SERVER_SEED="1")

    _was_refused(done, user, secret)
    assert build.python.calls(TOOL_RESOLVE) == [], "the resolver was not asked"
    assert _reads(build) == [], (
        "no configuration was read, from this checkout or from anywhere"
    )
    assert build.kit.code.calls() == [], "no window was opened"
    assert engine_changes(build.kit) == []
    _nothing_was_told(build, user, secret)


def test_up_of_a_pinned_profile_with_its_container_refuses_before_it_starts_or_pushes(
    tmp_path: Path,
) -> None:
    """The refusal says that nothing is made, so a container that is stopped is not
    started and the profile is not pushed into it before the origin that is read for the
    window is refused."""
    build = Build(tmp_path, tool_ref=REF)
    _a_stopped_container_whose_workspace_the_export_names(build)
    user, secret = _origin_of(build, "{user}:{secret}")

    done = build.make("up", SKIP_VSCODE_SERVER_SEED="1")

    _was_refused(done, user, secret)
    assert build.python.calls(TOOL_RESOLVE) == [], "the resolver was not asked"
    assert _reads(build) == [] and build.kit.code.calls() == []
    assert engine_changes(build.kit) == [], "the container was not started"
    assert build.pushes() == [], "no profile was pushed into it"
    _nothing_was_told(build, user, secret)


def _a_clean_origin_that_a_rule_of_the_checkout_gives_a_password(
    build: Build,
) -> tuple[str, str]:
    """Give the checkout of `build` an origin whose configured URL holds no password,
    and a rule of its own config that git applies to it, which rewrites it into a URL
    that does. The user name and the password are made for the run."""
    user, secret = made_for_the_run()
    host = ORIGIN_HOST_AND_PATH.partition("/")[0]
    if "origin" not in git(build.root, "remote").split():
        git(build.root, "remote", "add", "origin", f"https://{ORIGIN_HOST_AND_PATH}")
    git(
        build.root,
        "config",
        f"url.https://{user}:{secret}@{host}/.insteadOf",
        f"https://{host}/",
    )
    return user, secret


@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned build", "an unpinned build"]
)
def test_a_password_that_a_rewrite_rule_adds_is_refused_and_the_message_names_the_rule(
    tmp_path: Path, tool_ref: str | None
) -> None:
    """The URL that git keeps for origin has no password, so the fix of the refusal, a
    new URL for origin, is not what is wrong: the refusal says where the password comes
    from, and the command it names lists the rule and the file of it."""
    build = Build(tmp_path, tool_ref=tool_ref)
    user, secret = _a_clean_origin_that_a_rule_of_the_checkout_gives_a_password(build)
    assert git(build.root, "config", "--get", "remote.origin.url").strip() == (
        f"https://{ORIGIN_HOST_AND_PATH}"
    ), "the URL that is kept for origin has no password"
    assert secret in git(build.root, "remote", "get-url", "origin"), "git rewrites it"

    done = build.make("build")

    _refused_with_nothing_made(build, done, user, secret)
    assert INSTEAD_OF_LINE in done.stderr, done.stderr
    listed = git(build.root, *shlex.split(INSTEAD_OF)[1:])
    assert ".git/config" in listed.split("\t")[0], (
        "the command names the file of the rule"
    )
    assert secret in listed, "the command lists the rule that adds the password"


# ---------------------------------------------------------------------------
# a remote engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned build", "an unpinned build"]
)
def test_a_remote_build_refuses_a_password_in_origin_before_anything_is_made(
    tmp_path: Path, kind: str, tool_ref: str | None
) -> None:
    url, user, secret = _origin_url("{user}:{secret}")

    build = RemoteBuild(tmp_path, kind, origin_url=url, tool_ref=tool_ref)

    _was_refused(build.done, user, secret, through_make=False)
    assert engine_changes(build.kit) == [], (
        "nothing was made, started, run in or removed"
    )
    assert build.kit.devcontainer.calls() == [], "the devcontainer CLI was not reached"
    assert build.python.calls(TOOL_RESOLVE) == [], "the resolver was not asked"
    for stand in (build.kit.docker, build.kit.devcontainer, build.kit.code):
        for call in stand.calls():
            holds_no_part_of_the_user_info(
                f"{call.line}\n{call.stdin or ''}", user, secret
            )


# ---------------------------------------------------------------------------
# a leading dash, a character that is not printable ASCII, a port that is not a number,
# and a login before the host of an address with no scheme
# ---------------------------------------------------------------------------

# The rows of the table that are refused for those, as a build meets them. A line feed
# at the end of the URL is not one of them: the shell reads origin through a command
# substitution, which drops it, so what it reads has none.
_UNSAFE_ROWS = [
    case
    for case in CASES
    if case.refusal in (LOGIN, BRACKETS, OPTION, UNUSABLE, PORT)
    and not case.template.endswith("\n")
]
_UNSAFE_HTTPS_ROWS = [
    case for case in _UNSAFE_ROWS if case.template.lstrip().startswith("https://")
]


def _ids(rows: list[Case]) -> list[str]:
    return [case.name for case in rows]


@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned build", "an unpinned build"]
)
@pytest.mark.parametrize("case", _UNSAFE_ROWS, ids=_ids(_UNSAFE_ROWS))
def test_a_local_build_refuses_an_unusable_origin_before_anything_is_made(
    tmp_path: Path, case: Case, tool_ref: str | None
) -> None:
    """The shell reads what git keeps as it is kept, so a space that a rule of Python
    would strip, or a line that git would take for a second key, is refused by the one
    reader."""
    user, secret = made_for_the_run()
    build = Build(tmp_path, tool_ref=tool_ref)
    git(build.root, "config", "--", "remote.origin.url", case.url(user, secret))

    done = build.make("build")

    _refused_with_nothing_made(build, done, user, secret, problem=case.refusal.value)


@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned build", "an unpinned build"]
)
@pytest.mark.parametrize("case", _UNSAFE_HTTPS_ROWS, ids=_ids(_UNSAFE_HTTPS_ROWS))
def test_a_remote_build_refuses_an_unusable_origin_before_anything_is_made(
    tmp_path: Path, case: Case, tool_ref: str | None
) -> None:
    user, secret = made_for_the_run()

    build = RemoteBuild(
        tmp_path, "ssh", origin_url=case.url(user, secret), tool_ref=tool_ref
    )

    _was_refused(
        build.done, user, secret, through_make=False, problem=case.refusal.value
    )
    assert engine_changes(build.kit) == [], (
        "nothing was made, started, run in or removed"
    )
    assert build.kit.devcontainer.calls() == [], "the devcontainer CLI was not reached"
    assert build.python.calls(TOOL_RESOLVE) == [], "the resolver was not asked"


def test_a_second_key_in_origin_never_reaches_the_credential_helper(
    tmp_path: Path,
) -> None:
    """git reads a line of the question it is asked as a key, so a line feed in the URL
    that `git credential fill` is given asks about another host than the one that is
    cloned."""
    build = Build(tmp_path, tool_ref=REF)
    log = tmp_path / "helper-log"
    credential_helper_that_logs(build, log)
    injected = f"https://{ORIGIN_HOST_AND_PATH}\nhost=evil.example.invalid"
    git(build.root, "config", "remote.origin.url", injected)

    done = build.make("build")

    assert done.returncode != 0
    assert "evil.example.invalid" not in done.stdout + done.stderr
    assert hosts_asked(log) == [], "the helper was asked nothing"
    _no_engine_change_was_made(build)


# ---------------------------------------------------------------------------
# what is not refused
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned build", "an unpinned build"]
)
def test_a_local_build_does_not_refuse_a_user_name_alone(
    tmp_path: Path, tool_ref: str | None
) -> None:
    build = Build(tmp_path, tool_ref=tool_ref)
    _origin_of(build, A_USER_NAME_ALONE)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    assert PROBLEM not in done.stderr


def test_a_remote_build_does_not_refuse_a_user_name_alone(tmp_path: Path) -> None:
    url, _, _ = _origin_url(A_USER_NAME_ALONE)

    build = RemoteBuild(tmp_path, "ssh", origin_url=url)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    assert PROBLEM not in build.done.stderr


def test_an_empty_password_is_no_password_to_a_build_that_clones_this_checkout(
    tmp_path: Path,
) -> None:
    """An unpinned local build asks no credential of git, so what an empty password does
    to the credential lookup of a clone of origin is not in its way."""
    build = Build(tmp_path)
    _origin_of(build, A_USER_NAME_AND_A_COLON)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    assert PROBLEM not in done.stderr


@pytest.mark.parametrize(
    "tool_ref", [REF, None], ids=["a pinned build", "an unpinned build"]
)
def test_a_clone_of_origin_does_not_call_an_empty_password_a_password(
    tmp_path: Path, tool_ref: str | None
) -> None:
    """On a remote engine, or for a pinned profile, git is asked for the credential of
    the whole URL, and git reads `user:@host` as a user with a password that is empty,
    so no helper is asked and the build ends at that lookup, as it did before. That is
    not the refusal of a password."""
    url, _, _ = _origin_url(A_USER_NAME_AND_A_COLON)

    build = RemoteBuild(tmp_path, "ssh", origin_url=url, tool_ref=tool_ref)

    assert PROBLEM not in build.done.stderr, build.done.stderr
    assert "no git credentials" in build.done.stderr, build.done.stderr
    assert NO_CREDENTIALS_LINE in build.done.stderr, (
        "the refusal says what in the URL to take out"
    )


# ---------------------------------------------------------------------------
# the readers
# ---------------------------------------------------------------------------


def _code_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def test_container_sh_reads_origin_in_one_function_that_applies_the_rule() -> None:
    text = _CONTAINER_SH.read_text(encoding="utf-8")

    reads = [line for line in _code_lines(text) if re.search(r"remote\s+get-url", line)]

    assert len(reads) == 1, f"origin is read in {len(reads)} places: {reads}"
    reader = _function_body(_READER, text)
    assert "remote get-url" in reader, "the one read is not in the reader"
    assert f'{_RULE} "$url"' in reader, (
        "the reader does not apply the rule to what it read"
    )


def test_every_caller_of_the_reader_stops_the_run_when_the_reader_refuses() -> None:
    """The reader runs in a command substitution, where its `exit` ends only that
    subshell, so each caller ends the run with the status it gave."""
    uses = [
        line
        for line in _code_lines(_CONTAINER_SH.read_text(encoding="utf-8"))
        if _READER in line and not line.startswith(f"{_READER}()")
    ]

    assert len(uses) >= 3, f"the readers of origin are {uses}"
    for line in uses:
        assert re.search(rf'="\$\({_READER}\)" \|\| exit \$\?$', line.strip()), (
            f"a caller does not stop on a refusal: {line.strip()}"
        )


# What reads the URL of origin outside the tests and the documents, and why each is
# allowed. A new reader fails this case until a person has decided what it does with a
# password. A file is a reader when it asks git for the URL of origin in any of the ways
# that git has: `remote get-url`, `remote -v`, `remote show`, the `remote.origin.url`
# key, and `get-url` as a word of an argument list.
_READERS = {
    ".devcontainer/remote-docker/container.sh": "rdc_origin_url, the one reader, "
    "applies the rule",
    ".claude/plugins/devcontainer/scripts/devcontainer_config/tool_ref.py": (
        "parse_origin, the resolver's rule, takes the URL it is given"
    ),
    ".claude/plugins/devcontainer/scripts/devcontainer_config/repo.py": (
        "repo_slug applies parse_origin to the URL, then names an instance after the "
        "last segment of its path (tests/test_origin_password_slug.py)"
    ),
}
_READS_ORIGIN = re.compile(
    r"remote\s+get-url|remote\.origin\.url|config\s+--get\s+remote"
    r"|remote\s+-v|remote\s+show|[\"']get-url[\"']"
)


def test_the_python_reader_applies_the_one_python_rule_before_taking_anything() -> None:
    """The documents say that every command that reads origin refuses a password, so
    `repo_slug`, which reads it to name an instance, calls the rule of the resolver
    before it reads a name."""
    path = _ROOT / ".claude/plugins/devcontainer/scripts/devcontainer_config/repo.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    (slug,) = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "repo_slug"
    ]
    calls = [
        node.func.attr
        for node in ast.walk(slug)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]

    assert "parse_origin" in calls, (
        f"repo_slug does not apply the rule; it calls {calls}"
    )


def test_no_file_reads_the_url_of_origin_that_this_decision_has_not_looked_at() -> None:
    listed = subprocess.run(
        [resolve_executable("git"), "-C", str(_ROOT), "ls-files", "-z"],
        capture_output=True,
        check=True,
        timeout=command_timeout(),
    ).stdout.decode("utf-8")
    readers = []
    for relative in listed.split("\0"):
        if not relative or relative.startswith(("tests/", "docs/", ".agents/")):
            continue
        if relative.endswith((".md", ".json", ".txt", ".lock")):
            continue
        path = _ROOT / relative
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if _READS_ORIGIN.search(text):
            readers.append(relative)

    assert sorted(readers) == sorted(_READERS), (
        f"the files that read the URL of origin are {sorted(readers)}, and the ones a "
        "person "
        f"has looked at are {sorted(_READERS)}"
    )
