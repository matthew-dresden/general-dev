"""Every git account this machine routes a host to reaches the container, and stays there.

`devcontainer_config.gitcreds` is the git half of `make push-creds`. It reads the
username rules this machine's git config holds for a host
(`credential.https://<host>[/<path>].username`), resolves one credential per account
those rules name plus the host's default, and writes all of them into the container:
one line per account in `~/.git-credentials`, and `credential.helper store` with the
same username rules in `~/.config/git/config`. That file, not `~/.gitconfig`, because
the VS Code Dev Containers extension rewrites `credential.helper` with `--replace-all`
in `/etc/gitconfig` and `~/.gitconfig` every time a window attaches, and git reads
`~/.config/git/config` as part of the same global scope.

Every test runs against a fake runner: no git, no docker, no network. A secret never
reaches an argv, stdout or an error message, and these tests check each of those.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from devcontainer_config import gitcreds

_HOST = "github.com"
_SECRETS = {
    "personal-user": "personal-secret-value",
    "work_user": "work-secret-value",
}
_RULES_OUTPUT = (
    "credential.https://github.com.username personal-user\n"
    "credential.https://github.com/work-org.username work_user\n"
    "credential.https://github.com/other-org.username work_user\n"
)


@dataclass
class _FakeGit:
    """Answers `git config --get-regexp`, `git credential fill` and `docker exec` like the tools."""

    rules_output: str = _RULES_OUTPUT
    default_user: str = "personal-user"
    secrets: Mapping[str, str] = field(default_factory=lambda: dict(_SECRETS))
    docker_returncode: int = 0
    docker_stdout: str = ""
    calls: list[tuple[list[str], str | None, Mapping[str, str] | None]] = field(
        default_factory=list
    )

    def __call__(
        self, argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        argv = list(argv)
        self.calls.append((argv, stdin, env))
        if argv[:3] == ["git", "config", "--get-regexp"]:
            code = 0 if self.rules_output else 1
            return subprocess.CompletedProcess(argv, code, self.rules_output, "")
        if argv[:3] == ["git", "credential", "fill"]:
            fields = dict(line.split("=", 1) for line in (stdin or "").splitlines() if "=" in line)
            user = fields.get("username", self.default_user)
            secret = self.secrets.get(user)
            if secret is None:
                return subprocess.CompletedProcess(
                    argv, 128, "", "fatal: no credential for that user\n"
                )
            return subprocess.CompletedProcess(
                argv, 0, f"protocol=https\nhost={_HOST}\nusername={user}\npassword={secret}\n", ""
            )
        if argv[:1] == ["docker"]:
            return subprocess.CompletedProcess(
                argv,
                self.docker_returncode,
                self.docker_stdout,
                "boom\n" if self.docker_returncode else "",
            )
        raise AssertionError(f"unexpected command: {argv}")

    def fills(self) -> list[str]:
        return [
            stdin or ""
            for argv, stdin, _env in self.calls
            if argv[:3] == ["git", "credential", "fill"]
        ]

    def docker_calls(self) -> list[tuple[list[str], str | None]]:
        return [(argv, stdin) for argv, stdin, _env in self.calls if argv[:1] == ["docker"]]


# ---------------------------------------------------------------------------
# Reading this machine's routing
# ---------------------------------------------------------------------------


def test_username_rules_are_read_for_the_host_and_its_paths() -> None:
    fake = _FakeGit()
    rules = gitcreds.username_rules(_HOST, fake)
    assert rules == [
        gitcreds.UsernameRule("https://github.com", "personal-user"),
        gitcreds.UsernameRule("https://github.com/work-org", "work_user"),
        gitcreds.UsernameRule("https://github.com/other-org", "work_user"),
    ]
    (argv, _stdin, _env) = fake.calls[0]
    assert argv == [
        "git",
        "config",
        "--get-regexp",
        r"^credential\.https://github\.com(/.*)?\.username$",
    ]


def test_no_username_rules_is_an_empty_list_not_an_error() -> None:
    assert gitcreds.username_rules(_HOST, _FakeGit(rules_output="")) == []


@pytest.mark.parametrize(
    "line",
    [
        'credential.https://github.com/a"b.username someone',
        "credential.https://github.com/org.username some one",
        "credential.https://github.com/org.username bad\x01user",
    ],
)
def test_a_rule_that_cannot_be_written_safely_into_a_config_file_is_refused(line: str) -> None:
    with pytest.raises(gitcreds.GitCredsError, match="cannot be copied"):
        gitcreds.username_rules(_HOST, _FakeGit(rules_output=line + "\n"))


def test_a_host_that_is_not_a_bare_hostname_is_refused() -> None:
    with pytest.raises(gitcreds.GitCredsError, match="bare hostname"):
        gitcreds.username_rules("github.com/org", _FakeGit())


# ---------------------------------------------------------------------------
# Resolving one credential per account
# ---------------------------------------------------------------------------


def test_one_credential_is_resolved_per_account_default_first() -> None:
    fake = _FakeGit()
    accounts = gitcreds.resolve_accounts(_HOST, gitcreds.username_rules(_HOST, fake), fake)
    assert [account.username for account in accounts] == ["personal-user", "work_user"]
    assert [account.secret for account in accounts] == [
        "personal-secret-value",
        "work-secret-value",
    ]
    assert fake.fills() == [
        "protocol=https\nhost=github.com\n\n",
        "protocol=https\nhost=github.com\nusername=work_user\n\n",
    ]


def test_every_resolution_runs_with_prompting_off() -> None:
    fake = _FakeGit()
    gitcreds.resolve_accounts(_HOST, gitcreds.username_rules(_HOST, fake), fake)
    envs = [env for argv, _stdin, env in fake.calls if argv[:3] == ["git", "credential", "fill"]]
    assert envs and all(env is not None and env["GIT_TERMINAL_PROMPT"] == "0" for env in envs)
    assert all(env is not None and env["GCM_INTERACTIVE"] == "false" for env in envs)


def test_no_secret_is_ever_placed_on_an_argv() -> None:
    fake = _FakeGit()
    gitcreds.seed("container-id", "vscode", _HOST, fake)
    for argv, _stdin, _env in fake.calls:
        for secret in _SECRETS.values():
            assert all(secret not in part for part in argv)


def test_an_account_that_does_not_resolve_fails_naming_the_account_and_not_a_secret() -> None:
    fake = _FakeGit(secrets={"personal-user": "personal-secret-value"})
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_accounts(_HOST, gitcreds.username_rules(_HOST, fake), fake)
    message = str(raised.value)
    assert "work_user" in message
    assert "github.com" in message
    assert "personal-secret-value" not in message


def test_an_answer_for_a_different_account_than_asked_is_refused() -> None:
    fake = _FakeGit()
    original = fake.__call__

    def swap(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        done = original(argv, stdin, env=env)
        if list(argv)[:3] == ["git", "credential", "fill"] and "username=work_user" in (
            stdin or ""
        ):
            return subprocess.CompletedProcess(
                done.args, 0, done.stdout.replace("username=work_user", "username=someone-else"), ""
            )
        return done

    with pytest.raises(gitcreds.GitCredsError, match="work_user"):
        gitcreds.resolve_accounts(_HOST, gitcreds.username_rules(_HOST, fake), swap)


def test_with_no_rules_the_host_default_is_the_one_account() -> None:
    fake = _FakeGit(rules_output="")
    accounts = gitcreds.resolve_accounts(_HOST, [], fake)
    assert [account.username for account in accounts] == ["personal-user"]


def test_an_account_never_shows_its_secret_in_its_repr() -> None:
    account = gitcreds.Account("someone", "the-secret")
    assert "the-secret" not in repr(account)


# ---------------------------------------------------------------------------
# What is written into the container
# ---------------------------------------------------------------------------


def test_the_credentials_file_has_one_line_per_account() -> None:
    text = gitcreds.render_credentials(
        _HOST,
        [gitcreds.Account("personal-user", "a:b@c/d"), gitcreds.Account("work_user", "plain")],
    )
    assert (
        text
        == "https://personal-user:a%3Ab%40c%2Fd@github.com\nhttps://work_user:plain@github.com\n"
    )


def test_the_config_file_sets_the_store_helper_and_copies_every_rule() -> None:
    text = gitcreds.render_config(
        [
            gitcreds.UsernameRule("https://github.com", "personal-user"),
            gitcreds.UsernameRule("https://github.com/work-org", "work_user"),
        ]
    )
    assert text == (
        "[credential]\n"
        "\thelper = store\n"
        '[credential "https://github.com"]\n'
        "\tusername = personal-user\n"
        '[credential "https://github.com/work-org"]\n'
        "\tusername = work_user\n"
    )


def _expected_documents() -> dict[str, str]:
    return {
        ".git-credentials": gitcreds.render_credentials(
            _HOST, [gitcreds.Account(u, s) for u, s in _SECRETS.items()]
        ),
        ".config/git/config": gitcreds.render_config(gitcreds.username_rules(_HOST, _FakeGit())),
    }


def test_seed_writes_each_file_with_its_document_on_stdin() -> None:
    fake = _FakeGit()
    result = gitcreds.seed("container-id", "vscode", _HOST, fake)
    calls = fake.docker_calls()
    assert [argv[-1] for argv, _stdin in calls] == [".git-credentials", ".config/git/config"]
    for argv, stdin in calls:
        assert argv[:8] == ["docker", "exec", "-i", "-u", "vscode", "container-id", "sh", "-c"]
        script = argv[8]
        assert "umask 077" in script and "chmod 600" in script and "mv -f" in script
        assert stdin == _expected_documents()[argv[-1]]
    assert result == gitcreds.SeedResult(usernames=("personal-user", "work_user"), rule_count=3)


def test_the_payload_writes_through_a_real_shell_exactly_as_rendered(tmp_path: Path) -> None:
    """The in-container script, run by a real sh against a temp HOME, writes both files intact."""
    fake = _FakeGit()
    gitcreds.seed("container-id", "vscode", _HOST, fake)
    (tmp_path / ".config" / "git").mkdir(parents=True)
    (tmp_path / ".config" / "git" / "config").write_text("[stale]\n", encoding="utf-8")
    for argv, stdin in fake.docker_calls():
        done = subprocess.run(
            ["sh", "-c", argv[8], *argv[9:]],
            input=stdin,
            text=True,
            env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    for relative, document in _expected_documents().items():
        written = tmp_path / relative
        assert written.read_text(encoding="utf-8") == document
        assert written.stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.rglob("*.tmp"))


def test_a_failing_docker_exec_fails_the_seed_with_its_stderr() -> None:
    with pytest.raises(gitcreds.GitCredsError, match="boom"):
        gitcreds.seed("container-id", "vscode", _HOST, _FakeGit(docker_returncode=1))


# ---------------------------------------------------------------------------
# Verifying, detached, inside the container
# ---------------------------------------------------------------------------


def test_verify_asks_the_store_for_every_seeded_account_with_no_vs_code_socket() -> None:
    calls: list[tuple[list[str], str | None]] = []

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append((list(argv), stdin))
        if any("sed" in part for part in argv):
            return subprocess.CompletedProcess(argv, 0, "personal-user\nwork_user\n", "")
        return subprocess.CompletedProcess(
            argv, 0, "protocol=https\nhost=github.com\nusername=x\npassword=y\n", ""
        )

    assert gitcreds.verify("container-id", "vscode", _HOST, runner) == (
        "personal-user",
        "work_user",
    )
    fills = [(argv, stdin) for argv, stdin in calls if "fill" in argv]
    assert len(fills) == 2
    for argv, _stdin in fills:
        assert argv[:6] == ["docker", "exec", "-i", "-u", "vscode", "container-id"]
        assert (
            "env" in argv and "-u" in argv[argv.index("env") :] and "REMOTE_CONTAINERS_IPC" in argv
        )
        assert "GIT_TERMINAL_PROMPT=0" in argv
    assert [stdin for _argv, stdin in fills] == [
        "protocol=https\nhost=github.com\nusername=personal-user\n\n",
        "protocol=https\nhost=github.com\nusername=work_user\n\n",
    ]


def test_verify_fails_naming_the_account_the_store_cannot_answer() -> None:
    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        if any("sed" in part for part in argv):
            return subprocess.CompletedProcess(argv, 0, "personal-user\nwork_user\n", "")
        if "username=work_user" in (stdin or ""):
            return subprocess.CompletedProcess(argv, 128, "", "fatal: could not read Password\n")
        return subprocess.CompletedProcess(argv, 0, "username=personal-user\npassword=y\n", "")

    with pytest.raises(gitcreds.GitCredsError, match="work_user"):
        gitcreds.verify("container-id", "vscode", _HOST, runner)


def test_verify_fails_when_nothing_was_seeded() -> None:
    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "", "")

    with pytest.raises(gitcreds.GitCredsError, match="no account"):
        gitcreds.verify("container-id", "vscode", _HOST, runner)


# ---------------------------------------------------------------------------
# The CLI entry points container.sh calls
# ---------------------------------------------------------------------------


def _main(args: list[str]) -> int:
    from devcontainer_config import cli

    with pytest.raises(SystemExit) as exited:
        cli.main(args)
    code = exited.value.code
    return code if isinstance(code, int) else 1


def test_the_seed_command_prints_the_accounts_and_never_a_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from devcontainer_config import hostcreds

    monkeypatch.setattr(hostcreds, "subprocess_runner", _FakeGit())
    args = ["git-creds-seed", "--container", "cid", "--user", "vscode", "--host", _HOST]
    assert _main(args) == 0
    out, err = capsys.readouterr()
    assert out == (
        "seeded 2 account(s) for github.com: personal-user, work_user; 3 username rule(s)\n"
    )
    for secret in _SECRETS.values():
        assert secret not in out + err


def test_the_seed_command_exits_1_naming_an_account_that_does_not_resolve(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from devcontainer_config import hostcreds

    fake = _FakeGit(secrets={"personal-user": "personal-secret-value"})
    monkeypatch.setattr(hostcreds, "subprocess_runner", fake)
    args = ["git-creds-seed", "--container", "cid", "--user", "vscode", "--host", _HOST]
    assert _main(args) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith("ERROR: ") and "work_user" in err
    assert not fake.docker_calls(), "nothing may be written when an account is missing"


def test_the_verify_command_reports_every_account(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from devcontainer_config import hostcreds

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        if any("sed" in part for part in argv):
            return subprocess.CompletedProcess(argv, 0, "personal-user\nwork_user\n", "")
        return subprocess.CompletedProcess(argv, 0, "username=x\npassword=y\n", "")

    monkeypatch.setattr(hostcreds, "subprocess_runner", runner)
    args = ["git-creds-verify", "--container", "cid", "--user", "vscode", "--host", _HOST]
    assert _main(args) == 0
    assert capsys.readouterr().out == (
        "the git store answers for personal-user, work_user on github.com "
        "with no VS Code attached\n"
    )


# ---------------------------------------------------------------------------
# Exact messages and argv: what the operator reads, and what reaches docker
# ---------------------------------------------------------------------------

_REMEDY = (
    "on this machine (for example run git ls-remote on one of its private repositories, "
    "or gh auth login), then retry."
)


def _answering(stdout: str, code: int = 0, stderr: str = "") -> gitcreds.hostcreds.Runner:
    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    return runner


def test_the_not_a_bare_host_message_is_exact() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_accounts("a/b", [], _FakeGit())
    assert str(raised.value) == "'a/b' is not a bare hostname (no scheme, path, port or user)"


def test_a_failed_rules_read_is_an_error_not_an_empty_list() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.username_rules(_HOST, _answering("", code=3, stderr="bad config file\n"))
    assert str(raised.value) == "reading the username rules for github.com failed: bad config file"


def test_the_refused_rule_message_is_exact() -> None:
    line = "credential.https://github.com/a b.username someone\n"
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.username_rules(_HOST, _FakeGit(rules_output=line))
    assert str(raised.value) == (
        "the git config rule 'credential.https://github.com/a' cannot be copied into the "
        "container's git config safely; only a URL path of letters, digits and ._~- and a "
        "username of letters, digits and ._- are copied. Correct the rule on this machine, "
        "then retry."
    )


def test_the_missing_default_account_message_is_exact() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_accounts(_HOST, [], _answering("", code=128, stderr="fatal: nothing\n"))
    assert str(raised.value) == (
        "no credential for the default account on github.com: fatal: nothing. "
        f"Sign the default account in to github.com {_REMEDY}"
    )


def test_an_answer_without_a_password_is_refused_with_an_exact_message() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_accounts(_HOST, [], _answering("username=someone\n"))
    assert str(raised.value) == (
        "the credential helper gave no complete credential for the default account on "
        f"github.com. Sign the default account in to github.com {_REMEDY}"
    )


def test_an_answer_for_another_account_has_an_exact_message() -> None:
    rules = [gitcreds.UsernameRule("https://github.com/org", "wanted")]
    runner = _answering("username=wanted-not\npassword=x\n")
    calls = iter([_answering("username=default\npassword=x\n"), runner])

    def sequence(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return next(calls)(argv, stdin, env=env)

    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.resolve_accounts(_HOST, rules, sequence)
    assert str(raised.value) == (
        "asked for wanted on github.com, the credential helper answered for another account. "
        f"Sign wanted in to github.com {_REMEDY}"
    )


def test_a_secret_containing_equals_signs_is_kept_whole() -> None:
    accounts = gitcreds.resolve_accounts(_HOST, [], _answering("username=u\npassword=a=b==\n"))
    assert accounts == [gitcreds.Account("u", "a=b==")]


def test_seed_hands_docker_exactly_the_writer_and_the_file() -> None:
    fake = _FakeGit()
    gitcreds.seed("cid", "vscode", _HOST, fake)
    assert [argv for argv, _stdin in fake.docker_calls()] == [
        [
            "docker",
            "exec",
            "-i",
            "-u",
            "vscode",
            "cid",
            "sh",
            "-c",
            gitcreds._WRITE_SCRIPT,
            "write",
            ".git-credentials",
        ],
        [
            "docker",
            "exec",
            "-i",
            "-u",
            "vscode",
            "cid",
            "sh",
            "-c",
            gitcreds._WRITE_SCRIPT,
            "write",
            ".config/git/config",
        ],
    ]


def test_the_failed_write_message_is_exact() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.seed("cid", "vscode", _HOST, _FakeGit(docker_returncode=1))
    assert str(raised.value) == "writing ~/.git-credentials into container cid failed: boom"


def test_verify_hands_docker_exactly_the_listing_and_one_detached_fill_per_account() -> None:
    calls: list[list[str]] = []

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if len(calls) == 1:
            return subprocess.CompletedProcess(argv, 0, "only-user\n", "")
        return subprocess.CompletedProcess(argv, 0, "username=only-user\npassword=x\n", "")

    gitcreds.verify("cid", "vscode", _HOST, runner)
    assert calls == [
        ["docker", "exec", "-i", "-u", "vscode", "cid", "sh", "-c", gitcreds._USERNAMES_SCRIPT],
        [
            "docker",
            "exec",
            "-i",
            "-u",
            "vscode",
            "cid",
            "env",
            "-u",
            "REMOTE_CONTAINERS_IPC",
            "GIT_TERMINAL_PROMPT=0",
            "git",
            "credential",
            "fill",
        ],
    ]


def test_verify_refuses_an_answer_that_exits_0_without_a_password() -> None:
    answers = iter(["only-user\n", "username=only-user\n"])

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, next(answers), "")

    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.verify("cid", "vscode", _HOST, runner)
    assert str(raised.value) == (
        "the container's git store does not answer for only-user on github.com without "
        "VS Code attached. Push again: make push-creds"
    )


def test_the_nothing_stored_message_is_exact() -> None:
    with pytest.raises(gitcreds.GitCredsError) as raised:
        gitcreds.verify("cid", "vscode", _HOST, _answering(""))
    assert str(raised.value) == "no account is stored in ~/.git-credentials in container cid"


def test_the_listing_script_prints_only_usernames_from_a_real_credentials_file(
    tmp_path: Path,
) -> None:
    (tmp_path / ".git-credentials").write_text(
        "https://one:secret-a@github.com\nhttps://two-2:b%3Dc@github.com\n", encoding="utf-8"
    )
    done = subprocess.run(
        ["sh", "-c", gitcreds._USERNAMES_SCRIPT],
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0
    assert done.stdout == "one\ntwo-2\n"


def test_the_writer_script_fails_when_the_file_cannot_be_written(tmp_path: Path) -> None:
    (tmp_path / ".config").write_text("a file where a folder must go", encoding="utf-8")
    done = subprocess.run(
        ["sh", "-c", gitcreds._WRITE_SCRIPT, "write", ".config/git/config"],
        input="[credential]\n",
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0


def test_verify_accepts_a_password_on_the_first_line_of_the_answer() -> None:
    answers = iter(["only-user\n", "password=x\nusername=only-user\n"])

    def runner(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, next(answers), "")

    assert gitcreds.verify("cid", "vscode", _HOST, runner) == ("only-user",)
