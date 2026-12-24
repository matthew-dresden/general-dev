"""One host is asked about, cloned and given the credential, whatever the URL of origin
spells.

A build of a pinned profile asks git for this machine's credential for origin, clones
origin on the engine, and writes the credential it was given into the store file of the
clone, so the credential of one host reaches the clone of another unless the three read
the same host out of the URL. The host is what the authority of the URL names once its
user-info is taken off, and the authority ends at the first `/`, `?` or `#`, as it does
for git. These cases run the real `make build` over a disposable checkout with a
credential helper that records what it is asked, once for each URL of the table of
`tests/origin_password_cases.py` that a pinned build accepts, and read the host from the
three places: the question git was asked, the URL of the clone, and the line of the
store file. The functions that read the host and strip the user-info are also run alone
over the whole table and compared with an oracle written the other way round, from the
Python parts of the URL.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from build_support import Build
from conftest import _function_body
from docker_stub import command_timeout
from origin_password_cases import ACCEPTED, CASES, Case, made_for_the_run
from profile_select_support import git
from test_profile_build_pinned import REF, _clone

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"
# The functions that take an address apart: every one of `rdc_url_*` and the one that
# names its host, defined together so that a helper they gain is in the run without this
# file naming it.
_URL_FUNCTION = re.compile(r"^(rdc_url_\w+|rdc_remote_host)\(\)\s*\{", re.MULTILINE)

# What a pinned build gets as far as the clone with: an https URL that no rule refuses,
# and whose user name is not given an empty password. git reads `user:@host` as a user
# whose password is given, and asks no helper for one, so a build of such an origin ends
# at that lookup (it says so, `tests/test_origin_password_paths.py`). A user name that
# holds an unencoded `@` is left out as well: git ends the user name at the first `@`
# and asks about the rest as a host, which the clone's own reading of the URL does not,
# and no helper holds a credential for that host name.
_AN_AT_SIGN_IN_THE_USER_NAME = "an unencoded at sign in a user name"
HTTPS_ROWS = [
    case
    for case in CASES
    if case.refusal is ACCEPTED
    and case.template.startswith("https://")
    and ":@" not in case.template
    and case.name != _AN_AT_SIGN_IN_THE_USER_NAME
]
# The rows that name a second host after a `?` or a `#`, which is where two readings of
# the end of the authority part: the host before it is the host, and the one after it is
# text.
_SECOND_HOST = "evil.example.invalid"
_QUERY_ROWS = [case for case in HTTPS_ROWS if _SECOND_HOST in case.template]


def credential_helper_that_logs(build: Build, log: Path) -> None:
    """Make this machine's only credential helper one that records what git asks it, and
    answers."""
    git(
        build.root,
        "config",
        "credential.helper",
        f"!f() {{ cat >> '{log}'; echo username=builder; echo "
        f"password={build.secret}; }}; f",
    )


def hostport_of(url: str) -> str:
    """The host of `url` and its port, as its authority names them once the user-info is
    off.

    Written from the parts Python splits a URL into, which is the other way round from
    the shell functions that this is held to.
    """
    return urlsplit(url).netloc.rpartition("@")[2]


def hosts_asked(log: Path) -> list[str]:
    """The `host` of every question git put to the helper, in order."""
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [line.removeprefix("host=") for line in lines if line.startswith("host=")]


def host_cloned(script: str) -> str:
    """The host of the URL the seed script clones."""
    for line in script.splitlines():
        words = shlex.split(line)
        if "clone" in words and "git" in words[:1]:
            return hostport_of(
                [word for word in words[words.index("clone") + 1 :] if "://" in word][0]
            )
    raise AssertionError(f"the seed script clones nothing: {script}")


def host_stored(script: str) -> str:
    """The host the seed script writes the credential for."""
    for line in script.splitlines():
        words = shlex.split(line)
        if words[:1] == ["printf"] and ".git-credentials" in line:
            return words[4]
    raise AssertionError(f"the seed script stores no credential: {script}")


@pytest.mark.parametrize("case", HTTPS_ROWS, ids=[case.name for case in HTTPS_ROWS])
def test_the_host_git_is_asked_about_is_the_host_cloned_and_the_credential_host(
    tmp_path: Path, case: Case
) -> None:
    user, secret = made_for_the_run()
    url = case.url(user, secret)
    build = Build(tmp_path, tool_ref=REF)
    log = tmp_path / "helper-log"
    credential_helper_that_logs(build, log)
    git(build.root, "remote", "set-url", "origin", url)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    script = _clone(build).stdin
    assert script is not None
    asked = hosts_asked(log)
    assert asked, "git was never asked for a credential"
    assert set(asked) == {hostport_of(url)}, f"git was asked about {asked}"
    assert host_cloned(script) == hostport_of(url)
    assert host_stored(script) == hostport_of(url)


@pytest.mark.parametrize("case", _QUERY_ROWS, ids=[case.name for case in _QUERY_ROWS])
def test_a_second_host_after_a_query_or_a_fragment_is_never_the_host_of_the_credential(
    tmp_path: Path, case: Case
) -> None:
    """The J1 form: the user-info is read out of the query, and the credential of the
    first host is stored for the second. Whatever stands after `?` or `#` names no
    host."""
    user, secret = made_for_the_run()
    url = case.url(user, secret)
    build = Build(tmp_path, tool_ref=REF)
    credential_helper_that_logs(build, tmp_path / "helper-log")
    git(build.root, "remote", "set-url", "origin", url)

    done = build.make("build")

    assert done.returncode == 0, done.stderr[-800:]
    script = _clone(build).stdin
    assert script is not None
    assert _SECOND_HOST not in host_stored(script)
    assert _SECOND_HOST not in host_cloned(script)


# ---------------------------------------------------------------------------
# the functions that read the host and strip the user-info, alone, over the whole table
# ---------------------------------------------------------------------------


def _function(name: str, tmp_path: Path, url: str) -> str:
    """The text `name` of `container.sh` prints for `url`, run alone with the functions
    it uses."""
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    names = _URL_FUNCTION.findall(text)
    definitions = "".join(
        f"{each}() {{\n{_function_body(each, text)}\n}}\n"
        for each in dict.fromkeys(names)
    )
    script = tmp_path / "host.sh"
    script.write_text(
        f'set -euo pipefail\nsource "{_LIB_SH}"\n{definitions}{name} "$1"\n'
    )
    done = subprocess.run(
        [shutil.which("bash") or "bash", str(script), url],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        check=False,
        timeout=command_timeout(),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


_URL_ROWS = [
    case for case in CASES if case.refusal is ACCEPTED and "://" in case.template
]


@pytest.mark.parametrize("case", _URL_ROWS, ids=[case.name for case in _URL_ROWS])
def test_the_host_of_an_address_is_what_its_authority_names_without_the_user_info(
    tmp_path: Path, case: Case
) -> None:
    user, secret = made_for_the_run()
    url = case.url(user, secret)

    assert _function("rdc_remote_host", tmp_path, url) == hostport_of(url)


@pytest.mark.parametrize("case", _URL_ROWS, ids=[case.name for case in _URL_ROWS])
def test_the_address_without_its_user_info_keeps_everything_after_the_authority(
    tmp_path: Path, case: Case
) -> None:
    user, secret = made_for_the_run()
    url = case.url(user, secret)
    parts = urlsplit(url)
    expected = url.replace(f"//{parts.netloc}", f"//{hostport_of(url)}", 1)

    assert _function("rdc_url_without_userinfo", tmp_path, url) == expected


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("git@github.com:owner/repo.git", "github.com"),
        ("someone@git.example.invalid:team/repo.git", "git.example.invalid"),
        ("github.com:owner/repo.git", "github.com"),
    ],
)
def test_the_host_of_an_scp_like_address_is_what_stands_before_its_colon(
    tmp_path: Path, url: str, host: str
) -> None:
    assert _function("rdc_remote_host", tmp_path, url) == host
    assert _function("rdc_url_without_userinfo", tmp_path, url) == url
