"""`tool-resolve`, the command a build runs to learn where a pinned tool ref is
exported.

`devcontainer_config.tool_ref` holds the decisions (`tests/test_tool_ref.py`). These
cases run the command as make does, with the URL of origin on standard input, and read
what it printed: four `KEY=VALUE` lines on standard output and nothing else when it
succeeds, and an `ERROR:` message on standard error, exit status 1 and nothing on
standard output when it does not. Origin is a real bare repository, so what the command
prints is what git answered.
"""

from __future__ import annotations

import importlib
import logging
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from gitfixtures import generated_root
from markdown_blocks import collapse
from origin_password_cases import FIX, PASSWORD_REFUSAL, UNUSABLE_REFUSAL
from profile_select_support import child_environment
from tool_ref_support import (
    CONFIG,
    FLOOR,
    RELEASE,
    Origin,
    command_timeout,
    run_cli,
    run_module,
    seeded_origin,
    unused_port,
)

KEYS = ("TOOL_REF", "TOOL_KIND", "TOOL_COMMIT", "TOOL_CONFIG_ROOT")

# What the command says of standard input that is not text, which has no row in the
# table of `tests/origin_password_cases.py`: both languages are handed a string there.
NOT_UTF8_REFUSAL = (
    "ERROR: the URL of origin is not usable: it is not UTF-8 text\n"
    f"Write it as ASCII, with percent-encoding for any other byte:  {FIX}"
)


@pytest.fixture
def origin(tmp_path: Path) -> Origin:
    return seeded_origin(tmp_path)


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return generated_root(tmp_path)


def a_release(origin: Origin, tag: str = RELEASE) -> str:
    commit = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "later"}\n'})
    origin.tag(tag)
    return commit


def lines_of(text: str) -> dict[str, str]:
    """The `KEY=VALUE` lines of `text`, in order; a line that is not one fails the
    case."""
    pairs = [line.partition("=") for line in text.splitlines()]
    assert all(separator for _, separator, _ in pairs), text
    return {key: value for key, _, value in pairs}


