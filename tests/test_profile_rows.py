"""`profile-list`: every profile with the state of its container, from one merge.

`make status`, `make list-containers` and `profile-list` show rows built from the same
two facts: the profiles the profiles repository holds, and the containers an engine
reports for this project's label. A profile with no container is `absent`, a container
whose profile file is gone is an `unknown profile`, and an engine that cannot answer is
a row of its own and a failure, so one engine being down never hides what the others
reported.

A folder that holds a `profile.json` under a name the schema refuses is a row too, in
the state `name refused`, with the reasons the schema gives for the name, so a profile
that cannot be built is not missing from the listing.

The rows are driven through `cli.main` with a fake docker runner, the seam
`tests/test_containers_listing.py` uses, so no case reaches docker.
"""

from __future__ import annotations

import errno
import json
import os
import re
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from devcontainer_config import containers
from gd_kit import secrets_scan
from gd_kit.profile.model import CLAUDE_VOLUME_SUFFIX, RESERVED_PROFILE_NAMES
from gd_kit.profile.redaction import REDACTED
from gd_kit.profile.validate import name_problems
from gitfixtures import run_cli
from profile_select_support import (
    PINNED_PROJECT_NAME,
    PROFILES_VARIABLE,
    profiles_repo,
    valid_documents,
)
from profile_support import fixture_document
from refusal_support import NEEDS_A_PERMISSION_REFUSAL, NO_SEARCH_MODES, refused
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


