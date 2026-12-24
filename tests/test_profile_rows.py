"""`profile-list`: every profile with the state of its container, from one merge.

`make status`, `make list-containers` and `profile-list` show rows built from the same
two facts: the profiles the profiles repository holds, and the containers an engine
reports for this project's label. A profile with no container is `absent`, a container
whose profile file is gone is an `unknown profile`, and an engine that cannot answer is
a row of its own and a failure, so one engine being down never hides what the others
reported.

The rows are driven through `cli.main` with a fake docker runner, the seam
`tests/test_containers_listing.py` uses, so no case reaches docker.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from devcontainer_config import containers
from gitfixtures import run_cli
from profile_select_support import (
    PINNED_PROJECT_NAME,
    PROFILES_VARIABLE,
    profiles_repo,
    valid_documents,
)
from test_containers_listing import (
    _LOCAL_CONTEXT,
    _err,
    _FakeRunner,
    _make_instance,
    _ok,
    _repo_root,
)

COMMIT = "b" * 40


# ---------------------------------------------------------------------------
# the rows
# ---------------------------------------------------------------------------


def _ps(name: str, state: str, profile: str, ref: str) -> str:
    """One `docker ps --format` line of the shape the listing asks for: six
    tab-separated fields."""
    return "\t".join([name, state, "image", "2 hours ago", profile, ref])


def _list_rows(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    root: Path,
    profiles: Path,
    runner: _FakeRunner,
    *args: str,
) -> tuple[int, str, str]:
    """`cli profile-list` over the checkout `root`, with the profiles repository
    `profiles`."""
    monkeypatch.setenv(PROFILES_VARIABLE, str(profiles))
    monkeypatch.setattr(containers, "subprocess_runner", runner)
    code = run_cli(
        monkeypatch, root, ["profile-list", "--local-context", _LOCAL_CONTEXT, *args]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _json_rows(out: str) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [
        json.loads(line) for line in out.splitlines() if line.strip()
    ]
    return rows


def test_rows_merge_every_profile_with_its_container_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _repo_root(tmp_path)
    profiles = profiles_repo(tmp_path, valid_documents("alpha", "beta"))
    runner = _FakeRunner()
    runner.queue(
        _ok(
            "\n".join(
                [
                    _ps(
                        "general-dev-alpha", "running", "alpha", "profiles/alpha/v1.0.0"
                    ),
                    _ps("general-dev-gone", "exited", "gone", COMMIT),
                ]
            )
        )
    )

    code, out, _ = _list_rows(monkeypatch, capsys, checkout, profiles, runner, "--json")

    assert code == 0
    assert _json_rows(out) == [
        {
            "profile": "alpha",
            "state": "running",
            "engine": "local",
            "container": "general-dev-alpha",
            "ref": "profiles/alpha/v1.0.0",
        },
        {
            "profile": "beta",
            "state": "absent",
            "engine": None,
            "container": None,
            "ref": None,
        },
        {
            "profile": "gone",
            "state": "unknown profile",
            "engine": "local",
            "container": "general-dev-gone",
            "ref": COMMIT,
        },
    ]
    assert f"label=devcontainer.project={PINNED_PROJECT_NAME}" in " ".join(
        runner.calls[0]
    )


def test_a_container_with_no_profile_label_is_an_unknown_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _repo_root(tmp_path)
    profiles = profiles_repo(tmp_path, valid_documents("alpha"))
    runner = _FakeRunner()
    runner.queue(_ok(_ps("general-dev-old", "running", "", "")))

    code, out, _ = _list_rows(monkeypatch, capsys, checkout, profiles, runner, "--json")

    assert code == 0
    assert _json_rows(out)[1] == {
        "profile": None,
        "state": "unknown profile",
        "engine": "local",
        "container": "general-dev-old",
        "ref": None,
    }


def test_one_profile_with_a_container_on_two_engines_has_a_row_on_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _repo_root(tmp_path)
    _make_instance(checkout, "far")
    profiles = profiles_repo(tmp_path, valid_documents("alpha"))
    runner = _FakeRunner()
    runner.queue(_ok(_ps("general-dev-alpha", "running", "alpha", "ref-local")))
    runner.queue(_ok(_ps("general-dev-alpha", "exited", "alpha", "ref-far")))

    code, out, _ = _list_rows(monkeypatch, capsys, checkout, profiles, runner, "--json")

    assert code == 0
    assert [
        (row["profile"], row["state"], row["engine"]) for row in _json_rows(out)
    ] == [
        ("alpha", "running", "local"),
        ("alpha", "exited", "far"),
    ]


def test_an_unreachable_engine_is_a_row_and_a_failure_and_hides_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _repo_root(tmp_path)
    _make_instance(checkout, "far")
    profiles = profiles_repo(tmp_path, valid_documents("alpha"))
    runner = _FakeRunner()
    runner.queue(_ok(_ps("general-dev-alpha", "running", "alpha", "ref")))
    runner.queue(_err("error during connect: the forward is not open"))

    code, out, err = _list_rows(
        monkeypatch, capsys, checkout, profiles, runner, "--json"
    )

    assert code == 1
    assert [
        (row["profile"], row["state"], row["engine"]) for row in _json_rows(out)
    ] == [
        ("alpha", "running", "local"),
        (None, "unreachable", "far"),
    ]
    assert "ERROR: far" in err
    assert "error during connect" in err


def test_the_table_lists_a_profile_with_no_container_as_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _repo_root(tmp_path)
    profiles = profiles_repo(tmp_path, valid_documents("alpha", "beta"))
    runner = _FakeRunner()
    runner.queue(_ok(_ps("general-dev-alpha", "running", "alpha", "ref")))

    code, out, _ = _list_rows(monkeypatch, capsys, checkout, profiles, runner)

    assert code == 0
    header, *rows, summary = out.splitlines()
    assert header.split() == ["PROFILE", "STATE", "ENGINE", "CONTAINER", "REF"]
    assert rows[0].split() == ["alpha", "running", "local", "general-dev-alpha", "ref"]
    assert rows[1].split() == ["beta", "absent", "-", "-", "-"]
    assert summary == "2 profile(s), 1 container(s) listed across 1 engine(s)"


def test_the_listing_needs_the_profiles_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checkout = _repo_root(tmp_path)
    runner = _FakeRunner()
    monkeypatch.delenv(PROFILES_VARIABLE, raising=False)
    monkeypatch.setattr(containers, "subprocess_runner", runner)

    code = run_cli(
        monkeypatch, checkout, ["profile-list", "--local-context", _LOCAL_CONTEXT]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert PROFILES_VARIABLE in captured.err
    assert runner.calls == [], (
        "no engine is probed before the selection is known to be usable"
    )