def test_a_tag_prints_the_four_lines_and_exits_zero(
    origin: Origin,
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit = a_release(origin)

    run = run_cli(
        capsys,
        monkeypatch,
        ["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)],
        origin.url + "\n",
    )

    assert run.code == 0
    assert run.stderr == ""
    assert list(lines_of(run.stdout)) == list(KEYS)
    assert lines_of(run.stdout) == {
        "TOOL_REF": RELEASE,
        "TOOL_KIND": "tag",
        "TOOL_COMMIT": commit,
        "TOOL_CONFIG_ROOT": str(cache / "export" / commit),
    }
    assert (cache / "export" / commit / CONFIG / "devcontainer.json").is_file()


def test_the_same_run_works_as_a_child_process_the_way_make_runs_it(
    origin: Origin, cache: Path
) -> None:
    commit = a_release(origin)

    done = run_module(
        ["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)], origin.url + "\n"
    )

    assert done.returncode == 0, done.stderr
    assert lines_of(done.stdout)["TOOL_COMMIT"] == commit
    assert done.stderr == ""


def test_dev_widens_the_ref_kinds_to_a_branch(
    origin: Origin,
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tip = origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "branch"}\n'})
    origin.branch("feature/x")
    arguments = ["tool-resolve", "--ref", "feature/x", "--cache-dir", str(cache)]

    without = run_cli(capsys, monkeypatch, arguments, origin.url)
    with_dev = run_cli(capsys, monkeypatch, [*arguments, "--dev"], origin.url)

    assert (without.code, without.stdout) == (1, "")
    assert "DEV=1" in without.stderr
    assert with_dev.code == 0
    assert lines_of(with_dev.stdout)["TOOL_KIND"] == "branch"
    assert lines_of(with_dev.stdout)["TOOL_COMMIT"] == tip


def test_dev_is_a_flag_that_takes_no_value_and_a_commit_resolves_with_it(
    origin: Origin,
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit = origin.rev("HEAD")

    run = run_cli(
        capsys,
        monkeypatch,
        ["tool-resolve", "--dev", "--ref", commit, "--cache-dir", str(cache)],
        origin.url,
    )

    assert run.code == 0
    assert lines_of(run.stdout)["TOOL_KIND"] == "commit"


def failing_cases(origin: Origin) -> list[tuple[str, str, str]]:
    """(name, ref, a fragment of the message) for each way a resolve fails, made on
    `origin`."""
    a_release(origin)
    origin.commit({f"{CONFIG}/devcontainer.json": b'{"name": "tip"}\n'})
    origin.branch("feature/x")
    old = origin.commit_orphan({f"{CONFIG}/devcontainer.json": b"{}\n"})
    origin.tag("devcontainer--v0.9.0", at=old)
    return [
        ("a ref that is not on origin", "devcontainer--v9.9.9", "is not on origin"),
        (
            "a branch without dev",
            "feature/x",
            "is a branch on origin, and a branch moves",
        ),
        (
            "a commit without dev",
            origin.rev("HEAD"),
            "is a commit, and only a release tag",
        ),
        (
            "a ref older than the floor",
            "devcontainer--v0.9.0",
            f"is older than {FLOOR}",
        ),
    ]


def test_each_failure_exits_one_with_an_error_on_stderr_and_nothing_on_stdout(
    origin: Origin,
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name, ref, fragment in failing_cases(origin):
        run = run_cli(
            capsys,
            monkeypatch,
            ["tool-resolve", "--ref", ref, "--cache-dir", str(cache)],
            origin.url,
        )

        assert run.code == 1, name
        assert run.stdout == "", name
        assert run.stderr.startswith("ERROR: "), name
        assert fragment in run.stderr, name
        assert "Traceback" not in run.stderr, name


def test_an_origin_without_the_floor_tag_exits_one_naming_it(
    tmp_path: Path,
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin = seeded_origin(tmp_path, floor=False)
    a_release(origin)

    run = run_cli(
        capsys,
        monkeypatch,
        ["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)],
        origin.url,
    )

    assert (run.code, run.stdout) == (1, "")
    assert run.stderr.startswith(f"ERROR: origin has no tag {FLOOR}")


def test_a_cache_entry_that_was_changed_exits_one_naming_the_folder_to_delete(
    origin: Origin,
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit = a_release(origin)
    arguments = ["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)]
    assert run_cli(capsys, monkeypatch, arguments, origin.url).code == 0
    (cache / "export" / commit / CONFIG / "devcontainer.json").write_text(
        "changed", encoding="utf-8"
    )

    run = run_cli(capsys, monkeypatch, arguments, origin.url)

    assert (run.code, run.stdout) == (1, "")
    assert run.stderr.startswith(f"ERROR: the cached export for {commit} was changed (")
    assert f"Delete {cache / 'export' / commit} and build again." in run.stderr


@pytest.mark.parametrize("empty", ["ref", "cache folder"])
def test_an_empty_ref_or_cache_folder_exits_one(
    origin: Origin,
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    empty: str,
) -> None:
    ref = "" if empty == "ref" else RELEASE
    folder = "" if empty == "cache folder" else str(cache)

    run = run_cli(
        capsys,
        monkeypatch,
        ["tool-resolve", "--ref", ref, "--cache-dir", folder],
        origin.url,
    )

    assert (run.code, run.stdout) == (1, "")
    assert run.stderr.startswith("ERROR: ")


def test_an_empty_standard_input_exits_one_saying_origin_is_needed(
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = run_cli(
        capsys,
        monkeypatch,
        ["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)],
        "",
    )

    assert (run.code, run.stdout) == (1, "")
    assert run.stderr == (
        "ERROR: the URL of origin is empty\n"
        "This checkout needs an origin remote:  git remote add origin <url>\n"
    )


@pytest.mark.parametrize(
    "stdin",
    [
        "https://github.com/owner/repo.git \n",
        " https://github.com/owner/repo.git\n",
        "https://github.com/owner/repo.git\n\n",
        "https://github.com/owner/repo.git\r\n",
        "https://github.com/owner/repo.git\nhost=evil.example.invalid\n",
    ],
    ids=[
        "a trailing space",
        "a leading space",
        "two line ends",
        "a carriage return",
        "a second line",
    ],
)
def test_only_the_line_end_that_ends_the_line_is_dropped_other_white_space_is_refused(
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    stdin: str,
) -> None:
    run = run_cli(
        capsys,
        monkeypatch,
        ["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)],
        stdin,
    )

    assert (run.code, run.stdout) == (1, "")
    assert run.stderr == UNUSABLE_REFUSAL + "\n"
    assert list(cache.iterdir()) == [], "the cache was not touched"


def test_a_byte_that_is_not_utf_8_on_stdin_exits_one_with_a_message_and_no_traceback(
    cache: Path, tmp_path: Path
) -> None:
    given = tmp_path / "origin-url"
    given.write_bytes(b"https://github.com/owner/repo\xff.git\n")

    with given.open("rb") as stdin:
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "devcontainer_config.cli",
                "tool-resolve",
                "--ref",
                RELEASE,
                "--cache-dir",
                str(cache),
            ],
            stdin=stdin,
            capture_output=True,
            text=True,
            env={**child_environment({}), "PYTHONIOENCODING": "utf-8:strict"},
            check=False,
            timeout=command_timeout(),
        )

    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr == NOT_UTF8_REFUSAL + "\n"
    assert list(cache.iterdir()) == [], "the cache was not touched"


def test_a_standard_input_that_cannot_be_decoded_is_refused_in_process_as_well(
    cache: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Undecodable:
        def read(self) -> str:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(sys, "stdin", Undecodable())
    cli = importlib.import_module("devcontainer_config.cli")

    with pytest.raises(SystemExit) as raised:
        cli.main(["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)])

    captured = capsys.readouterr()
    assert (raised.value.code, captured.out) == (1, "")
    assert captured.err == NOT_UTF8_REFUSAL + "\n"


@pytest.mark.parametrize("missing", ["--ref", "--cache-dir"])
def test_a_missing_argument_is_a_usage_error(
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    given = {"--ref": RELEASE, "--cache-dir": str(cache)}
    arguments = ["tool-resolve"]
    for flag, value in given.items():
        if flag != missing:
            arguments += [flag, value]

    run = run_cli(capsys, monkeypatch, arguments, "")

    assert (run.code, run.stdout) == (2, "")
    assert missing in run.stderr


def test_an_origin_that_holds_a_password_exits_one_and_the_user_info_is_in_no_output(
    cache: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user, secret = f"user{uuid.uuid4().hex}", f"s3cr3t{uuid.uuid4().hex}"
    url = f"https://{user}:{secret}@127.0.0.1:{unused_port()}/repo.git"
    arguments = ["tool-resolve", "--ref", RELEASE, "--cache-dir", str(cache)]

    with caplog.at_level(logging.DEBUG):
        in_process = run_cli(capsys, monkeypatch, arguments, url + "\n")
    child = run_module(arguments, url + "\n")

    for code, out, err in (
        (in_process.code, in_process.stdout, in_process.stderr),
        (child.returncode, child.stdout, child.stderr),
    ):
        assert code == 1
        assert out == ""
        assert err == PASSWORD_REFUSAL + "\n"
        assert user not in err and secret not in err
    assert user not in caplog.text and secret not in caplog.text
    assert list(cache.iterdir()) == [], "the cache was not touched"


def test_the_help_says_where_the_origin_url_is_read_from() -> None:
    done = run_module(["tool-resolve", "--help"], "")

    help_text = collapse(done.stdout)
    assert done.returncode == 0
    assert "standard input" in help_text
    for flag in ("--ref", "--cache-dir", "--dev"):
        assert flag in help_text