def _volumes_of(name: str) -> str:
    """The four volumes the row names for the profile `name`, space separated: the
    workspace and Claude volumes and the profile's own two VS Code volumes (issue
    #108)."""
    return (
        f"general-dev-{name} general-dev-{name}-claude "
        f"vscode-server-general-dev-{name} "
        f"vscode-extensions-cache-general-dev-{name}"
    )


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
            "volumes": _volumes_of("alpha"),
        },
        {
            "profile": "beta",
            "state": "absent",
            "engine": None,
            "container": None,
            "ref": None,
            "volumes": _volumes_of("beta"),
        },
        {
            "profile": "gone",
            "state": "unknown profile",
            "engine": "local",
            "container": "general-dev-gone",
            "ref": COMMIT,
            "volumes": None,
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
        "volumes": None,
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
    assert header.split() == [
        "PROFILE",
        "STATE",
        "ENGINE",
        "CONTAINER",
        "REF",
        "VOLUMES",
    ]
    assert _cells(rows[0]) == [
        "alpha",
        "running",
        "local",
        "general-dev-alpha",
        "ref",
        _volumes_of("alpha"),
    ]
    assert _cells(rows[1]) == ["beta", "absent", "-", "-", "-", _volumes_of("beta")]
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


# ---------------------------------------------------------------------------
# a folder whose name the schema refuses
# ---------------------------------------------------------------------------

STATE_REFUSED = "name refused"

# One folder for each way `name_problems` refuses a name: the grammar (an upper-case
# letter, an underscore, a hyphen first or twice in a row, a character that does not
# print), a reserved name, a name that ends in the Claude volume suffix, and a name that
# looks like a credential. The two credential-shaped names are composed from the
# scanner's own sample prefixes when this file is imported and never written out, so the
# repository's own scan finds nothing in it.
_CONTROL_CHARACTER = "bad\nname"
_CREDENTIAL_SHAPED = secrets_scan.SAMPLE_PREFIXES["anthropic-key"][0] + uuid.uuid4().hex
_UPPER_CASE_CREDENTIAL_SHAPED = (
    secrets_scan.SAMPLE_PREFIXES["aws-access-key-id"][0] + uuid.uuid4().hex[:16].upper()
)
REFUSED_FOLDERS = {
    "ends in the claude volume suffix": f"work{CLAUDE_VOLUME_SUFFIX}",
    "reserved": sorted(RESERVED_PROFILE_NAMES)[0],
    "upper case": "Mixed",
    "underscore": "my_profile",
    "leading hyphen": "-lead",
    "doubled hyphen": "a--b",
    "character that does not print": _CONTROL_CHARACTER,
    "looks like a credential": _CREDENTIAL_SHAPED,
    "upper case and looks like a credential": _UPPER_CASE_CREDENTIAL_SHAPED,
}

# The folders a failure must name without printing the name as it is: a printable name
# the schema refuses, one with an escape sequence, one with a line break that would
# start a second failure, and one that looks like a credential.
_ESCAPE_SEQUENCE = "red\x1b[31mtext"
_FORGED_FAILURE = "x\nERROR: forged line"
NAMED_IN_A_FAILURE = {
    "printable": "Mixed",
    "escape sequence": _ESCAPE_SEQUENCE,
    "line break that starts a second failure": _FORGED_FAILURE,
    "looks like a credential": _CREDENTIAL_SHAPED,
}

# What a listing says for a folder whose name must not be printed as it is: one that
# holds a character that does not print is quoted, and one that looks like a credential
# is withheld, as every other message of a profile does.
_SHOWN_AS = {
    _CONTROL_CHARACTER: repr(_CONTROL_CHARACTER),
    _ESCAPE_SEQUENCE: repr(_ESCAPE_SEQUENCE),
    _FORGED_FAILURE: repr(_FORGED_FAILURE),
    _CREDENTIAL_SHAPED: REDACTED,
    _UPPER_CASE_CREDENTIAL_SHAPED: REDACTED,
}

_VALID = "ok"
_NO_CONTAINER = {"engine": None, "container": None, "ref": None, "volumes": None}


def _profiles_holding(tmp_path: Path, *folders: str) -> Path:
    """A profiles repository with the valid profile `ok`, and a folder named for each of
    `folders` that holds a `profile.json`.

    The folders are written without a commit, because the listing reads the disk.
    """
    root = profiles_repo(tmp_path, valid_documents(_VALID))
    for name in folders:
        folder = root / "profiles" / name
        folder.mkdir()
        (folder / "profile.json").write_text(
            json.dumps(fixture_document()), encoding="utf-8"
        )
    return root


def _refused_row(folder: str) -> dict[str, object]:
    """The row the listing gives the folder `folder`, as `--json` prints it."""
    return {
        "profile": _SHOWN_AS.get(folder, folder),
        "state": STATE_REFUSED,
        **_NO_CONTAINER,
        "problems": name_problems(folder),
    }


def _valid_row() -> dict[str, object]:
    return {
        "profile": _VALID,
        "state": "absent",
        "engine": None,
        "container": None,
        "ref": None,
        "volumes": _volumes_of(_VALID),
    }


def _canonical(rows: list[dict[str, object]]) -> Counter[str]:
    """The rows as a multiset, so two rows that read the same are counted twice and the
    order the listing sorts them in is not part of what is compared."""
    return Counter(json.dumps(row, sort_keys=True) for row in rows)


def _cells(line: str) -> list[str]:
    """The cells of a table line: the table pads columns with at least two spaces, and
    no cell holds two in a row."""
    return re.split(r"\s{2,}", line)


def _listing_with_no_container(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    profiles: Path,
    *args: str,
) -> tuple[int, str, str]:
    """`profile-list` over `profiles`, on an engine that holds no container."""
    runner = _FakeRunner()
    runner.queue(_ok(""))
    return _list_rows(
        monkeypatch, capsys, _repo_root(tmp_path), profiles, runner, *args
    )


def test_every_refused_kind_here_is_a_name_the_schema_refuses_and_says_why() -> None:
    for kind, folder in (*REFUSED_FOLDERS.items(), *NAMED_IN_A_FAILURE.items()):
        assert name_problems(folder), f"{kind}: the schema accepts {folder!r}"
    assert len(name_problems(_UPPER_CASE_CREDENTIAL_SHAPED)) == 2, (
        "one name can have two problems, and the row gives both"
    )


@pytest.mark.parametrize(
    "folder", list(REFUSED_FOLDERS.values()), ids=list(REFUSED_FOLDERS)
)
def test_a_folder_whose_name_the_schema_refuses_is_one_row_that_gives_the_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
) -> None:
    profiles = _profiles_holding(tmp_path, folder)

    code, out, err = _listing_with_no_container(
        monkeypatch, capsys, tmp_path, profiles, "--json"
    )

    assert code == 0, err
    assert _canonical(_json_rows(out)) == _canonical(
        [_valid_row(), _refused_row(folder)]
    )
    if _SHOWN_AS.get(folder, folder) != folder:
        assert folder not in out + err, "the name is printed as it is"


