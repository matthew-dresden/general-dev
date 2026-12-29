"""What git does with an address that has no scheme, which is why `<user>:<secret>@host`
is refused.

git reads an address with no scheme as scp-like when a `:` comes before any `/`: a host,
and the path of the repository on it. The host ends at the first `:` after the `]` of
the first `@[` when the address has one, and at its first `:` otherwise. So
`<user>:<secret>@<host>:<path>` makes git start ssh for a host named `<user>`, with the
secret, the host and the path of the address as the path of a repository there, which
sends a secret to a host that was never meant to have it, and
`x@<user>:<secret>@[::1]:<path>` makes it start ssh for the host `::1` with the login
`x@<user>:<secret>`. An address with a `/` before its first `:` is a path on this
machine and starts no ssh at all.

These cases run the git on this machine with a stand-in ssh that records what git hands
it and fails, so no network is used. They are the evidence for the rule that the table
of `tests/origin_password_cases.py` states, and they fail when a version of git reads
these addresses another way, which is when the rule is to be looked at again.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest
from docker_stub import command_timeout
from gd_kit.executables import resolve_executable
from gitfixtures import hermetic_git_env
from origin_password_cases import made_for_the_run


class Reading(NamedTuple):
    """What one address makes git hand to ssh: the host, and the command it runs there,
    or no call at all."""

    template: str
    host: str | None
    path: str | None


# `{user}` and `{secret}` are made for the run. The host that ssh is started for, and
# the login it is given, are where a secret that sits before the first `:` ends up.
_READINGS = {
    "a secret before the first colon": Reading(
        "{user}:{secret}@example.invalid:team/repo.git",
        "{user}",
        "{secret}@example.invalid:team/repo.git",
    ),
    "a user name before the host": Reading(
        "git@example.invalid:team/repo.git", "git@example.invalid", "team/repo.git"
    ),
    "an at sign in the path": Reading(
        "example.invalid:dir/a@b", "example.invalid", "dir/a@b"
    ),
    "a slash before the colon": Reading(
        "/srv/{user}:{secret}@host/repo.git", None, None
    ),
    "a dot path before the colon": Reading("./{user}:{secret}@host/repo", None, None),
    "a directory before the colon": Reading(
        "dir/{user}:{secret}@host:o/r.git", None, None
    ),
    "a secret in a login before an ipv6 host": Reading(
        "x@{user}:{secret}@[::1]:team/repo.git",
        "x@{user}:{secret}@::1",
        "team/repo.git",
    ),
    "a colon in the path before an ipv6 host": Reading(
        "git@example.invalid:owner/a@[b]:c", "git@example.invalid:owner/a@b", "c"
    ),
    "an ipv6 host after a user name": Reading(
        "git@[::1]:owner/a@[b]", "git@::1", "owner/a@[b]"
    ),
    "a slash before the colon and an ipv6 host": Reading(
        "/srv/{user}:{secret}@[::1]/repo.git", None, None
    ),
    # git strips the brackets of a host in brackets that starts the address or follows
    # the first `@` with a `[` right behind it, and hands what was inside to ssh as the
    # host, an `@` and a secret included, with whatever stood before that `@` in front
    # of it.
    "a secret inside a host in brackets that follows a user name": Reading(
        "x@[{user}:{secret}@h]:path", "x@{user}:{secret}@h", "path"
    ),
    "a secret inside a host in brackets": Reading(
        "[x@{user}:{secret}@h]:path", "x@{user}:{secret}@h", "path"
    ),
    "a secret inside an ipv6 host in brackets": Reading(
        "[x@{user}:{secret}@::1]:path", "x@{user}:{secret}@::1", "path"
    ),
    "a user name inside a host in brackets": Reading("[x@y]:path", "x@y", "path"),
    "a secret inside brackets that follow empty brackets": Reading(
        "x[]@[{user}:{secret}@h]:path", "x[]@{user}:{secret}@h", "path"
    ),
    "a secret inside brackets that follow a host in brackets": Reading(
        "[a]@[{user}:{secret}@h]:path", "[a]@{user}:{secret}@h", "path"
    ),
    "a path that holds an at sign between brackets": Reading(
        "git@example.invalid:owner/[a@b]", "git@example.invalid", "owner/[a@b]"
    ),
    "an ipv6 host after a user name with a scope": Reading(
        "user@[fe80::1]:repo", "user@fe80::1", "repo"
    ),
    "an at sign in the path after an ipv6 host": Reading("a@[b]:c@d", "a@b", "c@d"),
    "an ipv6 host and no user name": Reading("[::1]:repo", "::1", "repo"),
    "a bracket that is not closed": Reading("/srv/git/re[po.git", None, None),
    "a bracket that is not closed in the path of a host": Reading(
        "git@example.invalid:dir/re[po.git", "git@example.invalid", "dir/re[po.git"
    ),
    "a path of this machine with an at sign between brackets": Reading(
        "/srv/[a@b]/repo.git", None, None
    ),
    "a slash before the colon and an at sign between brackets": Reading(
        "/srv/[a@b]:path", None, None
    ),
    "an at sign between brackets and no colon": Reading("[x@y]", None, None),
    "an at sign after a bracket that is not closed in the path of a host": Reading(
        "git@example.invalid:dir/re[p@o", "git@example.invalid", "dir/re[p@o"
    ),
}


def _ssh_calls(tmp_path: Path, address: str) -> list[list[str]]:
    """The calls that `git ls-remote` of `address` made to the ssh that records them.

    git first asks ssh which variant it is, with `-G`, and those calls are left out:
    what is left is the call that would have reached the host.
    """
    log = tmp_path / "ssh-calls.jsonl"
    stand_in = tmp_path / "ssh-stand-in"
    stand_in.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "sys.exit(255)\n",
        encoding="utf-8",
    )
    stand_in.chmod(0o755)
    environment = hermetic_git_env(os.environ)
    environment.update(
        {
            "GIT_SSH_COMMAND": str(stand_in),
            "GIT_TERMINAL_PROMPT": "0",
            "HOME": str(tmp_path),
        }
    )
    subprocess.run(
        [resolve_executable("git"), "ls-remote", "--", address],
        cwd=tmp_path,
        env=environment,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
    )
    if not log.exists():
        return []
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return [call for call in calls if "-G" not in call]


@pytest.mark.parametrize("name", _READINGS)
def test_git_reads_an_address_with_no_scheme_as_a_host_and_a_path_the_way_the_rule_says(
    tmp_path: Path, name: str
) -> None:
    reading = _READINGS[name]
    user, secret = made_for_the_run()
    fill = {"user": user, "secret": secret}

    calls = _ssh_calls(tmp_path, reading.template.format(**fill))

    if reading.host is None:
        assert calls == [], "git read it as a path on this machine and started no ssh"
        return
    assert reading.path is not None
    assert calls == [
        [
            reading.host.format(**fill),
            f"git-upload-pack '{reading.path.format(**fill)}'",
        ]
    ]
