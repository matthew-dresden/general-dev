"""The push as a whole: resolve first, write in order, stop at the first failure, then
check.

A push resolves every value on the Mac before it writes anything, so a credential that
is missing changes nothing in the container. It then runs one step at a time and stops
at the first that fails, naming the item and never a value, and it ends by checking each
item it wrote: the mode, the text that is not secret, and that the container's own git
store answers for each account. The verification a person asks for (`verify`) runs the
same checks and adds the probe of the bundles' commands, what the profile no longer
declares and the entries of the environment that need a rebuild. Both name items and
never values.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from command_wait_support import COMMAND_TIMEOUT_VARIABLE
from devcontainer_config import hostcreds
from gd_kit.profile import Entry
from gd_kit.profile.bundles import DEFAULT_BUNDLES
from profile_push_support import (
    PROJECT,
    FakeContainer,
    a_container,
    a_mac,
    module,
    nothing_observed,
    profile_of,
    push_profile,
    verify_profile,
)
from profile_ready_support import NOT_UTF8, MacStubs
from profile_support import TEMPLATES, profile_module


def _writes(container: FakeContainer) -> list[str]:
    """The files the push wrote, in order."""
    return [call.argv[4] for call in container.calls if call.argv[3:4] == ("write",)]


class _FailingOn:
    """A container that fails a command whose argv holds `needle`, with `stderr` as its
    message."""

    def __init__(self, inner: FakeContainer, needle: str, stderr: str) -> None:
        self.inner = inner
        self.needle = needle
        self.stderr = stderr

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if self.needle in argv:
            return subprocess.CompletedProcess(list(argv), 1, "", self.stderr)
        return self.inner(argv, stdin, root=root)


class _Pretending:
    """A container that says every write of `needle` worked and writes nothing."""

    def __init__(self, inner: FakeContainer, needle: str) -> None:
        self.inner = inner
        self.needle = needle

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        if command[3:4] == ("write",) and command[4] == self.needle:
            return subprocess.CompletedProcess(list(command), 0, "", "")
        return self.inner(argv, stdin, root=root)


def test_a_value_that_cannot_be_resolved_changes_nothing_in_the_container(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    mac.keychain.clear()
    container = a_container(tmp_path, values)

    with pytest.raises(push.PushError) as raised:
        push_profile(profile_of(), container, mac)

    assert "secret EXAMPLE_API_TOKEN" in str(raised.value)
    assert _writes(container) == []
    assert not any(value in str(raised.value) for value in values.values())
    assert not container.path(".git-credentials").exists()


def _snapshot(container: FakeContainer) -> dict[str, tuple[int, bytes | None]]:
    """Every file and folder of the container: its mode and, for a file, its content."""
    return {
        str(path.relative_to(container.root)): (
            path.stat().st_mode,
            path.read_bytes() if path.is_file() else None,
        )
        for path in sorted(container.root.rglob("*"))
    }


def test_nothing_in_the_container_changes_until_the_steps_run(tmp_path: Path) -> None:
    """A push observes, plans and prepares by reading, and the first change is the run
    of the steps, which is the fourth of its four steps. `docs/profiles.md` says so."""
    push = module("profile_push")
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    settings_text = push.settings_for(profile, TEMPLATES)
    before = _snapshot(container)

    observed = push.collect(profile, container, settings_text)
    planned = push.plan(profile, observed, settings_text, PROJECT)
    steps = push.prepare(planned, push.Context(mac, container))

    assert container.calls, (
        "the container was read: the observation and the files it rewrites"
    )
    assert steps, "an empty container has something to be pushed"
    assert _snapshot(container) == before, (
        "observing, planning and preparing changed it"
    )
    for step in steps:
        push.run_step(step, container)
    assert _snapshot(container) != before, "running the steps is what changes it"


def test_an_account_the_mac_cannot_answer_for_is_named_and_nothing_is_written(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    del mac.git["work-user"]
    container = a_container(tmp_path, values)

    with pytest.raises(push.PushError, match="git credentials.*work-user"):
        push_profile(profile_of(), container, mac)

    assert _writes(container) == []


def test_a_session_the_mac_cannot_export_is_named_and_nothing_is_written(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    mac.aws.clear()
    container = a_container(tmp_path, values)

    with pytest.raises(push.PushError, match="aws export example-dev"):
        push_profile(profile_of(), container, mac)

    assert _writes(container) == []


# The Mac of the next two cases is the production runner over stand-ins of the commands
# first on PATH (`tests/profile_ready_support.py`), since a deadline and the reading of
# an answer as text are the runner's.


def _a_push_over_stand_ins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stubs: MacStubs
) -> tuple[FakeContainer, float, Exception]:
    """The push of the fixture profile with the production runner as its Mac: the
    container, the deadline the runner is given, and what the push raised."""
    push = module("profile_push")
    _, values = a_mac()
    container = a_container(tmp_path / "container", values)
    seconds = stubs.on_path(monkeypatch)
    with pytest.raises(push.PushError) as raised:
        push.push(
            profile_of(),
            templates_dir=TEMPLATES,
            keychain_project=PROJECT,
            container=container,
            mac=hostcreds.subprocess_runner,
        )
    return container, seconds, raised.value


def test_a_keychain_that_never_answers_stops_the_push_naming_the_secret_and_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stubs = MacStubs(tmp_path)
    stubs.keychain_never_answers(f"devcontainer/{PROJECT}/EXAMPLE_API_TOKEN", None)

    container, seconds, error = _a_push_over_stand_ins(tmp_path, monkeypatch, stubs)

    message = str(error)
    assert message.startswith("secret EXAMPLE_API_TOKEN: ")
    assert f"within {seconds:g} seconds" in message
    assert COMMAND_TIMEOUT_VARIABLE in message, "how to wait longer"
    assert _writes(container) == [], "nothing is written until every value is in hand"


def test_a_keychain_that_answers_in_bytes_that_are_not_text_stops_the_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stubs = MacStubs(tmp_path)
    stubs.keychain_answers_with(
        f"devcontainer/{PROJECT}/EXAMPLE_API_TOKEN", None, NOT_UTF8
    )

    container, _, error = _a_push_over_stand_ins(tmp_path, monkeypatch, stubs)

    message = str(error)
    assert message.startswith("secret EXAMPLE_API_TOKEN: ")
    assert "UTF-8" in message
    for quoted in ("0xff", "invalid start byte", "position"):
        assert quoted not in message.lower(), "nothing of the bytes is repeated"
    assert _writes(container) == [], "nothing is written until every value is in hand"


def test_the_first_failing_step_stops_the_push_naming_its_item(tmp_path: Path) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    inner = a_container(tmp_path, values)
    container = _FailingOn(
        inner, ".config/git/config", "mkdir: cannot create directory"
    )

    with pytest.raises(push.PushError) as raised:
        push.push(
            profile_of(),
            templates_dir=TEMPLATES,
            keychain_project="demo-project",
            container=container,
            mac=mac,
        )

    message = str(raised.value)
    assert (
        "git credential config" in message
        and "mkdir: cannot create directory" in message
    )
    assert _writes(inner)[-1] == ".git-credentials", "nothing after the failed step ran"
    assert not any(value in message for value in values.values())


def test_the_message_of_a_step_that_carries_a_secret_is_not_repeated(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    inner = a_container(tmp_path, values)
    container = _FailingOn(inner, ".git-credentials", f"cat: {values['git-work-user']}")

    with pytest.raises(push.PushError) as raised:
        push.push(
            profile_of(),
            templates_dir=TEMPLATES,
            keychain_project="demo-project",
            container=container,
            mac=mac,
        )

    message = str(raised.value)
    assert "git credentials file" in message
    assert values["git-work-user"] not in message


def test_a_second_push_of_the_same_profile_changes_nothing_it_did_not_have_to(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()

    first = push_profile(profile, container, mac)
    second = push_profile(profile, container, mac)

    assert second.written == first.written
    assert second.removed == () and first.removed == ()
    assert second.rebuild == ()
    assert verify_profile(profile, container).ok


def test_the_report_names_every_item_and_never_a_value(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    report = push_profile(profile_of(), container, mac)

    assert set(report.written) == {
        "secret EXAMPLE_API_TOKEN",
        "secret ZAI_API_KEY",
        "aws export example-dev",
        "git credentials file",
        "git credential config",
        "git identity profile-identity",
        "git identity of work-user",
        "git include stanza",
        "gh sign-in personal-user",
        "gh sign-in work-user",
        "gh hosts file",
        "aws config",
        "claude managed settings",
    }
    assert any(line == "wrote secret ZAI_API_KEY" for line in report.lines())
    text = "\n".join(report.lines())
    assert not any(value in text for value in values.values())


def test_verify_passes_after_a_push_and_names_what_it_checked(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)

    report = verify_profile(profile, container)

    assert report.ok and report.findings == ()
    assert {
        "git credentials file",
        "git credentials of personal-user",
        "git credentials of work-user",
        "gh sign-in work-user",
        "secret ZAI_API_KEY",
        "claude managed settings",
        "git include stanza",
    } <= set(report.passed)
    assert all(line.startswith("PASS ") for line in report.lines())


@pytest.mark.parametrize(
    ("damage", "item", "problem"),
    [
        (
            lambda c: c.path(".git-credentials").chmod(0o644),
            "git credentials file",
            "mode",
        ),
        (
            lambda c: c.path(".hostcreds/ZAI_API_KEY.env").unlink(),
            "secret ZAI_API_KEY",
            "missing",
        ),
        (
            lambda c: c.path(".hostcreds").chmod(0o755),
            "secret ZAI_API_KEY",
            "directory",
        ),
        (
            lambda c: c.write(".config/git/config", "[credential]\n"),
            "git credential config",
            "differs",
        ),
        (lambda c: c.write(".aws/config", ""), "aws config", "empty"),
    ],
)
def test_verify_names_the_item_and_what_is_wrong_with_it(
    tmp_path: Path, damage: Callable[[FakeContainer], object], item: str, problem: str
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)
    damage(container)

    report = verify_profile(profile, container)

    assert not report.ok
    hit = [found for found in report.findings if found.item == item]
    assert len(hit) >= 1 and problem in hit[0].problem
    assert all(line.startswith(("PASS ", "FAIL ")) for line in report.lines())
    assert any(line.startswith("FAIL ") and item in line for line in report.lines())


def test_verify_names_what_the_container_holds_that_the_profile_does_not_declare(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)
    container.write(".hostcreds/LEFTOVER.env", "export LEFTOVER='x'\n")
    container.write(
        ".git-credentials",
        container.read(".git-credentials") + "https://leftover-user:x@github.com\n",
    )

    found = {
        (item.item, item.problem)
        for item in verify_profile(profile, container).findings
    }

    assert (
        "secrets LEFTOVER",
        "is in the container and the profile does not declare it",
    ) in found
    assert (
        "git.accounts leftover-user",
        "is in the container and the profile does not declare it",
    ) in found


def test_verify_says_a_git_store_that_does_not_answer_for_an_account(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)
    container.write(
        ".git-credentials",
        f"https://personal-user:{values['git-personal-user']}@github.com\n",
    )

    found = [
        (item.item, item.problem)
        for item in verify_profile(profile, container).findings
    ]

    assert (
        "git credentials of work-user",
        "is not answered by the container's git store",
    ) in found
    assert not any(
        values["git-personal-user"] in text for pair in found for text in pair
    )


def test_verify_says_a_gh_sign_in_that_is_missing_or_not_active(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)
    done = container(
        [
            "gh",
            "auth",
            "login",
            "--with-token",
            "--insecure-storage",
            "--hostname",
            "github.com",
        ],
        values["gh-work-user"] + "\n",
    )
    assert done.returncode == 0

    found = [
        (item.item, item.problem)
        for item in verify_profile(profile, container).findings
    ]

    assert found == [("gh active account", "is not the profile's default account")]


def test_plan_removes_what_the_container_holds_and_the_profile_does_not_declare() -> (
    None
):
    push = module("profile_push")
    observed = profile_module().State(
        secrets=frozenset({"GONE"}),
        aws_export=frozenset({"gone-profile"}),
        gh_accounts=frozenset({"gone-user"}),
        git_accounts=frozenset(),
        identity={},
        provider=None,
        bundles=frozenset(DEFAULT_BUNDLES),
        tool={},
        files=frozenset(
            {".config/git/identity-gone-user", ".aws/config", ".config/gh/hosts.yml"}
        ),
    )
    bare = profile_of(
        (("github", "gh"), False),
        (("aws",), {"profiles": {}, "export": []}),
        (("tool_ref",), "devcontainer--v2.0.0"),
    )

    planned = push.plan(bare, observed, "{}\n", "demo-project")

    assert sorted(planned.removed_items) == [
        "aws config",
        "aws export gone-profile",
        "gh hosts file",
        "git identity of gone-user",
        "secret GONE",
    ]
    assert planned.rebuild == (Entry("tool", "ref"),)


def test_plan_of_an_empty_container_removes_nothing() -> None:
    planned = module("profile_push").plan(
        profile_of(), nothing_observed(), "{}\n", "demo-project"
    )

    assert planned.removed_items == ()


def test_a_step_that_says_it_worked_and_did_not_is_caught_by_the_checks_after_it(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    container = _Pretending(a_container(tmp_path, values), ".git-credentials")

    with pytest.raises(push.PushError) as raised:
        push.push(
            profile_of(),
            templates_dir=TEMPLATES,
            keychain_project=PROJECT,
            container=container,
            mac=mac,
        )

    message = str(raised.value)
    assert "the container does not match the profile after the push" in message
    assert "git credentials file is missing" in message
    assert not any(value in message for value in values.values())


def test_unreadable_container_stops_the_push_before_the_mac_is_asked_anything() -> None:
    push = module("profile_push")
    mac, _ = a_mac()
    seen: list[tuple[str, ...]] = []

    def broken(
        argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        seen.append(tuple(argv))
        return subprocess.CompletedProcess(
            list(argv), 3, "", "docker: no such container\n"
        )

    with pytest.raises(push.PushError, match="no such container"):
        push.push(
            profile_of(),
            templates_dir=TEMPLATES,
            keychain_project=PROJECT,
            container=broken,
            mac=mac,
        )

    assert len(seen) == 1 and mac.calls == []


def test_a_secret_with_a_source_the_push_cannot_read_stops_the_plan() -> None:
    push = module("profile_push")
    profile = profile_of()
    odd = replace(
        profile,
        secrets=(replace(profile.secrets[0], source="env"), *profile.secrets[1:]),
    )

    with pytest.raises(push.PushError, match="EXAMPLE_API_TOKEN"):
        push.plan(odd, nothing_observed(), "{}\n", PROJECT)


def test_a_profile_that_cannot_be_written_as_text_stops_the_plan() -> None:
    push = module("profile_push")
    profile = profile_of()
    broken = replace(profile, github=replace(profile.github, default="two\nlines"))

    with pytest.raises(push.PushError, match="control character"):
        push.plan(broken, nothing_observed(), "{}\n", PROJECT)


def test_a_path_no_profile_manages_has_no_item_name() -> None:
    with pytest.raises(ValueError, match="not a file a profile manages"):
        module("profile_checks").item_of_path(".bashrc")


def test_verify_says_an_include_stanza_that_is_damaged_or_gone(tmp_path: Path) -> None:
    kit = profile_module()
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)

    container.write(".gitconfig", f"{kit.IDENTITY_BEGIN_MARKER}\n[user]\n", mode=0o644)
    damaged = [
        (item.item, item.problem)
        for item in verify_profile(profile, container).findings
    ]
    assert [item for item, _ in damaged] == ["git include stanza"]
    assert "damaged" in damaged[0][1]

    container.path(".gitconfig").unlink()
    gone = [
        (item.item, item.problem)
        for item in verify_profile(profile, container).findings
    ]
    assert gone == [("git include stanza", "is missing from ~/.gitconfig")]


def test_verify_says_a_gitconfig_it_cannot_read(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)
    container.path(".gitconfig").unlink()
    container.path(".gitconfig").mkdir()

    found = [
        (item.item, item.problem)
        for item in verify_profile(profile, container).findings
    ]

    include = [problem for item, problem in found if item == "git include stanza"]
    assert (
        len(include) == 1 and "reading .gitconfig in the container failed" in include[0]
    )
