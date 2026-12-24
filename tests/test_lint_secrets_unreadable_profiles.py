"""A profiles folder that cannot be read ends the scan in the named error, not a
traceback.

`profile_select._names_in` turns the `OSError` of listing the `profiles` folder into a
`ProfileSelectError` that names `GD_PROFILES_DIR`, which `secrets._profiles_under`
already turns into a `SecretScanError`. Without that, the scan ends in a
`PermissionError` and `lint-secrets` prints a traceback, which a person cannot act on.

A folder of the profiles repository that holds a `profile.json` under a name the schema
refuses is a profile the scan cannot read as well. It fails the scan and is named, with
the problem the schema reports for its name, in place of being left out without a word.

The folder is made unreadable with a real `chmod`, so the failure is the operating
system's own and no function is replaced. The cases state their precondition and fail
when it does not hold (a process that can read a folder whatever its mode, such as root,
cannot run them), except the cases that need a folder the disk will not look into, which
skip for such a process as the other test files do. They all put the mode back so the
temporary folder can be removed.

The disk's refusal has to reach the scan on every Python version. `Path.is_file` raises
the permission error before Python 3.14 and answers "no" from it, so a scan that asked
it would report the refusal on one interpreter and go on in silence on the other.
"""

from __future__ import annotations

import os
import stat
import subprocess
import uuid
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

import pytest
from devcontainer_config import hostcreds, secrets
from gd_kit.profile.redaction import credential_kind
from gd_kit.profile.validate import name_problems
from gd_kit.secrets_scan import SecretScanError
from gitfixtures import generated_root, init_repo, run_cli
from profile_push_support import a_mac
from profile_select_support import profiles_repo
from profile_support import changed, fixture_document

PROFILES_DIR = "GD_PROFILES_DIR"


@pytest.fixture
def unreadable_profiles(tmp_path: Path) -> Iterator[Path]:
    """A profiles repository whose `profiles` folder the process cannot list."""
    repository = profiles_repo(tmp_path, {"demo": fixture_document()})
    folder = repository / "profiles"
    original = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(0)
    try:
        assert not os.access(folder, os.R_OK), (
            "this process can read a folder of mode 000"
        )
        yield repository
    finally:
        folder.chmod(original)


def _nothing_is_asked(
    argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    raise AssertionError(
        "the keychain was asked, and a scan that cannot read the profiles asks nothing"
    )


def test_the_scan_names_the_variable_when_the_profiles_folder_cannot_be_read(
    unreadable_profiles: Path,
) -> None:
    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(unreadable_profiles), _nothing_is_asked)

    message = str(raised.value)
    assert PROFILES_DIR in message


def test_lint_secrets_ends_in_the_named_error_and_no_traceback(
    unreadable_profiles: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    monkeypatch.setenv(PROFILES_DIR, str(unreadable_profiles))
    monkeypatch.setattr(hostcreds, "subprocess_runner", _nothing_is_asked)

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert PROFILES_DIR in captured.err
    assert "Traceback" not in captured.err + captured.out


# ---------------------------------------------------------------------------
# a folder the scan cannot take for a profile is named, not skipped
# ---------------------------------------------------------------------------

# Names the schema refuses, which `profile_select.known_profiles` leaves out of the
# profiles it lists: a name that ends in `-claude` (it was a valid name before decision
# D18), one with an upper-case letter, and a reserved one. A folder with such a name
# that holds a `profile.json` is a profile as far as a person is concerned, and a secret
# only it declares would not be compared.
REFUSED_NAMES = {
    "ends in -claude": "work-claude",
    "upper case": "Mixed",
    "reserved": "repo",
}


def _repository_with(tmp_path: Path, *folders: str) -> Path:
    """A profiles repository: the usable profile `ok` and a copy of it in each of
    `folders`."""
    return profiles_repo(
        tmp_path, {name: fixture_document() for name in ("ok", *folders)}
    )


@pytest.mark.parametrize(
    "folder", list(REFUSED_NAMES.values()), ids=list(REFUSED_NAMES)
)
def test_a_folder_whose_name_a_profile_cannot_have_fails_the_scan_naming_it_and_why(
    tmp_path: Path, folder: str
) -> None:
    repository = _repository_with(tmp_path, folder)

    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(repository), _nothing_is_asked)

    message = str(raised.value)
    assert f"profiles/{folder}" in message
    assert name_problems(folder)[0] in message
    assert (
        "Rename each folder to a name a profile can have, or move it out of profiles/"
        in message
    )


def test_every_such_folder_is_named_in_the_one_failure(tmp_path: Path) -> None:
    folders = list(REFUSED_NAMES.values())
    repository = _repository_with(tmp_path, *folders)

    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(repository), _nothing_is_asked)

    message = str(raised.value)
    for folder in folders:
        assert f"profiles/{folder}" in message
        assert name_problems(folder)[0] in message


def test_a_profiles_folder_that_holds_nothing_but_such_a_folder_still_names_it(
    tmp_path: Path,
) -> None:
    repository = profiles_repo(tmp_path, {"work-claude": fixture_document()})

    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(repository), _nothing_is_asked)

    assert "profiles/work-claude" in str(raised.value)


def test_a_folder_with_such_a_name_that_holds_no_profile_file_is_not_a_profile(
    tmp_path: Path,
) -> None:
    """Notes, a build folder or a clone beside the profiles are not profiles, whatever
    they are called, and the scan has nothing to say about them."""
    repository = _repository_with(tmp_path)
    (repository / "profiles" / "Notes").mkdir()
    (repository / "profiles" / "Notes" / "README.md").write_text(
        "not a profile\n", encoding="utf-8"
    )
    (repository / "profiles" / "README.md").write_text("also not\n", encoding="utf-8")
    mac, _ = a_mac(keychain_project="general-dev")

    found = secrets.profile_secret_values(str(repository), mac)

    assert found.profile_count == 1