def test_a_folder_of_each_refused_kind_beside_a_valid_profile_is_one_row_each(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folders = list(REFUSED_FOLDERS.values())
    profiles = _profiles_holding(tmp_path, *folders)

    code, out, err = _listing_with_no_container(
        monkeypatch, capsys, tmp_path, profiles, "--json"
    )

    assert code == 0, err
    assert _canonical(_json_rows(out)) == _canonical(
        [_valid_row(), *(_refused_row(folder) for folder in folders)]
    )
    assert len(_json_rows(out)) == 1 + len(REFUSED_FOLDERS)


def test_the_table_shows_a_refused_folder_as_a_row_and_gives_the_reason_below_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folders = (f"work{CLAUDE_VOLUME_SUFFIX}", "Mixed")
    profiles = _profiles_holding(tmp_path, *folders)

    code, out, err = _listing_with_no_container(monkeypatch, capsys, tmp_path, profiles)

    assert (code, err) == (0, "")
    header, *lines = out.splitlines()
    assert header.split() == [
        "PROFILE",
        "STATE",
        "ENGINE",
        "CONTAINER",
        "REF",
        "VOLUMES",
    ]
    rows, reasons, summary = lines[:3], lines[3:-1], lines[-1]
    assert [_cells(row) for row in rows] == [
        ["Mixed", STATE_REFUSED, "-", "-", "-", "-"],
        [_VALID, "absent", "-", "-", "-", _volumes_of(_VALID)],
        [f"work{CLAUDE_VOLUME_SUFFIX}", STATE_REFUSED, "-", "-", "-", "-"],
    ]
    assert reasons == [
        f"profiles/{folder}: {problem}"
        for folder in ("Mixed", f"work{CLAUDE_VOLUME_SUFFIX}")
        for problem in name_problems(folder)
    ]
    assert summary == (
        "1 profile(s), 0 container(s) listed across 1 engine(s), 2 with a refused name"
    )


def test_a_name_with_a_character_that_does_not_print_cannot_break_the_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    profiles = _profiles_holding(tmp_path, _CONTROL_CHARACTER)

    code, out, err = _listing_with_no_container(monkeypatch, capsys, tmp_path, profiles)

    assert code == 0, err
    assert _CONTROL_CHARACTER not in out
    assert repr(_CONTROL_CHARACTER) in out
    assert len(out.splitlines()) == (
        1 + 2 + len(name_problems(_CONTROL_CHARACTER)) + 1
    ), "the header, two rows, the reasons and the summary are every line"


def test_a_credential_shaped_name_is_withheld_from_the_table_and_its_reasons(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    profiles = _profiles_holding(tmp_path, _CREDENTIAL_SHAPED)

    code, out, err = _listing_with_no_container(monkeypatch, capsys, tmp_path, profiles)

    assert code == 0, err
    assert _CREDENTIAL_SHAPED not in out + err
    assert f"profiles/{REDACTED}: " in out


def test_a_container_labeled_with_a_refused_name_stays_an_unknown_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The folder is not a profile, so no container belongs to it: the container is the
    orphan row it was, and the folder is a row of its own."""
    folder = f"work{CLAUDE_VOLUME_SUFFIX}"
    profiles = _profiles_holding(tmp_path, folder)
    runner = _FakeRunner()
    runner.queue(_ok(_ps(f"general-dev-{folder}", "running", folder, COMMIT)))

    code, out, err = _list_rows(
        monkeypatch, capsys, _repo_root(tmp_path), profiles, runner, "--json"
    )

    assert code == 0, err
    assert Counter(
        (row["profile"], row["state"], row["container"]) for row in _json_rows(out)
    ) == Counter(
        [
            (_VALID, "absent", None),
            (folder, "unknown profile", f"general-dev-{folder}"),
            (folder, STATE_REFUSED, None),
        ]
    )


@NEEDS_A_PERMISSION_REFUSAL
@pytest.mark.parametrize("mode", NO_SEARCH_MODES)
def test_a_folder_the_disk_will_not_look_into_fails_the_listing_whatever_it_is_called(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: int,
) -> None:
    """Whether `profiles/Mixed` holds a `profile.json` cannot be told when it cannot be
    searched, and the listing has a row for each folder that does, so it names the
    folder instead of leaving it out."""
    profiles = _profiles_holding(tmp_path, "Mixed")
    entry = profiles / "profiles" / "Mixed"

    with refused(entry, mode):
        code, out, err = _listing_with_no_container(
            monkeypatch, capsys, tmp_path, profiles
        )

    assert code == 1
    assert out == ""
    assert PROFILES_VARIABLE in err
    assert str(entry) in err
    assert "Permission denied" in err


@contextmanager
def _a_profile_file_that_links_to_itself(entry: Path) -> Iterator[None]:
    """`entry/profile.json` as a link to itself, which the disk refuses to look up for
    every user, root included. Git stores such a link, so a cloned profiles repository
    can hold one."""
    profile_file = entry / "profile.json"
    profile_file.unlink()
    profile_file.symlink_to(profile_file.name)
    yield


def _one_failure_that_names_the_folder_safely(
    profiles: Path, folder: str, reason: int, listing: tuple[int, str, str]
) -> None:
    """`listing` is a failure that names `profiles/<folder>` as a person may read it
    and says why the disk refused (`reason`, an `errno`), in one `ERROR:` line."""
    code, out, err = listing
    shown = _SHOWN_AS.get(folder, folder)
    assert code == 1, err
    assert out == ""
    assert PROFILES_VARIABLE in err
    assert f"cannot read {profiles / 'profiles' / shown}: {os.strerror(reason)}" in err
    if shown != folder:
        assert folder not in err, "the name is printed as it is"
    assert [char for char in err if not char.isprintable() and char != "\n"] == [], (
        "a character that does not print reaches the terminal"
    )
    assert len([line for line in err.splitlines() if line.startswith("ERROR:")]) == 1, (
        "a name that holds a line break starts a failure of its own"
    )


@pytest.mark.parametrize(
    "folder", list(NAMED_IN_A_FAILURE.values()), ids=list(NAMED_IN_A_FAILURE)
)
def test_a_folder_whose_profile_file_cannot_be_looked_up_is_named_as_a_listing_shows_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
) -> None:
    """A link that loops is refused to root as well, so this case needs no `chmod`."""
    profiles = _profiles_holding(tmp_path, folder)

    with _a_profile_file_that_links_to_itself(profiles / "profiles" / folder):
        listing = _listing_with_no_container(monkeypatch, capsys, tmp_path, profiles)

    _one_failure_that_names_the_folder_safely(profiles, folder, errno.ELOOP, listing)


@NEEDS_A_PERMISSION_REFUSAL
@pytest.mark.parametrize("mode", NO_SEARCH_MODES)
@pytest.mark.parametrize(
    "folder", list(NAMED_IN_A_FAILURE.values()), ids=list(NAMED_IN_A_FAILURE)
)
def test_a_folder_the_disk_will_not_search_is_named_as_a_listing_shows_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    folder: str,
    mode: int,
) -> None:
    profiles = _profiles_holding(tmp_path, folder)

    with refused(profiles / "profiles" / folder, mode):
        listing = _listing_with_no_container(monkeypatch, capsys, tmp_path, profiles)

    _one_failure_that_names_the_folder_safely(profiles, folder, errno.EACCES, listing)


def test_a_folder_with_no_profile_file_has_no_row_whatever_it_is_called(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    profiles = _profiles_holding(tmp_path)
    folder = profiles / "profiles"
    (folder / "Notes").mkdir()
    (folder / "Notes" / "README.md").write_text("not a profile\n", encoding="utf-8")
    (folder / f"empty{CLAUDE_VOLUME_SUFFIX}").mkdir()
    (folder / "Docs" / "profile.json").mkdir(parents=True)
    (folder / "README.md").write_text("also not\n", encoding="utf-8")

    code, out, err = _listing_with_no_container(
        monkeypatch, capsys, tmp_path, profiles, "--json"
    )

    assert code == 0, err
    assert _json_rows(out) == [_valid_row()]
