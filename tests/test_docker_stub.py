"""The recording stand-ins in `tests/docker_stub.py` do what the suites that run them
rely on.

A suite asserts on what a stand-in recorded and on what it answered, so a stand-in that
recorded wrongly or answered the wrong rule would make every one of those assertions
meaningless. These cases run the stand-ins as a process does: through PATH, with the
arguments and the standard input a make target would give them.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from docker_stub import STUB_CONTEXT, STUBBED_COMMANDS, StubKit, run


def _call(
    kit: StubKit, *argv: str, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """`argv` run through the kit's PATH, with `stdin` on its standard input when
    given."""
    return run(argv, kit.environment(), cwd=kit.bin_dir, stdin=stdin)


def test_every_call_is_recorded_in_order_with_its_argv(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)

    _call(kit, "docker", "ps", "-aq", "--filter", "label=a=b")
    _call(kit, "docker", "inspect", "abc", "--format", "{{.Name}}")

    assert kit.docker.lines() == [
        "ps -aq --filter label=a=b",
        "inspect abc --format {{.Name}}",
    ]
    assert kit.docker.calls()[0].argv == ("ps", "-aq", "--filter", "label=a=b")


def test_each_command_has_its_own_record(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)

    _call(kit, "docker", "info")
    _call(kit, "devcontainer", "up")
    _call(kit, "code", "--folder-uri", "x")

    assert kit.docker.lines() == ["info"]
    assert kit.devcontainer.lines() == ["up"]
    assert kit.code.lines() == ["--folder-uri x"]
    assert set(STUBBED_COMMANDS) == {"docker", "devcontainer", "code"}


def test_a_rule_answers_with_its_output_and_status(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="abc\n", stderr="warned\n", returncode=3)

    done = _call(kit, "docker", "--context", "c", "ps", "-aq")

    assert (done.stdout, done.stderr, done.returncode) == ("abc\n", "warned\n", 3)


def test_a_call_no_rule_matches_exits_zero_and_prints_nothing(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="abc\n")

    done = _call(kit, "docker", "volume", "ls")

    assert (done.stdout, done.stderr, done.returncode) == ("", "", 0)


def test_the_rule_written_last_wins(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="first\n")
    kit.docker.answer("ps", stdout="second\n")

    assert _call(kit, "docker", "ps").stdout == "second\n"


def test_the_tokens_of_a_rule_must_appear_in_its_order(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("inspect", "abc", "{{.Name}}", stdout="named\n")

    in_order = _call(kit, "docker", "inspect", "abc", "--format", "{{.Name}}")
    reversed_ = _call(kit, "docker", "inspect", "{{.Name}}", "abc")

    assert in_order.stdout == "named\n"
    assert reversed_.stdout == ""


def test_the_kit_answers_the_active_context(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)

    assert _call(kit, "docker", "context", "show").stdout == f"{STUB_CONTEXT}\n"


def test_what_an_interactive_call_reads_is_captured_and_nothing_else_is(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)

    _call(kit, "docker", "exec", "-i", "box", "sh", "-c", "cat > f", stdin="payload\n")
    _call(kit, "docker", "exec", "box", "true")

    first, second = kit.docker.calls()
    assert first.stdin == "payload\n"
    assert second.stdin is None


def test_the_timeline_orders_the_calls_of_all_three_commands(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)

    _call(kit, "docker", "volume", "create", "one")
    _call(kit, "devcontainer", "up")
    _call(kit, "docker", "ps")
    _call(kit, "code", "--version")

    assert [(command, call.line) for command, call in kit.timeline()] == [
        ("docker", "volume create one"),
        ("devcontainer", "up"),
        ("docker", "ps"),
        ("code", "--version"),
    ]


def test_the_timeline_is_empty_before_any_call(tmp_path: Path) -> None:
    assert StubKit(tmp_path).timeline() == []


def test_a_file_named_after_a_registered_flag_is_kept_as_it_was_at_the_call(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    kit.devcontainer.keep_file_after("--override-config")
    named = tmp_path / "override.json"
    named.write_text('{"first": true}', encoding="utf-8")

    _call(
        kit, "devcontainer", "up", "--override-config", str(named), "--id-label", "a=b"
    )
    named.write_text('{"second": true}', encoding="utf-8")
    _call(kit, "devcontainer", "up", "--override-config", str(named))
    named.unlink()
    _call(kit, "devcontainer", "up", "--override-config", str(named))
    _call(kit, "devcontainer", "up", "--other", str(tmp_path / "override.json"))

    first, second, deleted, other = kit.devcontainer.calls()
    assert first.files == {"--override-config": '{"first": true}'}
    assert second.files == {"--override-config": '{"second": true}'}, (
        "each call keeps its own"
    )
    assert deleted.files == {}, "a flag that names no file keeps nothing"
    assert other.files == {}, "only a registered flag is followed"


def test_a_flag_is_kept_for_the_command_it_was_registered_on_only(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    kit.devcontainer.keep_file_after("--override-config")
    named = tmp_path / "override.json"
    named.write_text("{}", encoding="utf-8")

    _call(kit, "docker", "run", "--override-config", str(named))

    assert kit.docker.calls()[0].files == {}


def test_a_rule_with_until_answers_only_before_the_call_it_names(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="gone-soon\n")
    kit.docker.answer("ps", stdout="present\n", until=("rm", "-f"))

    before = _call(kit, "docker", "ps", "-aq")
    _call(kit, "docker", "--context", "c", "rm", "-f", "box")
    after = _call(kit, "docker", "ps", "-aq")

    assert before.stdout == "present\n"
    assert after.stdout == "gone-soon\n", (
        "the older rule answers once the moment has passed"
    )


def test_until_is_read_from_the_calls_before_the_one_being_answered(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("rm", stdout="still there\n", until=("rm",))

    first = _call(kit, "docker", "rm", "box")
    second = _call(kit, "docker", "rm", "box")

    assert first.stdout == "still there\n", (
        "the call that holds the tokens is itself answered"
    )
    assert second.stdout == ""


def test_until_tokens_must_appear_in_their_order_to_end_a_rule(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="present\n", until=("volume", "rm", "one"))

    _call(kit, "docker", "volume", "rm", "two")
    _call(kit, "docker", "rm", "volume", "one")
    still = _call(kit, "docker", "ps")
    _call(kit, "docker", "volume", "rm", "one")
    ended = _call(kit, "docker", "ps")

    assert still.stdout == "present\n"
    assert ended.stdout == ""


def test_until_looks_at_the_calls_of_its_own_command_only(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="present\n", until=("up",))

    _call(kit, "devcontainer", "up")

    assert _call(kit, "docker", "ps").stdout == "present\n"


def test_a_rule_with_after_answers_only_once_a_call_of_the_named_command_exited_zero(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="present\n", after=("devcontainer", "up"))

    before = _call(kit, "docker", "ps", "-aq")
    _call(kit, "devcontainer", "up", "--workspace-folder", "x")
    after = _call(kit, "docker", "ps", "-aq")

    assert before.stdout == "", "no `up` has succeeded yet, so the rule does not apply"
    assert after.stdout == "present\n"


def test_after_does_not_count_a_call_that_failed(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.devcontainer.answer("up", returncode=1, until=("up",))
    kit.docker.answer("ps", stdout="present\n", after=("devcontainer", "up"))

    failed = _call(kit, "devcontainer", "up")
    still_none = _call(kit, "docker", "ps")
    succeeded = _call(kit, "devcontainer", "up")
    now_there = _call(kit, "docker", "ps")

    assert (failed.returncode, succeeded.returncode) == (1, 0)
    assert still_none.stdout == "", "an `up` that exited 1 made no container"
    assert now_there.stdout == "present\n"


def test_after_tokens_must_appear_in_their_order(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", stdout="present\n", after=("docker", "volume", "create"))

    _call(kit, "docker", "create", "volume", "one")
    wrong_order = _call(kit, "docker", "ps")
    _call(kit, "docker", "volume", "create", "one")
    right_order = _call(kit, "docker", "ps")

    assert wrong_order.stdout == ""
    assert right_order.stdout == "present\n", "a rule may name its own command too"


def test_after_must_name_a_command_the_kit_stands_in_for(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)

    with pytest.raises(ValueError, match="not one of"):
        kit.docker.answer("ps", after=("kubectl", "apply"))


def test_the_environment_puts_the_stand_ins_first_and_carries_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROFILE", "from-the-session")
    kit = StubKit(tmp_path)

    env = kit.environment(GD_PROFILES_DIR="/somewhere")

    assert env["PATH"].split(os.pathsep)[0] == str(kit.bin_dir)
    assert set(env) == {"PATH", "HOME", "GD_PROFILES_DIR"}


def test_run_closes_standard_input_so_a_prompt_cannot_wait(tmp_path: Path) -> None:
    kit = StubKit(tmp_path)

    done = run(
        ["sh", "-c", "read answer || echo closed"], kit.environment(), cwd=tmp_path
    )

    assert done.stdout == "closed\n"
