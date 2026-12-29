"""The credential that the seed stores is the one git looks for when it clones.

The seed writes this machine's credential for origin into the store file of the clone,
as one line of the form `https://<user>:<secret>@<host>`, and the clone then asks git's
`store` helper for the credential of the whole URL. The helper finds a line only for the
host and the port that the URL names, so a line that names the host alone is not found
for `host:8443`, and the clone fails to authenticate although this machine holds the
credential. These cases take the line that a real `make build` puts in the script of the
seed, write it to a store file in a scratch folder, and ask real git for the credential
of the URL that the seed clones, with no helper of this machine in the way: once with
`git credential fill`, which has to answer with the credential, and once against the
store that `git credential approve` writes for the same credential, which has to answer
the same. A credential that is stored for the host alone is the control: git does not
find it for a port.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from build_support import Build
from docker_stub import command_timeout
from gd_kit.executables import resolve_executable
from gitfixtures import hermetic_git_env
from origin_password_cases import Case, made_for_the_run
from profile_select_support import git
from test_origin_password_hosts import HTTPS_ROWS, hostport_of
from test_profile_build_pinned import REF, _clone

# The file the seed script writes in the clone container, which a case writes in its own
# folder.
_SEED_STORE = "/root/.git-credentials"


def _one_row_for_each_host_and_port() -> list[Case]:
    """The first row of the table for each host and port that an https URL of it
    names."""
    user, secret = made_for_the_run()
    rows: dict[str, Case] = {}
    for case in HTTPS_ROWS:
        rows.setdefault(hostport_of(case.url(user, secret)), case)
    return list(rows.values())


_ROWS = _one_row_for_each_host_and_port()
_IDS = [case.name for case in _ROWS]
_ROWS_WITH_A_PORT = [
    case for case in _ROWS if urlsplit(case.url(*made_for_the_run())).port is not None
]


def _seed_script(tmp_path: Path, case: Case) -> tuple[str, str, str]:
    """The seed script of a real pinned build of the origin `case` makes, the URL it
    clones, and the secret that this machine's credential helper gave."""
    user, secret = made_for_the_run()
    build = Build(tmp_path, tool_ref=REF)
    git(build.root, "remote", "set-url", "origin", case.url(user, secret))
    done = build.make("build")
    assert done.returncode == 0, done.stderr[-800:]
    script = _clone(build).stdin
    assert script is not None
    return script, _url_cloned(script), build.secret


def _url_cloned(script: str) -> str:
    for line in script.splitlines():
        words = shlex.split(line)
        if "clone" in words and words[:1] == ["git"]:
            return next(
                word for word in words[words.index("clone") + 1 :] if "://" in word
            )
    raise AssertionError(f"the seed script clones nothing: {script}")


def _line_that_stores_the_credential(script: str) -> str:
    lines = [
        line
        for line in script.splitlines()
        if line.startswith("printf") and _SEED_STORE in line
    ]
    assert len(lines) == 1, (
        f"the seed script writes the credential in {len(lines)} lines"
    )
    return lines[0]


def _user_the_seed_stores(script: str) -> str:
    """The user name of the line, which is the second word after the format of the
    `printf`."""
    return shlex.split(_line_that_stores_the_credential(script))[2]


def _store_the_seed_writes(script: str, store: Path) -> None:
    """Run the line of the seed script that writes the credential, with its file moved
    to `store`.

    The line is an argument of the shell, not its input, so no pipe is written.
    """
    line = _line_that_stores_the_credential(script)
    subprocess.run(
        [
            resolve_executable("sh"),
            "-c",
            line.replace(_SEED_STORE, shlex.quote(str(store))),
        ],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=command_timeout(),
    )


def _credential(
    tmp_path: Path, store: Path, verb: str, question: str
) -> subprocess.CompletedProcess[str]:
    """`git credential <verb>` with the store file `store` as its only helper, asked
    `question`.

    git reads no config of this machine, may not prompt, and has its question as a file,
    so no pipe that the test writes can stall it.
    """
    asked = tmp_path / f"question-{verb}"
    asked.write_text(question, encoding="utf-8")
    environment = hermetic_git_env(os.environ)
    environment.update({"GIT_TERMINAL_PROMPT": "0", "HOME": str(tmp_path)})
    with asked.open(encoding="utf-8") as stdin:
        return subprocess.run(
            [
                resolve_executable("git"),
                "-c",
                "credential.helper=",
                "-c",
                f"credential.helper=store --file={shlex.quote(str(store))}",
                "credential",
                verb,
            ],
            stdin=stdin,
            capture_output=True,
            text=True,
            env=environment,
            check=False,
            timeout=command_timeout(),
        )


@pytest.mark.parametrize("case", _ROWS, ids=_IDS)
def test_git_finds_the_credential_the_seed_stores_for_the_url_it_clones(
    tmp_path: Path, case: Case
) -> None:
    script, url, secret = _seed_script(tmp_path, case)
    store = tmp_path / "seed-store"
    _store_the_seed_writes(script, store)

    done = _credential(tmp_path, store, "fill", f"url={url}\n\n")

    assert done.returncode == 0, done.stderr
    answered = dict(
        line.split("=", 1) for line in done.stdout.splitlines() if "=" in line
    )
    assert (answered.get("username"), answered.get("password")) == (
        _user_the_seed_stores(script),
        secret,
    )


@pytest.mark.parametrize("case", _ROWS, ids=_IDS)
def test_the_seed_store_answers_as_the_store_git_writes_for_the_same_credential(
    tmp_path: Path, case: Case
) -> None:
    """git writes the host of its own line with its `:` and brackets percent-encoded, so
    the two lines are not the same text: they are the same credential if git answers
    alike from either."""
    script, url, secret = _seed_script(tmp_path, case)
    seed_store = tmp_path / "seed-store"
    _store_the_seed_writes(script, seed_store)
    git_store = tmp_path / "git-store"
    user = _user_the_seed_stores(script)
    question = f"url={url}\n\n"

    stored = _credential(
        tmp_path,
        git_store,
        "approve",
        f"url={url}\nusername={user}\npassword={secret}\n\n",
    )
    from_git = _credential(tmp_path, git_store, "fill", question)
    from_seed = _credential(tmp_path, seed_store, "fill", question)

    assert stored.returncode == 0, stored.stderr
    assert from_git.returncode == 0, from_git.stderr
    assert from_seed.returncode == 0, from_seed.stderr
    assert from_seed.stdout == from_git.stdout
    assert f"password={secret}\n" in from_seed.stdout


@pytest.mark.parametrize("case", _ROWS_WITH_A_PORT, ids=lambda case: case.name)
def test_a_credential_stored_for_a_host_alone_is_not_found_for_the_host_and_a_port(
    tmp_path: Path, case: Case
) -> None:
    """The control: git matches the port, so a line without it is the failure these
    cases catch."""
    user, secret = made_for_the_run()
    url = case.url(user, secret)
    store = tmp_path / "host-only-store"
    host_only = hostport_of(url).rpartition(":")[0]
    store.write_text(f"https://{user}:{secret}@{host_only}\n", encoding="utf-8")

    done = _credential(tmp_path, store, "fill", f"url={url}\n\n")

    assert done.returncode != 0
    assert secret not in done.stdout + done.stderr
