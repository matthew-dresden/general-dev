"""What a message prints of the URL of origin is its scheme, its host and port, and its
path, and nothing else.

The user-info of an address can be a token, and so can its query string and its
fragment, so no message that names origin prints any of them. What git is given is
another thing: the clone and the questions to the credential helper use the address as
the person wrote it, minus the user-info that is taken off, so a token in a query string
still reaches the host that asked for it, and never an output.

`Remote.display` of the resolver and `rdc_url_shown` of `container.sh` are the two forms
of what is printed, and `rdc_url_without_userinfo` and `Remote.url` are the two forms of
what git is given. Each is held to an oracle written from the parts of the text of the
URL and not from the function it checks, over the rows of the table of
`tests/origin_password_cases.py`. Then every message that names origin, in the paths of
a build, a rebuild and the resolver, is checked for a token written in the query string
and in the fragment.
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

import pytest
from build_support import Build
from docker_stub import StubKit, run
from gd_kit.runner import subprocess_runner
from origin_password_cases import ACCEPTED, CASES, Case, made_for_the_run
from origin_shell_support import SHELLS, run_call, run_function, text
from profile_select_support import git
from seed_clone_support import real_git_clone
from test_container_lifecycle import a_container
from test_profile_build_pinned import REF, _clone
from test_profile_build_remote import ORIGIN, RemoteBuild
from test_tool_ref import refusal, resolve
from tool_ref_support import RELEASE, tool_ref_module, unused_port

_ON_EACH_SHELL = pytest.mark.parametrize("shell", SHELLS.values(), ids=SHELLS)

# How an address with a scheme starts. A path that holds a `://` further in, such as
# `/srv/a://host/repo`, has no scheme and is shown whole.
_STARTS_WITH_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")

# The rows of the table that are an address with a scheme and that no rule refuses: what
# a message prints of them is the part this file is about.
_URL_ROWS = [
    case
    for case in CASES
    if case.refusal is ACCEPTED and _STARTS_WITH_SCHEME.match(case.template)
]
_IDS = [case.name for case in _URL_ROWS]


def _parts(url: str) -> tuple[str, str, str, str]:
    """The scheme, the authority, the path and what follows the path (the query string
    and the fragment) of a URL with a scheme, split by the text of it."""
    scheme, _, rest = url.partition("://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    after = rest[len(authority) :]
    path = re.split(r"[?#]", after, maxsplit=1)[0]
    return scheme, authority, path, after[len(path) :]


def shown(url: str) -> str:
    """What a message prints of `url`: scheme, host and port, and path."""
    scheme, authority, path, _ = _parts(url)
    return f"{scheme}://{authority.rpartition('@')[2]}{path}"


def given_to_git(url: str) -> str:
    """What git is given for `url`: the address as it was written, without the user-info
    of an http or https URL, and with the login of any other scheme."""
    scheme, authority, path, after = _parts(url)
    userinfo, at, hostport = authority.rpartition("@")
    login = userinfo.partition(":")[0] if at else ""
    keeps = login and scheme not in ("http", "https")
    return f"{scheme}://{login + '@' if keeps else ''}{hostport}{path}{after}"


# ---------------------------------------------------------------------------
# the two forms, over the table
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", _URL_ROWS, ids=_IDS)
def test_the_resolver_shows_scheme_host_port_and_path_and_gives_git_the_rest(
    case: Case,
) -> None:
    user, secret = made_for_the_run()
    url = case.url(user, secret)

    origin = tool_ref_module().parse_origin(url)

    assert origin.display == shown(url)
    assert origin.url == given_to_git(url)


@_ON_EACH_SHELL
@pytest.mark.parametrize("case", _URL_ROWS, ids=_IDS)
def test_the_shell_shows_scheme_host_port_and_path_of_every_url_of_the_table(
    case: Case, shell: str, tmp_path: Path
) -> None:
    user, secret = made_for_the_run()
    url = case.url(user, secret)

    stdout, stderr = text(
        run_function(tmp_path, "rdc_url_shown", url, login_shell=shell)
    )

    assert stderr == ""
    assert stdout == shown(url)


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:owner/repo.git",
        "github.com:owner/repo.git",
        "/srv/git/repo.git",
        "../relative/repo",
        "/srv/a://host/repo.git",
    ],
)
def test_an_address_with_no_scheme_has_no_query_and_is_shown_whole(
    url: str, tmp_path: Path
) -> None:
    """An scp-like address and a path have no query string and no fragment: whatever
    follows the host is the path."""
    assert tool_ref_module().parse_origin(url).display == url
    stdout, _ = text(run_function(tmp_path, "rdc_url_shown", url))
    assert stdout == url


# ---------------------------------------------------------------------------
# every message that names origin
# ---------------------------------------------------------------------------


class Tokened(NamedTuple):
    """An origin that carries a user name in its user-info, a token in its query string
    and another in its fragment, which no message may print, and the parts of it."""

    url: str
    user: str
    secret: str
    fragment: str


def _tokened(origin: str = ORIGIN, scheme: str = "https") -> Tokened:
    """`origin` with the scheme `scheme`, a user name, and a query string and a fragment
    that each hold a value made for this run."""
    user, secret = made_for_the_run()
    fragment = f"frag{uuid.uuid4().hex}"
    host_and_path = origin.partition("://")[2]
    return Tokened(
        f"{scheme}://{user}@{host_and_path}?token={secret}#{fragment}",
        user,
        secret,
        fragment,
    )


def _no_token(output: str, tokened: Tokened) -> None:
    for form in (tokened.secret, tokened.user, tokened.fragment):
        assert form not in output, f"the output holds {form[:14]}...: {output!r}"


@_ON_EACH_SHELL
def test_a_remote_build_prints_origin_without_a_token_and_clones_with_the_query(
    tmp_path: Path, shell: str
) -> None:
    tokened = _tokened()

    build = RemoteBuild(tmp_path, "ssh", origin_url=tokened.url, login_shell=shell)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    _no_token(build.done.stdout + build.done.stderr, tokened)
    assert f"cloning {ORIGIN} (" in build.done.stdout, build.done.stdout
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    given = given_to_git(tokened.url)
    assert f"'{given}'" in clone.stdin, "git is given the address as it was written"
    assert tokened.user not in clone.stdin, "and no user name that was in the user-info"


def test_a_failed_remote_clone_prints_origin_without_a_token(tmp_path: Path) -> None:
    tokened = _tokened()

    build = RemoteBuild(tmp_path, "ssh", origin_url=tokened.url, clone_fails=True)

    assert build.done.returncode != 0
    assert f"Cloning {ORIGIN} into the volume failed" in build.done.stderr, (
        build.done.stderr
    )
    _no_token(build.done.stdout + build.done.stderr, tokened)


def _unreachable() -> tuple[str, Tokened]:
    """An address on a port nothing listens on, as a message shows it, and the same
    address as an origin that carries a user name, a query string and a fragment."""
    shown_address = f"http://127.0.0.1:{unused_port()}/repo.git"
    return shown_address, _tokened(shown_address, "http")


def test_a_seed_that_runs_the_real_git_prints_the_address_git_was_given(
    tmp_path: Path,
) -> None:
    """The stand-in lets git's own line through, query string and fragment included: the
    case that follows can only fail if it does."""
    kit = StubKit(tmp_path)
    front = real_git_clone(tmp_path / "front", kit.docker.executable, tmp_path / "home")
    _, tokened = _unreachable()
    environment = kit.environment(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    environment["PATH"] = os.pathsep.join([str(front), environment["PATH"]])
    docker = str(front / "docker")
    script = f"set -e\ngit clone '{given_to_git(tokened.url)}' '{tmp_path / 'clone'}'\n"

    seed = run(
        [docker, "run", "--rm", "-i", "image", "sh", "-s"],
        environment,
        cwd=tmp_path,
        stdin=script,
    )
    other = run([docker, "ps", "-aq"], environment, cwd=tmp_path)

    assert seed.returncode != 0, seed.stderr
    assert "fatal: unable to access" in seed.stderr, seed.stderr
    assert tokened.secret in seed.stderr, seed.stderr
    assert tokened.fragment in seed.stderr, seed.stderr
    assert other.returncode == 0, other.stderr
    assert kit.docker.lines() == ["ps -aq"], (
        "only a call that is not a seed is the kit's"
    )


@_ON_EACH_SHELL
def test_a_failed_clone_prints_the_line_git_says_without_a_token(
    tmp_path: Path, shell: str
) -> None:
    """git names the address it was given, query string and fragment included, in the
    line it prints when it cannot reach a host (`fatal: unable to access '<url>/'`),
    and the output of the clone reaches the screen, so the build takes them out of it.
    A real git clones an address on a port that nothing listens on, and its other lines
    are kept."""
    shown_address, tokened = _unreachable()

    build = RemoteBuild(
        tmp_path,
        "ssh",
        origin_url=tokened.url,
        real_clone=True,
        login_shell=shell,
        CONTAINER_WORKSPACES_ROOT=str(tmp_path / "workspaces"),
    )

    assert build.done.returncode != 0
    output = build.done.stdout + build.done.stderr
    _no_token(output, tokened)
    assert f"Cloning {shown_address} into the volume failed" in output, output
    assert f"fatal: unable to access '{shown_address}/'" in output, output
    assert "Cloning into" in output, "the other lines of git are kept"


# An address and what a message says of it, each made of characters that a pattern, a
# replacement or a read would treat as their own.
_GIVEN = "https://h.invalid/a*b[c-d]?e=f\\g&h#i"
_SHOWN = "https://h.invalid/a&b\\0[x]*"

# What git printed, and what is said of it: every copy of the address is the shown one,
# and the rest of every line is as it was.
_SAYINGS = {
    "an address in a line of git": (
        f"fatal: unable to access '{_GIVEN}/': refused\n",
        f"fatal: unable to access '{_SHOWN}/': refused\n",
    ),
    "two copies in one line": (
        f"{_GIVEN} then {_GIVEN}\n",
        f"{_SHOWN} then {_SHOWN}\n",
    ),
    "a copy in each of two lines": (
        f"{_GIVEN}\nbetween\n{_GIVEN}\n",
        f"{_SHOWN}\nbetween\n{_SHOWN}\n",
    ),
    "a line with no address": (
        "Cloning into 'x'...\n\n  indented \\ line  \n",
        "Cloning into 'x'...\n\n  indented \\ line  \n",
    ),
    "a last line with no line end": (f"first\n{_GIVEN}", f"first\n{_SHOWN}\n"),
    "a part of the address is not the address": (
        f"{_GIVEN[:-1]} and {_GIVEN}x\n",
        f"{_GIVEN[:-1]} and {_SHOWN}x\n",
    ),
}


@_ON_EACH_SHELL
@pytest.mark.parametrize("printed,said", _SAYINGS.values(), ids=_SAYINGS)
def test_what_git_printed_is_said_with_the_address_as_a_message_shows_it(
    printed: str, said: str, shell: str, tmp_path: Path
) -> None:
    """The address is found as text, whatever characters it holds, and every copy of
    it is replaced, as text too."""
    output = tmp_path / "printed.txt"
    output.write_text(printed, encoding="utf-8")

    done = run_call(
        tmp_path,
        'rdc_say_without_address "$1" "$2" < "$3"',
        _GIVEN,
        _SHOWN,
        str(output),
        login_shell=shell,
    )

    assert text(done) == (said, "")
    assert done.returncode == 0


@pytest.mark.parametrize("target", ["build", "rebuild"])
def test_a_pinned_build_and_rebuild_print_origin_without_a_token(
    tmp_path: Path, target: str
) -> None:
    tokened = _tokened()
    build = Build(tmp_path, tool_ref=REF)
    git(build.root, "remote", "set-url", "origin", tokened.url)
    if target == "rebuild":
        a_container(build)

    done = build.make(target)

    assert done.returncode == 0, done.stderr[-800:]
    _no_token(done.stdout + done.stderr, tokened)
    assert f"cloning {ORIGIN} (" in done.stdout, done.stdout
    assert f"'{given_to_git(tokened.url)}'" in (_clone(build).stdin or "")


def test_the_refusal_of_an_http_origin_names_its_kind_and_no_token(
    tmp_path: Path,
) -> None:
    tokened = _tokened(scheme="http")
    build = Build(tmp_path, tool_ref=REF)
    git(build.root, "remote", "set-url", "origin", tokened.url)

    done = build.make("build")

    assert done.returncode != 0
    assert "an http URL" in done.stderr, done.stderr
    _no_token(done.stdout + done.stderr, tokened)


def test_the_resolver_prints_origin_without_a_token_when_the_ref_is_not_there(
    tmp_path: Path,
) -> None:
    """The message of a ref that origin does not hold names origin by `display`."""
    tokened = _tokened()

    def origin_that_holds_nothing(
        argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if "ls-remote" in argv:
            return subprocess.CompletedProcess(list(argv), 0, "", "")
        return subprocess_runner(argv, stdin)

    message = refusal(
        lambda: resolve(
            tokened.url, RELEASE, tmp_path / "cache", runner=origin_that_holds_nothing
        )
    )

    assert f"is not on origin ({ORIGIN})" in message, message
    _no_token(message, tokened)


def test_the_resolver_prints_origin_without_a_token_when_git_cannot_read_it(
    tmp_path: Path,
) -> None:
    """git names the URL it was given, query string and fragment included, in the line
    it prints when it cannot reach a host (`fatal: unable to access '<url>/': ...`), and
    the resolver passes that line on, so it takes them out of it."""
    port = unused_port()
    tokened = _tokened(f"http://127.0.0.1:{port}/repo.git", "http")

    message = refusal(lambda: resolve(tokened.url, RELEASE, tmp_path / "cache"))

    assert message.startswith(
        f"ERROR: cannot read origin (http://127.0.0.1:{port}/repo.git)"
    )
    _no_token(message, tokened)