def test_lint_secrets_names_the_folder_on_stderr_and_ends_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repository = _repository_with(tmp_path, "work-claude")
    root = generated_root(tmp_path)
    init_repo(root)
    monkeypatch.setenv(PROFILES_DIR, str(repository))
    monkeypatch.setattr(hostcreds, "subprocess_runner", _nothing_is_asked)

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert "profiles/work-claude" in captured.err
    assert "Traceback" not in captured.err + captured.out
    assert "hostcreds values" not in captured.out, (
        "no report of a scan that did not run"
    )


@pytest.fixture
def unsearchable_folder(tmp_path: Path) -> Iterator[Path]:
    """A profiles repository whose folder `Mixed`, a name no profile can have, cannot be
    looked into: whether it holds a `profile.json` is unknown."""
    repository = _repository_with(tmp_path)
    folder = repository / "profiles" / "Mixed"
    folder.mkdir()
    original = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(0)
    try:
        assert not os.access(folder, os.X_OK), (
            "this process can search a folder of mode 000"
        )
        yield repository
    finally:
        folder.chmod(original)


def test_a_folder_that_cannot_be_looked_into_fails_the_scan_naming_it(
    unsearchable_folder: Path,
) -> None:
    """The scan cannot say it holds no profile, so it does not say so: it names the
    folder, the way it names a profiles folder it cannot list."""
    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(unsearchable_folder), _nothing_is_asked)

    message = str(raised.value)
    assert "profiles/Mixed" in message
    assert "cannot be read" in message
    assert PROFILES_DIR in message


@pytest.fixture
def unsearchable_profile(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """A profiles repository and the folder of its profile `ok`, a name a profile can
    have, which cannot be looked into: whether it holds a `profile.json` is unknown."""
    if os.geteuid() == 0:
        pytest.skip("root reads every folder, so no mode makes one unsearchable to it")
    repository = _repository_with(tmp_path)
    folder = repository / "profiles" / "ok"
    original = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(0)
    try:
        yield repository, folder
    finally:
        folder.chmod(original)


def test_a_profile_folder_that_cannot_be_looked_into_fails_the_scan_naming_it(
    unsearchable_profile: tuple[Path, Path],
) -> None:
    """The profiles are listed by their names and a folder is a profile when it holds a
    `profile.json`. A folder the disk will not look into is neither one nor the other,
    and Python 3.14 and later answer "no file" for it, which left its secrets out of the
    scan in silence."""
    repository, folder = unsearchable_profile

    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(repository), _nothing_is_asked)

    message = str(raised.value)
    assert PROFILES_DIR in message
    assert str(folder) in message
    assert "cannot read" in message


def test_a_root_that_cannot_be_searched_fails_the_scan_of_shell_env_naming_the_file(
    tmp_path: Path,
) -> None:
    """`shell.env` is absent in a fresh clone and the scan goes on without it. A root
    the disk will not search is not a clone without the file, and the scan does not say
    it is."""
    if os.geteuid() == 0:
        pytest.skip("root reads every folder, so no mode makes one unsearchable to it")
    root = generated_root(tmp_path)
    (root / "shell.env").write_text("MY_KEY=value\n", encoding="utf-8")
    original = stat.S_IMODE(root.stat().st_mode)
    root.chmod(0)
    try:
        with pytest.raises(SecretScanError) as raised:
            secrets.shell_env_lines(root)
    finally:
        root.chmod(original)

    message = str(raised.value)
    assert str(root / "shell.env") in message
    assert "cannot read" in message


def test_a_folder_named_like_a_credential_or_with_a_line_break_is_not_printed_as_it_is(
    tmp_path: Path,
) -> None:
    """The folder name is a person's choice, and the report goes to a terminal and a CI
    log: a name that looks like a token is withheld, and one with a line break cannot
    add a line to it."""
    token = "ghp_" + uuid.uuid4().hex[:32] + uuid.uuid4().hex[:4]
    assert credential_kind(token) is not None, (
        "the case needs a name that looks like a token"
    )
    planted = "work\nERROR: planted line"
    repository = _repository_with(tmp_path, token, planted)

    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(repository), _nothing_is_asked)

    message = str(raised.value)
    assert token not in message
    assert "profiles/<redacted>" in message
    assert "\nERROR: planted line" not in message
    assert "work\\nERROR: planted line" in message


def test_the_scan_that_cannot_read_the_profiles_says_how_to_go_on(
    unreadable_profiles: Path,
) -> None:
    """Two ways out: point the variable at the profiles repository, or unset it, which
    scans without profiles and says so in the report."""
    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(unreadable_profiles), _nothing_is_asked)

    assert str(raised.value).splitlines()[-1] == (
        f"Point {PROFILES_DIR} at your profiles repository, or unset it to scan "
        "without profiles."
    )


def test_a_profile_that_is_not_valid_fails_the_scan_with_the_command_that_checks_it(
    tmp_path: Path,
) -> None:
    """The error of the loader lists the problems, and the line after it names the
    command that lists them again after an edit, with the file."""
    document = changed(fixture_document(), (("schema",), 2))
    repository = profiles_repo(tmp_path, {"beta": document})

    with pytest.raises(SecretScanError) as raised:
        secrets.profile_secret_values(str(repository), _nothing_is_asked)

    message = str(raised.value)
    file = repository / "profiles" / "beta" / "profile.json"
    assert (
        "the profile beta cannot be read, so its secrets cannot be checked for"
        in message
    )
    assert message.splitlines()[-1] == (
        f"Fix the profile (make profile-check PROFILE_FILE={file}), then retry."
    )
